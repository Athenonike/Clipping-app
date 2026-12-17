"""render.brief (workstream 3): turn one brief into a finished vertical video stored next to it.

Queued for every brief by generate.briefs (RENDER_ON_GENERATE), or by hand with force/look to re-render.
"""

from __future__ import annotations

from clipping_contracts.models import RenderBriefPayload

from ..analysis.ffmpeg import MediaError
from ..render.job import RenderInputError, mark_failed, run_render
from . import JobContext, PermanentError, handler


@handler("render.brief")
def render_brief(payload: RenderBriefPayload, ctx: JobContext) -> dict[str, object]:
    bid = str(payload.brief_id)
    try:
        return run_render(
            ctx.conn, bid, look_name=payload.look, force=bool(payload.force), heartbeat=ctx.heartbeat
        )
    except (RenderInputError, ValueError) as exc:
        ctx.conn.rollback()
        raise PermanentError(str(exc)) from exc
    except MediaError as exc:
        mark_failed(ctx.conn, bid, str(exc))
        raise PermanentError(str(exc)) from exc
    except Exception as exc:
        mark_failed(ctx.conn, bid, f"retrying: {exc}", final=False)
        raise
