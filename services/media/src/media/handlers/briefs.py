"""generate.briefs (workstream 3): turn a processed source video into draft briefs for brand review.

Enqueued by the brand dashboard (workstream 4, requestBriefs) once the video is 'ready'.
"""

from __future__ import annotations

import logging

from clipping_contracts.models import GenerateBriefsPayload

from ..config import get_settings
from ..generation import SourceError, generate_briefs
from ..render.job import enqueue_for_briefs
from . import JobContext, PermanentError, handler

log = logging.getLogger("media.generation")


@handler("generate.briefs")
def generate(payload: GenerateBriefsPayload, ctx: JobContext) -> dict[str, object]:
    try:
        res = generate_briefs(
            ctx.conn,
            str(payload.campaign_id),
            str(payload.source_video_id),
            target_count=payload.target_count or 40,
            random_share=0.5 if payload.random_share is None else payload.random_share,
            explore_share=0.2 if payload.explore_share is None else payload.explore_share,
            job_id=str(ctx.job_id),
        )
    except SourceError as exc:
        raise PermanentError(str(exc)) from exc
    # SourceNotReady and API errors propagate as ordinary exceptions, so the queue retries with backoff.
    if isinstance(res, str):
        return {"batch_id": res, "already_done": True}
    out = res.summary()
    if get_settings().render_on_generate and res.brief_ids:
        row = ctx.conn.execute(
            "select org_id from public.briefs where id = %s", (res.brief_ids[0],)
        ).fetchone()
        if row is not None:
            out["renders_queued"] = enqueue_for_briefs(ctx.conn, str(row[0]), res.brief_ids)
    return out
