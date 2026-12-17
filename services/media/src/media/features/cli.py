"""media-features: run the extractor on local files, without the database. This is how the brief's acceptance
check runs: 100 test videos, cost per video, and hook-type agreement with the hand-labelled gold set.

    media-features run videos/*.mp4 --out features.jsonl
    media-features run videos/*.mp4 --gold gold.csv          # gold.csv: file,hook_type[,structure]
    media-features eval features.jsonl --gold gold.csv       # re-score a previous run without re-extracting

Exit code 1 when --gold is given and a target is missed (agreement < 80% or mean cost > $0.005).
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from . import Extractor, SubjectInput

TARGET_AGREEMENT = 0.80
TARGET_COST_USD = 0.005


def _read_gold(path: str) -> dict[str, dict[str, str]]:
    with open(path, newline="") as f:
        return {os.path.basename(r["file"]): r for r in csv.DictReader(f) if r.get("file")}


def _report(rows: list[dict[str, Any]], gold: dict[str, dict[str, str]] | None) -> bool:
    ok = True
    costs = sorted(float(r["cost_usd"]) for r in rows)
    if costs:
        mean = sum(costs) / len(costs)
        p95 = costs[min(int(0.95 * len(costs)), len(costs) - 1)]
        print(f"videos: {len(rows)}  cost per video: mean ${mean:.5f}  p95 ${p95:.5f}  max ${costs[-1]:.5f}")
        if mean > TARGET_COST_USD:
            print(f"  MISSED: mean cost above ${TARGET_COST_USD}")
            ok = False
    if gold:
        pairs = [(gold[r["file"]]["hook_type"].strip(), r["hook_type"]) for r in rows if r["file"] in gold]
        if pairs:
            agree = sum(1 for g, p in pairs if g == p) / len(pairs)
            target = f"{TARGET_AGREEMENT:.0%}"
            print(f"hook-type agreement with gold: {agree:.1%} on {len(pairs)} videos (target {target})")
            confusions = Counter((g, p) for g, p in pairs if g != p).most_common(5)
            for (g, p), n in confusions:
                print(f"  gold {g} -> predicted {p}: {n}")
            if agree < TARGET_AGREEMENT:
                ok = False
        missing = sorted(set(gold) - {r["file"] for r in rows})
        if missing:
            print(f"  {len(missing)} gold files were not processed, e.g. {missing[:3]}")
    return ok


def _run(args: argparse.Namespace) -> int:
    ext = Extractor.from_env()
    print(f"labeler: {ext.labeler.name}; unavailable: {ext.analyzers.unavailable or 'none'}", file=sys.stderr)
    rows: list[dict[str, Any]] = []
    out = open(args.out, "w") if args.out else None  # noqa: SIM115
    try:
        for i, f in enumerate(args.files, 1):
            si = SubjectInput("source_video", f"local-{i}", None, video_path=f)
            try:
                row = ext.run(si)
            except Exception as exc:  # noqa: BLE001
                print(f"{f}: FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
            rec = {
                "file": os.path.basename(f),
                "hook_type": row.hook_type,
                "structure": row.structure,
                "cost_usd": row.cost_usd,
                "signals": row.signals.model_dump(mode="json"),
                "embeddings": [
                    {"kind": e.kind, "model": e.model, "dims": len(e.vector)} for e in row.embeddings
                ],
            }
            rows.append(rec)
            print(
                f"[{i}/{len(args.files)}] {rec['file']}: hook={row.hook_type} cost=${row.cost_usd:.5f}",
                file=sys.stderr,
            )
            if out:
                out.write(json.dumps(rec) + "\n")
    finally:
        if out:
            out.close()
    return 0 if _report(rows, _read_gold(args.gold) if args.gold else None) or not args.gold else 1


def _eval(args: argparse.Namespace) -> int:
    rows = [json.loads(line) for line in Path(args.results).read_text().splitlines() if line.strip()]
    return 0 if _report(rows, _read_gold(args.gold)) else 1


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"))
    p = argparse.ArgumentParser(prog="media-features")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="extract features from local video files")
    r.add_argument("files", nargs="+")
    r.add_argument("--out", help="write one JSON line per video")
    r.add_argument("--gold", help="CSV with columns file,hook_type")
    e = sub.add_parser("eval", help="score a previous --out file against the gold set")
    e.add_argument("results")
    e.add_argument("--gold", required=True)
    args = p.parse_args(argv)
    sys.exit(_run(args) if args.cmd == "run" else _eval(args))


if __name__ == "__main__":
    main()
