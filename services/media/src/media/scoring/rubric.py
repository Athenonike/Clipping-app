"""Versioned Stage A rubric: criteria, deterministic checks, and how criterion scores combine.

The LLM judge fills the criteria that need judgment; the rules here fill the ones that do not, and they win
where both exist (the on-screen word count is a count, not an opinion). Bump RUBRIC_VERSION whenever
criteria, weights or thresholds change, because it is part of model_version and predictions are compared by
version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..features.text import _PAIN, _RESULT, tokens

RUBRIC_VERSION = "rubric-a1"

# Criterion -> weight in the overall score. Keep in sync with the judge prompt in judge.py.
WEIGHTS: dict[str, float] = {
    "specific": 0.20,  # concrete: a number, a named thing or situation, not a generic claim
    "short_text": 0.10,  # on-screen text in the first 3 s is at most 8 words
    "pain_or_result": 0.20,  # names a viewer pain or a concrete result
    "fast_payoff": 0.20,  # pays off (or clearly sets up the payoff) within 3 seconds
    "pattern_fit": 0.15,  # uses a pattern with a high viral-versus-normal ratio
    "creator_fit": 0.15,  # a creator can film it in their own voice (face, voice or reaction)
}
CRITERIA = tuple(WEIGHTS)
MAX_ONSCREEN_WORDS = 8
# Hard veto: walls of text never pass, whatever the judge says.
VETO_ONSCREEN_WORDS = 14

_NUMBER = re.compile(r"\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand)\b")


@dataclass
class RuleScores:
    scores: dict[str, float] = field(default_factory=dict)
    vetoes: list[str] = field(default_factory=list)


def onscreen_words(text: str | None) -> int:
    return len(tokens(text or ""))


def rule_scores(hook_text: str, on_screen_text: str | None, caption_text: str | None) -> RuleScores:
    """Scores the rules can give with confidence, plus hard vetoes."""
    out = RuleScores()
    if not hook_text.strip():
        out.vetoes.append("empty hook")
    n = onscreen_words(on_screen_text if on_screen_text is not None else hook_text)
    if n > VETO_ONSCREEN_WORDS:
        out.vetoes.append(f"{n} on-screen words in the first 3 s")
    out.scores["short_text"] = (
        10.0 if n <= MAX_ONSCREEN_WORDS else max(0.0, 10.0 - 2.0 * (n - MAX_ONSCREEN_WORDS))
    )
    return out


def rule_fallback_scores(
    hook_text: str, on_screen_text: str | None, caption_text: str | None
) -> dict[str, float]:
    """Crude keyword proxies for the judgment criteria, used only when no LLM judge is available."""
    low = " ".join(x for x in (hook_text, on_screen_text, caption_text) if x).lower()
    pain, result = bool(_PAIN.search(low)), bool(_RESULT.search(low))
    words = len(tokens(hook_text))
    return {
        "specific": 7.0 if _NUMBER.search(low) else 4.0,
        "pain_or_result": 8.0 if (pain or result) else 3.0,
        "fast_payoff": 7.0 if words <= 12 else 4.0,
        "creator_fit": 5.0,
    }


def overall(scores: dict[str, float]) -> float:
    """Weighted mean over the criteria present (a missing criterion is unknown, not zero)."""
    present = {k: w for k, w in WEIGHTS.items() if k in scores}
    total = sum(present.values())
    if total == 0:
        return 5.0
    return sum(scores[k] * w for k, w in present.items()) / total


def pattern_fit_score(best_boost: float | None, worst_avoid: float | None = None) -> float:
    """0-10 from the library: the strongest matched boost pattern's viral-versus-normal ratio, capped by the
    weakest matched avoid pattern. No matching pattern is neutral-low (4)."""
    score = (
        4.0 if best_boost is None else min(10.0, 5.0 + 2.5 * (best_boost - 1.0)) if best_boost > 1 else 4.0
    )
    if worst_avoid is not None and worst_avoid < 1.0:
        # ratio 1 -> 4, 0.5 -> 2, 0 -> 0
        score = min(score, max(0.0, 4.0 * worst_avoid))
    return score
