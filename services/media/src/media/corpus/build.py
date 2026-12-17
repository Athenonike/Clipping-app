"""build.patterns: mine the corpus, check the result on held-out accounts, write patterns up, and replace the
active pattern set (old versions stay, inactive). Runs weekly."""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from .patterns import MinedPattern, MiningParams, Sample, evaluate_holdout, facets, mine
from .traits import hook_text
from .writeup import Writer

log = logging.getLogger("media.corpus")


@dataclass
class CorpusRow:
    id: str
    account: str | None
    is_viral: bool | None
    ratio: float | None
    niche: str | None
    items: frozenset[str]
    hook: str | None


def load_corpus(conn: Connection[Any]) -> list[CorpusRow]:
    rows = conn.execute(
        """
        select pv.id::text, pv.platform::text, pv.account_platform_id, pv.is_viral, pv.view_ratio, pv.niche,
               pv.derived, pv.title, pv.caption, vf.hook_type::text, vf.structure,
               vf.signals->'hook'->>'payoff'
        from public.public_videos pv
        left join lateral (
          select hook_type, structure, signals from public.video_features f
          where f.subject_type = 'public_video' and f.subject_id = pv.id
          order by f.created_at desc limit 1
        ) vf on true"""
    ).fetchall()
    return [
        CorpusRow(
            id=r[0],
            account=f"{r[1]}:{r[2]}" if r[2] else None,
            is_viral=r[3],
            ratio=r[4],
            niche=r[5],
            items=facets(r[9], r[10], r[11], r[6]),
            hook=hook_text(r[7], r[8]),
        )
        for r in rows
    ]


def _examples(m: MinedPattern, by_id: dict[str, CorpusRow], n: int = 5) -> list[CorpusRow]:
    viral = sorted((by_id[i] for i in m.member_ids if by_id[i].is_viral), key=lambda r: -(r.ratio or 0.0))
    out: list[CorpusRow] = []
    seen: set[str | None] = set()
    for r in viral:
        if r.account in seen:
            continue
        seen.add(r.account)
        out.append(r)
        if len(out) == n:
            break
    return out


def build_patterns(
    conn: Connection[Any], writer: Writer, params: MiningParams | None = None, folds: int = 5
) -> dict[str, Any]:
    p = params or MiningParams()
    corpus = load_corpus(conn)
    by_id = {r.id: r for r in corpus}
    labelled = [r for r in corpus if r.is_viral is not None and r.account]
    samples = [Sample(r.id, r.account or "", bool(r.is_viral), r.items, r.ratio) for r in labelled]
    niches = sorted({r.niche for r in labelled if r.niche})
    scopes: list[str | None] = [None, *niches]

    previous = {
        (r[0], r[1]): (r[2], r[3])
        for r in conn.execute(
            "select niche, cluster_key, name, description from public.patterns where active"
        ).fetchall()
    }
    summary: dict[str, Any] = {
        "corpus": {
            "videos": len(corpus),
            "labelled": len(labelled),
            "viral": sum(1 for r in labelled if r.is_viral),
            "with_features": sum(1 for r in corpus if any(i.startswith("hook_type=") for i in r.items)),
        },
        "writer": writer.name,
        "scopes": {},
    }
    results: list[tuple[str | None, MinedPattern, str, str, list[str]]] = []
    for scope in scopes:
        ss = [s for s, r in zip(samples, labelled, strict=True) if scope is None or r.niche == scope]
        n_v = sum(s.viral for s in ss)
        info: dict[str, Any] = {"samples": len(ss), "viral": n_v, "accounts": len({s.account for s in ss})}
        if n_v < 3 * p.min_support:
            info["skipped"] = f"fewer than {3 * p.min_support} viral posts"
            summary["scopes"][scope or "all"] = info
            continue
        mined = mine(ss, p)
        info["holdout"] = evaluate_holdout(ss, p, folds)
        info["boost"] = sum(1 for m in mined if m.kind == "boost")
        info["avoid"] = sum(1 for m in mined if m.kind == "avoid")
        summary["scopes"][scope or "all"] = info
        for m in mined:
            ex = _examples(m, by_id)
            prev = previous.get((scope, m.key))
            name, desc = prev if prev else writer.write(m, scope, [r.hook for r in ex if r.hook])
            results.append((scope, m, name, desc, [r.id for r in ex]))

    build_id = _persist(conn, p, summary, results, corpus)
    summary["build_id"] = build_id
    summary["patterns"] = len(results)
    log.info("pattern build %s: %d patterns", build_id, len(results))
    return summary


def _persist(
    conn: Connection[Any],
    p: MiningParams,
    summary: dict[str, Any],
    results: list[tuple[str | None, MinedPattern, str, str, list[str]]],
    corpus: list[CorpusRow],
) -> str:
    row = conn.execute(
        "insert into public.pattern_builds (params, summary) values (%s, %s) returning id::text",
        (Jsonb(p.__dict__), Jsonb(summary)),
    ).fetchone()
    assert row is not None
    build_id: str = row[0]
    conn.execute("update public.patterns set active = false where active")
    conn.execute("delete from public.public_video_patterns")
    by_scope: dict[str | None, list[CorpusRow]] = defaultdict(list)
    for r in corpus:
        by_scope[None].append(r)
        if r.niche:
            by_scope[r.niche].append(r)
    for scope, m, name, desc, examples in results:
        prow = conn.execute(
            """
            insert into public.patterns
              (name, description, cluster_key, version, viral_ratio, example_video_ids, active, niche,
               build_id, stats)
            values (%s, %s, %s,
                    coalesce((select max(version) from public.patterns
                              where cluster_key = %s and niche is not distinct from %s), 0) + 1,
                    %s, %s::uuid[], true, %s, %s, %s)
            returning id""",
            (name, desc, m.key, m.key, scope, round(m.ratio, 4), examples, scope, build_id, Jsonb(m.stats())),
        ).fetchone()
        assert prow is not None
        items = frozenset(m.items)
        members = [r.id for r in by_scope[scope] if items <= r.items]
        with conn.cursor() as cur:
            cur.executemany(
                "insert into public.public_video_patterns (public_video_id, pattern_id) values (%s, %s)",
                [(i, prow[0]) for i in members],
            )
    return build_id
