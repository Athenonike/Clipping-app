"""Creative evolution without the API: repair, compositor, panel scoring, the whole loop on a fake client."""

from __future__ import annotations

import json
import os
import shutil
from types import SimpleNamespace
from typing import Any

import pytest

from media.analysis.ffmpeg import probe, run
from media.evolve import compose, panel
from media.evolve.evolve import evolve, finalize
from media.evolve.llm import BudgetExceeded, Claude, Ledger
from media.evolve.spec import (
    Card,
    Clip,
    Concept,
    ConceptBatch,
    Overlay,
    SfxCue,
    SourceMap,
    Split,
    Still,
    VoiceLine,
    Word,
    repair,
    total_duration,
)

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture(autouse=True)
def _no_voice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KOKORO_MODEL", raising=False)
    monkeypatch.setattr(compose.voice, "synthesize", lambda *a, **k: 0.0)


@pytest.fixture
def source(tmp_path: Any) -> SourceMap:
    path = str(tmp_path / "src.mp4")
    run(
        [
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=540x960:rate=30:duration=8",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=330:duration=8",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            path,
        ]
    )
    words = [Word(text=f"word{i}", start=i * 0.5, end=i * 0.5 + 0.4) for i in range(16)]
    return SourceMap(
        path=path,
        duration=8.0,
        width=540,
        height=960,
        has_audio=True,
        burned_captions=True,
        words=words,
        comments=["does it hold?"],
    )


def concept(**kw: Any) -> Concept:
    base: dict[str, Any] = {
        "name": "t",
        "strategy": "s",
        "format": "f",
        "hook": "h",
        "timeline": [Clip(src_in=0.0, src_out=2.0)],
    }
    base.update(kw)
    return Concept(**base)


def test_repair_clamps_to_source_and_bounds() -> None:
    src = SourceMap(path="x", duration=10.0, width=1080, height=1920, has_audio=True)
    c = concept(
        timeline=[
            Clip(src_in=-3, src_out=50, speed=9, zoom=5),
            Still(src_t=99, duration=30),
            Card(duration=0.01, text="x"),
            Clip(src_in=2, src_out=9, reverse=True),
        ],
        overlays=[Overlay(start=1, end=999, text="a " * 40)],
    )
    r = repair(c, src)
    clip = r.timeline[0]
    assert (
        isinstance(clip, Clip)
        and clip.src_in == 0
        and clip.src_out == 10
        and clip.speed == 1.5  # clean-edit ceiling: faster reads as glitchy
        and clip.zoom == 1.4
    )
    assert isinstance(r.timeline[1], Still) and r.timeline[1].duration == 0.8
    card = r.timeline[2]
    assert isinstance(card, Card) and card.duration == 0.25  # stretched to the shortest renderable length
    assert len(r.timeline) == 3  # the last clip replays footage the first already used, so it is dropped
    assert not any(isinstance(s, Clip) and s.reverse for s in r.timeline)  # reverse is never rendered
    assert r.overlays[0].end <= total_duration(r) and len(r.overlays[0].text.split()) <= 16


def test_repair_caps_total_length() -> None:
    src = SourceMap(path="x", duration=30.0, width=1080, height=1920, has_audio=True)
    r = repair(concept(timeline=[Clip(src_in=0, src_out=30)] * 3), src)
    assert total_duration(r) <= 45.0


def test_panel_score_is_monotone_and_bounded() -> None:
    def view(curve: list[float], share: float) -> panel.PersonaView:
        return panel.PersonaView(
            first_impression="",
            still_watching=curve,
            leave_reason="",
            p_like=0.05,
            p_comment=0.01,
            p_share=share,
            p_save=0.01,
            p_follow=0.0,
            p_rewatch=0.1,
            comment_they_would_write="",
            best_moment="",
            worst_moment="",
            one_change="",
        )

    curve, hold3, completion, avg, eng, fit = panel.score(
        [view([0.9, 0.95, 0.6], 0.02), view([0.5], 0.0)], 4.0
    )
    assert len(curve) == 4 and all(a >= b for a, b in zip(curve, curve[1:], strict=False))
    assert 0 <= completion <= hold3 <= 1 and 0 <= fit <= 100
    _, _, _, _, _, better = panel.score([view([1, 1, 1, 1], 0.2)] * 2, 4.0)
    assert better > fit


@needs_ffmpeg
def test_render_every_segment_type(source: SourceMap, tmp_path: Any) -> None:
    c = repair(
        concept(
            layout="meme_top",
            meme_caption="me when it works",
            hide_source_captions=True,
            source_audio="duck",
            timeline=[
                Split(duration=1.5, top_in=0.0, bottom_in=6.0, top_label="BEFORE", bottom_label="AFTER"),
                Card(duration=0.8, text="does it hold?", bg="blur", src_t=7.0),
                Clip(src_in=1.0, src_out=3.0, speed=2.0, zoom=1.4, focus="top"),
                Still(src_t=4.0, duration=0.8, push_in=True),
                Clip(src_in=5.0, src_out=6.0, reverse=True),
                Clip(src_in=6.0, src_out=8.0, freeze_end=0.5),
            ],
            overlays=[Overlay(start=0, end=1.5, text="watch this", style="hook", position="top")],
            voiceover=[VoiceLine(start=1.6, text="hello")],
            sfx=[SfxCue(at=0.0, kind="whoosh"), SfxCue(at=1.0, kind="ding")],
        ),
        source,
    )
    out = str(tmp_path / "out.mp4")
    pb = compose.render(c, source, out, str(tmp_path / "w"))
    p = probe(out)
    assert (p.width, p.height) == (1080, 1920) and p.has_audio
    assert abs(p.duration_s - total_duration(c)) < 0.35
    assert abs(pb.duration - total_duration(c)) < 0.01
    text = pb.describe()
    assert "split screen" in text and "sound effect: whoosh" in text and "meme caption" in text
    frames = compose.frames_for_panel(out, pb.duration, str(tmp_path / "f"))
    assert frames and all(os.path.exists(f) for _, f in frames) and frames[0][0] == 0.0


@needs_ffmpeg
def test_heard_maps_source_words_through_cuts(source: SourceMap, tmp_path: Any) -> None:
    c = repair(
        concept(
            timeline=[
                Clip(src_in=2.0, src_out=4.0),
                Card(duration=1.0, text="hi"),
                Clip(src_in=4.0, src_out=6.0, speed=2.5),
            ]
        ),
        source,
    )
    pb = compose.render(c, source, str(tmp_path / "o.mp4"), str(tmp_path / "w"))
    assert len(pb.heard) == 2  # speed is capped at 1.5x, so the sped-up clip keeps its audio
    h = pb.heard[0]
    assert h.start == pytest.approx(0.0, abs=0.15) and "word4" in h.text and "word9" not in h.text
    second = pb.heard[1]
    assert "word9" in second.text and second.start >= h.end + 0.9  # pushed back by the silent card


def test_repair_opens_on_footage_not_a_card() -> None:
    src = SourceMap(path="x", duration=10.0, width=1080, height=1920, has_audio=True)
    r = repair(
        concept(
            timeline=[Card(duration=1.0, text="does it hold?"), Clip(src_in=0.0, src_out=4.0)],
            overlays=[Overlay(start=2.0, end=3.0, text="later", position="lower")],
        ),
        src,
    )
    assert isinstance(r.timeline[0], Clip)
    hook = r.overlays[0]
    assert hook.text == "does it hold?" and hook.start == 0.0 and hook.position == "upper"
    assert r.overlays[1].start == pytest.approx(1.0)


# ---- whole loop on a fake client ------------------------------------------------------------------------


class FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.n = 0

    def parse(self, **kw: Any) -> Any:
        self.calls.append(kw)
        self.n += 1
        schema = kw["output_format"]
        usage = SimpleNamespace(
            input_tokens=1000, output_tokens=200, cache_read_input_tokens=0, cache_creation_input_tokens=0
        )
        if schema is ConceptBatch:
            text = kw["messages"][0]["content"][-1]["text"]
            n = 3 if "Invent" in text else 2
            out = [
                concept(
                    name=f"c{self.n}-{i}",
                    parents=["g0-01"] if "children" in text else [],
                    timeline=[Clip(src_in=i, src_out=i + 2.0, speed=1 + i * 0.5)],
                    overlays=[Overlay(start=0, end=1, text=f"hook {i}")],
                )
                for i in range(n)
            ]
            parsed: Any = ConceptBatch(concepts=out)
        elif schema is panel.PersonaView:
            # Longer videos lose more viewers: a deterministic, plausible curve.
            k = sum(1 for c in kw["messages"][0]["content"] if c.get("type") == "image")
            parsed = panel.PersonaView(
                first_impression="hm",
                still_watching=[max(0.1, 0.9 - 0.05 * i - 0.01 * k) for i in range(10)],
                leave_reason="slow",
                p_like=0.05,
                p_comment=0.01,
                p_share=0.01,
                p_save=0.01,
                p_follow=0.0,
                p_rewatch=0.05,
                comment_they_would_write="",
                best_moment="",
                worst_moment="",
                one_change="faster",
            )
        else:
            parsed = schema.model_validate({"picks": []})
        return SimpleNamespace(parsed_output=parsed, stop_reason="end_turn", usage=usage, model=kw["model"])


@needs_ffmpeg
def test_evolve_loop_end_to_end_with_fake_client(source: SourceMap, tmp_path: Any) -> None:
    fake = FakeMessages()
    claude = Claude(Ledger(budget_usd=100), client=SimpleNamespace(beta=SimpleNamespace(messages=fake)))
    out = str(tmp_path / "run")
    r = evolve(claude, source, out, generations=1, population=3, survivors=2, wild=1, log=lambda s: None)
    assert r.control is not None and r.control.verdict is not None
    assert [len(g) for g in r.generations] == [3, 2]
    assert all(e.verdict and e.verdict.fitness > 0 for e in r.entries.values()), [
        e.error for e in r.entries.values()
    ]
    panel_calls = [c for c in fake.calls if c["output_format"] is panel.PersonaView]
    assert len(panel_calls) == len(panel.PERSONAS) * 6  # control + 3 + 2
    # frames are cached once per video and shared across personas
    assert any(b.get("cache_control") for b in panel_calls[0]["messages"][0]["content"])
    breed = [c for c in fake.calls if c["output_format"] is ConceptBatch][1]
    assert "AUDIENCE" in breed["messages"][0]["content"][-1]["text"]
    with open(os.path.join(out, "state.json")) as fh:
        state = json.load(fh)
    assert state["cost_usd"] > 0 and len(state["entries"]) == 5
    picks = finalize(claude, r, n=2)
    assert len(picks) == 2 and os.path.exists(os.path.join(out, "final", picks[0]["file"]))


def test_budget_stops_calls() -> None:
    led = Ledger(budget_usd=0.01)
    led.charge("x", "claude-opus-5-5", SimpleNamespace(input_tokens=10_000, output_tokens=0))
    with pytest.raises(BudgetExceeded):
        led.check()


def test_repair_gives_the_last_word_room_to_land() -> None:
    src = SourceMap(path="x", duration=10.0, width=1080, height=1920, has_audio=True)
    r = repair(concept(timeline=[Clip(src_in=0.0, src_out=10.0)]), src)
    last = r.timeline[-1]
    assert isinstance(last, Clip) and last.freeze_end > 0  # source ends here, so the tail is a short hold
    assert total_duration(r) == pytest.approx(10.5)


def test_rank_prefers_breakouts_over_big_accounts() -> None:
    from datetime import UTC, datetime

    from media.evolve.niche import load_candidates, rank

    def post(owner: str, n: int, plays: int, dur: float = 20.0) -> dict[str, object]:
        return {
            "url": f"https://www.instagram.com/reel/{owner}{n}/",
            "ownerUsername": owner,
            "videoPlayCount": plays,
            "videoDuration": dur,
            "timestamp": "2026-11-01T00:00:00.000Z",
        }

    items = [post("giant", i, 2_000_000) for i in range(4)]
    items += [post("small", i, 20_000) for i in range(3)] + [post("small", 9, 400_000)]
    items += [post("small", 10, 9_000_000, dur=180.0), {"url": "x", "videoPlayCount": None}]
    ranked = rank(load_candidates(items), now=datetime(2026, 12, 17, tzinfo=UTC))
    assert not rank(load_candidates([{**i, "baselineOnly": True} for i in items[:4]]))
    assert len(ranked) == 8  # the 3-minute video and the photo are out
    assert ranked[0].owner == "small" and ranked[0].plays == 400_000
    assert ranked[0].breakout == 20.0
    assert ranked[1].owner == "giant" and ranked[1].breakout == 1.0


def test_repair_never_replays_the_same_words() -> None:
    src = SourceMap(path="x", duration=10.0, width=1080, height=1920, has_audio=True)
    fixed = repair(
        concept(
            timeline=[
                Clip(src_in=0.0, src_out=4.0),
                Clip(src_in=0.0, src_out=4.0),
                Clip(src_in=2.0, src_out=7.0),
            ]
        ),
        src,
    )
    spans = [(s.src_in, s.src_out) for s in fixed.timeline if isinstance(s, Clip)]
    for (a0, a1), (b0, b1) in zip(spans, spans[1:], strict=False):
        assert b0 >= a1 - 0.05 or b1 <= a0 + 0.05
