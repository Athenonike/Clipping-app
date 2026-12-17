"""Ingest on the three sample videos (tests/fixtures/videos.py), without database or storage."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from media.analysis import ffmpeg, signals
from media.analysis.ffmpeg import MediaError
from media.handlers.ingest import IngestResult, analyze_file
from media.handlers.moments import find_moments
from tests.fixtures.videos import ALL, APP_DEMO, PODCAST, SCREEN_RECORDING, Fixture, FixtureTranscriber


@pytest.fixture(scope="module")
def ingested(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, IngestResult]]:
    out: dict[str, IngestResult] = {}
    for fx in ALL:
        d = tmp_path_factory.mktemp(fx.name)
        src = fx.make(str(d / "source.mp4"))
        out[fx.name] = analyze_file(src, str(d), FixtureTranscriber(fx), preset="ultrafast")
    yield out


@pytest.mark.parametrize("fx", ALL, ids=lambda f: f.name)
def test_normalized_to_vertical_master(ingested: dict[str, IngestResult], fx: Fixture) -> None:
    r = ingested[fx.name]
    p = ffmpeg.probe(r.normalized_path)
    assert (p.width, p.height) == (1080, 1920)
    assert p.video_codec == "h264"
    assert p.fps <= 30.0 + 1e-6
    assert abs(p.duration_s - fx.duration) < 0.6
    assert p.has_audio == bool(fx.script)
    assert len(r.thumbnail_paths) == 3 and all(os.path.getsize(t) > 1000 for t in r.thumbnail_paths)


@pytest.mark.parametrize("fx", ALL, ids=lambda f: f.name)
def test_shots_found_at_the_real_cuts(ingested: dict[str, IngestResult], fx: Fixture) -> None:
    cuts = ingested[fx.name].cuts
    assert len(cuts) == len(fx.cuts)
    assert all(abs(a - b) <= 0.2 for a, b in zip(cuts, fx.cuts, strict=True))


def test_per_second_signals(ingested: dict[str, IngestResult]) -> None:
    demo = ingested[APP_DEMO.name]
    assert len(demo.loudness_db) == len(demo.motion) == 60
    # Loud while a sentence is spoken, quiet in the long gap at the end of the script.
    last_word = APP_DEMO.words()[-1].e
    assert max(demo.loudness_db[: int(last_word)]) > -25
    assert max(demo.loudness_db[int(last_word) + 2 :]) < -30
    silent = ingested[SCREEN_RECORDING.name]
    assert set(silent.loudness_db) == {signals.SILENCE_DB}
    assert not silent.transcript.words


def test_analysis_json_shape(ingested: dict[str, IngestResult]) -> None:
    a = ingested[PODCAST.name].analysis_json(["k0", "k1", "k2"])
    assert a["version"] == 1 and a["has_speech"] is True
    assert a["shots"] == [[0.0, 40.0]]
    assert a["probe"]["fps"] == 60.0 and a["probe"]["width"] == 720
    assert set(a) >= {"probe", "shots", "cuts", "loudness_db", "motion", "thumbnails", "timings"}


@pytest.mark.parametrize("fx", ALL, ids=lambda f: f.name)
def test_rules_moments_on_samples(ingested: dict[str, IngestResult], fx: Fixture) -> None:
    r = ingested[fx.name]
    ms = find_moments(r.transcript, r.analysis_json([]), r.probe.duration_s, 10)
    assert len(ms) >= 3
    for m in ms:
        assert 3.0 <= m.duration <= 20.0
        assert 0 <= m.start_s < m.end_s <= fx.duration
        assert 0.0 <= m.energy <= 1.0
    ordered = sorted(ms, key=lambda m: m.start_s)
    assert all(
        a.end_s - b.start_s <= 0.25 * min(a.duration, b.duration)
        for a, b in zip(ordered, ordered[1:], strict=False)
    )
    if fx.script:
        # Speech moments start at a word (or a cut just before one) and never cut a word in half.
        words = fx.words()
        for m in ms:
            assert not any(w.s < m.start_s < w.e or w.s < m.end_s < w.e for w in words), m


def test_rejects_non_video(tmp_path: object) -> None:
    p = os.path.join(str(tmp_path), "notes.mp4")
    with open(p, "w") as f:
        f.write("not a video")
    with pytest.raises(MediaError):
        analyze_file(p, str(tmp_path), FixtureTranscriber(APP_DEMO))


def test_rejects_too_long(tmp_path: object) -> None:
    src = SCREEN_RECORDING.make(os.path.join(str(tmp_path), "s.mp4"))
    with pytest.raises(MediaError, match="limit"):
        analyze_file(src, str(tmp_path), FixtureTranscriber(SCREEN_RECORDING), max_seconds=10)
