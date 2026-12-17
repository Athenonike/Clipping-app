"""Vetting score (unit) and the compute.vetting job (integration, MEDIA_DB_TESTS=1)."""

import base64
import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import psycopg

from media.config import Settings
from media.crypto import decrypt, encrypt
from media.social import Account, Tokens, encrypt_tokens, mock_posts, token_aad
from media.vetting import PostStat, score_account
from media.worker import drain

NOW = datetime(2026, 12, 17, tzinfo=UTC)


def _posts(views: list[int], er: float = 0.05, every_days: float = 3) -> list[PostStat]:
    return [
        PostStat(
            NOW - timedelta(days=i * every_days), v, int(v * er * 0.85), int(v * er * 0.1), int(v * er * 0.05)
        )
        for i, v in enumerate(views)
    ]


def test_tiers_follow_median_views() -> None:
    assert score_account(_posts([30_000] * 10), 100_000, NOW).tier == "a"
    assert score_account(_posts([5_000] * 10), 40_000, NOW).tier == "b"
    assert score_account(_posts([800] * 10), 4_000, NOW).tier == "c"
    low = score_account(_posts([100] * 10), 1_000, NOW)
    assert low.tier == "rejected" and "low_reach" in low.metrics["flags"]


def test_a_small_creator_who_gets_views_outranks_a_big_one_who_does_not() -> None:
    small = score_account(_posts([25_000] * 8), 5_000, NOW)
    big = score_account(_posts([2_000] * 8, er=0.002), 500_000, NOW)
    assert small.tier == "a"
    assert big.tier == "rejected"
    assert {"followers_without_views", "engagement_too_low"} <= set(big.metrics["bot_signals"])


def test_too_few_recent_posts_stays_unvetted() -> None:
    old = [PostStat(NOW - timedelta(days=200), 50_000, 2_000)]
    r = score_account(old + _posts([10_000, 10_000]), 10_000, NOW)
    assert r.tier == "unvetted"
    assert r.metrics["flags"] == ["too_few_posts"]


def test_bought_views_spike_raises_bot_risk() -> None:
    posts = _posts([2_000] * 9) + [PostStat(NOW - timedelta(days=1), 200_000, 20, 0, 0)]
    r = score_account(posts, 20_000, NOW)
    assert "view_spike_without_engagement" in r.metrics["bot_signals"]
    assert r.bot_risk >= 0.6
    assert r.tier == "rejected"


def test_low_engagement_drops_one_tier() -> None:
    r = score_account(_posts([30_000] * 10, er=0.008), 50_000, NOW)
    assert r.tier == "b"
    assert "low_engagement" in r.metrics["flags"]


def test_comment_bot_share_feeds_bot_risk() -> None:
    clean = score_account(_posts([5_000] * 10), 40_000, NOW)
    botty = score_account(_posts([5_000] * 10), 40_000, NOW, comment_bot_share=0.7)
    assert clean.bot_risk == 0
    assert botty.bot_risk >= 0.7 and botty.tier == "rejected"


def test_mock_accounts_are_deterministic_and_bot_handles_fail() -> None:
    real = Account("x", "tiktok", "mock_tiktok_maya", "maya", 50_000, None, None, None)
    bot = Account("y", "tiktok", "mock_tiktok_viewbot", "viewbot", 50_000, None, None, None)
    assert mock_posts(real, NOW) == mock_posts(real, NOW)
    assert score_account(*mock_posts(real, NOW), NOW).tier in ("a", "b")
    assert score_account(*mock_posts(bot, NOW), NOW).tier == "rejected"


def test_tokens_use_the_same_aad_as_the_web_app() -> None:
    key = base64.b64encode(os.urandom(32)).decode()
    acct = Account("x", "youtube", "UC123", "chan", None, None, None, None)
    access, refresh = encrypt_tokens(acct, Tokens("a-token", "r-token", None), key)
    assert decrypt(access, key) == "a-token"
    assert refresh is not None and decrypt(refresh, key, token_aad("youtube", "UC123")) == "r-token"
    assert encrypt("x", key, token_aad("youtube", "UC123"))[:2] == b"v1"


def _creator_with_account(conn: psycopg.Connection, handle: str) -> tuple[str, str]:
    user = conn.execute(
        "insert into auth.users (email, raw_user_meta_data) values (%s, %s) returning id",
        (f"{uuid.uuid4()}@test.local", json.dumps({"role": "creator"})),
    ).fetchone()
    assert user
    creator = conn.execute("select id, org_id from creators where user_id = %s", (user[0],)).fetchone()
    assert creator
    acct = conn.execute(
        """insert into social_accounts
             (org_id, creator_id, platform, platform_account_id, handle, follower_count)
           values (%s, %s, 'tiktok', %s, %s, 40000) returning id""",
        (creator[1], creator[0], f"mock_tiktok_{handle}_{uuid.uuid4().hex[:6]}", handle),
    ).fetchone()
    assert acct
    conn.commit()
    return str(creator[0]), str(acct[0])


def test_vetting_job_stores_result_and_sets_creator_tier(db_url: str) -> None:
    settings = Settings(database_url=db_url)
    with psycopg.connect(db_url) as conn:
        creator_id, good = _creator_with_account(conn, "maya")
        _, bad = _creator_with_account(conn, "clickbot")
        for acct in (good, bad):
            conn.execute(
                "select public.enqueue_job('compute.vetting', %s::jsonb)",
                (json.dumps({"social_account_id": acct}),),
            )
        conn.commit()
        drain(conn, settings, "pytest", ["compute.vetting"])

        row = conn.execute(
            "select tier, computed_by, metrics from account_vetting where social_account_id = %s", (good,)
        ).fetchone()
        assert row and row[0] in ("a", "b") and row[1] == "job" and row[2]["median_views"] > 0
        tier = conn.execute("select tier, vetted_at from creators where id = %s", (creator_id,)).fetchone()
        assert tier and tier[0] == row[0] and tier[1] is not None
        bad_row = conn.execute(
            "select tier, bot_risk from account_vetting where social_account_id = %s", (bad,)
        ).fetchone()
        assert bad_row and bad_row[0] == "rejected" and bad_row[1] >= 0.6

        # Disconnecting the only account sends the creator back to unvetted.
        conn.execute("update social_accounts set revoked_at = now() where id = %s", (good,))
        assert conn.execute("select public.refresh_creator_tier(%s)", (creator_id,)).fetchone() == (
            "unvetted",
        )
        conn.commit()
