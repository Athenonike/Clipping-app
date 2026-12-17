"""render.brief: load a brief, render it from the source video's master, store the video next to the brief.

    brief (+ variant opening/format, transcript, normalized master)
      -> renders row 'rendering' -> plan -> ffmpeg -> R2 orgs/{org}/renders/{brief_id}/video.mp4 + cover.jpg
      -> renders row 'ready' (ready_to_post, creator_todo, plan)

One render per brief (renders.brief_id is unique). A brief that already has a ready render from this
renderer version is skipped unless the job says force.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .. import storage
from ..config import Settings, get_settings
from .encode import RENDERER_VERSION, render
from .looks import Look, get_look, look_for
from .plan import RenderPlan, build_plan, opening_from_shots

log = logging.getLogger("media.render")


class RenderInputError(Exception):
    """The brief cannot be rendered (missing row, no master yet). Not worth retrying."""


@dataclass
class RenderInput:
    brief_id: str
    org_id: str
    content: dict[str, Any]
    opening: str | None
    batch_index: int
    master_key: str
    words: list[dict[str, Any]]
    word_timings: str
    source_duration: float | None
    source_has_captions: bool = False


def _one(conn: Connection[Any], sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def timing_kind(model: str | None, words: list[dict[str, Any]]) -> str:
    """'real' for word times from speech recognition, 'estimated' for times spread over a supplied text."""
    if not words:
        return "none"
    if model and any(k in model.lower() for k in ("estimated", "even", "spread", "seed")):
        return "estimated"
    return "real"


def load_input(conn: Connection[Any], brief_id: str) -> RenderInput:
    row = _one(
        conn,
        """select b.org_id, b.content, v.opening, v.batch_id, sv.normalized_r2_key, sv.duration_s,
                  coalesce((sv.analysis ->> 'has_burned_captions')::boolean, false) as has_captions,
                  t.words, t.model
             from public.briefs b
             join public.variants v on v.id = b.variant_id and v.org_id = b.org_id
             left join public.source_videos sv
               on sv.id = (b.content -> 'source_clip' ->> 'source_video_id')::uuid and sv.org_id = b.org_id
             left join public.transcripts t on t.source_video_id = sv.id and t.org_id = b.org_id
            where b.id = %s""",
        (brief_id,),
    )
    if row is None:
        raise RenderInputError(f"brief {brief_id} not found")
    if not row["normalized_r2_key"]:
        raise RenderInputError(f"brief {brief_id}: source video has no normalized master (not ingested)")
    index = 0
    if row["batch_id"] is not None:
        r = _one(
            conn,
            """select count(*) as n from public.briefs b2
                 join public.variants v2 on v2.id = b2.variant_id and v2.org_id = b2.org_id
                 join public.variants v on v.id = (select variant_id from public.briefs where id = %s)
                where v2.batch_id = v.batch_id
                  and (coalesce(v2.selection_rank, 1000000), b2.id)
                      < (coalesce(v.selection_rank, 1000000), %s::uuid)""",
            (brief_id, brief_id),
        )
        index = int(r["n"]) if r else 0
    words = row["words"] if isinstance(row["words"], list) else []
    content = row["content"]
    return RenderInput(
        brief_id=str(brief_id),
        org_id=str(row["org_id"]),
        content=content,
        opening=row["opening"] or opening_from_shots(content),
        batch_index=index,
        master_key=row["normalized_r2_key"],
        words=words,
        word_timings=timing_kind(row["model"], words),
        source_duration=float(row["duration_s"]) if row["duration_s"] is not None else None,
        source_has_captions=bool(row["has_captions"]),
    )


def plan_for(inp: RenderInput, look: Look) -> RenderPlan:
    return build_plan(
        inp.content,
        look=look,
        opening=inp.opening,
        words=inp.words,
        word_timings=inp.word_timings,
        source_duration=inp.source_duration,
        burn_captions=not inp.source_has_captions,
    )


def run_render(
    conn: Connection[Any],
    brief_id: str,
    *,
    look_name: str | None = None,
    force: bool = False,
    settings: Settings | None = None,
    heartbeat: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    s = settings or get_settings()
    inp = load_input(conn, brief_id)
    look = get_look(look_name) if look_name else look_for(inp.batch_index)
    existing = _one(
        conn,
        "select status::text as status, renderer_version from public.renders where brief_id = %s",
        (brief_id,),
    )
    if (
        existing
        and existing["status"] == "ready"
        and existing["renderer_version"] == RENDERER_VERSION
        and not force
    ):
        return {"brief_id": brief_id, "already_done": True}
    plan = plan_for(inp, look)
    conn.execute(
        """insert into public.renders (org_id, brief_id, status, renderer_version, look)
           values (%s, %s, 'rendering', %s, %s)
           on conflict (brief_id) do update
              set status = 'rendering', renderer_version = excluded.renderer_version, look = excluded.look,
                  error = null""",
        (inp.org_id, brief_id, RENDERER_VERSION, look.name),
    )
    conn.commit()  # the dashboard shows "rendering" while we work

    video_key = storage.R2Key.render(inp.org_id, brief_id, "video.mp4")
    cover_key = storage.R2Key.render(inp.org_id, brief_id, "cover.jpg")
    with tempfile.TemporaryDirectory(prefix="render-") as tmp:
        master = os.path.join(tmp, "master.mp4")
        storage.download(inp.master_key, master, s)
        if heartbeat:
            heartbeat()
        from ..analysis.ffmpeg import probe

        out = render(master, probe(master), plan, look, tmp, preset=s.render_preset)
        if heartbeat:
            heartbeat()
        storage.upload(out.video_path, video_key, "video/mp4", s)
        storage.upload(out.cover_path, cover_key, "image/jpeg", s)

    conn.execute(
        """update public.renders
              set status = 'ready', video_r2_key = %s, cover_r2_key = %s, duration_s = %s, bytes = %s,
                  ready_to_post = %s, creator_todo = %s, plan = %s, error = null
            where brief_id = %s""",
        (
            video_key,
            cover_key,
            out.duration_s,
            out.bytes,
            plan.ready_to_post,
            Jsonb([asdict(t) for t in plan.creator_todo]),
            Jsonb(plan.as_json()),
            brief_id,
        ),
    )
    log.info("rendered brief %s: %s, %.1fs, %d bytes, ready_to_post=%s", brief_id, look.name,
             out.duration_s, out.bytes, plan.ready_to_post)  # fmt: skip
    return {
        "brief_id": brief_id,
        "look": look.name,
        "video_r2_key": video_key,
        "duration_s": out.duration_s,
        "ready_to_post": plan.ready_to_post,
        "creator_todo": len(plan.creator_todo),
    }


def mark_failed(conn: Connection[Any], brief_id: str, message: str, *, final: bool = True) -> None:
    """Record the error on the render row; `final` also sets status 'failed' (no retry coming)."""
    conn.rollback()
    conn.execute(
        "update public.renders set status = case when %s then 'failed'::public.render_status else status end,"
        " error = %s where brief_id = %s",
        (final, message[:2000], brief_id),
    )
    conn.commit()


def enqueue_for_briefs(conn: Connection[Any], org_id: str, brief_ids: list[str]) -> int:
    """Queue one render.brief per brief (deduplicated per brief)."""
    for bid in brief_ids:
        conn.execute(
            "select public.enqueue_job('render.brief', %s, %s, now(), %s)",
            (Jsonb({"brief_id": bid}), org_id, f"render.brief:{bid}"),
        )
    return len(brief_ids)
