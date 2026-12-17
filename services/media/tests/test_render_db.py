"""render.brief against a migrated database (MEDIA_DB_TESTS=1). R2 is replaced by a local folder.

Seeds a source video with a real 1080x1920 master, a transcript and a two-brief batch, then runs the job
handler: renders row lifecycle, looks per batch position, creator to-dos, idempotence, missing master.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from typing import Any

import psycopg
import pytest

from media import storage
from media.analysis.ffmpeg import run
from media.handlers import JobContext, PermanentError, get_handler
from media.render.looks import look_for

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def bucket(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> str:
    root = os.path.join(tmp_path, "bucket")

    def upload(path: str, key: str, content_type: str, settings: Any = None) -> None:
        os.makedirs(os.path.dirname(os.path.join(root, key)), exist_ok=True)
        shutil.copy(path, os.path.join(root, key))

    def download(key: str, path: str, settings: Any = None) -> None:
        shutil.copy(os.path.join(root, key), path)

    monkeypatch.setattr(storage, "upload", upload)
    monkeypatch.setattr(storage, "download", download)
    monkeypatch.setenv("RENDER_PRESET", "ultrafast")
    from media.config import get_settings

    get_settings.cache_clear()
    return root


def _seed(conn: psycopg.Connection, tmp: str, *, master: bool = True) -> tuple[str, list[str]]:
    o = conn.execute("insert into orgs (kind, name) values ('brand', 'Render test') returning id").fetchone()[
        0
    ]  # type: ignore[index]
    brand = conn.execute(
        "insert into brands (org_id, name) values (%s, 'Brand') returning id", (o,)
    ).fetchone()[0]  # type: ignore[index]
    camp = conn.execute(
        "insert into campaigns (org_id, brand_id, name) values (%s, %s, 'C') returning id", (o, brand)
    ).fetchone()[0]  # type: ignore[index]
    sv = uuid.uuid4()
    norm_key = None
    if master:
        path = os.path.join(tmp, "master.mp4")
        run(["-y", "-f", "lavfi", "-i", "testsrc2=s=1080x1920:r=30:d=8", "-f", "lavfi", "-i", "sine=d=8",
             "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", path])  # fmt: skip
        norm_key = storage.R2Key.normalized(str(o), str(sv))
        storage.upload(path, norm_key, "video/mp4")
    conn.execute(
        "insert into source_videos (id, org_id, campaign_id, r2_key, status, duration_s, normalized_r2_key)"
        " values (%s, %s, %s, %s, 'ready', 8, %s)",
        (sv, o, camp, f"orgs/{o}/source/{sv}/src.mp4", norm_key),
    )
    words = [{"w": f"word{i}", "s": i * 0.4, "e": i * 0.4 + 0.3} for i in range(20)]
    conn.execute(
        "insert into transcripts (org_id, source_video_id, text, words, model) values (%s, %s, 'x', %s, 'fixture')",  # noqa: E501
        (o, sv, json.dumps(words)),
    )
    m = conn.execute(
        "insert into moments (org_id, source_video_id, start_s, end_s) values (%s, %s, 1, 7) returning id",
        (o, sv),
    ).fetchone()[0]  # type: ignore[index]
    batch = conn.execute(
        "insert into generation_batches (org_id, campaign_id, source_video_id) values (%s, %s, %s) returning id",  # noqa: E501
        (o, camp, sv),
    ).fetchone()[0]  # type: ignore[index]
    briefs = []
    for rank, (fmt, opening) in enumerate([("clip_edit", "result_first"), ("green_screen", "face_cam")]):
        h = conn.execute(
            "insert into hooks (org_id, moment_id, batch_id, text, hook_type) values (%s, %s, %s, 'Hook', 'problem')"  # noqa: E501
            " returning id",
            (o, m, batch),
        ).fetchone()[0]  # type: ignore[index]
        v = conn.execute(
            "insert into variants (org_id, campaign_id, batch_id, moment_id, hook_id, format, length_s, opening,"  # noqa: E501
            " status, selection_rank) values (%s, %s, %s, %s, %s, %s, 12, %s, 'selected', %s) returning id",
            (o, camp, batch, m, h, fmt, opening, rank),
        ).fetchone()[0]  # type: ignore[index]
        content = {
            "hook_line": f"Hook number {rank}", "hook_type": "problem", "format": fmt,
            "shots": [{"description": "x"}], "source_clip": {"source_video_id": str(sv), "start_s": 1, "end_s": 7},  # noqa: E501
            "on_screen_text": ["Title"], "caption": "c #ad", "cta": "Use code {promo_code}",
            "disclosure": "Paid partnership.", "target_length_s": 12,
        }  # fmt: skip
        b = conn.execute(
            "insert into briefs (org_id, campaign_id, variant_id, content) values (%s, %s, %s, %s) returning id",  # noqa: E501
            (o, camp, v, json.dumps(content)),
        ).fetchone()[0]  # type: ignore[index]
        briefs.append(str(b))
    conn.commit()
    return str(o), briefs


def _ctx(conn: psycopg.Connection) -> JobContext:
    return JobContext(uuid.uuid4(), None, 1, "test", conn, lambda: True)


def test_render_brief_job(db_url: str, bucket: str, tmp_path: Any) -> None:
    h = get_handler("render.brief")
    assert h is not None
    with psycopg.connect(db_url) as conn:
        org, (b0, b1) = _seed(conn, str(tmp_path))
        from clipping_contracts.models import RenderBriefPayload

        r0 = h(RenderBriefPayload(brief_id=b0), _ctx(conn))
        conn.commit()
        r1 = h(RenderBriefPayload(brief_id=b1), _ctx(conn))
        conn.commit()
        assert isinstance(r0, dict) and isinstance(r1, dict)
        assert r0["look"] == look_for(0).name and r1["look"] == look_for(1).name
        rows = conn.execute(
            "select brief_id::text, status::text, ready_to_post, creator_todo, video_r2_key, plan, duration_s"
            " from renders where org_id = %s order by created_at",
            (org,),
        ).fetchall()
        by = {r[0]: r for r in rows}
        assert by[b0][1] == "ready" and by[b0][2] is True
        assert by[b1][1] == "ready" and by[b1][2] is False
        assert {t["kind"] for t in by[b1][3]} >= {"film_first_shot", "film_format", "tracking"}
        assert by[b0][4] == f"orgs/{org}/renders/{b0}/video.mp4"
        assert os.path.getsize(os.path.join(bucket, by[b0][4])) > 10_000
        assert by[b0][5]["opening_rendered"] == "result_first" and by[b0][5]["word_timings"] == "real"
        assert float(by[b0][6]) == pytest.approx(7.5, abs=0.2)

        again = h(RenderBriefPayload(brief_id=b0), _ctx(conn))
        assert again == {"brief_id": b0, "already_done": True}
        forced = h(RenderBriefPayload(brief_id=b0, look="editorial", force=True), _ctx(conn))
        conn.commit()
        assert isinstance(forced, dict) and forced["look"] == "editorial"
        assert conn.execute("select count(*) from renders where brief_id = %s", (b0,)).fetchone()[0] == 1  # type: ignore[index]


def test_missing_master_is_permanent(db_url: str, bucket: str, tmp_path: Any) -> None:
    h = get_handler("render.brief")
    assert h is not None
    from clipping_contracts.models import RenderBriefPayload

    with psycopg.connect(db_url) as conn:
        _, (b0, _b1) = _seed(conn, str(tmp_path), master=False)
        with pytest.raises(PermanentError, match="normalized master"):
            h(RenderBriefPayload(brief_id=b0), _ctx(conn))
        with pytest.raises(PermanentError, match="not found"):
            h(RenderBriefPayload(brief_id=str(uuid.uuid4())), _ctx(conn))
