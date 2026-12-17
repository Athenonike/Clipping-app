"""Statistics for the model-vs-random online test (virality brief V5). Pure functions, no database.

The test, as the virality model design defines it:
  * unit of analysis: one labeled post (72 h lift label from brief V3);
  * arms: 'model' (selector's pick) vs 'random' (uniform among rubric-passing candidates). 'explore' slots are
    reported on their own and kept out of the comparison;
  * primary metric: hit rate, the share of posts with lift_views > ln 2;
  * secondary: mean winsorized lift_views (capped at the pooled 99th percentile, one cap for both arms),
    lift in shares per view, lift in installs per 1k views;
  * CUPED: each metric is adjusted with a pre-period covariate per creator account, theta pooled over
    both arms;
  * posts by the same creator are correlated, so every standard error is cluster-robust by creator (CR1).

Intervals are normal-approximation 95% intervals. With fewer than ~20 creators they are optimistic, and the
report says so.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

Z95 = 1.959963984540054


def mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs)


def quantile(xs: Sequence[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default 'linear' method)."""
    if not xs:
        raise ValueError("quantile of empty sequence")
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def winsorize_upper(xs: Sequence[float], cap: float) -> list[float]:
    return [min(x, cap) for x in xs]


def normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2))


@dataclass(frozen=True)
class CupedFit:
    theta: float
    covariate_mean: float
    n_with_covariate: int
    # Share of the outcome's variance that the adjustment removed (0 when there is no usable covariate).
    variance_reduction: float


def cuped(ys: Sequence[float], xs: Sequence[float | None]) -> tuple[list[float], CupedFit]:
    """y_adj = y - theta * (x - mean(x)), theta = cov(x, y) / var(x), fitted on the posts that have x.

    Posts without a covariate are given the mean, so they are left unadjusted. theta is pooled over both arms
    (it must not depend on the arm, or the adjustment would bias the difference)."""
    pairs = [(y, x) for y, x in zip(ys, xs, strict=True) if x is not None]
    if len(pairs) < 3:
        return list(ys), CupedFit(0.0, 0.0, len(pairs), 0.0)
    my = mean([p[0] for p in pairs])
    mx = mean([p[1] for p in pairs])
    var_x = sum((x - mx) ** 2 for _, x in pairs)
    if var_x <= 1e-12:
        return list(ys), CupedFit(0.0, mx, len(pairs), 0.0)
    theta = sum((y - my) * (x - mx) for y, x in pairs) / var_x
    adj = [y - theta * ((x if x is not None else mx) - mx) for y, x in zip(ys, xs, strict=True)]
    var_y = _var(ys)
    reduction = 1 - _var(adj) / var_y if var_y > 0 else 0.0
    return adj, CupedFit(theta, mx, len(pairs), reduction)


def _var(xs: Sequence[float]) -> float:
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return sum((x - m) ** 2 for x in xs) / (len(xs) - 1)


@dataclass(frozen=True)
class ArmMean:
    n: int
    clusters: int
    mean: float
    se: float
    ci_low: float
    ci_high: float


def clustered_mean(ys: Sequence[float], clusters: Sequence[str]) -> ArmMean:
    """Mean with a cluster-robust SE: Var = G/(G-1) * sum_g (sum_{i in g} (y_i - ybar))^2 / n^2."""
    n = len(ys)
    if n == 0:
        return ArmMean(0, 0, math.nan, math.nan, math.nan, math.nan)
    m = mean(ys)
    sums: dict[str, float] = defaultdict(float)
    for y, g in zip(ys, clusters, strict=True):
        sums[g] += y - m
    g_count = len(sums)
    if g_count < 2:
        return ArmMean(n, g_count, m, math.nan, math.nan, math.nan)
    var = g_count / (g_count - 1) * sum(s * s for s in sums.values()) / (n * n)
    se = math.sqrt(var)
    return ArmMean(n, g_count, m, se, m - Z95 * se, m + Z95 * se)


@dataclass(frozen=True)
class Comparison:
    """model minus random: OLS y = a + b * [arm == model], CR1 standard errors clustered by creator."""

    metric: str
    model: ArmMean
    random: ArmMean
    diff: float
    se: float
    ci_low: float
    ci_high: float
    p_value: float
    clusters: int
    cuped: CupedFit | None

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = _clean(asdict(self))
        return out


def compare(
    metric: str,
    ys: Sequence[float],
    is_model: Sequence[bool],
    clusters: Sequence[str],
    covariates: Sequence[float | None] | None = None,
) -> Comparison | None:
    """Difference in means between the arms. Returns None unless both arms have at least one post."""
    fit = None
    if covariates is not None:
        ys, fit = cuped(ys, covariates)
    ym = [y for y, t in zip(ys, is_model, strict=True) if t]
    yr = [y for y, t in zip(ys, is_model, strict=True) if not t]
    if not ym or not yr:
        return None
    gm = [g for g, t in zip(clusters, is_model, strict=True) if t]
    gr = [g for g, t in zip(clusters, is_model, strict=True) if not t]
    arm_m, arm_r = clustered_mean(ym, gm), clustered_mean(yr, gr)
    diff = arm_m.mean - arm_r.mean

    # Sandwich estimator for X = [1, T]. (X'X)^-1 = 1/(n0 n1) * [[n1, -n1], [-n1, n]].
    n = len(ys)
    n1 = len(ym)
    n0 = n - n1
    inv = [[n1 / (n0 * n1), -n1 / (n0 * n1)], [-n1 / (n0 * n1), n / (n0 * n1)]]
    score: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for y, t, g in zip(ys, is_model, clusters, strict=True):
        u = y - (arm_m.mean if t else arm_r.mean)
        s = score[g]
        s[0] += u
        s[1] += u * (1.0 if t else 0.0)
    g_count = len(score)
    if g_count < 2:
        se = math.nan
    else:
        meat = [[0.0, 0.0], [0.0, 0.0]]
        for s0, s1 in score.values():
            meat[0][0] += s0 * s0
            meat[0][1] += s0 * s1
            meat[1][0] += s1 * s0
            meat[1][1] += s1 * s1
        # Row 1 of inv @ meat @ inv, column 1.
        a = [inv[1][0] * meat[0][j] + inv[1][1] * meat[1][j] for j in range(2)]
        v11 = a[0] * inv[0][1] + a[1] * inv[1][1]
        k = 2
        c = g_count / (g_count - 1) * (n - 1) / (n - k) if n > k else math.nan
        se = math.sqrt(max(v11 * c, 0.0))
    z = diff / se if se and not math.isnan(se) else math.nan
    return Comparison(
        metric=metric,
        model=arm_m,
        random=arm_r,
        diff=diff,
        se=se,
        ci_low=diff - Z95 * se,
        ci_high=diff + Z95 * se,
        p_value=normal_two_sided_p(z) if not math.isnan(z) else math.nan,
        clusters=g_count,
        cuped=fit,
    )


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Spearman rank correlation with average ranks for ties."""
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den > 0 else None


def _ranks(xs: Sequence[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def two_proportion_n(p0: float, p1: float, power: float = 0.8) -> int:
    """Posts per arm to detect p0 -> p1 with a two-sided 5% test (independent posts, no CUPED)."""
    z_b = {0.8: 0.8416212335729143, 0.9: 1.2815515655446004}[power]
    pbar = (p0 + p1) / 2
    num = (Z95 * math.sqrt(2 * pbar * (1 - pbar)) + z_b * math.sqrt(p0 * (1 - p0) + p1 * (1 - p1))) ** 2
    return math.ceil(num / (p1 - p0) ** 2)


def _clean(o: Any) -> Any:
    """JSON-safe: NaN and infinities become None."""
    if isinstance(o, float):
        return None if math.isnan(o) or math.isinf(o) else o
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [_clean(v) for v in o]
    return o


clean_json = _clean
