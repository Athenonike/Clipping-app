"""Honest scoring of pairwise judges on held-out creators: accuracy vs a coin flip, with uncertainty."""

from __future__ import annotations

import math
import random
from typing import Any

import numpy as np

from .learn import sign_test_p


def summarize(p_hit: list[float], seed: int = 7) -> dict[str, Any]:
    """p_hit: per held-out pair, the judge's probability that the real hit is the hit."""
    if not p_hit:
        return {"pairs": 0}
    correct = [1.0 if p > 0.5 else 0.5 if p == 0.5 else 0.0 for p in p_hit]
    rng = random.Random(seed)  # noqa: S311 - bootstrap resampling, not security
    boots = []
    for _ in range(4000):
        s = [correct[rng.randrange(len(correct))] for _ in correct]
        boots.append(sum(s) / len(s))
    boots.sort()
    wins = sum(1 for c in correct if c == 1.0)
    losses = sum(1 for c in correct if c == 0.0)
    eps = 1e-6
    return {
        "pairs": len(p_hit),
        "accuracy": round(sum(correct) / len(correct), 3),
        "ci95": [round(boots[100], 3), round(boots[3899], 3)],
        "p_vs_coin": round(sign_test_p(wins, losses), 4),
        "brier": round(float(np.mean([(1 - p) ** 2 for p in p_hit])), 4),  # coin flip = 0.25
        "log_loss": round(
            float(np.mean([-math.log(min(max(p, eps), 1 - eps)) for p in p_hit])), 4
        ),  # coin = 0.693
    }


def p_hit_from_orders(hit_first: dict[str, Any] | None, hit_second: dict[str, Any] | None) -> float | None:
    """Average the judge's belief in the hit over both presentation orders (cancels position bias)."""
    ps = []
    for r, hit_label in ((hit_first, "A"), (hit_second, "B")):
        if not r:
            continue
        c = float(r["confidence"])
        ps.append(c if r["winner"] == hit_label else 1 - c)
    return sum(ps) / len(ps) if ps else None


def fit_logistic(
    x: np.ndarray, y: np.ndarray, l2: float = 1.0, iters: int = 3000, lr: float = 0.1
) -> np.ndarray:
    """Plain L2 logistic regression (no intercept: pair differences are symmetric)."""
    w = np.zeros(x.shape[1])
    for _ in range(iters):
        p = 1 / (1 + np.exp(-x @ w))
        w -= lr * (x.T @ (p - y) / len(y) + l2 * w / len(y))
    return w
