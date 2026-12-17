"""ingest.video -> find.moments through the real queue, database and an S3 stand-in.

Needs MEDIA_DB_TESTS=1, a migrated DATABASE_URL and S3_ENDPOINT_URL (moto or MinIO), as in CI.
Whisper is replaced by the fixture transcript and embeddings use the offline hash embedder.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator

import psycopg
import pytest
from botocore.exceptions import ClientError

from media import storage
from media.config import Settings, get_settings
from media.handlers import ingest as ingest_mod
from media.worker import drain
from tests.fixtures.videos import APP_DEMO, SCREEN_RECORDING, Fixture, FixtureTranscriber

TYPES = ["ingest.video", "find.moments"]


@pytest.fixture
def env(db_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    if not os.environ.get("S3_ENDPOINT_URL"):
        pytest.skip("set S3_ENDPOINT_URL to an S3 stand-in (moto or MinIO)")
    monkeypatch.setenv("EMBEDDING_MODEL", "hash")
    monkeypatch.setenv("NORMALIZE_PRESET", "ultrafast")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    get_settings.cache_clear()
    s = get_settings()
    s.anthropic_api_key = None
    client = storage.client(s)
    try:
        client.head_bucket(Bucket=s.r2_bucket)
    except ClientError:
        # R2 and MinIO accept a plain create; moto wants the location to match the "auto" region.
        try:
            client.create_bucket(Bucket=s.r2_bucket)
        except ClientError:
            client.create_bucket(Bucket=s.r2_bucket, CreateBucketConfiguration={"LocationConstraint": "auto"})
    yield s
    get_settings.cache_clear()


def _setup_video(conn: psycopg.Connection, s: Settings, fx: Fixture, tmp: str) -> tuple[uuid.UUID, uuid.UUID]:
    org = conn.execute(
        "insert into orgs (kind, name) values ('brand', 'Ingest test') returning id"
    ).fetchone()
    assert org
    vid = uuid.uuid4()
    key = storage.R2Key.source(str(org[0]), str(vid), f"{fx.name}.mp4")
    storage.upload(fx.make(os.path.join(tmp, "src.mp4")), key, "video/mp4", s)
    conn.execute(
        "insert into source_videos (id, org_id, r2_key, original_filename, content_type, status)"
        " values (%s, %s, %s, %s, 'video/mp4', 'uploaded')",
        (vid, org[0], key, f"{fx.name}.mp4"),
    )
    conn.execute(
        "select enqueue_job('ingest.video', %s::jsonb, %s, now(), %s)",
        (json.dumps({"source_video_id": str(vid)}), org[0], f"ingest.video:{vid}"),
    )
    conn.commit()
    return org[0], vid


def _run(conn: psycopg.Connection, s: Settings, fx: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ingest_mod, "get_transcriber", lambda *a, **k: FixtureTranscriber(fx))
    drain(conn, s, "pytest-ingest", TYPES)


def test_upload_to_ready_with_moments(env: Settings, db_url: str, tmp_path: object,
                                      monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    with psycopg.connect(db_url) as conn, psycopg.connect(db_url, autocommit=True) as listener:
        listener.execute("listen moments_ready")
        org, vid = _setup_video(conn, env, APP_DEMO, str(tmp_path))
        _run(conn, env, APP_DEMO, monkeypatch)

        status, dur, w, h, norm_key, thumb, analysis, err = conn.execute(
            "select status::text, duration_s, width, height, normalized_r2_key, thumbnail_r2_key,"
            " analysis, error from source_videos where id = %s",
            (vid,),
        ).fetchone()  # type: ignore[misc]
        assert status == "ready", err
        assert float(dur) == pytest.approx(60, abs=0.6) and (w, h) == (1280, 720)
        assert norm_key.endswith("/normalized.mp4") and thumb in analysis["thumbnails"]
        assert analysis["moments"]["picked_by"] == ["rules"]
        head = storage.client(env).head_object(Bucket=env.r2_bucket, Key=norm_key)
        assert head["ContentType"] == "video/mp4" and head["ContentLength"] > 10_000

        text, words, model = conn.execute(
            "select text, words, model from transcripts where source_video_id = %s", (vid,)
        ).fetchone()  # type: ignore[misc]
        assert text.startswith("Hey, I'm Maya") and len(words) == len(APP_DEMO.words()) and model == "fixture"

        moments = conn.execute(
            "select id, start_s, end_s, rank, kind, picked_by, energy_score from moments"
            " where source_video_id = %s order by rank",
            (vid,),
        ).fetchall()
        assert len(moments) >= 5
        assert [m[3] for m in moments] == list(range(1, len(moments) + 1))
        assert all(3 <= float(m[2]) - float(m[1]) <= 20 for m in moments)
        emb = conn.execute(
            "select count(*), min(dims), min(model) from embeddings where subject_type = 'moment'"
            " and subject_id = any(%s)",
            ([m[0] for m in moments],),
        ).fetchone()
        assert emb == (len(moments), 384, "hash-bow-384")

        statuses = conn.execute(
            "select type, status::text from jobs where payload->>'source_video_id' = %s", (str(vid),)
        ).fetchall()
        assert sorted(statuses) == [("find.moments", "succeeded"), ("ingest.video", "succeeded")]

        events = [json.loads(n.payload) for n in listener.notifies(timeout=1, stop_after=1)]
        assert events and events[0]["source_video_id"] == str(vid) and events[0]["count"] == len(moments)

        # Re-running moment finding replaces moments (and their embeddings) rather than duplicating them.
        conn.execute(
            "select enqueue_job('find.moments', %s::jsonb, %s)",
            (json.dumps({"source_video_id": str(vid)}), org),
        )
        conn.commit()
        drain(conn, env, "pytest-ingest", ["find.moments"])
        n_moments = conn.execute("select count(*) from moments where source_video_id = %s", (vid,)).fetchone()
        n_emb = conn.execute(
            "select count(*) from embeddings e join moments m on m.id = e.subject_id"
            " where m.source_video_id = %s",
            (vid,),
        ).fetchone()
        assert n_moments == n_emb == (len(moments),)


def test_silent_vertical_video(env: Settings, db_url: str, tmp_path: object,
                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    with psycopg.connect(db_url) as conn:
        _, vid = _setup_video(conn, env, SCREEN_RECORDING, str(tmp_path))
        _run(conn, env, SCREEN_RECORDING, monkeypatch)
        status, analysis = conn.execute(
            "select status::text, analysis from source_videos where id = %s", (vid,)
        ).fetchone()  # type: ignore[misc]
        assert status == "ready" and analysis["has_speech"] is False
        assert len(analysis["shots"]) == 5
        n = conn.execute("select count(*) from moments where source_video_id = %s", (vid,)).fetchone()
        assert n and n[0] >= 3


def test_bad_file_fails_permanently(env: Settings, db_url: str, monkeypatch: pytest.MonkeyPatch,
                                    tmp_path: object) -> None:  # fmt: skip
    with psycopg.connect(db_url) as conn:
        org = conn.execute(
            "insert into orgs (kind, name) values ('brand', 'Bad file') returning id"
        ).fetchone()
        assert org
        vid = uuid.uuid4()
        key = storage.R2Key.source(str(org[0]), str(vid), "x.mp4")
        p = os.path.join(str(tmp_path), "x.mp4")
        with open(p, "wb") as f:
            f.write(b"\x00" * 4096)
        storage.upload(p, key, "video/mp4", env)
        conn.execute(
            "insert into source_videos (id, org_id, r2_key, status) values (%s, %s, %s, 'uploaded')",
            (vid, org[0], key),
        )
        jid = conn.execute(
            "select enqueue_job('ingest.video', %s::jsonb, %s)",
            (json.dumps({"source_video_id": str(vid)}), org[0]),
        ).fetchone()
        conn.commit()
        _run(conn, env, APP_DEMO, monkeypatch)
        status, err = conn.execute(
            "select status::text, error from source_videos where id = %s", (vid,)
        ).fetchone()  # type: ignore[misc]
        assert status == "failed" and "not a readable media file" in err
        assert jid
        job = conn.execute("select status::text, attempts from jobs where id = %s", (jid[0],)).fetchone()
        assert job == ("failed", 1)
