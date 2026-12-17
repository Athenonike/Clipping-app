"""Apify Instagram Scraper route for the pattern library: client safety (token, caps, off switch), parsing,
and collection end to end on the fake world (DB part needs MEDIA_DB_TESTS=1)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest

from media import corpus
from media.corpus.apify import ApifyInstagramClient, parse_reel
from media.corpus.collect_apify import collect_instagram_scraper, import_items, mostly_latin
from media.corpus.config import CorpusSettings
from media.corpus.fake import FakeWorld
from media.corpus.niches import NICHES
from media.corpus.quota import Ledger, QuotaExhausted
from media.corpus.sweep import sweep


class StubLedger:
    def __init__(self, used: int = 0, room: int | None = None) -> None:
        self.used, self.room, self.rows = used, room, []

    def apify_results_this_month(self) -> int:
        return self.used

    def apify_run_room(self) -> int | None:
        return self.room

    def record_apify(self, op: str, key: str | None, results: int) -> None:
        self.rows.append((op, key, results))
        self.used += results


def test_token_goes_in_a_header_and_every_run_is_capped() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[{"id": "1", "shortCode": "A", "type": "Video", "videoPlayCount": 5}])

    led = StubLedger(used=2990)
    c = ApifyInstagramClient(
        "apify_api_secret",
        led,
        max_usd_per_run=0.4,
        monthly_results=3000,
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    out = c.hashtag_reels("studytips", 30)
    req = seen[0]
    assert (
        "apify_api_secret" not in str(req.url) and req.headers["authorization"] == "Bearer apify_api_secret"
    )
    assert req.url.path == "/v2/acts/apify~instagram-scraper/run-sync-get-dataset-items"
    assert req.url.params["maxTotalChargeUsd"] == "0.4"
    assert req.url.params["maxItems"] == "10"  # only 10 results left this month
    assert json.loads(req.content)["directUrls"] == ["https://www.instagram.com/explore/tags/studytips/"]
    assert [r.short_code for r in out] == ["A"] and led.rows == [("apify:hashtag_reels", "studytips", 1)]
    led.used = 3000
    with pytest.raises(QuotaExhausted):
        c.profile_reels("someone", 24, 180)  # refused before any request
    assert len(seen) == 1
    with pytest.raises(QuotaExhausted):
        ApifyInstagramClient(
            "t", StubLedger(room=0), http=httpx.Client(transport=httpx.MockTransport(handler))
        ).profiles(["a"])


def test_parse_reel_handles_missing_and_hidden_counts() -> None:
    r = parse_reel(
        {
            "id": "9",
            "shortCode": "Dx",
            "productType": "clips",
            "likesCount": -1,
            "igPlayCount": 120,
            "timestamp": "2026-12-14T22:20:46.000Z",
            "videoDuration": 9.7,
            "ownerUsername": "a",
            "ownerId": 77,
        }
    )
    assert r is not None and r.is_video and r.views == 120 and r.likes is None and r.owner_id == "77"
    assert r.timestamp == datetime(2026, 12, 14, 22, 20, 46, tzinfo=UTC) and r.duration_s == 9.7
    assert r.url == "https://www.instagram.com/reel/Dx/"
    carousel = parse_reel({"id": "1", "type": "Sidecar", "productType": "carousel_container"})
    assert carousel is not None and not carousel.is_video
    assert parse_reel({"error": "not_found"}) is None


def test_latin_filter() -> None:
    assert mostly_latin("3 apps every student needs 📚 #studytips")
    assert mostly_latin("Dica de amiga pra decorar as cefalosporinas")
    assert not mostly_latin("اسم التطبيق Knowuntiy ‼️🤩#تعليم #studywithme #studying #study #دراسة")
    assert mostly_latin(None) and mostly_latin("🔥🔥")


def test_off_switch_and_separate_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    led = StubLedger()
    s = CorpusSettings(_env_file=None, instagram_user_id="1", instagram_access_token="meta-token")
    with pytest.raises(corpus.NotConfigured, match="switched off"):
        corpus.scraper_client(s, led)  # type: ignore[arg-type]
    on = CorpusSettings(_env_file=None, corpus_ig_scraper_enabled=True, instagram_access_token="meta-token")
    with pytest.raises(corpus.NotConfigured, match="APIFY_TOKEN"):
        corpus.scraper_client(on, led)  # type: ignore[arg-type]  # Meta credentials are never a fallback
    monkeypatch.setenv("APIFY_TOKEN", "apify-token")
    monkeypatch.setenv("CORPUS_IG_SCRAPER_ENABLED", "1")
    c = corpus.scraper_client(CorpusSettings(_env_file=None), led)  # type: ignore[arg-type]
    assert c._token == "apify-token"


# --- database ---


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db_url) as c:
        c.execute(
            "truncate public.public_video_patterns, public.patterns, public.pattern_builds,"
            " public.corpus_api_calls, public.public_videos, public.jobs cascade"
        )
        c.commit()
        yield c


@pytest.fixture
def ledger_conn(db_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db_url, autocommit=True) as c:
        yield c


def test_collect_through_the_scraper(conn: psycopg.Connection, ledger_conn: psycopg.Connection) -> None:
    s = CorpusSettings(_env_file=None, corpus_ig_scraper_enabled=True, corpus_apify_accounts_per_niche=5)
    led = Ledger(ledger_conn, s.corpus_youtube_daily_units, s.corpus_ig_hashtags_per_week, None)
    client = ApifyInstagramClient("t", led, http=FakeWorld().client())
    res = collect_instagram_scraper(conn, client, s, [NICHES["productivity"]])
    conn.commit()
    assert res.stopped is None and res.hashtags and 1 <= res.accounts_labelled <= 5
    rows = conn.execute(
        "select account_handle, source, stats->>'ratio_metric', is_viral, niche, platform_video_id,"
        " account_platform_id, raw_expires_at > now() + interval '170 days' from public_videos"
    ).fetchall()
    assert rows and {r[1] for r in rows} == {"apify_ig_profile"} and {r[4] for r in rows} == {"productivity"}
    assert all(not h.endswith(("5", "7")) for h, *_ in rows)  # Arabic-caption and private accounts skipped
    assert {r[2] for r in rows if r[2]} == {"views"} and any(r[3] for r in rows)
    assert all(r[5].startswith("C") and r[6].startswith("igpk:") and r[7] for r in rows)
    ops = dict(ledger_conn.execute("select op, sum(units) from corpus_api_calls group by op").fetchall())
    assert set(ops) == {"apify:hashtag_reels", "apify:profile_details", "apify:profile_reels"}
    assert led.hashtags_this_week() == set()  # never counts against Meta's hashtag limit
    assert led.apify_results_this_month() == sum(ops.values()) == client.results
    jobs = conn.execute("select count(*) from jobs where type = 'extract.features'").fetchone()
    assert jobs == (len(rows),)

    # A second run inside the recheck window reads no account again.
    again = collect_instagram_scraper(conn, client, s, [NICHES["productivity"]])
    assert again.accounts_labelled == 0 or not (
        {r[0] for r in rows}
        & set(
            conn.execute(
                "select account_handle from public_videos where refreshed_at > now() - interval '1 second'"
            ).fetchall()
        )
    )

    # A run cap in results stops cleanly.
    capped = Ledger(ledger_conn, 1, 30, 40)
    res2 = collect_instagram_scraper(
        conn, ApifyInstagramClient("t", capped, http=FakeWorld().client()), s, [NICHES["fitness"]]
    )
    assert res2.stopped and capped.spent <= 40


def test_import_items_matches_collect(conn: psycopg.Connection) -> None:
    w = FakeWorld()
    reels = [w._apify_reel("imp_user", k) for k in range(20)]
    profiles = [{"id": reels[0]["ownerId"], "username": "imp_user", "followersCount": 1234, "private": False}]
    res = import_items(conn, CorpusSettings(_env_file=None), "ai_tools", reels, profiles)
    conn.commit()
    assert res.inserted == 20 and res.accounts_labelled == 1 and res.labelled_posts > 5
    f = conn.execute("select distinct (stats->>'account_followers')::int from public_videos").fetchall()
    assert f == [(1234,)]


def test_sweep_schedules_the_scraper_weekly_only_when_on(conn: psycopg.Connection) -> None:
    now = datetime(2026, 12, 17, 18, tzinfo=UTC)
    assert "corpus.collect instagram via apify" not in sweep(conn, CorpusSettings(_env_file=None), now)
    on = CorpusSettings(_env_file=None, corpus_ig_scraper_enabled=True, apify_token="t")
    assert sweep(conn, on, now + timedelta(hours=1)) == ["corpus.collect instagram via apify"]
    assert sweep(conn, on, now + timedelta(days=1)) == ["corpus.refresh"]
    payload = conn.execute(
        "select payload from jobs where dedupe_key like 'corpus.collect:instagram:apify:%'"
    ).fetchone()
    assert payload == ({"platform": "instagram", "via": "apify"},)
