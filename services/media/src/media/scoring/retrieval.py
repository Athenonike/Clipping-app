"""What the judge and the generator see besides the candidates: patterns, viral examples, our own history.

Data comes only from sources the design doc allows: the public pattern library (virality brief V2, built
from the official YouTube and Instagram APIs) and our own creators' post outcomes (brief V3). The DB
retriever reads V2's and V3's tables when they exist and returns less when they do not, so the scorer runs
(with a weaker context) before those PRs land.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Protocol

from psycopg import Connection
from psycopg.rows import dict_row

from .config import ScoringSettings

log = logging.getLogger("media.scoring")


@dataclass
class PatternRef:
    id: str
    name: str
    cluster_key: str  # conjunction of facet items, e.g. "hook_type=pov|hook_named_pain" (V2)
    viral_ratio: float | None
    description: str | None = None
    kind: str = "boost"  # 'boost' (over-represented in viral posts) or 'avoid' (under-represented)
    ratio_ci_low: float | None = None
    ratio_ci_high: float | None = None

    @property
    def strength(self) -> float | None:
        """Conservative ratio: the CI bound nearest to 1 when V2 has a bootstrap interval."""
        bound = self.ratio_ci_low if self.kind == "boost" else self.ratio_ci_high
        return bound if bound is not None else self.viral_ratio

    @property
    def items(self) -> frozenset[str]:
        return frozenset(x for x in self.cluster_key.split("|") if x)


@dataclass
class Example:
    """A hook with a known outcome: a viral public video, or one of our own posts (hit or miss)."""

    text: str
    hook_type: str | None
    kind: str  # 'viral' | 'own_hit' | 'own_miss'
    lift: float | None = None  # view_ratio for public videos (as log), lift_views for own posts
    format: str | None = None


@dataclass
class RetrievalContext:
    niches: list[str] = field(default_factory=list)
    patterns: list[PatternRef] = field(default_factory=list)
    viral_examples: list[Example] = field(default_factory=list)
    own_hits: list[Example] = field(default_factory=list)
    own_misses: list[Example] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what was missing, for provenance

    def tested_arms(self) -> set[tuple[str | None, str | None]]:
        """(hook_type, format) pairs we already have outcomes for."""
        return {(e.hook_type, e.format) for e in self.own_hits + self.own_misses}


class Retriever(Protocol):
    def context(self, campaign_id: str, source_video_id: str | None) -> RetrievalContext: ...


class StaticRetriever:
    """Fixed context, for tests and the benchmark."""

    def __init__(self, ctx: RetrievalContext) -> None:
        self.ctx = ctx

    def context(self, campaign_id: str, source_video_id: str | None) -> RetrievalContext:
        return self.ctx


def _rows(conn: Connection[Any], sql: str, params: tuple[Any, ...] | dict[str, Any]) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def _relation_exists(conn: Connection[Any], name: str) -> bool:
    r = _rows(conn, "select to_regclass(%s) is not null as ok", (name,))
    return bool(r and r[0]["ok"])


def _columns(conn: Connection[Any], table: str) -> set[str]:
    r = _rows(
        conn,
        "select column_name from information_schema.columns"
        " where table_schema = 'public' and table_name = %s",
        (table,),
    )
    return {str(x["column_name"]) for x in r}


class DbRetriever:
    def __init__(self, conn: Connection[Any], s: ScoringSettings) -> None:
        self.conn, self.s = conn, s

    def context(self, campaign_id: str, source_video_id: str | None) -> RetrievalContext:
        ctx = RetrievalContext()
        camp = _rows(
            self.conn,
            "select org_id, target_audience from public.campaigns where id = %s",
            (campaign_id,),
        )
        if not camp:
            ctx.notes.append("campaign not found")
            return ctx
        org_id = str(camp[0]["org_id"])
        ta = camp[0]["target_audience"] or {}
        ctx.niches = [str(n) for n in (ta.get("niches") or []) if n]
        self._patterns(ctx)
        self._viral(ctx, source_video_id)
        self._own(ctx, org_id)
        return ctx

    # --- V2: pattern library --------------------------------------------------------------------------------
    def _patterns(self, ctx: RetrievalContext) -> None:
        cols = _columns(self.conn, "patterns")
        niche_filter = "and (niche is null or niche = any(%s))" if "niche" in cols and ctx.niches else ""
        has_stats = "stats" in cols
        lo = "(stats->>'ratio_ci_low')::float8" if has_stats else "null::float8"
        hi = "(stats->>'ratio_ci_high')::float8" if has_stats else "null::float8"
        kind = (
            "coalesce(stats->>'kind', case when viral_ratio < 1 then 'avoid' else 'boost' end)"
            if has_stats
            else "case when viral_ratio < 1 then 'avoid' else 'boost' end"
        )
        params: tuple[Any, ...] = (ctx.niches,) if niche_filter else ()
        rows = _rows(
            self.conn,
            f"""select id, name, description, cluster_key, viral_ratio, {lo} as ci_low, {hi} as ci_high,
                       {kind} as kind
                from public.patterns where active {niche_filter}""",  # noqa: S608
            params,
        )
        refs = [
            PatternRef(
                id=str(r["id"]),
                name=r["name"],
                cluster_key=r["cluster_key"],
                viral_ratio=r["viral_ratio"],
                description=r["description"],
                kind=r["kind"],
                ratio_ci_low=r["ci_low"],
                ratio_ci_high=r["ci_high"],
            )
            for r in rows
        ]
        boost = sorted((p for p in refs if p.kind == "boost"), key=lambda p: -(p.strength or 0.0))
        avoid = sorted((p for p in refs if p.kind == "avoid"), key=lambda p: p.strength or 1.0)
        n = self.s.retrieval_patterns
        ctx.patterns = boost[:n] + avoid[: max(1, n // 3)]
        if not refs:
            ctx.notes.append("no active patterns (V2 pattern library empty or not built)")

    def _viral(self, ctx: RetrievalContext, source_video_id: str | None) -> None:
        cols = _columns(self.conn, "public_videos")
        has_niche, has_ratio = "niche" in cols, "view_ratio" in cols
        niche_sql = "and pv.niche = any(%(niches)s)" if has_niche and ctx.niches else ""
        hook_sql = (
            "coalesce(vf.signals->'hook'->>'spoken_first_line', vf.signals->'hook'->>'onscreen_text_3s',"
            " split_part(coalesce(pv.title, pv.caption, ''), E'\\n', 1))"
        )
        ratio_sql = "pv.view_ratio" if has_ratio else "null::float8"
        params: dict[str, Any] = {
            "niches": ctx.niches,
            "k": self.s.retrieval_viral_examples,
            "src": source_video_id,
        }
        nn = ""
        if source_video_id:
            # Nearest neighbours by the source video's transcript embedding, same embedding model only.
            nn = """, src as (select embedding, model from public.embeddings
                              where subject_type = 'source_video' and subject_id = %(src)s
                                and kind = 'transcript' limit 1)"""
        by_ratio = f"{ratio_sql} desc nulls last"
        nearest = (
            "(select min(e.embedding operator(extensions.<=>) src.embedding)"
            " from public.embeddings e, src"
            " where e.subject_type = 'public_video' and e.subject_id = pv.id and e.model = src.model"
            " and e.kind in ('hook', 'caption', 'transcript')) nulls last"
        )
        order = f"order by {nearest}, {by_ratio}" if source_video_id else f"order by {by_ratio}"  # noqa: S608
        sql = f"""with base as (select 1){nn}
            select {hook_sql} as hook, vf.hook_type::text as hook_type, {ratio_sql} as ratio
            from public.public_videos pv
            left join lateral (select signals, hook_type from public.video_features
                               where subject_type = 'public_video' and subject_id = pv.id
                               order by created_at desc limit 1) vf on true
            where pv.is_viral is true {niche_sql}
            {order}
            limit %(k)s"""  # noqa: S608 - only fixed fragments are interpolated
        try:
            with self.conn.transaction():  # savepoint: a failure here must not abort the caller's transaction
                rows = _rows(self.conn, sql, params)
        except Exception as exc:  # noqa: BLE001 - e.g. pgvector operator missing in a bare test DB
            log.warning("viral example retrieval failed, continuing without: %s", exc)
            rows = []
        ctx.viral_examples = [
            Example(
                text=str(r["hook"]).strip(),
                hook_type=r["hook_type"],
                kind="viral",
                lift=math.log(r["ratio"]) if r["ratio"] and r["ratio"] > 0 else None,
            )
            for r in rows
            if r["hook"] and str(r["hook"]).strip()
        ]
        if not ctx.viral_examples:
            ctx.notes.append("no viral examples (V2 corpus empty, purged, or no niche match)")

    # --- V3: our own outcomes -------------------------------------------------------------------------------
    def _own(self, ctx: RetrievalContext, org_id: str) -> None:
        if not _relation_exists(self.conn, "public.post_outcome_labels"):
            ctx.notes.append("no own history (post_outcome_labels not present: V3 not merged)")
            return
        scope = "and l.org_id = %(org)s" if self.s.retrieval_own_scope == "org" else ""
        base = f"""select h.text, h.hook_type::text as hook_type, l.format::text as format, l.lift_views
            from public.post_outcome_labels l
            join public.hooks h on h.id = l.hook_id and h.org_id = l.org_id
            join public.campaigns c on c.id = l.campaign_id and c.org_id = l.org_id
            where l.horizon = '72h' and l.lift_views is not null {scope}
              and (cardinality(%(niches)s::text[]) = 0
                   or coalesce(c.target_audience->'niches', '[]'::jsonb) ?| %(niches)s::text[])"""  # noqa: S608
        p: dict[str, Any] = {"org": org_id, "niches": ctx.niches, "k": self.s.retrieval_own_examples}
        hits = _rows(self.conn, base + " and l.is_hit order by l.lift_views desc limit %(k)s", p)
        misses = _rows(self.conn, base + " and not l.is_hit order by l.lift_views asc limit %(k)s", p)
        ctx.own_hits = [
            Example(r["text"], r["hook_type"], "own_hit", r["lift_views"], r["format"]) for r in hits
        ]
        ctx.own_misses = [
            Example(r["text"], r["hook_type"], "own_miss", r["lift_views"], r["format"]) for r in misses
        ]
