"""Model-free pieces of the feature extractor: text rules, keyframe times, labelers (no network)."""

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from media.features.config import FeatureSettings
from media.features.extract import keyframe_times
from media.features.inputs import KnownAnalysis, KnownTranscript, Word
from media.features.labels import (
    AnthropicLabeler,
    FallbackLabeler,
    GeminiLabeler,
    LabelInput,
    RulesLabeler,
    get_labeler,
)
from media.features.text import caption_signals, first_line, speech_seconds, transcript_signals


def _words(text: str, start: float = 0.0, step: float = 0.4) -> list[Word]:
    return [Word(w=w, s=start + i * step, e=start + i * step + 0.3) for i, w in enumerate(text.split())]


def test_first_line_stops_after_the_sentence_that_crosses_3s() -> None:
    t = KnownTranscript(
        text="", words=_words("Stop wasting money on coffee every single day. Here is why it matters")
    )
    assert first_line(t) == "Stop wasting money on coffee every single day."


def test_transcript_signals() -> None:
    text = "Are you tired of waking up late? You can fix it in one week."
    t = KnownTranscript(text=text, words=_words(text), language="en")
    s = transcript_signals(t, duration_s=10.0)
    assert s.word_count == 14
    assert s.words_per_second == 1.4
    assert s.question_in_first_line is True
    assert s.named_pain is True
    assert s.named_result is True
    assert s.second_person_rate == pytest.approx(2 / 14, abs=1e-3)
    assert transcript_signals(None, 10.0).word_count is None


def test_speech_seconds_merges_overlaps_and_clips() -> None:
    words = [Word("a", 0.0, 1.0), Word("b", 0.5, 1.5), Word("c", 9.5, 11.0)]
    assert speech_seconds(words, duration_s=10.0) == pytest.approx(2.0)


def test_caption_signals() -> None:
    c = caption_signals("3 apps I can't live without #productivity #Apps link in bio")
    assert c.hashtags == ["productivity", "apps"]
    assert c.has_cta is True and c.cta_type == "link"
    assert caption_signals(None).length_chars is None


def test_keyframe_times_cover_hook_window_then_spread() -> None:
    t = keyframe_times(30.0, 8)
    assert t[:4] == [0.0, 1.0, 2.0, 3.0]
    assert len(t) == 8 and t == sorted(t) and t[-1] < 30.0
    assert keyframe_times(2.0, 8) == [0.0, 1.0]


def test_known_analysis_from_ingest_json() -> None:
    a = KnownAnalysis.from_analysis_json(
        {
            "version": 1,
            "probe": {"duration_s": 12.5, "width": 1080, "height": 1920, "has_audio": True},
            "cuts": [1.5, 4.0],
            "shots": [[0, 1.5], [1.5, 4.0], [4.0, 12.5]],
            "loudness_db": [-20.0],
            "motion": [0.1],
        }
    )
    assert a.duration_s == 12.5 and a.cuts == [1.5, 4.0] and a.shots and a.shots[2] == (4.0, 12.5)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("POV: you just moved to a new city", "pov"),
        ("3 apps that replaced my assistant", "list"),
        ("iPhone vs Pixel camera test", "comparison"),
        ("I tried waking up at 5am for 30 days", "challenge"),
        ("Tired of losing your keys?", "problem"),
        ("Nobody tells you this about renting", "curiosity"),
    ],
)
def test_rules_labeler(line: str, expected: str) -> None:
    lab = RulesLabeler().label(LabelInput(line, None, line, None, None, 20.0, 3))
    assert lab.hook_type == expected and lab.source == "rules"


def _x() -> LabelInput:
    return LabelInput("Stop doing this", "STOP", "Stop doing this. Do that.", "#tips", None, 15.0, 4)


class _FakeMessages:
    def __init__(self, parsed: object, stop: str = "end_turn") -> None:
        self.parsed, self.stop, self.calls = parsed, stop, []  # type: ignore[var-annotated]

    def parse(self, **kw: object) -> SimpleNamespace:
        self.calls.append(kw)
        return SimpleNamespace(
            parsed_output=self.parsed,
            stop_reason=self.stop,
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
        )


def test_anthropic_labeler_parses_and_costs() -> None:
    from media.features.labels import _LLMLabels

    msgs = _FakeMessages(_LLMLabels(hook_type="problem", structure="tutorial", payoff="promised"))
    lab = AnthropicLabeler(FeatureSettings(), client=SimpleNamespace(messages=msgs)).label(_x())
    assert (lab.hook_type, lab.structure, lab.payoff) == ("problem", "tutorial", "promised")
    assert lab.source == "llm:claude-haiku-5-5"
    assert lab.cost_usd == pytest.approx((1200 * 0.10 + 300 * 0.50) / 1e6)
    call = msgs.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["output_config"] == {"effort": "low"}


def test_fallback_labeler_uses_rules_on_refusal() -> None:
    msgs = _FakeMessages(None, stop="refusal")
    lab = FallbackLabeler(AnthropicLabeler(FeatureSettings(), client=SimpleNamespace(messages=msgs))).label(
        _x()
    )
    assert lab.source.startswith("rules (fallback") and lab.hook_type == "problem"


def test_gemini_labeler_over_http() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["x-goog-api-key"] == "k"
        assert "gemini-2.5-flash-lite:generateContent" in str(req.url)
        body = {"hook_type": "list", "structure": "list", "payoff": "shown"}
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(body)}]}}],
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 20},
            },
        )

    s = FeatureSettings(gemini_api_key=SecretStr("k"))
    lab = GeminiLabeler(s, http=httpx.Client(transport=httpx.MockTransport(handler))).label(_x())
    assert lab.hook_type == "list" and lab.payoff == "shown"
    assert lab.cost_usd == pytest.approx((1000 * 0.10 + 20 * 0.40) / 1e6)


def test_get_labeler_auto_picks_by_available_key() -> None:
    assert get_labeler(FeatureSettings(anthropic_api_key=None, gemini_api_key=None)).name == "rules"
    assert get_labeler(FeatureSettings(anthropic_api_key=SecretStr("x"))).name == "llm:claude-haiku-5-5"
    assert get_labeler(
        FeatureSettings(anthropic_api_key=None, gemini_api_key=SecretStr("g"))
    ).name.startswith("llm:gemini")
