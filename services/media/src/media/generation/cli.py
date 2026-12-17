"""media-briefs: run the brief engine outside the job queue and review what it produced.

  media-briefs run <campaign_id> <source_video_id>            generate, print checklist + briefs, roll back
  media-briefs run <campaign_id> <source_video_id> --commit   ... and keep the batch and draft briefs
  media-briefs run ... --writer template|anthropic|fake       hook writer (default: anthropic if a key is set)
  media-briefs show <generation_batch_id>                     checklist + briefs of an existing batch

The checklist is mechanical (counts, distinctness, contract fields). Whether the hooks are good is for a
human reading the markdown, and in the end for the model-vs-random test (V5). Exits 1 when a check fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

import psycopg

from ..config import get_settings
from .checklist import as_markdown, review
from .config import get_generation_settings
from .fake import FakeWriterClient
from .pipeline import GenerationResult, batch_rows, generate_briefs
from .source import load_source
from .writer import AnthropicWriter, HookWriter, TemplateWriter


def _print(rows: list[dict[str, Any]]) -> int:
    chk = review(rows)
    for p in chk.passed:
        print(f"  ok    {p}")
    for f in chk.failed:
        print(f"  FAIL  {f}")
    print()
    print(as_markdown(rows))
    return 0 if chk.ok else 1


def run(args: argparse.Namespace) -> int:
    gs = get_generation_settings()
    with psycopg.connect(get_settings().database_url) as conn:
        writer: HookWriter | None = None
        if args.writer == "template":
            writer = TemplateWriter(gs.gen_hooks_per_type)
        elif args.writer == "fake":
            writer = AnthropicWriter(
                gs, client=FakeWriterClient(load_source(conn, args.campaign, args.source))
            )
        elif args.writer == "anthropic":
            if not gs.anthropic_api_key:
                sys.exit("ANTHROPIC_API_KEY is not set")
            writer = AnthropicWriter(gs)
        res = generate_briefs(conn, args.campaign, args.source, target_count=args.count, writer=writer)
        if not isinstance(res, GenerationResult):
            print(f"already generated: batch {res}")
            return 0
        print(json.dumps(res.summary(), indent=2))
        code = _print(batch_rows(conn, res.batch_id))
        if args.commit:
            conn.commit()
            print(f"committed batch {res.batch_id}")
        else:
            conn.rollback()
            print("rolled back (pass --commit to keep)")
        return code


def show(args: argparse.Namespace) -> int:
    with psycopg.connect(get_settings().database_url) as conn:
        return _print(batch_rows(conn, args.batch))


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="media-briefs", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("campaign")
    r.add_argument("source")
    r.add_argument("--count", type=int, default=40)
    r.add_argument("--writer", choices=["auto", "template", "anthropic", "fake"], default="auto")
    r.add_argument("--commit", action="store_true")
    r.set_defaults(fn=run)
    s = sub.add_parser("show")
    s.add_argument("batch")
    s.set_defaults(fn=show)
    args = p.parse_args(argv)
    sys.exit(args.fn(args))
