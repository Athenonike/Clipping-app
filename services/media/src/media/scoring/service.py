"""Database side of scoring and selection for one generation batch.

The generator (workstream 3, the generate.briefs job) writes ~300 candidate hooks and variants for a batch,
then calls score_and_select(conn, batch_id, ...). This:

1. loads the batch's candidate variants as VariantSpec,
2. retrieves context (patterns, viral examples, our own hits and misses),
3. scores every candidate and stores one predictions row each (append-only; the report's calibration
   uses them),
4. picks the distinct set and assigns arms (model / random / explore),
5. marks variants selected (selection_arm, selection_rank) or discarded (arm left null), and records the
   selection seed and slot counts in generation_batches.params.selection plus scorer_version.

Briefs are written afterwards by the generator, from the selected variants and their prediction rows.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from clipping_contracts.models import ScoreResult, VariantSpec
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import ScoringSettings, get_scoring_settings
from .retrieval import DbRetriever, Retriever
from .scorer import BatchScores, Scorer, StageAScorer, passes
from .selector import Candidate, Selection, Selector
from .similarity import Embedder, SimilarityModel

log = logging.getLogger("media.scoring")


class BatchError(Exception):
    pass


@dataclass
class BatchOutcome:
    batch_id: str
    scorer_version: str
    candidates: int
    passing: int
    selection: Selection
    scores: BatchScores
    prediction_ids: dict[str, str] = field(default_factory=dict)  # variant_id -> predictions.id

    def summary(self) -> dict[str, Any]:
        j = self.scores.judge
        return {
            "batch_id": self.batch_id,
            "scorer_version": self.scorer_version,
            "candidates": self.candidates,
            "passing": self.passing,
            "selected": len(self.selection.picks),
            "selection": self.selection.params(),
            "seconds": round(self.scores.seconds, 2),
            "cost_usd": round(self.scores.cost_usd, 5),
            "judge_calls": j.calls if j else 0,
            "judge_failed_calls": j.failed_calls if j else 0,
            "notes": self.scores.notes + self.selection.notes,
        }


def _rows(conn: Connection[Any], sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def load_batch(conn: Connection[Any], batch_id: str) -> tuple[dict[str, Any], list[VariantSpec]]:
    b = _rows(
        conn,
        "select id, org_id, campaign_id, source_video_id, params"
        " from public.generation_batches where id = %s",
        (batch_id,),
    )
    if not b:
        raise BatchError(f"generation batch {batch_id} not found")
    rows = _rows(
        conn,
        """select v.id, v.campaign_id, v.moment_id, v.format::text as format, v.caption_style, v.caption_text,
                  coalesce(v.on_screen_text, h.on_screen_text) as on_screen_text, v.length_s, v.cta_type,
                  v.platform::text as platform, v.status::text as status, h.text as hook_text,
                  h.hook_type::text as hook_type
           from public.variants v
           join public.hooks h on h.id = v.hook_id and h.org_id = v.org_id
           where v.batch_id = %s and v.org_id = %s
           order by v.created_at, v.id""",
        (batch_id, b[0]["org_id"]),
    )
    done = [r for r in rows if r["status"] != "candidate"]
    if done:
        raise BatchError(f"batch {batch_id} already has {len(done)} selected or discarded variants")
    specs = [
        VariantSpec.model_validate(
            {
                "variant_id": r["id"],
                "campaign_id": r["campaign_id"],
                "moment_id": r["moment_id"],
                "hook_text": r["hook_text"],
                "hook_type": r["hook_type"],
                "format": r["format"],
                "caption_style": r["caption_style"],
                "caption_text": r["caption_text"],
                "on_screen_text": r["on_screen_text"],
                "length_s": float(r["length_s"]),
                "cta_type": r["cta_type"],
                "platform": r["platform"],
            }
        )
        for r in rows
    ]
    return b[0], specs


def moment_vectors(conn: Connection[Any], moment_ids: list[str]) -> dict[str, list[float]]:
    """Visual/semantic vector per moment when the ingest thread stored one (kind 'moment', one model)."""
    if not moment_ids:
        return {}
    rows = _rows(
        conn,
        """select distinct on (subject_id) subject_id, model, embedding::text as e
           from public.embeddings where subject_type = 'moment' and kind = 'moment' and subject_id = any(%s)
           order by subject_id, created_at desc""",
        (moment_ids,),
    )
    models = {r["model"] for r in rows}
    if len(models) != 1:
        return {}
    return {str(r["subject_id"]): [float(x) for x in r["e"].strip("[]").split(",")] for r in rows}


def exclusive_keys(conn: Connection[Any], batch_id: str) -> dict[str, tuple[str, ...]]:
    """Hard distinctness keys per variant: its hook, and its structure (moment + opening + format). Two
    briefs must differ in source moment, opening or edit format, not only in hook and caption text. The
    opening comes from the brief engine (workstream 3); variants written without one get only the hook key,
    and the similarity threshold still applies to them."""
    rows = _rows(
        conn,
        """select v.id, v.hook_id, v.moment_id, v.format::text as format, to_jsonb(v)->>'opening' as opening
           from public.variants v where v.batch_id = %s""",
        (batch_id,),
    )
    out: dict[str, tuple[str, ...]] = {}
    for r in rows:
        keys = [f"hook:{r['hook_id']}"]
        if r["opening"]:
            keys.append(f"structure:{r['moment_id']}|{r['opening']}|{r['format']}")
        out[str(r["id"])] = tuple(keys)
    return out


def candidates_from(
    specs: list[VariantSpec], scores: BatchScores, keys: dict[str, tuple[str, ...]] | None = None
) -> list[Candidate]:
    keys = keys or {}
    return [
        Candidate(
            variant_id=v.variant_id,
            hook_type=str(getattr(v.hook_type, "value", v.hook_type)),
            format=str(getattr(v.format, "value", v.format)),
            moment_id=str(v.moment_id),
            text=" ".join(x for x in (v.hook_text, v.on_screen_text) if x),
            passes_rubric=passes(r),
            predicted_lift=r.predicted_lift,
            uncertainty=r.uncertainty,
            untested=u,
            exclusive=keys.get(str(v.variant_id), ()),
        )
        for v, r, u in zip(specs, scores.results, scores.untested, strict=True)
    ]


def _insert_predictions(
    conn: Connection[Any], org_id: str, specs: list[VariantSpec], results: list[ScoreResult]
) -> dict[str, str]:
    out: dict[str, str] = {}
    with conn.cursor() as cur:
        for v, r in zip(specs, results, strict=True):
            cur.execute(
                """insert into public.predictions
                     (org_id, variant_id, model_version, predicted_lift, uncertainty, hold_3s,
                     installs_per_1k,
                      band, reasons, rubric)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (
                    org_id,
                    v.variant_id,
                    r.model_version,
                    r.predicted_lift,
                    r.uncertainty,
                    r.hold_3s,
                    r.installs_per_1k,
                    r.band.value if r.band else None,
                    Jsonb(r.reasons),
                    Jsonb(r.rubric or {}),
                ),
            )
            row = cur.fetchone()
            assert row is not None
            out[str(v.variant_id)] = str(row[0])
    return out


def register_model_version(conn: Connection[Any], version: str, params: dict[str, Any]) -> None:
    """One model_versions row per scorer version. The first one becomes live; later ones start in shadow and
    are promoted by the shadow-then-promote pipeline (V6)."""
    with conn.cursor() as cur:
        cur.execute(
            """with live as (select exists (select 1 from public.model_versions
                                           where name = 'scorer' and status = 'live') as any_live)
               insert into public.model_versions (name, kind, stage, version, params, status, promoted_at)
               select 'scorer', 'scorer', 'A', %s, %s,
                      case when any_live then 'shadow' else 'live' end::public.model_status,
                      case when any_live then null else now() end
               from live
               on conflict (name, version) do nothing""",
            (version, Jsonb(params)),
        )


def score_and_select(
    conn: Connection[Any],
    batch_id: str,
    *,
    target_count: int = 40,
    random_share: float = 0.5,
    explore_share: float = 0.2,
    seed: int | None = None,
    s: ScoringSettings | None = None,
    scorer: Scorer | None = None,
    retriever: Retriever | None = None,
    embedder: Embedder | None = None,
) -> BatchOutcome:
    s = s or get_scoring_settings()
    batch, specs = load_batch(conn, batch_id)
    if not specs:
        raise BatchError(f"batch {batch_id} has no candidate variants")
    org_id = str(batch["org_id"])
    scorer = scorer or StageAScorer(s)
    retriever = retriever or DbRetriever(conn, s)
    ctx = retriever.context(str(batch["campaign_id"]), str(batch["source_video_id"]))
    scores = scorer.score_batch(specs, ctx, seed=seed or 0)
    pred_ids = _insert_predictions(conn, org_id, specs, scores.results)

    cands = candidates_from(specs, scores, exclusive_keys(conn, batch_id))
    sim = SimilarityModel(
        [c.text for c in cands],
        [c.moment_id for c in cands],
        [c.format for c in cands],
        s,
        embedder=embedder,
        moment_vectors=moment_vectors(conn, sorted({c.moment_id for c in cands})),
    )
    sel = Selector(cands, sim, s).pick(
        target_count, random_share=random_share, explore_share=explore_share, seed=seed
    )

    picked = {p.variant_id: p for p in sel.picks}
    with conn.cursor() as cur:
        for v in specs:
            p = picked.get(v.variant_id)
            if p is not None:
                cur.execute(
                    """update public.variants set status = 'selected', selection_arm = %s, selection_rank = %s
                       where id = %s and org_id = %s""",
                    (p.arm, p.rank, v.variant_id, org_id),
                )
            else:
                cur.execute(
                    """update public.variants
                       set status = 'discarded', selection_arm = null, selection_rank = null
                       where id = %s and org_id = %s""",
                    (v.variant_id, org_id),
                )
        j = scores.judge
        scoring_meta = {
            "seconds": round(scores.seconds, 2),
            "cost_usd": round(scores.cost_usd, 5),
            "judge": j.source if j else None,
            "judge_calls": j.calls if j else 0,
            "judge_failed_calls": j.failed_calls if j else 0,
            "passing": sum(c.passes_rubric for c in cands),
            "similarity_text_model": sim.text_model,
            "notes": scores.notes,
        }
        cur.execute(
            """update public.generation_batches
               set scorer_version = %s, candidate_count = %s, selected_count = %s,
                   params = params || jsonb_build_object('selection', %s::jsonb, 'scoring', %s::jsonb)
               where id = %s and org_id = %s""",
            (
                scorer.version,
                len(specs),
                len(sel.picks),
                Jsonb(sel.params()),
                Jsonb(scoring_meta),
                batch_id,
                org_id,
            ),
        )
    register_model_version(
        conn, scorer.version, {"stage": "A", "lift_slope": s.scorer_lift_slope, "min_pass": s.scorer_min_pass}
    )
    out = BatchOutcome(
        batch_id=batch_id,
        scorer_version=scorer.version,
        candidates=len(specs),
        passing=sum(c.passes_rubric for c in cands),
        selection=sel,
        scores=scores,
        prediction_ids=pred_ids,
    )
    log.info("scored batch %s: %s", batch_id, out.summary())
    return out


def prediction_for(outcome: BatchOutcome, variant_id: UUID) -> str | None:
    """The predictions.id the generator should put on the brief for this variant."""
    return outcome.prediction_ids.get(str(variant_id))
