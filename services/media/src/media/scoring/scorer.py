"""score(variant): the one interface every scorer stage implements.

Stage A (this file): versioned rubric = deterministic rules + listwise LLM judge + pattern-library fit,
mapped to a cautious predicted lift with wide uncertainty. Stage B (V6, trained LambdaRank) and Stage C
(bandit) implement the same Scorer protocol, so generation and selection code never change.

ScoreResult.rubric carries every criterion score plus two summary keys: "overall" (0-10, weighted) and
"pass" (1.0 when the candidate is eligible for any brief slot, random ones included, else 0.0).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from clipping_contracts.models import PredictedBand, ScoreResult, VariantSpec

from .config import ScoringSettings
from .judge import Judge, JudgeItem, JudgeRun, get_judge, judge_version
from .patterns import candidate_items, matched_patterns
from .retrieval import RetrievalContext
from .rubric import overall, pattern_fit_score, rule_scores

log = logging.getLogger("media.scoring")


def _v(x: object) -> str:
    return str(getattr(x, "value", x))


@dataclass
class BatchScores:
    results: list[ScoreResult]
    untested: list[bool]  # no outcome yet for this (hook_type, format) arm in our own history
    patterns: list[list[str]]  # matched pattern cluster keys, per candidate
    judge: JudgeRun | None = None
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        return self.judge.cost_usd if self.judge else 0.0


class Scorer(Protocol):
    @property
    def version(self) -> str: ...

    def score_batch(
        self, variants: Sequence[VariantSpec], ctx: RetrievalContext, seed: int = 0
    ) -> BatchScores: ...


def passes(r: ScoreResult) -> bool:
    return bool(r.rubric and r.rubric.get("pass", 0.0) >= 1.0)


class StageAScorer:
    def __init__(self, s: ScoringSettings, judge: Judge | None = None) -> None:
        self.s = s
        self.judge = judge or get_judge(s)

    @property
    def version(self) -> str:
        return f"scorer-A:{judge_version(self.judge)}"

    def band(self, overall_score: float) -> PredictedBand:
        if overall_score >= 7.0:
            return PredictedBand.HIGH
        if overall_score >= 5.0:
            return PredictedBand.MEDIUM
        return PredictedBand.LOW

    def score(self, variant: VariantSpec, ctx: RetrievalContext | None = None) -> ScoreResult:
        return self.score_batch([variant], ctx or RetrievalContext()).results[0]

    def score_batch(
        self, variants: Sequence[VariantSpec], ctx: RetrievalContext, seed: int = 0
    ) -> BatchScores:
        t0 = time.monotonic()
        tested = ctx.tested_arms()
        items: list[JudgeItem] = []
        rules, pats = [], []
        for k, v in enumerate(variants):
            ht, fmt = _v(v.hook_type), _v(v.format)
            facet_items = candidate_items(v.hook_text, ht, v.caption_text, v.length_s)
            matched = matched_patterns(facet_items, ctx.patterns)
            pats.append(matched)
            rules.append(rule_scores(v.hook_text, v.on_screen_text, v.caption_text))
            items.append(
                JudgeItem(
                    key=k,
                    hook_text=v.hook_text,
                    hook_type=ht,
                    format=fmt,
                    length_s=v.length_s,
                    on_screen_text=v.on_screen_text,
                    caption_text=v.caption_text,
                    cta_type=v.cta_type,
                    patterns=[p.name for p in matched],
                )
            )
        run = self.judge.judge(items, ctx, seed) if items else None
        results: list[ScoreResult] = []
        untested: list[bool] = []
        for k, v in enumerate(variants):
            j = run.judgments[k] if run else None
            scores = dict(j.scores) if j else {}
            scores.update(rules[k].scores)  # counted rules win over opinions
            boosts = [p.strength for p in pats[k] if p.kind == "boost" and p.strength is not None]
            avoids = [p.strength for p in pats[k] if p.kind == "avoid" and p.strength is not None]
            scores["pattern_fit"] = pattern_fit_score(
                max(boosts) if boosts else None, min(avoids) if avoids else None
            )
            ov = overall(scores)
            vetoes = list(rules[k].vetoes) + ([j.veto] if j and j.veto else [])
            ok = not vetoes and ov >= self.s.scorer_min_pass
            is_untested = (_v(v.hook_type), _v(v.format)) not in tested
            untested.append(is_untested)
            unc = self.s.scorer_base_uncertainty + (
                self.s.scorer_untested_uncertainty if is_untested else 0.0
            )
            reasons: list[str] = []
            if vetoes:
                reasons += [f"veto: {x}" for x in vetoes]
            if j and j.reason:
                reasons.append(j.reason)
            good = [p.name for p in pats[k] if p.kind == "boost"]
            bad = [p.name for p in pats[k] if p.kind == "avoid"]
            if good:
                reasons.append("uses pattern: " + ", ".join(good[:3]))
            if bad:
                reasons.append("matches a pattern viral posts avoid: " + ", ".join(bad[:2]))
            if scores.get("short_text", 10.0) < 10.0:
                reasons.append("on-screen text over 8 words")
            if j and j.source != getattr(self.judge, "name", ""):
                reasons.append(f"scored by {j.source}")
            rubric = {k2: round(v2, 3) for k2, v2 in scores.items()}
            rubric["overall"] = round(ov, 3)
            rubric["pass"] = 1.0 if ok else 0.0
            results.append(
                ScoreResult(
                    predicted_lift=round(self.s.scorer_lift_slope * (ov - 5.0) / 5.0, 4),
                    uncertainty=round(unc, 4),
                    hold_3s=None,
                    installs_per_1k=None,
                    band=self.band(ov),
                    reasons=reasons,
                    rubric=rubric,
                    model_version=self.version,
                )
            )
        return BatchScores(
            results=results,
            untested=untested,
            patterns=[[p.cluster_key for p in m] for m in pats],
            judge=run,
            seconds=time.monotonic() - t0,
            notes=list(ctx.notes),
        )
