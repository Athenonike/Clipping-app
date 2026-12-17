"""Virality brief V4: rubric, judge, scorer, selector, benchmark. No network, no API keys."""

from __future__ import annotations

import uuid

import pytest
from clipping_contracts.models import VariantSpec

from media.scoring import cli
from media.scoring.config import ScoringSettings
from media.scoring.judge import AnthropicJudge, RulesJudge, _context_block
from media.scoring.patterns import candidate_items, matched_patterns
from media.scoring.retrieval import Example, PatternRef, RetrievalContext
from media.scoring.rubric import overall, pattern_fit_score, rule_scores
from media.scoring.scorer import StageAScorer, passes
from media.scoring.selector import Candidate, Selector, plan_slots
from media.scoring.service import candidates_from
from media.scoring.similarity import HashingEmbedder, SimilarityModel
from media.scoring.synthetic import FakeClaude, candidates, context


def S(**kw: object) -> ScoringSettings:
    return ScoringSettings(anthropic_api_key=None, **kw)  # type: ignore[arg-type]


def spec(
    hook: str, ht: str = "problem", fmt: str = "green_screen", moment: uuid.UUID | None = None, **kw: object
):
    return VariantSpec.model_validate(
        {
            "variant_id": uuid.uuid4(),
            "campaign_id": uuid.uuid4(),
            "moment_id": moment or uuid.uuid4(),
            "hook_text": hook,
            "hook_type": ht,
            "format": fmt,
            "length_s": 20,
            **kw,
        }
    )


# --- rubric ------------------------------------------------------------------------------------------------
def test_rule_scores_count_onscreen_words_and_veto_walls_of_text() -> None:
    assert rule_scores("Stop overspending", "Stop overspending", None).scores["short_text"] == 10
    r = rule_scores("x", "one two three four five six seven eight nine ten", None)
    assert r.scores["short_text"] == 6 and not r.vetoes
    wall = " ".join(["word"] * 15)
    assert rule_scores("x", wall, None).vetoes


def test_overall_ignores_missing_criteria() -> None:
    assert overall({"specific": 10}) == 10
    assert overall({}) == 5.0
    assert 0 < overall({"specific": 10, "short_text": 0}) < 10


# --- patterns ----------------------------------------------------------------------------------------------
def test_pattern_match_is_a_conjunction_of_facet_items() -> None:
    pov_pain = PatternRef("p", "POV + pain", "hook_named_pain|hook_type=pov", 2.0)
    needs_structure = PatternRef("q", "Listicle", "structure=list", 3.0)
    items = candidate_items("POV: you are tired of overspending", "pov", None, 20)
    assert {"hook_type=pov", "hook_named_pain", "duration=16_30"} <= items
    assert matched_patterns(items, [pov_pain, needs_structure]) == [pov_pain]
    items2 = candidate_items("POV: your morning coffee", "pov", None, 20)
    assert matched_patterns(items2, [pov_pain]) == []


def test_avoid_patterns_cap_pattern_fit() -> None:
    assert pattern_fit_score(None) == 4.0
    assert pattern_fit_score(2.0) == 7.5
    assert pattern_fit_score(2.0, 0.5) == 2.0
    s = S()
    long_hook = spec("I tried every single budgeting app on my phone for a month and here is what happened")
    short = spec("Stop overspending")
    out = StageAScorer(s, judge=RulesJudge()).score_batch([long_hook, short], context())
    assert (out.results[0].rubric or {})["pattern_fit"] < (out.results[1].rubric or {})["pattern_fit"]
    assert any("avoid" in r for r in out.results[0].reasons)


# --- scorer ------------------------------------------------------------------------------------------------
def test_stage_a_scores_have_contract_shape_and_pass_flag() -> None:
    s = S()
    scorer = StageAScorer(s, judge=RulesJudge())
    good = spec("Tired of overspending? 3 taps fix it")
    wall = spec("x", on_screen_text=" ".join(["word"] * 20))
    out = scorer.score_batch([good, wall], context())
    r_good, r_wall = out.results
    assert r_good.model_version == "scorer-A:rubric-a1+rules"
    assert passes(r_good) and not passes(r_wall)
    assert any(x.startswith("veto:") for x in r_wall.reasons)
    assert r_good.predicted_lift > r_wall.predicted_lift
    assert abs(r_good.predicted_lift) <= s.scorer_lift_slope
    assert r_good.uncertainty >= s.scorer_base_uncertainty
    assert set(r_good.rubric or {}) >= {"specific", "short_text", "pattern_fit", "overall", "pass"}


def test_untested_arms_get_wider_uncertainty() -> None:
    s = S()
    ctx = RetrievalContext(own_hits=[Example("x", "problem", "own_hit", 1.0, "green_screen")])
    out = StageAScorer(s, judge=RulesJudge()).score_batch(
        [spec("Stop overspending", "problem", "green_screen"), spec("Stop overspending", "problem", "skit")],
        ctx,
    )
    assert out.untested == [False, True]
    assert out.results[1].uncertainty > out.results[0].uncertainty


def test_single_score_interface() -> None:
    r = StageAScorer(S(), judge=RulesJudge()).score(spec("3 apps that fixed my budget", "list"))
    assert r.band is not None and r.reasons is not None


# --- judge -------------------------------------------------------------------------------------------------
def test_llm_judge_chunks_in_parallel_and_prices_tokens() -> None:
    s = S(scorer_chunk_size=10)
    fake = FakeClaude()
    judge = AnthropicJudge(s, client=fake)
    specs = candidates(45)
    out = StageAScorer(s, judge=judge).score_batch(specs, context(), seed=3)
    assert fake.calls == 5
    assert out.judge and out.judge.cost_usd > 0 and out.judge.failed_calls == 0
    assert all("rules" not in " ".join(r.reasons) for r in out.results)
    kw = fake.kwargs[0]
    assert kw["model"] == "claude-sonnet-5-5" and kw["fallbacks"] == "default"
    assert kw["system"][-1]["cache_control"] == {"type": "ephemeral"}
    # Every veto the fake judge raised shows up as a non-passing candidate.
    vetoed = [r for v, r in zip(specs, out.results, strict=True) if "can't do this" in v.hook_text.lower()]
    assert vetoed and not any(passes(r) for r in vetoed)


def test_llm_judge_failed_chunk_falls_back_to_rules() -> None:
    s = S(scorer_chunk_size=10, scorer_max_parallel=1)
    fake = FakeClaude(fail_every=2)
    out = StageAScorer(s, judge=AnthropicJudge(s, client=fake)).score_batch(candidates(40), context())
    assert out.judge and out.judge.failed_calls == 2
    assert sum("scored by rules" in " ".join(r.reasons) for r in out.results) == 20


def test_haiku_judge_sends_no_fallbacks() -> None:
    s = S(scorer_judge_model="claude-haiku-5-5")
    fake = FakeClaude()
    StageAScorer(s, judge=AnthropicJudge(s, client=fake)).score_batch(candidates(5), context())
    assert "fallbacks" not in fake.kwargs[0]


def test_context_block_lists_patterns_and_examples() -> None:
    txt = _context_block(context())
    assert "POV + named pain" in txt and "1.8x more" in txt and "planned my week" in txt
    assert "Long hook" in txt and "1.4x less" in txt


# --- selector ----------------------------------------------------------------------------------------------
def _selector(n: int = 300, **kw: object) -> tuple[Selector, list[Candidate], ScoringSettings]:
    s = S(**kw)
    specs = candidates(n)
    scores = StageAScorer(s, judge=AnthropicJudge(s, client=FakeClaude())).score_batch(specs, context())
    cands = candidates_from(specs, scores)
    sim = SimilarityModel(
        [c.text for c in cands], [c.moment_id for c in cands], [c.format for c in cands], s, HashingEmbedder()
    )
    return Selector(cands, sim, s), cands, s


def test_plan_slots_takes_explore_from_the_model_half() -> None:
    assert plan_slots(40, 0.5, 0.2) == {"model": 16, "random": 20, "explore": 4}
    assert plan_slots(40, 0.0, 0.2) == {"model": 32, "random": 0, "explore": 8}


def test_selection_is_distinct_varied_and_arms_are_filled() -> None:
    sel_, cands, s = _selector()
    sel = sel_.pick(40, random_share=0.5, explore_share=0.2, seed=11)
    assert len(sel.picks) == 40 and sel.filled == {"model": 16, "random": 20, "explore": 4}
    ids = [p.variant_id for p in sel.picks]
    assert len(set(ids)) == 40
    assert not any(sel_.too_similar(a, b) for i, a in enumerate(ids) for b in ids[i + 1 :])
    assert sel.max_pair_similarity < s.selector_max_similarity
    by_id = {c.variant_id: c for c in cands}
    assert all(by_id[i].passes_rubric for i in ids)
    assert len({by_id[i].hook_type for i in ids}) >= 4 and len({by_id[i].format for i in ids}) >= 3
    assert sorted(p.rank for p in sel.picks) == list(range(1, 41))
    assert sel.params()["seed"] == 11 and sel.params()["slots"] == sel.slots


def test_selection_is_reproducible_from_its_seed() -> None:
    sel_, _, _ = _selector()
    a = sel_.pick(40, seed=5)
    b = sel_.pick(40, seed=5)
    assert [(p.variant_id, p.arm) for p in a.picks] == [(p.variant_id, p.arm) for p in b.picks]


def test_model_arm_beats_random_arm_on_predicted_lift() -> None:
    sel_, _, _ = _selector()
    totals = {"model": [], "random": []}
    for seed in range(5):
        for p in sel_.pick(40, seed=seed).picks:
            if p.arm in totals:
                totals[p.arm].append(p.predicted_lift)
    mean = {k: sum(v) / len(v) for k, v in totals.items()}
    assert mean["model"] > mean["random"]


def test_quota_forces_variety_even_when_one_type_dominates_scores() -> None:
    s = S()
    cands = []
    for i in range(60):
        ht = "list" if i < 50 else ["pov", "problem", "reaction", "challenge"][i % 4]
        fmt = "skit" if i < 50 else ["green_screen", "clip_edit"][i % 2]
        cands.append(
            Candidate(
                uuid.uuid4(),
                ht,
                fmt,
                f"m{i}",
                f"hook number {i} " + "x" * i,
                True,
                0.3 if i < 50 else 0.0,
                0.8,
            )
        )
    sim = SimilarityModel([c.text for c in cands], [c.moment_id for c in cands], [c.format for c in cands], s)
    sel = Selector(cands, sim, s).pick(30, random_share=0.0, explore_share=0.0, seed=1)
    picked = [c for c in cands if c.variant_id in {p.variant_id for p in sel.picks}]
    assert len({c.hook_type for c in picked}) >= 4 and len({c.format for c in picked}) >= 3


def test_unfillable_slots_are_reported_not_faked() -> None:
    s = S()
    m = "same-moment"
    cands = [Candidate(uuid.uuid4(), "list", "skit", m, "3 apps that fixed my budget", True, 0.1, 0.8)] * 1
    cands += [Candidate(uuid.uuid4(), "list", "skit", m, "3 apps that fixed my budget", True, 0.1, 0.8)]
    sim = SimilarityModel([c.text for c in cands], [c.moment_id for c in cands], [c.format for c in cands], s)
    sel = Selector(cands, sim, s).pick(5, random_share=0.0, explore_share=0.0, seed=1)
    assert len(sel.picks) == 1 and sel.unfilled == 4 and sel.notes


# --- benchmark ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("judge", ["rules", "fake"])
def test_bench_meets_acceptance_bar(judge: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["bench", "--judge", judge])
    assert e.value.code == 0, capsys.readouterr().err
