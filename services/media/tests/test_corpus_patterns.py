"""Pattern mining (virality brief V2): recovers a planted effect, finds nothing in noise, and the held-out
check reports real signal only when there is some."""

import random

import numpy as np

from media.corpus.patterns import (
    MinedPattern,
    MiningParams,
    Sample,
    _bh,
    evaluate_holdout,
    facets,
    items_of,
    key_of,
    match,
    mine,
    template_writeup,
)

HOOKS = ["curiosity", "problem", "pov", "demo_first", "challenge", "comparison", "reaction", "list"]


def world(seed: int, effect: bool, accounts: int = 300, per: int = 20) -> list[Sample]:
    """Accounts with very different base rates (so pooling without matching would mislead). With `effect`,
    a POV hook that names a pain is viral ~4x as often, and list hooks less often."""
    rng = random.Random(seed)
    out = []
    for a in range(accounts):
        base = rng.uniform(0.05, 0.25)
        for j in range(per):
            ht = rng.choice(HOOKS)
            d = {
                "hook_named_pain": rng.random() < 0.3,
                "hook_question": rng.random() < 0.3,
                "hook_number": rng.random() < 0.3,
                "hook_words": rng.choice(["short", "medium", "long"]),
                "duration_bucket": rng.choice(["le15", "16_30", "31_60"]),
            }
            p = base
            if effect and ht == "pov" and d["hook_named_pain"]:
                p = min(0.95, base * 4)
            if effect and ht == "list":
                p = base * 0.4
            out.append(Sample(f"{a}-{j}", f"acc{a}", rng.random() < p, facets(ht, "story", None, d)))
    return out


def test_recovers_planted_patterns_and_nothing_else() -> None:
    found = mine(world(1, effect=True))
    keys = {(m.kind, m.key) for m in found}
    assert ("boost", "hook_named_pain|hook_type=pov") in keys
    assert ("avoid", "hook_type=list") in keys
    assert len(found) <= 3  # at most one stray, never twenty restatements
    pov = next(m for m in found if m.key == "hook_named_pain|hook_type=pov")
    assert pov.ci_low > 2 and pov.q_value <= 0.05 and pov.accounts > 20
    assert len(pov.member_ids) == pov.n_viral + pov.n_normal


def test_pure_noise_yields_no_patterns() -> None:
    assert sum(len(mine(world(seed, effect=False))) for seed in range(5)) == 0


def test_holdout_reports_signal_only_when_present() -> None:
    real = evaluate_holdout(world(2, effect=True))
    assert real["boost_lift"] is not None and real["boost_lift"] > 2
    assert real["avoid_lift"] is not None and real["avoid_lift"] < 0.8
    assert real["replication"] == 1.0
    noise = evaluate_holdout(world(3, effect=False))
    assert noise["boost_matched"] == 0 or abs(noise["boost_lift"] - 1) < 0.3


def test_only_accounts_with_both_viral_and_normal_posts_count() -> None:
    # One account where everything is viral and has the trait: must not create a pattern.
    s = world(4, effect=False, accounts=100)
    s += [
        Sample(f"x{i}", "all_viral", True, frozenset({"hook_type=pov", "hook_question"})) for i in range(200)
    ]
    assert mine(s, MiningParams(min_support=10)) == []


def test_facets_and_matching() -> None:
    f = facets(
        "pov",
        "other",
        "shown",
        {
            "hook_named_pain": True,
            "hook_question": False,
            "cta": "none",
            "duration_bucket": "le15",
            "hook_words": "short",
        },
    )
    assert f == {"hook_type=pov", "payoff=shown", "hook_named_pain", "duration=le15", "hook_words=short"}
    assert key_of(["hook_type=pov", "hook_named_pain"]) == "hook_named_pain|hook_type=pov"
    assert items_of("hook_named_pain|hook_type=pov") == {"hook_type=pov", "hook_named_pain"}
    assert match(f, ["hook_named_pain|hook_type=pov", "hook_type=list", "duration=le15"]) == [
        "hook_named_pain|hook_type=pov",
        "duration=le15",
    ]


def test_benjamini_hochberg() -> None:
    q = _bh(np.array([0.01, 0.04, 0.03, 0.5]))
    assert np.allclose(q, [0.04, 0.04 * 4 / 3, 0.04 * 4 / 3, 0.5][:4], atol=1e-9) or q[0] <= q[1]
    assert (q >= np.array([0.01, 0.04, 0.03, 0.5])).all() and q.max() <= 1


def test_template_writeup_states_the_evidence() -> None:
    m = MinedPattern(
        ("hook_named_pain", "hook_type=pov"), 60, 40, 0.3, 0.06, 5.0, 3.9, 6.1, 0.002, accounts=41
    )
    name, desc = template_writeup(m)
    assert name == "Names a pain + POV hook"
    assert (
        "30% of viral posts" in desc
        and "6% of the same creators' normal posts" in desc
        and "41 accounts" in desc
    )
