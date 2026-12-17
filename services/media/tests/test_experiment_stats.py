"""Experiment statistics (brief V5): a hand-calculated check, CUPED, and simulations of the estimator."""

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from media.experiments import stats
from media.experiments.report import PostRow, build_report, covariate_from_views, render_markdown

# ---------------------------------------------------------------- hand-calculated check
#
# Three creators, eight posts, 1 = hit:
#   model:  A 1, A 0, B 1, C 1      mean 3/4
#   random: A 0, B 0, B 1, C 0      mean 1/4          difference 1/2
#
# Residuals (y - arm mean):  A: +.25 -.75 (model) -.25 (random);  B: +.25 (model) -.25 +.75 (random);
#                            C: +.25 (model) -.25 (random)
# Per-cluster scores s0 = sum u, s1 = sum u*T:   A (-.75, -.5)   B (.75, .25)   C (0, .25)
# (X'X)^-1 with n = 8, n1 = n0 = 4:  [[.25, -.25], [-.25, .5]]
# Var(b) = c * sum_g (-.25 s0 + .5 s1)^2 = c * (.0625^2 + .0625^2 + .125^2) = c * .0234375
# CR1 c = G/(G-1) * (n-1)/(n-k) = 3/2 * 7/6 = 1.75  ->  Var(b) = .041015625, SE = .2025231
# Model arm mean alone: cluster residual sums A -.5, B .25, C .25 -> Var = 3/2 * .375 / 16 = .03515625

HAND = [
    ("A", True, 1),
    ("A", True, 0),
    ("B", True, 1),
    ("C", True, 1),
    ("A", False, 0),
    ("B", False, 0),
    ("B", False, 1),
    ("C", False, 0),
]


def test_hand_calculated_clustered_difference():
    c = stats.compare("hit_rate", [y for *_, y in HAND], [t for _, t, _ in HAND], [g for g, *_ in HAND])
    assert c is not None
    assert c.model.mean == 0.75 and c.random.mean == 0.25
    assert c.diff == 0.5
    assert c.se == pytest.approx(math.sqrt(0.041015625))
    assert c.se == pytest.approx(0.2025231, abs=1e-7)
    assert c.ci_low == pytest.approx(0.5 - 1.959964 * 0.2025231, abs=1e-6)
    assert c.p_value == pytest.approx(math.erfc(0.5 / 0.2025231 / math.sqrt(2)), abs=1e-6)
    assert c.model.se == pytest.approx(math.sqrt(0.03515625))
    assert c.clusters == 3


def test_disjoint_clusters_match_sum_of_arm_variances():
    # Every creator in one arm only: regression SE = sqrt(Var_m + Var_r) up to small-sample factors.
    rng = random.Random(1)
    ys, arms, gs = [], [], []
    for i in range(30):
        arm = i % 2 == 0
        for _ in range(rng.randint(1, 5)):
            ys.append(float(rng.random() < (0.3 if arm else 0.2)))
            arms.append(arm)
            gs.append(f"c{i}")
    c = stats.compare("x", ys, arms, gs)
    assert c is not None
    n, g = len(ys), 30
    m_g, r_g = 15, 15
    # Undo each estimator's small-sample factor and compare the raw sandwiches.
    raw_reg = c.se**2 / (g / (g - 1) * (n - 1) / (n - 2))
    raw_arms = c.model.se**2 / (m_g / (m_g - 1)) + c.random.se**2 / (r_g / (r_g - 1))
    assert raw_reg == pytest.approx(raw_arms, rel=1e-9)


def test_compare_needs_both_arms():
    assert stats.compare("x", [1.0, 0.0], [True, True], ["a", "b"]) is None


def test_quantile_matches_numpy_linear():
    xs = list(range(1, 101))
    assert stats.quantile(xs, 0.99) == pytest.approx(99.01)
    assert stats.quantile([3.0], 0.99) == 3.0
    assert stats.quantile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    assert stats.winsorize_upper([1, 5, 10], 6) == [1, 5, 6]


def test_cuped_removes_variance_explained_by_covariate():
    xs = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6]
    ys = [2 * x + 1 for x in xs]
    adj, fit = stats.cuped(ys, xs)
    assert fit.theta == pytest.approx(2)
    assert fit.variance_reduction == pytest.approx(1)
    assert all(a == pytest.approx(stats.mean(ys)) for a in adj)
    # Missing covariates are imputed with the mean, i.e. left as they are.
    adj2, fit2 = stats.cuped([*ys, 9.0], [*xs, None])
    assert adj2[-1] == 9.0 and fit2.n_with_covariate == 6


def test_cuped_without_usable_covariate_is_a_no_op():
    ys = [1.0, 0.0, 1.0]
    assert stats.cuped(ys, [None, None, None])[0] == ys
    assert stats.cuped(ys, [0.5, 0.5, 0.5])[0] == ys


def test_spearman_with_ties():
    assert stats.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1)
    assert stats.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1)
    # x ranks 1.5 1.5 3 4, y ranks 1 2 3 4 -> r = 0.9486833
    assert stats.spearman([1, 1, 2, 3], [1, 2, 3, 4]) == pytest.approx(0.9486833, abs=1e-6)
    assert stats.spearman([1, 2], [1, 2]) is None


def test_sample_size_matches_design_doc():
    # The design doc: 15% -> 22% needs "roughly 450 to 500 posts per arm before CUPED".
    assert 450 <= stats.two_proportion_n(0.15, 0.22) <= 500


# ---------------------------------------------------------------- simulations of the full estimator


def simulate(rng: random.Random, effect: float, creators: int = 40, posts_each: int = 12):
    """Creators differ in base hit rate; a pre-period covariate tracks that rate; each post is randomly model
    or random. Returns PostRows and covariates the report consumes."""
    t0 = datetime(2027, 1, 4, tzinfo=UTC)
    posts, covs = [], {}
    for c in range(creators):
        base = min(max(rng.gauss(0.15, 0.08), 0.01), 0.6)
        covs[f"acct{c}"] = covariate_from_views(
            [int(1000 * (5 if rng.random() < base else 1) * rng.uniform(0.8, 1.2)) for _ in range(20)]
        )
        for k in range(posts_each):
            arm = "model" if rng.random() < 0.5 else "random"
            p_hit = min(base + (effect if arm == "model" else 0), 0.95)
            hit = rng.random() < p_hit
            lift = (math.log(2) + rng.expovariate(2)) if hit else rng.gauss(-0.2, 0.4)
            posts.append(
                PostRow(
                    post_id=f"p{c}-{k}",
                    creator_id=f"cr{c}",
                    social_account_id=f"acct{c}",
                    campaign_id="camp",
                    arm=arm,
                    platform="tiktok",
                    posted_at=t0 + timedelta(hours=k * 13 + c),
                    is_hit=hit,
                    lift_views=lift,
                    predicted_lift=lift * 0.3 + rng.gauss(0, 0.3),
                    band=None,
                )
            )
    return posts, covs


def test_simulation_detects_a_real_effect():
    posts, covs = simulate(random.Random(7), effect=0.15, creators=60, posts_each=16)
    r = build_report(posts, covs, period_end=datetime(2027, 3, 1, tzinfo=UTC))
    hc = r["comparisons"]["hit_rate_cuped"]
    assert hc["ci_low"] > 0
    assert r["verdict"]["code"] == "model_ahead"
    assert hc["ci_low"] < 0.15 < hc["ci_high"]


def test_simulation_false_positive_rate_is_near_five_percent():
    rng = random.Random(11)
    sims = 300
    false_pos = 0
    for _ in range(sims):
        posts, covs = simulate(rng, effect=0.0, creators=40, posts_each=10)
        test = [p for p in posts if p.arm != "explore"]
        c = stats.compare(
            "hit",
            [float(p.is_hit) for p in test],
            [p.arm == "model" for p in test],
            [p.creator_id for p in test],
            [covs[p.social_account_id].hit_rate for p in test],
        )
        assert c is not None
        false_pos += c.ci_low > 0 or c.ci_high < 0
    assert 0.02 <= false_pos / sims <= 0.09


def test_report_shape_and_markdown():
    posts, covs = simulate(random.Random(3), effect=0.05, creators=8, posts_each=6)
    posts.append(
        PostRow(
            "x1",
            "cr0",
            "acct0",
            "camp",
            "explore",
            "tiktok",
            datetime(2027, 1, 5, tzinfo=UTC),
            True,
            1.5,
            predicted_lift=-3.0,
        )
    )
    r = build_report(
        posts,
        covs,
        period_end=datetime(2027, 2, 1, tzinfo=UTC),
        funnel={
            "model": {"briefs_issued": 20, "assignments": 18, "posts_published": 16, "posts_labeled": 16},
            "random": {"briefs_issued": 20, "assignments": 10, "posts_published": 8, "posts_labeled": 8},
        },
    )
    assert r["counts"]["explore"] == 1
    assert r["verdict"]["code"] == "too_early"
    assert len(r["misses"]) == 10
    # The explore post was predicted -3.0 and came in at +1.5: the biggest miss.
    assert r["misses"][0]["post_id"] == "x1"
    assert r["calibration"]["by"] == "predicted_lift_tertile"
    assert any("different rates" in w for w in r["warnings"])
    assert any("Only 8 creators" in w for w in r["warnings"])
    md = render_markdown(r)
    assert "Hit rate, CUPED" in md and "biggest misses" in md and "Verdict" in md


def test_verdict_rules():
    v = build_report([], {}, period_end=datetime(2027, 1, 1, tzinfo=UTC))["verdict"]
    assert v["code"] == "no_data"
    from media.experiments.report import verdict

    assert verdict({"ci_low": -0.01, "ci_high": 0.02}, 650)["code"] == "no_gap_stop"
    assert verdict({"ci_low": -0.01, "ci_high": 0.02}, 300)["code"] == "inconclusive"
    assert verdict({"ci_low": -0.08, "ci_high": -0.01}, 300)["code"] == "model_behind"
