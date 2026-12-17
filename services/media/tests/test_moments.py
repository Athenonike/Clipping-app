"""Moment selection logic, including the Claude picker with a fake client."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from media.analysis.embed import HashEmbedder, cosine, get_embedder
from media.analysis.transcribe import Transcript, Word
from media.handlers.moments import find_moments
from media.moments.llm import MomentPick, MomentPicks, build_prompt, to_moments
from media.moments.segment import EnergyCurve, Moment, select, sentences, snap
from tests.fixtures.videos import APP_DEMO


def _analysis(duration: int, cuts: list[float] | None = None) -> dict[str, Any]:
    return {
        "loudness_db": [-20.0 + (i % 7) for i in range(duration)],
        "motion": [0.01 * (i % 5) for i in range(duration)],
        "cuts": cuts or [],
    }


def test_sentences_split_on_punctuation_and_pauses() -> None:
    ws = [Word("Hi", 0, 0.3), Word("there.", 0.35, 0.7), Word("Look", 0.8, 1.0), Word("here", 2.5, 2.8)]
    ss = sentences(ws)
    assert [s.text for s in ss] == ["Hi there.", "Look", "here"]
    assert ss[0].start == 0 and ss[0].end == 0.7


def test_snap_prefers_nearby_cuts() -> None:
    assert snap(10.2, 15.0, [10.0, 15.3], 30) == (10.0, 15.3)
    assert snap(10.2, 15.0, [9.0, 16.0], 30) == (10.2, 15.0)


def test_select_skips_overlaps() -> None:
    a = Moment(0, 10, "a", "", score=0.9)
    b = Moment(2, 12, "b", "", score=0.8)
    c = Moment(10, 18, "c", "", score=0.7)
    assert [m.topic for m in select([a, b, c], 5)] == ["a", "c"]


def test_energy_curve_is_relative() -> None:
    e = EnergyCurve([-60, -60, -10, -10], [0, 0, 0.2, 0.2])
    assert e.mean(2, 4) > e.mean(0, 2)
    assert 0 <= e.mean(0, 4) <= 1


def test_to_moments_validates_model_output() -> None:
    sents = sentences(APP_DEMO.words())
    energy = EnergyCurve(*[_analysis(60)[k] for k in ("loudness_db", "motion")])
    picks = [
        MomentPick(
            first_sentence=7,
            last_sentence=9,
            kind="problem",
            topic="Why apps fail",
            reason="Question hook",
            hook_strength=5,
        ),  # fmt: skip
        MomentPick(
            first_sentence=0,
            last_sentence=12,
            kind="story",
            topic="Everything",
            reason="Too long",
            hook_strength=9,
        ),  # fmt: skip
        MomentPick(
            first_sentence=2,
            last_sentence=2,
            kind="demo_result",
            topic="Short",
            reason="Gets extended to 3s",
            hook_strength=2,
        ),  # fmt: skip
        MomentPick(
            first_sentence=40, last_sentence=41, kind="other", topic="Bad", reason="", hook_strength=1
        ),
    ]
    ms = to_moments(picks, sents, energy, [12.0, 24.0], 60.0, "claude-opus-5-5")
    assert len(ms) == 3
    assert all(3.0 <= m.duration <= 20.0 for m in ms)
    assert ms[0].kind == "problem" and ms[0].picked_by == "claude-opus-5-5"
    assert ms[0].text.startswith("Why do most budgeting apps fail?")
    assert ms[1].meta["hook_strength"] == 5.0  # clamped
    assert ms[0].score > ms[1].score > ms[2].score


class FakeClient:
    """Mimics client.beta.messages.parse and records the request."""

    def __init__(self, picks: list[MomentPick] | None = None, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._picks, self._error = picks, error
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kw: Any) -> Any:
        self.calls.append(kw)
        if self._error:
            raise self._error
        return SimpleNamespace(
            stop_reason="end_turn", model=kw["model"], parsed_output=MomentPicks(moments=self._picks or [])
        )


def test_find_moments_uses_llm_then_tops_up_with_rules() -> None:
    client = FakeClient(
        [
            MomentPick(
                first_sentence=10,
                last_sentence=11,
                kind="surprising_claim",
                topic="Secret feature",
                reason="Curiosity",
                hook_strength=4,
            ),  # fmt: skip
            MomentPick(
                first_sentence=7,
                last_sentence=9,
                kind="problem",
                topic="Why apps fail",
                reason="Question",
                hook_strength=5,
            ),  # fmt: skip
        ]
    )
    ms = find_moments(APP_DEMO.transcript(), _analysis(60, APP_DEMO.cuts), 60.0, 8, client=client)
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["output_format"] is MomentPicks
    assert call["fallbacks"] == "default" and call["thinking"] == {"type": "adaptive"}
    assert "[7]" in call["messages"][0]["content"]
    assert [m.topic for m in ms[:2]] == ["Secret feature", "Why apps fail"]
    assert len(ms) >= 5  # topped up to the minimum with rules picks
    assert {m.picked_by for m in ms} == {"claude-opus-5-5", "rules"}


def test_find_moments_falls_back_when_llm_fails() -> None:
    client = FakeClient(error=RuntimeError("overloaded"))
    ms = find_moments(APP_DEMO.transcript(), _analysis(60, APP_DEMO.cuts), 60.0, 8, client=client)
    assert ms and all(m.picked_by == "rules" for m in ms)


def test_silent_video_uses_shots() -> None:
    empty = Transcript("", [], None, "none")
    ms = find_moments(empty, _analysis(30, [6.0, 12.0, 18.0, 24.0]), 30.0, 10)
    assert len(ms) >= 3 and all(m.picked_by == "rules" and m.text == "" for m in ms)


def test_tiny_video_becomes_one_moment() -> None:
    ms = find_moments(Transcript("", [], None, "none"), _analysis(4), 4.0, 10)
    assert len(ms) == 1 and ms[0].end_s == 4.0


def test_prompt_lists_every_sentence() -> None:
    sents = sentences(APP_DEMO.words())
    p = build_prompt(sents, EnergyCurve([-20.0] * 60, [0.0] * 60), 8, 60)
    assert p.count("\n[") == len(sents)


def test_hash_embedder_is_deterministic_and_lexical() -> None:
    e = get_embedder("hash")
    assert isinstance(e, HashEmbedder) and e.dims == 384
    a, b, c = e.embed(["split rent with roommates", "split rent with roommates fast", "rocket launch"])
    assert len(a) == 384 and abs(cosine(a, a) - 1) < 1e-9
    assert cosine(a, b) > 0.6 > cosine(a, c)
