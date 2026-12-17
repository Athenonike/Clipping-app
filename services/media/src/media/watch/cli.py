"""media-watch: capture -> watch -> learn -> judge -> evaluate. See README.md in this folder."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import random
from pathlib import Path
from typing import Any

import numpy as np

from . import evaluate, learn, llm, store

log = logging.getLogger("media.watch")

PAIRS_SQL = """
with v as (
  select *, (stats->>'duration_s')::float d from public_videos
  where view_ratio is not null and purged_at is null
    and published_at < fetched_at - interval '14 days'
    and (stats->>'duration_s')::float between 5 and 180),
p as (
  select h.account_handle, h.niche, h.platform_video_id hit, f.platform_video_id flop,
         h.view_ratio hit_ratio, f.view_ratio flop_ratio,
         row_number() over (partition by h.account_handle order by h.view_ratio / f.view_ratio desc) rn
  from v h join v f on h.account_handle = f.account_handle
   and h.view_ratio >= %(hit)s and f.view_ratio <= %(flop)s
   and abs(h.d - f.d) <= greatest(10, 0.35 * h.d)
   and abs(extract(epoch from h.published_at - f.published_at)) < 90 * 86400)
select account_handle, niche, hit, flop, hit_ratio, flop_ratio from p where rn = 1
order by md5(account_handle)
"""


def split_of(handle: str) -> str:
    """Creators, not videos, are split, so the test set is creators the judge never learned from."""
    return "test" if int(hashlib.md5(handle.encode()).hexdigest(), 16) % 2 else "train"  # noqa: S324


def _spend_log(root: Path, step: str, s: llm.Spend) -> None:
    with (root / "spend.jsonl").open("a") as f:
        f.write(
            json.dumps(
                {
                    "step": step,
                    "calls": s.calls,
                    "in": s.input_tokens,
                    "out": s.output_tokens,
                    "usd": round(s.usd, 4),
                }
            )
            + "\n"
        )
    print(f"{step}: {s.calls} calls, {s.input_tokens} in / {s.output_tokens} out tokens, ${s.usd:.3f}")


def _run(jobs: dict[str, Any], batch: bool, spend: llm.Spend, save: Any) -> dict[str, Any]:
    if not jobs:
        return {}
    runner = llm.run_batch if batch else llm.run_direct
    return runner(jobs, spend, on_result=save)


def cmd_pairs(a: argparse.Namespace) -> None:
    import psycopg

    root = Path(a.root)
    root.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        rows = conn.execute(PAIRS_SQL, {"hit": a.hit_ratio, "flop": a.flop_ratio}).fetchall()
    with (root / "pairs.jsonl").open("w") as f:
        for h, n, hit, flop, hr, fr in rows:
            f.write(
                json.dumps(
                    {
                        "creator": h,
                        "niche": n,
                        "hit": hit,
                        "flop": flop,
                        "hit_ratio": hr,
                        "flop_ratio": fr,
                        "split": split_of(h),
                    }
                )
                + "\n"
            )
    print(f"{len(rows)} pairs written")


def cmd_ids(a: argparse.Namespace) -> None:
    root = Path(a.root)
    pairs = store.load_pairs(root)[a.offset : a.offset + a.limit]
    ids = [
        x for p in pairs for x in (p["hit"], p["flop"]) if not (root / "videos" / x / "capture.json").exists()
    ]
    print(json.dumps(ids))


def cmd_import(a: argparse.Namespace) -> None:
    ok, bad = store.import_batches([Path(p) for p in a.files], Path(a.root))
    print(f"imported {ok} videos, {bad} failed captures skipped")


def _complete_pairs(root: Path, split: str | None = None) -> list[dict[str, Any]]:
    out = []
    for p in store.load_pairs(root):
        if split and p["split"] != split:
            continue
        if all((root / "videos" / x / "capture.json").exists() for x in (p["hit"], p["flop"])):
            out.append(p)
    return out


def cmd_notes(a: argparse.Namespace) -> None:
    root = Path(a.root)
    (root / "notes").mkdir(exist_ok=True)
    jobs = {}
    for p in _complete_pairs(root):
        for vid in (p["hit"], p["flop"]):
            if not (root / "notes" / f"{vid}.json").exists():
                v = store.load(root, vid)
                assert v
                jobs[vid] = llm.notes_params(v)
    jobs = dict(list(jobs.items())[: a.limit]) if a.limit else jobs
    spend = llm.Spend()

    def save(k: str, r: Any) -> None:
        if r:
            (root / "notes" / f"{k}.json").write_text(json.dumps(r))

    _run(jobs, a.batch, spend, save)
    _spend_log(root, "notes", spend)


def _notes(root: Path, vid: str) -> dict[str, Any] | None:
    p = root / "notes" / f"{vid}.json"
    return json.loads(p.read_text()) if p.exists() else None


def cmd_learn(a: argparse.Namespace) -> None:
    root = Path(a.root)
    (root / "contrasts").mkdir(exist_ok=True)
    train = [p for p in _complete_pairs(root, "train") if _notes(root, p["hit"]) and _notes(root, p["flop"])]
    jobs = {}
    for p in train:
        if not (root / "contrasts" / f"{p['hit']}.json").exists():
            hit, flop = store.load(root, p["hit"]), store.load(root, p["flop"])
            assert hit and flop
            jobs[p["hit"]] = llm.contrast_params(
                hit, flop, {hit.id: _notes(root, hit.id), flop.id: _notes(root, flop.id)}
            )
    spend = llm.Spend()

    def save(k: str, r: Any) -> None:
        if r:
            (root / "contrasts" / f"{k}.json").write_text(json.dumps(r))

    _run(jobs, a.batch, spend, save)
    feats = []
    for p in train:
        hit, flop = store.load(root, p["hit"]), store.load(root, p["flop"])
        assert hit and flop
        feats.append(
            (
                learn.numeric_features(hit, _notes(root, hit.id)),
                learn.numeric_features(flop, _notes(root, flop.id)),
            )
        )
    stats = learn.paired_stats(feats)
    (root / "paired_stats.json").write_text(json.dumps(stats, indent=1))
    contrasts = [
        json.loads((root / "contrasts" / f"{p['hit']}.json").read_text())
        for p in train
        if (root / "contrasts" / f"{p['hit']}.json").exists()
    ]
    import anthropic  # the playbook is free text, not JSON

    msg = anthropic.Anthropic(max_retries=4).messages.create(**learn.playbook_params(stats, contrasts))
    spend.add(llm.MODEL, msg.usage, batch=False)
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    (root / "playbook.md").write_text(text)
    _spend_log(root, "learn", spend)
    print(f"{len(train)} training pairs, {len(contrasts)} contrasts; top paired stats:")
    for r in stats[:12]:
        print("  ", r)


def cmd_judge(a: argparse.Namespace) -> None:
    root = Path(a.root)
    out = root / "judgments" / a.mode
    out.mkdir(parents=True, exist_ok=True)
    playbook = (root / "playbook.md").read_text() if a.mode == "watch_playbook" else None
    pairs = _complete_pairs(root, a.split)
    if a.limit:
        pairs = pairs[: a.limit]
    jobs = {}
    for p in pairs:
        hit, flop = store.load(root, p["hit"]), store.load(root, p["flop"])
        assert hit and flop
        for order, (x, y) in (("hitA", (hit, flop)), ("hitB", (flop, hit))):
            key = f"{p['hit']}__{order}"
            if not (out / f"{key}.json").exists():
                jobs[key] = llm.judge_params(x, y, a.mode, playbook)
    spend = llm.Spend()

    def save(k: str, r: Any) -> None:
        if r:
            (out / f"{k}.json").write_text(json.dumps(r))

    _run(jobs, a.batch, spend, save)
    _spend_log(root, f"judge:{a.mode}", spend)


def _features_model(root: Path) -> dict[str, Any]:
    """Logistic model on measured + watched features, trained on train creators, scored on test creators."""

    def rows(split: str) -> list[tuple[dict[str, float], dict[str, float]]]:
        r = []
        for p in _complete_pairs(root, split):
            hn, fn = _notes(root, p["hit"]), _notes(root, p["flop"])
            if hn and fn:
                hit, flop = store.load(root, p["hit"]), store.load(root, p["flop"])
                assert hit and flop
                r.append((learn.numeric_features(hit, hn), learn.numeric_features(flop, fn)))
        return r

    tr, te = rows("train"), rows("test")
    if len(tr) < 10 or not te:
        return {"pairs": len(te), "note": "not enough pairs"}
    keys = sorted({k for h, f in tr for k in (*h, *f)})

    def vec(d: dict[str, float]) -> np.ndarray:
        return np.array([d.get(k, 0.0) for k in keys])

    dx = np.array([vec(h) - vec(f) for h, f in tr])
    scale = dx.std(axis=0) + 1e-6
    x = np.vstack([dx / scale, -dx / scale])
    y = np.concatenate([np.ones(len(dx)), np.zeros(len(dx))])
    w = evaluate.fit_logistic(x, y, l2=float(len(dx)))
    p_hit = [float(1 / (1 + np.exp(-((vec(h) - vec(f)) / scale) @ w))) for h, f in te]
    top = sorted(zip(keys, w, strict=True), key=lambda kv: -abs(kv[1]))[:10]
    return {**evaluate.summarize(p_hit), "top_weights": [[k, round(float(v), 3)] for k, v in top]}


def _read_judgment(mode_dir: Path, hit: str, order: str) -> Any:
    f = mode_dir / f"{hit}__{order}.json"
    return json.loads(f.read_text()) if f.exists() else None


def cmd_eval(a: argparse.Namespace) -> None:
    root = Path(a.root)
    report: dict[str, Any] = {}
    for mode_dir in sorted((root / "judgments").glob("*")):
        p_hit, first_pick_hit_a = [], []
        for p in _complete_pairs(root, a.split):
            ra, rb = _read_judgment(mode_dir, p["hit"], "hitA"), _read_judgment(mode_dir, p["hit"], "hitB")
            ph = evaluate.p_hit_from_orders(ra, rb)
            if ph is not None and ra and rb:
                p_hit.append(ph)
                first_pick_hit_a += [ra["winner"] == "A", rb["winner"] == "A"]
        s = evaluate.summarize(p_hit)
        if first_pick_hit_a:
            s["picks_A_rate"] = round(sum(first_pick_hit_a) / len(first_pick_hit_a), 3)
        report[mode_dir.name] = s
    report["features_model"] = _features_model(root)
    (root / f"report-{a.split}.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(prog="media-watch")
    ap.add_argument("--root", default=os.environ.get("WATCH_ROOT", "watch-data"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("pairs", help="pick each creator's hit and flop from the corpus DB")
    s.add_argument("--hit-ratio", type=float, default=2.0)
    s.add_argument("--flop-ratio", type=float, default=0.5)
    s = sub.add_parser("ids", help="video ids still to capture, as JSON for capture.js")
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--limit", type=int, default=50)
    s = sub.add_parser("import", help="unpack capture batch files")
    s.add_argument("files", nargs="+")
    for name in ("notes", "learn"):
        s = sub.add_parser(name)
        s.add_argument("--batch", action="store_true", help="Batches API: half price, slower")
        if name == "notes":
            s.add_argument("--limit", type=int, default=0)
    s = sub.add_parser("judge")
    s.add_argument("--mode", choices=["title", "watch", "watch_playbook"], required=True)
    s.add_argument("--split", default="test")
    s.add_argument("--limit", type=int, default=0)
    s.add_argument("--batch", action="store_true")
    s = sub.add_parser("eval")
    s.add_argument("--split", default="test")
    a = ap.parse_args(argv)
    random.seed(7)
    {
        "pairs": cmd_pairs,
        "ids": cmd_ids,
        "import": cmd_import,
        "notes": cmd_notes,
        "learn": cmd_learn,
        "judge": cmd_judge,
        "eval": cmd_eval,
    }[a.cmd](a)


if __name__ == "__main__":
    main()
