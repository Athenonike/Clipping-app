"""media-scorer: run the scorer and selector outside the job queue.

  media-scorer bench                       synthetic 300 candidates -> 40 picks; checks the V4 acceptance bar
  media-scorer bench --judge anthropic     real Claude judge (needs ANTHROPIC_API_KEY; costs money)
  media-scorer bench --judge fake --latency 4   fake Claude with simulated latency and estimated token cost
  media-scorer batch <generation_batch_id> score and select a real batch in DATABASE_URL

The acceptance bar (brief V4): 300 candidates scored and 40 picked in under 60 seconds for under $0.70, and
no two picks above the similarity threshold. Exits 1 when a target is missed.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from .config import ScoringSettings, get_scoring_settings
from .judge import AnthropicJudge, Judge, RulesJudge
from .scorer import StageAScorer
from .selector import Selector, quota
from .service import candidates_from
from .similarity import SimilarityModel
from .synthetic import FakeClaude, candidates, context

MAX_SECONDS, MAX_USD = 60.0, 0.70


def _judge(kind: str, s: ScoringSettings, latency: float) -> Judge:
    if kind == "rules":
        return RulesJudge()
    if kind == "fake":
        return AnthropicJudge(s, client=FakeClaude(latency_s=latency))
    if not s.anthropic_api_key:
        sys.exit("ANTHROPIC_API_KEY is not set")
    return AnthropicJudge(s)


def bench(args: argparse.Namespace) -> int:
    s = get_scoring_settings()
    if args.model:
        s = s.model_copy(update={"scorer_judge_model": args.model})
    specs = candidates(args.n, seed=args.seed)
    t0 = time.monotonic()
    scorer = StageAScorer(s, judge=_judge(args.judge, s, args.latency))
    scores = scorer.score_batch(specs, context(), seed=args.seed)
    cands = candidates_from(specs, scores)
    sim = SimilarityModel([c.text for c in cands], [c.moment_id for c in cands], [c.format for c in cands], s)
    sel = Selector(cands, sim, s).pick(
        args.k, random_share=args.random_share, explore_share=args.explore_share, seed=args.seed
    )
    secs = time.monotonic() - t0
    picked = [c for c in cands if c.variant_id in {p.variant_id for p in sel.picks}]
    elig = [c for c in cands if c.passes_rubric]
    need_h = quota(args.k, s.selector_min_hook_types, len({c.hook_type for c in elig}))
    need_f = quota(args.k, s.selector_min_formats, len({c.format for c in elig}))
    hook_types, formats = len({c.hook_type for c in picked}), len({c.format for c in picked})
    j = scores.judge
    report = {
        "scorer_version": scorer.version,
        "candidates": len(specs),
        "passing": len(elig),
        "picked": len(sel.picks),
        "arms": sel.filled,
        "seconds": round(secs, 2),
        "cost_usd": round(scores.cost_usd, 4),
        "cost_is_estimate": args.judge == "fake",
        "judge_calls": j.calls if j else 0,
        "tokens": {"in": j.input_tokens, "out": j.output_tokens, "cache_read": j.cache_read_tokens}
        if j
        else {},
        "max_pair_similarity": round(sel.max_pair_similarity, 3),
        "similarity_threshold": s.selector_max_similarity,
        "similarity_text_model": sim.text_model,
        "hook_types": f"{hook_types} (need {need_h})",
        "formats": f"{formats} (need {need_f})",
    }
    print(json.dumps(report, indent=2))
    fails = []
    if secs >= MAX_SECONDS:
        fails.append(f"took {secs:.1f}s (limit {MAX_SECONDS:.0f}s)")
    if scores.cost_usd >= MAX_USD:
        fails.append(f"cost ${scores.cost_usd:.3f} (limit ${MAX_USD})")
    if sel.max_pair_similarity >= s.selector_max_similarity:
        fails.append("two picks at or above the similarity threshold")
    if len(sel.picks) < args.k:
        fails.append(f"only {len(sel.picks)} of {args.k} slots filled")
    if hook_types < need_h or formats < need_f:
        fails.append("variety quota missed")
    for f in fails:
        print("FAIL:", f, file=sys.stderr)
    if not fails:
        print("PASS", file=sys.stderr)
    return 1 if fails else 0


def batch(args: argparse.Namespace) -> int:
    import psycopg

    from ..config import get_settings
    from .service import score_and_select

    with psycopg.connect(get_settings().database_url) as conn:
        out = score_and_select(
            conn,
            args.batch_id,
            target_count=args.k,
            random_share=args.random_share,
            explore_share=args.explore_share,
            seed=args.seed,
        )
        print(json.dumps(out.summary(), indent=2, default=str))
    return 0


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="media-scorer")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("bench", "batch"):
        sp = sub.add_parser(name)
        sp.add_argument("--k", type=int, default=40)
        sp.add_argument("--random-share", type=float, default=0.5)
        sp.add_argument("--explore-share", type=float, default=0.2)
        sp.add_argument("--seed", type=int, default=None if name == "batch" else 7)
        if name == "bench":
            sp.add_argument("--n", type=int, default=300)
            sp.add_argument("--judge", choices=["rules", "fake", "anthropic"], default="rules")
            sp.add_argument("--model", default=None, help="judge model, e.g. claude-haiku-5-5")
            sp.add_argument("--latency", type=float, default=0.0, help="fake judge: seconds per call")
        else:
            sp.add_argument("batch_id")
    args = p.parse_args(argv)
    sys.exit(bench(args) if args.cmd == "bench" else batch(args))
