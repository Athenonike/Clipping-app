"""find.moments (workstream 2): pick 5 to 10 self-contained moments, score their energy, embed them.

Claude picks sentence ranges when ANTHROPIC_API_KEY is set; otherwise (or if the call fails, or for a
video without speech) a rules picker does. On success the video becomes `ready` and Postgres sends
NOTIFY moments_ready with {"source_video_id", "org_id", "campaign_id", "count"}: that is the
moments.ready event the brief engine (workstream 3) listens for.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

from clipping_contracts.models import FindMomentsPayload
from psycopg.types.json import Jsonb

from ..analysis.embed import get_embedder
from ..analysis.signals import shots_from_cuts
from ..analysis.transcribe import Transcript
from ..config import Settings, get_settings
from ..moments import llm
from ..moments.segment import (
    EnergyCurve,
    Moment,
    overlap,
    select,
    sentences,
    speech_candidates,
    visual_candidates,
)
from . import JobContext, PermanentError, handler

log = logging.getLogger("media.moments")

MIN_MOMENTS = 5


def _anthropic_client(settings: Settings) -> Any | None:
    if not settings.anthropic_api_key:
        return None
    import anthropic

    return anthropic.Anthropic(api_key=settings.anthropic_api_key.get_secret_value(), max_retries=3)


def find_moments(
    transcript: Transcript,
    analysis: dict[str, Any],
    duration: float,
    k: int,
    *,
    client: Any | None = None,
    model: str = "claude-opus-5-5",
    effort: str = "medium",
) -> list[Moment]:
    """Pure moment selection from stored ingest output. Returns moments in rank order."""
    energy = EnergyCurve(analysis.get("loudness_db") or [], analysis.get("motion") or [])
    cuts = [float(c) for c in analysis.get("cuts") or []]
    sents = sentences(transcript.words)
    spoken = sum(s.duration for s in sents)

    if sents and spoken >= 3.0:
        rules = speech_candidates(sents, energy, cuts, duration)
        picked: list[Moment] = []
        if client is not None:
            try:
                picked = select(llm.pick_with_llm(client, model, effort, sents, energy, cuts, duration, k), k)
            except Exception:  # noqa: BLE001 - any failure falls back to the rules picker
                log.warning("LLM moment picking failed; using rules", exc_info=True)
                picked = []
        want = min(k, MIN_MOMENTS) if picked else k
        if len(picked) < want:
            extra = [c for c in rules if all(overlap(c, p) <= 0.25 for p in picked)]
            picked += select(extra, want - len(picked))
    else:
        shots = shots_from_cuts(cuts, duration)
        picked = select(visual_candidates(shots, energy, duration), k)

    if not picked and duration >= 3.0:  # e.g. a single quiet 4-second clip: the whole thing is the moment
        end = min(duration, 20.0)
        picked = [Moment(0.0, round(end, 3), "Whole video", "rules: video too short to split",
                         energy=energy.mean(0, end), score=0.0)]  # fmt: skip
    return picked


@handler("find.moments")
def find_moments_job(payload: FindMomentsPayload, ctx: JobContext) -> None:
    settings = get_settings()
    vid: UUID = payload.source_video_id
    row = ctx.conn.execute(
        """select v.org_id, v.campaign_id, v.duration_s, v.analysis, t.text, t.words, t.language, t.model
             from public.source_videos v left join public.transcripts t on t.source_video_id = v.id
            where v.id = %s for update of v""",
        (vid,),
    ).fetchone()
    if row is None:
        raise PermanentError(f"source video {vid} not found")
    org_id, campaign_id, duration, analysis, text, words, language, tmodel = row
    if ctx.org_id is not None and org_id != ctx.org_id:
        raise PermanentError("job org does not match the source video's org")
    if duration is None or not analysis:
        raise PermanentError("source video has not been ingested yet")
    in_use = ctx.conn.execute(
        "select 1 from public.hooks h join public.moments m on m.id = h.moment_id"
        " where m.source_video_id = %s limit 1",
        (vid,),
    ).fetchone()
    if in_use:
        raise PermanentError("moments already have hooks; re-running would delete briefs built on them")

    transcript = Transcript.from_row(text or "", words or [], language, tmodel)
    moments = find_moments(
        transcript,
        analysis,
        float(duration),
        payload.max_moments or 10,
        client=_anthropic_client(settings),
        model=settings.moments_llm_model,
        effort=settings.moments_llm_effort,
    )
    embedder = get_embedder(settings.embedding_model)
    vectors = embedder.embed([_embed_text(m) for m in moments]) if moments else []

    old = [r[0] for r in ctx.conn.execute("select id from public.moments where source_video_id = %s", (vid,))]
    if old:
        ctx.conn.execute(
            "delete from public.embeddings where subject_type = 'moment' and subject_id = any(%s)", (old,)
        )
        ctx.conn.execute("delete from public.moments where source_video_id = %s", (vid,))

    for rank, (m, vec) in enumerate(zip(moments, vectors, strict=True), start=1):
        mid = ctx.conn.execute(
            """insert into public.moments
                   (org_id, source_video_id, start_s, end_s, topic, reason, energy_score, rank,
                    kind, picked_by)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
            (org_id, vid, m.start_s, m.end_s, m.topic, m.reason, m.energy, rank, m.kind, m.picked_by),
        ).fetchone()
        assert mid is not None
        ctx.conn.execute(
            """insert into public.embeddings (org_id, subject_type, subject_id, kind, model, dims, embedding)
               values (%s, 'moment', %s, 'moment', %s, %s, %s::extensions.vector)""",
            (org_id, mid[0], embedder.model, len(vec), "[" + ",".join(f"{x:.6f}" for x in vec) + "]"),
        )

    ctx.conn.execute(
        """update public.source_videos
              set status = 'ready', error = null,
                  analysis = analysis || jsonb_build_object('moments', %s::jsonb)
            where id = %s""",
        (Jsonb({"count": len(moments), "picked_by": sorted({m.picked_by for m in moments})}), vid),
    )
    event = {
        "source_video_id": str(vid),
        "org_id": str(org_id),
        "campaign_id": str(campaign_id) if campaign_id else None,
        "count": len(moments),
    }
    ctx.conn.execute("select pg_notify('moments_ready', %s)", (json.dumps(event),))
    log.info("found %d moments for %s (%s)", len(moments), vid, {m.picked_by for m in moments})


def _embed_text(m: Moment) -> str:
    return f"{m.topic}. {m.text}".strip() if m.text else m.topic
