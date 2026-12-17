"""Render step without a database: plan rules, the ASS text layer and one real ffmpeg render."""

from __future__ import annotations

import os
import shutil
from typing import Any

import pytest

from media.analysis.ffmpeg import probe, run
from media.render.ass import build_ass, escape
from media.render.encode import ensure_master, render
from media.render.looks import LOOKS, get_look, look_for
from media.render.plan import SAFE_BOTTOM, build_plan, chunk_captions, opening_from_shots, read_time

SV = "00000000-0000-0000-0000-000000000001"


def brief(**kw: Any) -> dict[str, Any]:
    c: dict[str, Any] = {
        "hook_line": "Comb down the middle, lace both sides, pull forward, scrunch.",
        "hook_type": "demo_first",
        "format": "clip_edit",
        "shots": [{"description": "Opening (result first): payoff frame"}],
        "source_clip": {"source_video_id": SV, "start_s": 2.0, "end_s": 10.0},
        "on_screen_text": ["Middle part in 10 seconds"],
        "caption": "straight hair can do this #ad",
        "cta": "Link in bio",
        "disclosure": "Paid partnership with Brand. Keep #ad.",
        "target_length_s": 12,
    }
    c.update(kw)
    return c


def words(n: int = 30, step: float = 0.4) -> list[dict[str, Any]]:
    return [
        {"w": f"w{i}" + ("." if i % 7 == 6 else ""), "s": i * step, "e": i * step + 0.3} for i in range(n)
    ]


def test_looks_are_distinct_and_cycle() -> None:
    assert len({lk.name for lk in LOOKS}) == len(LOOKS) >= 6
    assert look_for(0) != look_for(1)
    assert look_for(len(LOOKS)) == look_for(0)
    assert all(lk.caption_margin_v >= SAFE_BOTTOM for lk in LOOKS)
    with pytest.raises(ValueError):
        get_look("nope")


def test_clip_edit_result_first_is_ready_with_teaser() -> None:
    p = build_plan(brief(), look=look_for(0), opening="result_first", words=words())
    assert p.ready_to_post and p.opening_rendered == "result_first"
    assert p.segments[0] == (8.5, 10.0) and p.segments[1] == (2.0, 10.0)
    assert p.duration == pytest.approx(9.5)
    kinds = [o.kind for o in p.overlays]
    assert kinds == ["hook", "title", "cta"]
    assert p.overlays[-1].end == p.duration
    # No caption during the payoff teaser; captions are the clip's own words, shifted by the teaser.
    assert p.captions and min(c.start for c in p.captions) >= 1.5
    assert [t.kind for t in p.creator_todo] == ["voiceover", "disclosure"]


def test_creator_formats_are_flagged_not_faked() -> None:
    p = build_plan(
        brief(format="reaction_split"), look=look_for(1), opening="reaction_cold_open", words=words()
    )
    assert not p.ready_to_post
    assert p.opening_rendered == "cold_open_on_clip"
    kinds = [t.kind for t in p.creator_todo]
    assert kinds[:2] == ["film_first_shot", "film_format"]


def test_placeholder_cta_goes_to_caption_todo() -> None:
    p = build_plan(brief(cta="Use code {promo_code}"), look=look_for(0), opening="text_card", words=words())
    assert "cta" not in [o.kind for o in p.overlays]
    assert any(t.kind == "tracking" for t in p.creator_todo)
    assert p.overlays[0].kind == "card" and p.dim_until > 0
    assert all(c.start >= p.dim_until for c in p.captions)


def test_no_captions_for_sources_that_have_them() -> None:
    p = build_plan(brief(), look=look_for(0), opening="motion_hook", words=words(), burn_captions=False)
    assert p.captions == [] and p.caption_source == "source_has_captions" and p.punch_in_s > 0


def test_no_words_means_no_captions_and_a_warning() -> None:
    p = build_plan(brief(), look=look_for(0), opening=None, words=[])
    assert p.caption_source == "none" and p.warnings


def test_clip_is_capped_and_title_dropped_when_it_repeats_hook() -> None:
    long = brief(source_clip={"source_video_id": SV, "start_s": 0, "end_s": 200},
                 on_screen_text=["comb down the middle"])  # fmt: skip
    p = build_plan(long, look=look_for(0), opening=None, words=[], source_duration=150)
    assert p.clip_end == 90.0 and len(p.warnings) >= 2
    assert "title" not in [o.kind for o in p.overlays]
    with pytest.raises(ValueError):
        build_plan(brief(source_clip={"source_video_id": SV, "start_s": 3, "end_s": 3.5}), look=look_for(0),
                   opening=None, words=[])  # fmt: skip


def test_chunking_breaks_at_count_punctuation_and_pauses() -> None:
    ws = [("a", 0.0, 0.2), ("b.", 0.25, 0.4), ("c", 0.45, 0.6), ("d", 1.5, 1.7), ("e", 1.75, 1.9), ("f", 1.95, 2.1),  # noqa: E501
          ("g", 2.15, 2.3)]  # fmt: skip
    chunks = chunk_captions(ws, 3)
    assert [[w for w, _, _ in c] for c in chunks] == [["a", "b."], ["c"], ["d", "e", "f"], ["g"]]
    assert read_time("one two") == 2.2 and read_time(" ".join(["x"] * 40)) == 4.5


def test_opening_from_shot_label() -> None:
    assert opening_from_shots(brief()) == "result_first"
    assert opening_from_shots(brief(shots=[{"description": "Opening (face cam): x"}])) == "face_cam"
    assert opening_from_shots(brief(shots=[{"description": "Hello"}])) is None


def test_ass_layer() -> None:
    lk = look_for(0)
    p = build_plan(brief(hook_line="Use {this} \\ trick"), look=lk, opening="result_first", words=words())
    text = build_ass(p, lk)
    assert "PlayResX: 1080" in text and "PlayResY: 1920" in text
    assert "Use (this)" in text and "{this}" not in text
    assert text.count("\nStyle: ") == 5
    assert "\\c&H00E5FF&" in text  # spoken-word highlight
    assert escape("a\nb {c}") == "a b (c)"


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@needs_ffmpeg
@pytest.mark.parametrize("opening", ["result_first", "text_card", "motion_hook"])
def test_real_render(tmp_path: Any, opening: str) -> None:
    src = os.path.join(tmp_path, "landscape.mp4")
    run(["-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=8", "-f", "lavfi", "-i", "sine=f=330:d=8",
         "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src])  # fmt: skip
    master, p = ensure_master(src, str(tmp_path), preset="ultrafast")
    assert (p.width, p.height) == (1080, 1920)
    lk = look_for(2)
    plan = build_plan(brief(source_clip={"source_video_id": SV, "start_s": 1.0, "end_s": 7.0}), look=lk,
                      opening=opening, words=words(), source_duration=p.duration_s)  # fmt: skip
    work = os.path.join(tmp_path, "r")
    os.makedirs(work)
    out = render(master, p, plan, lk, work, preset="ultrafast")
    got = probe(out.video_path)
    assert (got.width, got.height) == (1080, 1920) and got.has_audio
    assert got.duration_s == pytest.approx(plan.duration, abs=0.2)
    assert os.path.getsize(out.cover_path) > 1000 and out.bytes > 10_000
