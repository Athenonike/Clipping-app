"""media-render: render briefs into finished videos outside the job queue.

  media-render file VIDEO BRIEF.json [--words WORDS.json] [--look NAME] [--opening NAME] --out DIR
      Render one brief from a local video, no database or R2. BRIEF.json is a BriefContent object (or a list
      of them; each gets the next look). WORDS.json is the transcript's words [{w, s, e}, ...] in source time;
      add --estimated-timings when those times were spread over a text rather than recognised from audio,
      and --no-captions when the video already has burned-in captions.
  media-render brief BRIEF_ID [--look NAME] [--force]
      Run the render.brief job for one brief now (needs DATABASE_URL and R2 settings).
  media-render batch GENERATION_BATCH_ID
      Queue render.brief for every brief of a generation batch.
  media-render looks
      List the looks.

Each `file` render writes NN-<look>.mp4, a cover .jpg, the .ass text layer and NN-<look>.json (the plan:
what was burned in when, what the creator still has to film, and whether it is ready to post).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from dataclasses import asdict
from typing import Any

from .encode import ensure_master, render
from .looks import LOOKS, get_look, look_for
from .plan import build_plan, opening_from_shots


def _file(args: argparse.Namespace) -> int:
    with open(args.brief, encoding="utf-8") as f:
        raw = json.load(f)
    briefs: list[dict[str, Any]] = raw if isinstance(raw, list) else [raw]
    words: list[dict[str, Any]] = []
    if args.words:
        with open(args.words, encoding="utf-8") as f:
            words = json.load(f)
    os.makedirs(args.out, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="render-") as tmp:
        master, p = ensure_master(args.video, tmp)
        for i, content in enumerate(briefs):
            look = get_look(args.look) if args.look else look_for(i + args.offset)
            opening = args.opening or content.get("opening") or opening_from_shots(content)
            content = {k: v for k, v in content.items() if k != "opening"}
            plan = build_plan(
                content,
                look=look,
                opening=opening,
                words=words,
                word_timings="estimated" if args.estimated_timings else "real",
                source_duration=p.duration_s,
                burn_captions=not args.no_captions,
            )
            work = os.path.join(tmp, f"r{i}")
            os.makedirs(work)
            out = render(master, p, plan, look, work, preset=args.preset)
            stem = os.path.join(args.out, f"{i + 1:02d}-{look.name}")
            shutil.copy(out.video_path, stem + ".mp4")
            shutil.copy(out.cover_path, stem + ".jpg")
            shutil.copy(out.ass_path, stem + ".ass")
            meta = plan.as_json() | {
                "creator_todo": [asdict(t) for t in plan.creator_todo],
                "bytes": out.bytes,
            }
            with open(stem + ".json", "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
            state = (
                "ready to post" if plan.ready_to_post else f"needs creator ({len(plan.creator_todo)} to-dos)"
            )
            print(f"{stem}.mp4  {out.duration_s:.1f}s  {look.name}  opens {plan.opening_rendered}  {state}")
    return 0


def _brief(args: argparse.Namespace) -> int:
    import psycopg

    from ..config import get_settings
    from .job import run_render

    with psycopg.connect(get_settings().database_url) as conn:
        res = run_render(conn, args.brief_id, look_name=args.look, force=args.force)
        conn.commit()
    print(json.dumps(res, indent=2))
    return 0


def _batch(args: argparse.Namespace) -> int:
    import psycopg

    from ..config import get_settings
    from .job import enqueue_for_briefs

    with psycopg.connect(get_settings().database_url) as conn:
        rows = conn.execute(
            """select b.id, b.org_id from public.briefs b join public.variants v on v.id = b.variant_id
               where v.batch_id = %s order by v.selection_rank nulls last, b.id""",
            (args.batch_id,),
        ).fetchall()
        if not rows:
            print("no briefs in that batch", file=sys.stderr)
            return 1
        n = enqueue_for_briefs(conn, str(rows[0][1]), [str(r[0]) for r in rows])
        conn.commit()
    print(f"queued {n} render.brief jobs")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="media-render", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("file")
    f.add_argument("video")
    f.add_argument("brief")
    f.add_argument("--words")
    f.add_argument("--estimated-timings", action="store_true")
    f.add_argument("--no-captions", action="store_true", help="the video already has burned-in captions")
    f.add_argument("--look")
    f.add_argument("--opening")
    f.add_argument("--offset", type=int, default=0, help="first look index (default 0)")
    f.add_argument("--preset", default="veryfast")
    f.add_argument("--out", required=True)
    b = sub.add_parser("brief")
    b.add_argument("brief_id")
    b.add_argument("--look")
    b.add_argument("--force", action="store_true")
    bt = sub.add_parser("batch")
    bt.add_argument("batch_id")
    sub.add_parser("looks")
    args = ap.parse_args(argv)
    if args.cmd == "file":
        return _file(args)
    if args.cmd == "brief":
        return _brief(args)
    if args.cmd == "batch":
        return _batch(args)
    for lk in LOOKS:
        print(f"{lk.name:10s} captions {lk.caption.font} {lk.words_per_chunk} words, zoom {lk.zoom}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
