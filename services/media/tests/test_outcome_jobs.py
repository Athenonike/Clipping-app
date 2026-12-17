# ruff: noqa: E501 - long SQL seed statements
"""Outcome tracking end to end against the real queue and schema: sweep -> pull.metrics -> compute.outcome.

Needs a migrated database (pnpm db:test-reset) and MEDIA_DB_TESTS=1. Platform calls go to the fake client.
"""

import base64
import json
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from media import crypto
from media.config import Settings, get_settings
from media.outcomes import jobs
from media.outcomes.labels import HIT_LIFT
from media.outcomes.platforms import AuthExpired, Credentials, PostMetrics, RefreshedTokens
from media.outcomes.platforms.fake import FakeClient, fake_views_at
from media.outcomes.sweep import sweep
from media.worker import drain

KEY = base64.b64encode(b"k" * 32).decode()
TYPES = ["pull.metrics", "compute.outcome", "compute.baseline"]


@pytest.fixture
def env(db_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Settings]:
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", KEY)
    monkeypatch.delenv("OUTCOMES_FAKE_PLATFORMS", raising=False)
    get_settings.cache_clear()
    yield get_settings()
    get_settings.cache_clear()


def one(conn: psycopg.Connection, sql: str, *args: Any) -> Any:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return row[0]


def seed(
    conn: psycopg.Connection, platform: str = "tiktok", hours_ago: float = 73, token: str = "tok"
) -> dict:
    """Brand org with a campaign and brief; creator with a connected account; one published post."""
    brand_user = one(
        conn,
        "insert into auth.users (email, raw_user_meta_data) values (%s, %s) returning id",
        f"{uuid.uuid4()}@b.test",
        json.dumps({"role": "brand"}),
    )
    creator_user = one(
        conn, "insert into auth.users (email) values (%s) returning id", f"{uuid.uuid4()}@c.test"
    )
    org = one(conn, "select org_id from memberships where user_id = %s", brand_user)
    creator, corg = conn.execute(
        "select id, org_id from creators where user_id = %s", (creator_user,)
    ).fetchone()  # type: ignore[misc]
    brand = one(conn, "insert into brands (org_id, name) values (%s, 'Acme') returning id", org)
    camp = one(
        conn,
        "insert into campaigns (org_id, brand_id, name, status) values (%s, %s, 'L', 'active') returning id",
        org,
        brand,
    )
    sv = one(
        conn,
        "insert into source_videos (org_id, campaign_id, r2_key, status) values (%s, %s, %s, 'ready') returning id",
        org,
        camp,
        f"orgs/{org}/source/{uuid.uuid4()}/a.mp4",
    )
    m = one(
        conn,
        "insert into moments (org_id, source_video_id, start_s, end_s) values (%s, %s, 1, 8) returning id",
        org,
        sv,
    )
    h = one(
        conn,
        "insert into hooks (org_id, moment_id, text, hook_type) values (%s, %s, 'POV', 'pov') returning id",
        org,
        m,
    )
    v = one(
        conn,
        "insert into variants (org_id, campaign_id, moment_id, hook_id, format, length_s, status, selection_arm)"
        " values (%s, %s, %s, %s, 'green_screen', 20, 'selected', 'model') returning id",
        org,
        camp,
        m,
        h,
    )
    pred = one(
        conn,
        "insert into predictions (org_id, variant_id, model_version, predicted_lift, uncertainty)"
        " values (%s, %s, 'stageA-test', 0.4, 0.2) returning id",
        org,
        v,
    )
    brief = one(
        conn,
        "insert into briefs (org_id, campaign_id, variant_id, prediction_id, status, content, experiment_arm)"
        " values (%s, %s, %s, %s, 'open', '{}', 'model') returning id",
        org,
        camp,
        v,
        pred,
    )
    acct = one(
        conn,
        "insert into social_accounts (org_id, creator_id, platform, platform_account_id, access_token_enc,"
        " refresh_token_enc, token_expires_at) values (%s, %s, %s, %s, %s, %s, now() + interval '1 day') returning id",
        corg,
        creator,
        platform,
        f"acct-{uuid.uuid4().hex[:8]}",
        crypto.encrypt(token, KEY),
        crypto.encrypt("refresh", KEY),
    )
    asg = one(
        conn,
        "insert into assignments (org_id, campaign_id, brief_id, creator_id, social_account_id, status)"
        " values (%s, %s, %s, %s, %s, 'posted') returning id",
        org,
        camp,
        brief,
        creator,
        acct,
    )
    posted_at = datetime.now(UTC) - timedelta(hours=hours_ago)
    ppid = f"7{uuid.uuid4().int % 10**18:018d}"
    post = one(
        conn,
        "insert into posts (org_id, assignment_id, creator_id, social_account_id, platform, url, posted_at,"
        " publish_status) values (%s, %s, %s, %s, %s, %s, %s, 'published') returning id",
        org,
        asg,
        creator,
        acct,
        platform,
        f"https://www.tiktok.com/@me/video/{ppid}",
        posted_at,
    )
    conn.commit()
    return {"org": org, "post": post, "account": acct, "posted_at": posted_at, "ppid": ppid, "brief": brief}


def status_counts(conn: psycopg.Connection, post: uuid.UUID) -> dict[str, str]:
    rows = conn.execute(
        "select type || ':' || coalesce(payload->>'horizon', ''), status from jobs"
        " where payload->>'post_id' = %s",
        (str(post),),
    ).fetchall()
    return {k: s for k, s in rows}


def test_sweep_pulls_due_horizons_and_labels_the_post(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeClient("tiktok")
    monkeypatch.setattr(jobs, "clients", lambda platform, settings: fake)
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn)
        # The post URL resolves to a platform id through the fake client; publish time is what the post says.
        fake.published[
            fake.resolve_url(Credentials("", "", ""), f"https://www.tiktok.com/@me/video/{s['ppid']}")
        ] = s["posted_at"]

        res = sweep(conn, env)
        assert res.pull_metrics >= 3 and res.compute_baseline >= 1
        drain(conn, env, "pytest", TYPES)

        snaps = conn.execute(
            "select horizon::text, views, raw->>'hours_after_post' from metric_snapshots where post_id = %s order by 1",
            (s["post"],),
        ).fetchall()
        assert [h for h, _, _ in snaps] == ["1h", "24h", "72h"]
        assert all(v is not None for _, v, _ in snaps)
        assert one(conn, "select platform_post_id from posts where id = %s", s["post"]).startswith("fake-")

        # The 72h snapshot queued the label, which the same drain ran.
        out = conn.execute(
            "select views, lift_views, is_hit, baseline_id from post_outcomes where post_id = %s",
            (s["post"],),
        ).fetchone()
        assert out is not None
        views, lift, hit, baseline_id = out
        assert views == snaps[2][1]
        bl = conn.execute(
            "select window_posts, median_views_72h, details from creator_baselines where id = %s",
            (baseline_id,),
        ).fetchone()
        assert bl is not None
        assert bl[0] == 20 and bl[2]["purpose"] == "label" and bl[2]["post_id"] == str(s["post"])
        assert lift == pytest.approx(__import__("math").log((views + 1) / (bl[1] + 1)))
        assert hit == (lift > HIT_LIFT)

        label_row = conn.execute(
            "select brief_id, experiment_arm::text, predicted_lift, is_hit from post_outcome_labels where post_id = %s",
            (s["post"],),
        ).fetchone()
        assert label_row == (s["brief"], "model", 0.4, hit)

        # A second sweep finds nothing new for this post.
        sweep(conn, env)
        assert all(st == "succeeded" for st in status_counts(conn, s["post"]).values())


def test_only_due_horizons_are_pulled(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "clients", lambda platform, settings: FakeClient(platform))
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn, hours_ago=2)
        sweep(conn, env)
        assert set(status_counts(conn, s["post"])) == {"pull.metrics:1h"}


def test_expired_token_is_refreshed_and_saved(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    class Expiring(FakeClient):
        def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
            if creds.access_token == "old":
                raise AuthExpired("401")
            return super().fetch_post(creds, platform_post_id)

        def refresh(self, creds: Credentials) -> RefreshedTokens:
            assert creds.refresh_token == "refresh"
            return RefreshedTokens("new", "rotated", 86400)

    monkeypatch.setattr(jobs, "clients", lambda platform, settings: Expiring(platform))
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn, hours_ago=2, token="old")
        sweep(conn, env)
        drain(conn, env, "pytest", ["pull.metrics"])
        assert status_counts(conn, s["post"]) == {"pull.metrics:1h": "succeeded"}
        at, rt = conn.execute(
            "select access_token_enc, refresh_token_enc from social_accounts where id = %s", (s["account"],)
        ).fetchone()  # type: ignore[misc]
        assert crypto.decrypt(bytes(at), KEY) == "new" and crypto.decrypt(bytes(rt), KEY) == "rotated"


def test_failed_refresh_marks_account_and_stops_polling(
    env: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from media.outcomes.platforms import AuthRevoked

    class Revoked(FakeClient):
        def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
            raise AuthExpired("401")

        def refresh(self, creds: Credentials) -> RefreshedTokens:
            raise AuthRevoked("invalid_grant")

    monkeypatch.setattr(jobs, "clients", lambda platform, settings: Revoked(platform))
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn, hours_ago=2)
        sweep(conn, env)
        drain(conn, env, "pytest", ["pull.metrics"])
        assert status_counts(conn, s["post"]) == {"pull.metrics:1h": "failed"}
        assert one(conn, "select revoked_at is not null from social_accounts where id = %s", s["account"])
        sweep(conn, env)  # a disconnected account is not polled again
        assert status_counts(conn, s["post"]) == {"pull.metrics:1h": "failed"}


def test_72h_without_views_retries_instead_of_writing(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    class Lagging(FakeClient):
        def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
            return PostMetrics(views=None, likes=3)

    monkeypatch.setattr(jobs, "clients", lambda platform, settings: Lagging(platform))
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn, hours_ago=73)
        conn.execute(
            "select enqueue_job('pull.metrics', %s::jsonb)",
            (json.dumps({"post_id": str(s["post"]), "horizon": "72h"}),),
        )
        conn.commit()
        drain(conn, env, "pytest", ["pull.metrics"])
        assert (
            one(
                conn,
                "select count(*) from metric_snapshots where post_id = %s and horizon = '72h'",
                s["post"],
            )
            == 0
        )
        assert status_counts(conn, s["post"])["pull.metrics:72h"] == "queued"


def test_mock_accounts_get_fake_data_without_tokens(env: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_real_calls(platform: str, settings: Settings) -> FakeClient:
        raise AssertionError("a mock account must not reach a real platform client")

    monkeypatch.setattr(jobs, "clients", no_real_calls)
    with psycopg.connect(env.database_url) as conn:
        s = seed(conn, hours_ago=2)
        conn.execute(
            "update social_accounts set platform_account_id = %s, access_token_enc = null where id = %s",
            (f"mock_{uuid.uuid4().hex[:8]}", s["account"]),
        )
        conn.commit()
        conn.execute(
            "select enqueue_job('pull.metrics', %s::jsonb)",
            (json.dumps({"post_id": str(s["post"]), "horizon": "1h"}),),
        )
        conn.commit()
        drain(conn, env, "pytest", ["pull.metrics"])
        assert status_counts(conn, s["post"]) == {"pull.metrics:1h": "succeeded"}


def test_fake_views_grow_with_age() -> None:
    assert fake_views_at("x", 1) < fake_views_at("x", 24) < fake_views_at("x", 72)


@pytest.fixture(autouse=True)
def _no_real_env_leak() -> None:
    assert os.environ.get("OUTCOMES_FAKE_PLATFORMS") in (None, "", "0")
