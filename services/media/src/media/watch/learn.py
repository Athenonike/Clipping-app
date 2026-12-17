"""Learn what separates a creator's hit from their flop: paired statistics plus a Claude-written playbook."""

from __future__ import annotations

import json
import math
from collections import Counter
from typing import Any

from . import signals
from .llm import MODEL, SCORE_KEYS
from .store import Video

CATEGORICAL = ["hook_type", "format", "text_overlay", "pacing", "payoff_timing", "production"]
BOOLEAN = ["first_frame_face", "captions_burned_in"]


def numeric_features(v: Video, notes: dict[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, val in signals.compute(v.capture).items():
        if isinstance(val, (bool, int, float)):
            out[k] = float(val)
    if notes:
        for k in SCORE_KEYS:
            out[f"score_{k}"] = float(notes["scores"][k])
        for k in BOOLEAN:
            out[k] = float(bool(notes.get(k)))
        out["first_frame_has_text"] = float(bool((notes.get("first_frame_text") or "").strip()))
        for k in CATEGORICAL:
            out[f"{k}={notes.get(k)}"] = 1.0
    return out


def sign_test_p(wins: int, losses: int) -> float:
    """Two-sided exact binomial p for wins vs losses (ties dropped)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def paired_stats(pairs: list[tuple[dict[str, float], dict[str, float]]]) -> list[dict[str, Any]]:
    """For each feature: in how many pairs was the hit higher than the flop."""
    keys = sorted({k for h, f in pairs for k in (*h, *f)})
    rows: list[dict[str, Any]] = []
    for k in keys:
        w = sum(1 for h, f in pairs if h.get(k, 0.0) > f.get(k, 0.0))
        lo = sum(1 for h, f in pairs if h.get(k, 0.0) < f.get(k, 0.0))
        if w + lo < 5:
            continue
        hv = [h[k] for h, _ in pairs if k in h]
        fv = [f[k] for _, f in pairs if k in f]
        rows.append(
            {
                "feature": k,
                "hit_higher": w,
                "flop_higher": lo,
                "p": round(sign_test_p(w, lo), 4),
                "hit_mean": round(sum(hv) / len(hv), 3) if hv else None,
                "flop_mean": round(sum(fv) / len(fv), 3) if fv else None,
            }
        )
    rows.sort(key=lambda r: float(r["p"]))
    return rows


def factor_counts(contrasts: list[dict[str, Any]]) -> dict[str, Any]:
    c: Counter[str] = Counter()
    luck = 0
    for x in contrasts:
        luck += bool(x.get("mainly_topic_or_luck"))
        for d in x.get("differences", []):
            c[d["factor"].lower()[:60]] += d["weight"]
    return {"pairs": len(contrasts), "mainly_topic_or_luck": luck, "top_factors": c.most_common(40)}


PLAYBOOK_SYSTEM = (
    "You write a short, evidence-weighted playbook for judging Shorts. Input: (1) paired statistics over "
    "hit-vs-flop pairs from the same creators (hit_higher = pairs where the hit had more of the feature;\np "
    "= sign test), (2) per-pair contrasts you wrote after watching each pair. Write at most 450 words: the "
    "5-8 differences that held up most often, each with its evidence count, what seemed NOT to matter, and "
    "how often the gap looked like topic or luck. Be blunt about weak evidence. No preamble."
)


def playbook_params(stats: list[dict[str, Any]], contrasts: list[dict[str, Any]]) -> dict[str, Any]:
    text = (
        "Paired statistics (top 40 by p):\n"
        + json.dumps(stats[:40])
        + "\n\nFactor tally from contrasts:\n"
        + json.dumps(factor_counts(contrasts))
        + "\n\nContrast summaries:\n"
        + "\n".join(f"- {c.get('summary', '')}" for c in contrasts)
    )
    return {
        "model": MODEL,
        "max_tokens": 12000,
        "system": PLAYBOOK_SYSTEM,
        "output_config": {"effort": "high"},
        "messages": [{"role": "user", "content": text}],
    }
