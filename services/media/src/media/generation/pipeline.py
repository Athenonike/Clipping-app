"""The brief engine end to end: moments in, 30-50 distinct, scored draft briefs out.

    load source + moments -> retrieve patterns/examples (V2, V3) -> write hooks + captions per moment
    -> combine into ~300 candidates -> insert generation batch, hooks, variants
    -> score_and_select (V4: score, store predictions, pick distinct set, assign model/random/explore arms)
    -> write one draft brief per selected variant (BriefContent, prediction, band, arm)

Runs in the caller's transaction: if any step fails nothing is written, and the job retries cleanly. The
brand approves draft briefs on the dashboard (workstream 4) before creators see them.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..scoring import ScoringSettings, StaticRetriever, get_scoring_settings, score_and_select
from ..scoring.retrieval import DbRetriever, Retriever
from ..scoring.scorer import Scorer
from ..scoring.service import BatchOutcome
from ..scoring.similarity import Embedder
from .briefs import build_brief
from .combine import CandidateDraft, combine
from .config import GenerationSettings, get_generation_settings
from .source import SourceContext, load_source
from .writer import PROMPT_VERSION, HookWriter, WriterRun, get_writer

log = logging.getLogger("media.generation")


class GenerationError(Exception):
    pass


@dataclass
class GenerationResult:
    batch_id: str
    candidates: int
    selected: int
    brief_ids: list[str]
    outcome: BatchOutcome
    writer: WriterRun
    seconds: float
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        s = self.outcome.summary()
        return {
            "batch_id": self.batch_id,
            "candidates": self.candidates,
            "selected": self.selected,
            "briefs": len(self.brief_ids),
            "writer": self.writer.source,
            "writer_calls": self.writer.calls,
            "writer_failed_calls": self.writer.failed_calls,
            "cost_usd": round(self.writer.cost_usd + self.outcome.scores.cost_usd, 4),
            "seconds": round(self.seconds, 2),
            "scorer_version": s["scorer_version"],
            "selection": s["selection"],
            "notes": self.notes + s["notes"],
        }


def _existing_batch(conn: Connection[Any], job_id: str | None, source_video_id: str) -> str | None:
    """A batch this same job already finished (the job was retried after the commit)."""
    if not job_id:
        return None
    with conn.cursor() as cur:
        cur.execute(
            """select id from public.generation_batches
               where source_video_id = %s and status = 'succeeded' and params->>'job_id' = %s limit 1""",
            (source_video_id, job_id),
        )
        row = cur.fetchone()
    return str(row[0]) if row else None


def _insert_candidates(
    conn: Connection[Any], src: SourceContext, batch_id: str, cands: list[CandidateDraft], writer: WriterRun
) -> dict[int, str]:
    """Insert hooks (one per written hook) and variants (one per candidate). Returns index -> variant id."""
    hook_ids: dict[tuple[str, int], str] = {}
    out: dict[int, str] = {}
    with conn.cursor() as cur:
        for i, c in enumerate(cands):
            hk = (c.moment.id, c.hook_index)
            if hk not in hook_ids:
                cur.execute(
                    """insert into public.hooks
                         (org_id, moment_id, batch_id, text, hook_type, on_screen_text, generator,
                          prompt_version, first_shot)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                    (
                        src.org_id,
                        c.moment.id,
                        batch_id,
                        c.hook.text,
                        c.hook.hook_type,
                        c.hook.on_screen_text or None,
                        writer.source,
                        PROMPT_VERSION,
                        c.hook.first_shot or None,
                    ),
                )
                row = cur.fetchone()
                assert row is not None
                hook_ids[hk] = str(row[0])
            cur.execute(
                """insert into public.variants
                     (org_id, campaign_id, batch_id, moment_id, hook_id, format, caption_style, caption_text,
                      on_screen_text, length_s, cta_type, opening)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (
                    src.org_id,
                    src.campaign_id,
                    batch_id,
                    c.moment.id,
                    hook_ids[hk],
                    c.format,
                    c.caption_style,
                    c.caption_text,
                    c.hook.on_screen_text or None,
                    c.length_s,
                    c.cta_type,
                    c.opening,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            out[i] = str(row[0])
    return out


def generate_briefs(
    conn: Connection[Any],
    campaign_id: str,
    source_video_id: str,
    *,
    target_count: int = 40,
    random_share: float = 0.5,
    explore_share: float = 0.2,
    job_id: str | None = None,
    seed: int | None = None,
    gs: GenerationSettings | None = None,
    ss: ScoringSettings | None = None,
    writer: HookWriter | None = None,
    scorer: Scorer | None = None,
    retriever: Retriever | None = None,
    embedder: Embedder | None = None,
) -> GenerationResult | str:
    """Run the whole engine for one source video. Returns the result, or the id of the batch this job already
    finished (idempotent on retry)."""
    t0 = time.perf_counter()
    gs = gs or get_generation_settings()
    ss = ss or get_scoring_settings()
    done = _existing_batch(conn, job_id, source_video_id)
    if done:
        return done

    src = load_source(conn, campaign_id, source_video_id, max_moments=gs.gen_max_moments)
    retriever = retriever or DbRetriever(conn, ss)
    ctx = retriever.context(campaign_id, source_video_id)
    writer = writer or get_writer(gs)
    run = writer.write(src, ctx)
    cands = combine(src.moments, run.drafts, target=gs.gen_target_candidates)
    if not cands:
        raise GenerationError("the hook writer produced no usable hooks")

    params = {
        "job_id": job_id,
        "generator": {
            "writer": run.source,
            "prompt_version": PROMPT_VERSION,
            "hooks_per_type": gs.gen_hooks_per_type,
            "target_candidates": gs.gen_target_candidates,
        },
    }
    with conn.cursor() as cur:
        cur.execute(
            """insert into public.generation_batches (org_id, campaign_id, source_video_id, status, params)
               values (%s, %s, %s, 'running', %s) returning id""",
            (src.org_id, campaign_id, source_video_id, Jsonb(params)),
        )
        row = cur.fetchone()
        assert row is not None
        batch_id = str(row[0])
    variant_ids = _insert_candidates(conn, src, batch_id, cands, run)
    by_variant = {vid: cands[i] for i, vid in variant_ids.items()}

    outcome = score_and_select(
        conn,
        batch_id,
        target_count=target_count,
        random_share=random_share,
        explore_share=explore_share,
        seed=seed,
        s=ss,
        scorer=scorer,
        retriever=StaticRetriever(ctx),
        embedder=embedder,
    )

    bands = _bands(conn, list(outcome.prediction_ids.values()))
    brief_ids: list[str] = []
    with conn.cursor() as cur:
        for p in sorted(outcome.selection.picks, key=lambda p: p.rank):
            vid = str(p.variant_id)
            c = by_variant[vid]
            keyword = run.drafts[c.moment.id].comment_keyword
            content = build_brief(c, source_video_id=source_video_id, brand=src.brand_name, keyword=keyword)
            band = bands.get(outcome.prediction_ids.get(vid, ""))
            cur.execute(
                """insert into public.briefs
                     (org_id, campaign_id, variant_id, prediction_id, status, content, experiment_arm,
                      predicted_band)
                   values (%s, %s, %s, %s, 'draft', %s, %s, %s) returning id""",
                (
                    src.org_id,
                    campaign_id,
                    vid,
                    outcome.prediction_ids.get(vid),
                    Jsonb(content),
                    p.arm,
                    band,
                ),
            )
            row = cur.fetchone()
            assert row is not None
            brief_ids.append(str(row[0]))
        gen_meta = {
            "writer_calls": run.calls,
            "writer_failed_calls": run.failed_calls,
            "writer_cost_usd": round(run.cost_usd, 5),
            "writer_tokens": {"input": run.input_tokens, "output": run.output_tokens},
            "moments": len(src.moments),
            "hooks": len({(c.moment.id, c.hook_index) for c in cands}),
            "candidates": len(cands),
            "briefs": len(brief_ids),
            "notes": run.notes,
        }
        cur.execute(
            """update public.generation_batches
               set status = 'succeeded', completed_at = now(),
                   params = params || jsonb_build_object('generation', %s::jsonb)
               where id = %s and org_id = %s""",
            (Jsonb(gen_meta), batch_id, src.org_id),
        )
    res = GenerationResult(
        batch_id=batch_id,
        candidates=len(cands),
        selected=len(outcome.selection.picks),
        brief_ids=brief_ids,
        outcome=outcome,
        writer=run,
        seconds=time.perf_counter() - t0,
        notes=list(run.notes),
    )
    log.info("generated briefs for %s: %s", source_video_id, res.summary())
    return res


def _bands(conn: Connection[Any], prediction_ids: list[str]) -> dict[str, str | None]:
    with conn.cursor() as cur:
        cur.execute(
            "select id::text, band::text from public.predictions where id = any(%s::uuid[])",
            (prediction_ids,),
        )
        return {r[0]: r[1] for r in cur.fetchall()}


def batch_rows(conn: Connection[Any], batch_id: str) -> list[dict[str, Any]]:
    """Briefs of a batch with their variant structure, for the review checklist and the CLI."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """select b.id, b.content, b.experiment_arm::text as arm, b.predicted_band::text as band,
                      v.moment_id::text as moment_id, v.hook_id::text as hook_id, v.format::text as format,
                      v.opening, v.selection_rank, p.predicted_lift
               from public.briefs b
               join public.variants v on v.id = b.variant_id
               left join public.predictions p on p.id = b.prediction_id
               where v.batch_id = %s order by v.selection_rank""",
            (batch_id,),
        )
        return list(cur.fetchall())
