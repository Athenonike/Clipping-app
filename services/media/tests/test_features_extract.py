"""extract() on a real (synthetic) video with FFmpeg, fake models, and the extract.features job end to end."""

import json
import shutil
import subprocess
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import psycopg
import pytest

from media.config import Settings
from media.features import Extractor, KnownTranscript, SubjectInput, Word
from media.features.analysis_adapter import Toolkit
from media.features.config import FeatureSettings
from media.features.labels import RulesLabeler
from media.features.models import Analyzers, FaceResult
from media.handlers import features as features_handler
from media.worker import drain

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture(scope="session")
def video(tmp_path_factory: pytest.TempPathFactory) -> str:
    """6 s portrait clip: 3 s red, then 3 s test pattern (one cut at 3 s), 440 Hz tone throughout."""
    p = tmp_path_factory.mktemp("vid") / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=360x640:d=3:r=25",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=360x640:d=3:r=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=6",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(p),
        ],
        check=True,
    )
    return str(p)


class FakeFaces:
    name = "fake-faces"

    def detect(self, frame: np.ndarray) -> FaceResult:
        # "Face" whenever the frame is not the solid red intro.
        red = frame[..., 0].mean() > 200 and frame[..., 1].mean() < 50
        return FaceResult(count=0 if red else 1, largest_area=0.0 if red else 0.2)


class FakeOCR:
    name = "fake-ocr"

    def read(self, frame: np.ndarray) -> str:
        return "3 apps you need" if frame[..., 0].mean() > 200 else ""


class FakeImages:
    model, dims = "fake-siglip", 4

    def embed(self, frames: list[np.ndarray]) -> list[list[float]]:
        return [[float(f[..., c].mean()) / 255 for c in range(3)] + [1.0] for f in frames]


class FakeAudio:
    model, dims = "fake-clap", 3

    def embed(self, audio: np.ndarray) -> list[float]:
        return [float(audio.mean()), float(audio.std()), 1.0]


class FakeText:
    model, dims = "hash-test", 2

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(len(t)), 1.0] for t in texts]


def _extractor(with_models: bool = True) -> Extractor:
    tk = Toolkit()
    if with_models:
        from media.features.analysis_adapter import TextEmbedder

        tk.text_embedder = lambda: TextEmbedder("hash-test", 2, FakeText())  # type: ignore[method-assign]
        an = Analyzers(
            FakeFaces(), FakeOCR(), FakeImages(), FakeAudio(), None, {"tempo": "unavailable: disabled"}
        )
    else:
        an = Analyzers(None, None, None, None, None, {})
    return Extractor(FeatureSettings(), tk, an, RulesLabeler())


def _transcript() -> KnownTranscript:
    text = "Three apps you need. First one saves you an hour a day."
    words = [Word(w, 0.2 + i * 0.4, 0.5 + i * 0.4) for i, w in enumerate(text.split())]
    return KnownTranscript(text=text, words=words, language="en", model="faster-whisper/small")


def test_extract_real_video_with_fake_models(video: str) -> None:
    si = SubjectInput(
        "source_video",
        str(uuid.uuid4()),
        None,
        video_path=video,
        transcript=_transcript(),
        caption="3 apps I use daily #apps link in bio",
    )
    row = _extractor().run(si)
    s = row.signals
    assert s.visual.width == 360 and s.visual.height == 640 and s.visual.aspect_ratio == pytest.approx(0.5625)
    assert s.visual.duration_s == pytest.approx(6.0, abs=0.1)
    assert s.visual.keyframe_times[:4] == [0.0, 1.0, 2.0, 3.0] and len(s.visual.keyframe_times) == 8
    assert 0.2 < (s.visual.brightness_mean or 0) < 0.8
    # Fake faces appear after the red intro: first keyframe after 3 s.
    assert s.hook.time_to_first_face_s is not None and s.hook.time_to_first_face_s >= 3.0
    assert s.hook.onscreen_text_3s == "3 apps you need"
    assert s.hook.spoken_first_line == "Three apps you need."
    assert row.hook_type == "list" and s.hook.hook_type_source == "rules"
    assert s.audio.loudness_first_1s_db is not None and s.audio.loudness_first_1s_db > -30
    assert s.audio.speech_share is not None and 0 < s.audio.speech_share <= 1
    assert s.caption.cta_type == "link"
    assert s.pacing.loop_ending is False
    kinds = sorted(e.kind for e in row.embeddings)
    assert kinds.count("keyframe") == 8 and {"video", "audio", "transcript", "caption", "hook"} <= set(kinds)
    assert [e.index for e in row.embeddings if e.kind == "keyframe"] == list(range(8))
    assert s.provenance.components["transcript"].startswith("reused")
    assert s.provenance.cost_usd["llm"] == 0.0 and 0 < s.provenance.cost_usd["total"] < 0.005
    json.dumps(s.model_dump(mode="json"))  # serializable for the jsonb column


def test_extract_without_optional_models_records_why(video: str) -> None:
    row = _extractor(with_models=False).run(
        SubjectInput("submission", str(uuid.uuid4()), None, video_path=video)
    )
    comp = row.signals.provenance.components
    assert row.signals.visual.face_present_share is None
    assert row.embeddings == [] or all(e.kind != "keyframe" for e in row.embeddings)
    # media.analysis is not on this branch yet, so the transcript and pacing say why they are empty.
    if Toolkit().missing():
        assert comp["transcript"].startswith("unavailable")
        assert "media.analysis" in comp


def test_metadata_only_public_video() -> None:
    posted = datetime(2026, 12, 1, 18, 30, tzinfo=UTC)
    si = SubjectInput(
        "public_video",
        str(uuid.uuid4()),
        None,
        caption="POV: your landlord texts at 2am #renting",
        platform="youtube",
        posted_at=posted,
        previous_post_at=posted - timedelta(days=2),
        followers=12000,
        timezone="America/New_York",
    )
    row = _extractor(with_models=False).run(si)
    s = row.signals
    assert s.provenance.subject_has_video is False
    assert row.hook_type == "pov"
    assert (
        s.posting.hour_local == 13 and s.posting.weekday_local == 1 and s.posting.days_since_last_post == 2.0
    )
    assert s.account.followers == 12000


# --- job end to end (needs MEDIA_DB_TESTS=1 and a migrated database) ----------------------------------------
def test_extract_features_job(db_url: str, video: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(features_handler, "_extractor", _extractor())
    monkeypatch.setattr(features_handler, "download", lambda key, path: shutil.copy(video, path))
    settings = Settings(database_url=db_url)
    with psycopg.connect(db_url) as conn:
        org = conn.execute(
            "insert into orgs (kind, name) values ('brand', 'Features test') returning id"
        ).fetchone()
        assert org
        analysis = {
            "version": 1,
            "probe": {"duration_s": 6.0, "width": 360, "height": 640, "has_audio": True},
            "cuts": [3.0],
            "shots": [[0, 3.0], [3.0, 6.0]],
            "loudness_db": [-12.0] * 6,
            "motion": [0.0, 0.0, 0.0, 0.4, 0.1, 0.1],
        }
        sv = conn.execute(
            "insert into source_videos (org_id, r2_key, status, analysis)"
            " values (%s, %s, 'ready', %s) returning id",
            (org[0], f"orgs/{org[0]}/source/x/clip.mp4", json.dumps(analysis)),
        ).fetchone()
        assert sv
        t = _transcript()
        conn.execute(
            "insert into transcripts (org_id, source_video_id, language, text, words, model)"
            " values (%s, %s, 'en', %s, %s, %s)",
            (org[0], sv[0], t.text, json.dumps([w.__dict__ for w in t.words]), t.model),
        )
        conn.commit()
        payload = {"subject_type": "source_video", "subject_id": str(sv[0])}
        for _ in range(2):  # second run replaces, not duplicates
            job = conn.execute(
                "select public.enqueue_job('extract.features', %s::jsonb, %s)", (json.dumps(payload), org[0])
            ).fetchone()
            conn.commit()
            assert job
            drain(conn, settings, "pytest", ["extract.features"])
            status, result, err = conn.execute(
                "select status, result, last_error from jobs where id = %s", (job[0],)
            ).fetchone()  # type: ignore[misc]
            assert status == "succeeded", err
        assert result["hook_type"] == "list" and result["embeddings"] == 12

        vf = conn.execute(
            "select org_id, hook_type::text, structure, signals from video_features where subject_id = %s",
            (sv[0],),
        ).fetchall()
        assert len(vf) == 1 and vf[0][0] == org[0] and vf[0][1] == "list"
        sig = vf[0][3]
        assert sig["pacing"]["cut_count"] == 1 and sig["hook"]["time_to_first_cut_s"] == 3.0
        assert sig["visual"]["motion_first_3s"] == 0.0
        emb = conn.execute(
            "select kind, position, dims from embeddings where subject_id = %s order by kind, position",
            (sv[0],),
        ).fetchall()
        assert len(emb) == 12  # no caption on a source video
        assert [p for k, p, _ in emb if k == "keyframe"] == list(range(8))


def test_extract_features_job_unknown_subject_fails_permanently(db_url: str) -> None:
    settings = Settings(database_url=db_url)
    with psycopg.connect(db_url) as conn:
        payload = {"subject_type": "post", "subject_id": str(uuid.uuid4())}
        job = conn.execute(
            "select public.enqueue_job('extract.features', %s::jsonb)", (json.dumps(payload),)
        ).fetchone()
        conn.commit()
        assert job
        drain(conn, settings, "pytest", ["extract.features"])
        status, attempts = conn.execute(
            "select status, attempts from jobs where id = %s", (job[0],)
        ).fetchone()  # type: ignore[misc]
        assert status == "failed" and attempts == 1


def test_fixture_is_a_real_file(video: str) -> None:
    assert Path(video).stat().st_size > 1000


def test_scraped_public_reel_is_fetched_analysed_and_not_kept(
    db_url: str, video: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Reel collected through the Apify scraper carries its CDN link: the job fetches the file into a temp
    dir, analyses the video itself, then drops the link. A dead link falls back to metadata only, and links to
    any other host are never fetched."""
    fetched: list[str] = []

    def fetch(url: str, path: str) -> None:
        fetched.append(url)
        if "dead" in url:
            raise OSError("gone")
        shutil.copy(video, path)

    monkeypatch.setattr(features_handler, "_extractor", _extractor())
    monkeypatch.setattr(features_handler, "fetch_url", fetch)
    settings = Settings(database_url=db_url)
    urls = {
        "ok": "https://scontent-lax3-1.cdninstagram.com/o1/v/t16/f2/m86/clip.mp4?sig=1",
        "dead": "https://scontent.cdninstagram.com/dead.mp4",
        "evil": "https://example.com/clip.mp4",
    }
    with psycopg.connect(db_url) as conn:
        ids = {}
        for k, u in urls.items():
            row = conn.execute(
                "insert into public_videos (platform, platform_video_id, caption, stats, source)"
                " values ('instagram', %s, 'POV: you finally plan your week', %s, 'apify_ig_profile')"
                " returning id",
                (f"T{uuid.uuid4().hex[:8]}", json.dumps({"views": 10, "video_url": u})),
            ).fetchone()
            assert row
            ids[k] = row[0]
            conn.execute(
                "select public.enqueue_job('extract.features', %s::jsonb)",
                (json.dumps({"subject_type": "public_video", "subject_id": str(row[0])}),),
            )
        conn.commit()
        drain(conn, settings, "pytest", ["extract.features"])
        assert sorted(fetched) == sorted([urls["ok"], urls["dead"]])
        for k, pid in ids.items():
            has_video, dur, stats = conn.execute(
                "select (vf.signals->'provenance'->>'subject_has_video')::boolean,"
                " (vf.signals->'visual'->>'duration_s')::float, pv.stats from video_features vf"
                " join public_videos pv on pv.id = vf.subject_id where vf.subject_id = %s",
                (pid,),
            ).fetchone()  # type: ignore[misc]
            assert has_video is (k == "ok")
            if k == "ok":
                assert dur == pytest.approx(6.0, abs=0.1)
            assert ("video_url" in stats) is (k == "evil")  # used links are dropped; the bad one was ignored
