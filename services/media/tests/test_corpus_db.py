"""Pattern library end to end on a real database with the fake APIs: collect, label, extract, build, refresh,
purge, quotas and the sweep. Needs MEDIA_DB_TESTS=1 (see conftest)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from media import corpus
from media.config import Settings
from media.corpus.build import build_patterns
from media.corpus.collect import collect_instagram, collect_youtube
from media.corpus.config import CorpusSettings
from media.corpus.fake import FakeWorld
from media.corpus.instagram import InstagramClient
from media.corpus.niches import NICHES
from media.corpus.patterns import MiningParams
from media.corpus.quota import Ledger
from media.corpus.refresh import purge, refresh
from media.corpus.sweep import sweep
from media.corpus.writeup import TemplateWriter
from media.corpus.youtube import YouTubeClient
from media.features import Extractor
from media.features.analysis_adapter import Toolkit
from media.features.config import FeatureSettings
from media.features.labels import RulesLabeler
from media.features.models import Analyzers
from media.handlers import features as features_handler
from media.worker import drain


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db_url) as c:
        c.execute(
            "truncate public.public_video_patterns, public.patterns, public.pattern_builds,"
            " public.corpus_api_calls, public.public_videos, public.jobs cascade"
        )
        c.execute("delete from public.video_features where subject_type = 'public_video'")
        c.commit()
        yield c


@pytest.fixture
def ledger_conn(db_url: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(db_url, autocommit=True) as c:
        yield c


def _clients(
    lc: psycopg.Connection, s: CorpusSettings, cap: int | None = None
) -> tuple[YouTubeClient, InstagramClient]:
    led = Ledger(lc, s.corpus_youtube_daily_units, s.corpus_ig_hashtags_per_week, cap)
    http = FakeWorld().client()
    return YouTubeClient("k", led, http), InstagramClient("me", "t", led, http=http)


def _extract_all(conn: psycopg.Connection, db_url: str) -> None:
    features_handler.extractor_factory = lambda: Extractor(
        FeatureSettings(features_text_embedder="none"),
        Toolkit(text_embedder="none"),
        Analyzers(None, None, None, None, None, {}),
        RulesLabeler(),
    )
    features_handler._extractor = None
    drain(conn, Settings(database_url=db_url), "pytest", ["extract.features"])


def test_collect_label_extract_build(
    conn: psycopg.Connection, ledger_conn: psycopg.Connection, db_url: str
) -> None:
    s = CorpusSettings()
    yt, ig = _clients(ledger_conn, s, cap=1500)
    res = collect_youtube(conn, yt, s, list(NICHES.values()))
    conn.commit()
    assert res.stopped and "run cap" in res.stopped and yt.ledger.spent <= 1500
    used = ledger_conn.execute(
        "select sum(units) from corpus_api_calls where platform = 'youtube'"
    ).fetchone()
    assert used and used[0] == yt.ledger.spent

    n, viral, normal, jobs = conn.execute(
        "select count(*), count(*) filter (where is_viral), count(*) filter (where is_viral = false),"
        " (select count(*) from jobs where type = 'extract.features') from public_videos"
    ).fetchone()  # type: ignore[misc]
    assert n > 1000 and viral > 100 and normal > 500 and jobs == n
    row = conn.execute(
        "select stats, derived, raw_expires_at - now() > interval '29 days', source, niche from public_videos"
        " where is_viral limit 1"
    ).fetchone()
    assert row is not None
    assert row[0]["account_median_views"] > 0 and row[0]["baseline_n"] >= 5 and row[2] is True
    assert "hook_named_pain" in row[1] and row[3] in ("yt_search", "yt_channel") and row[4] in NICHES

    _extract_all(conn, db_url)
    assert conn.execute(
        "select count(*) from video_features where subject_type = 'public_video'"
    ).fetchone() == (n,)

    summary = build_patterns(conn, TemplateWriter(), MiningParams(bootstrap=200))
    conn.commit()
    pats = conn.execute(
        "select cluster_key, stats->>'kind', viral_ratio, array_length(example_video_ids, 1), id, version"
        " from patterns where active and niche is null"
    ).fetchall()
    keys = {(k, kind) for k, kind, *_ in pats}
    # The fake world plants exactly two effects; the rules labeller tags "POV ..., tired of ..." as pov.
    assert ("hook_named_pain|hook_type=pov", "boost") in keys
    assert ("hook_type=list", "avoid") in keys
    pov = next(p for p in pats if p[0] == "hook_named_pain|hook_type=pov")
    assert pov[2] > 2 and pov[3] == 5
    members = conn.execute(
        "select count(*) from public_video_patterns where pattern_id = %s", (pov[4],)
    ).fetchone()
    assert members and members[0] > 50
    hold = summary["scopes"]["all"]["holdout"]
    assert hold["boost_lift"] > 1.5

    # A second build deactivates the first and bumps versions; names are kept.
    build_patterns(conn, TemplateWriter(), MiningParams(bootstrap=200))
    conn.commit()
    v = conn.execute(
        "select count(*) filter (where active), max(version) from patterns"
        " where cluster_key = %s and niche is null",
        (pov[0],),
    ).fetchone()
    assert v == (1, 2)


def test_purge_scrubs_raw_fields_and_refresh_extends(
    conn: psycopg.Connection, ledger_conn: psycopg.Connection
) -> None:
    s = CorpusSettings()
    yt, ig = _clients(ledger_conn, s)
    # A fake-world video due for refresh; a deleted one; one already expired that cannot be refreshed.
    rows = conn.execute(
        """insert into public_videos (platform, platform_video_id, account_platform_id, account_handle, url,
             title, caption, stats, raw_expires_at, source, is_viral, view_ratio, niche, derived)
           values ('youtube', 'UCfake001_3', 'UCfake001', 'h', 'u', 'old title', 'c', '{"views": 1}',
                   now() + interval '2 days', 'yt_search', true, 3.0, 'fitness', '{"hook_question": true}'),
                  ('youtube', 'deleted_1', 'UCx', 'h', 'u', 'secret title', 'c', '{"views": 9}',
                   now() + interval '1 day', 'yt_search', true, 3.0, 'fitness', '{}'),
                  ('instagram', 'tag_1', null, null, 'u', null, 'caption text', '{"likes": 9}',
                   now() - interval '1 minute', 'ig_hashtag_top', null, null, 'fitness', '{"cta": "link"}'),
                  ('instagram', 'manual_1', null, null, 'u', 'hand logged', null, '{}', null, 'manual', true,
                   null, 'fitness', '{}')
           returning id""",
    ).fetchall()
    ids = [str(r[0]) for r in rows]
    for i in ids[1:3]:
        conn.execute(
            "insert into video_features (subject_type, subject_id, extractor_version, hook_type, signals)"
            " values ('public_video', %s, 'v1.0', 'pov', %s)",
            (
                i,
                json.dumps(
                    {
                        "caption": {"text": "caption text", "hashtags": ["a"], "has_cta": True},
                        "hook": {"spoken_first_line": "x", "hook_type": "pov"},
                        "account": {"followers": 10, "niche": ["fitness"]},
                    }
                ),
            ),
        )
    conn.commit()

    res = refresh(conn, s, yt, ig)
    conn.commit()
    assert res.refreshed == 1 and res.gone == 1 and res.purged == 1
    fresh = conn.execute(
        "select title, stats->>'views', raw_expires_at > now() + interval '29 days', purged_at, niche"
        " from public_videos where id = %s",
        (ids[0],),
    ).fetchone()
    assert fresh and fresh[0] != "old title" and int(fresh[1]) > 1 and fresh[2] and fresh[3] is None
    assert fresh[4] == "fitness"
    for i in ids[1:3]:
        pv = conn.execute(
            "select title, caption, url, account_handle, account_platform_id, stats, view_ratio, is_viral,"
            " purged_at is not null, derived, niche from public_videos where id = %s",
            (i,),
        ).fetchone()
        assert pv is not None
        assert pv[:8] == (None, None, None, None, None, {}, None, None) and pv[8] is True
        assert pv[10] == "fitness"  # content-derived and our own fields survive
        sig, hook = conn.execute(
            "select signals, hook_type::text from video_features where subject_id = %s", (i,)
        ).fetchone()  # type: ignore[misc]
        assert (
            sig["caption"]["text"] is None and sig["caption"]["hashtags"] == [] and sig["caption"]["has_cta"]
        )
        assert (
            sig["hook"]["spoken_first_line"] is None and sig["hook"]["hook_type"] == "pov" and hook == "pov"
        )
        assert sig["account"]["followers"] is None and sig["account"]["niche"] == ["fitness"]
    manual = conn.execute("select title, purged_at from public_videos where id = %s", (ids[3],)).fetchone()
    assert manual == ("hand logged", None)
    assert purge(conn, []) == 0


def test_instagram_weekly_hashtag_limit(conn: psycopg.Connection, ledger_conn: psycopg.Connection) -> None:
    s = CorpusSettings(corpus_ig_hashtags_per_week=4)
    _, ig = _clients(ledger_conn, s)
    res = collect_instagram(conn, ig, s, list(NICHES.values()), {"fitness": ["coach_a"]})
    conn.commit()
    assert len(res.hashtags) == 4 and res.stopped == "Instagram weekly hashtag limit reached"
    again = collect_instagram(conn, ig, s, list(NICHES.values()))
    assert again.hashtags == []  # already read this week, and no room for new ones
    acct = conn.execute(
        "select count(*), count(*) filter (where is_viral is not null) from public_videos"
        " where source = 'ig_business_discovery' and account_handle = 'coach_a'"
    ).fetchone()
    assert acct and acct[0] == 30 and acct[1] > 0
    unlabeled = conn.execute(
        "select count(*) filter (where is_viral is not null) from public_videos"
        " where source = 'ig_hashtag_top'"
    ).fetchone()
    assert unlabeled == (0,)


def test_youtube_daily_budget_is_shared_across_runs(
    conn: psycopg.Connection, ledger_conn: psycopg.Connection
) -> None:
    s = CorpusSettings(corpus_youtube_daily_units=250)
    yt, _ = _clients(ledger_conn, s)
    r1 = collect_youtube(conn, yt, s, [NICHES["fitness"]])
    yt2, _ = _clients(ledger_conn, s)
    r2 = collect_youtube(conn, yt2, s, [NICHES["fitness"]])
    assert r1.stopped and "daily budget" in r1.stopped and r2.queries == 0
    total = ledger_conn.execute("select sum(units) from corpus_api_calls").fetchone()
    assert total and total[0] <= 250


def test_sweep_enqueues_once_per_period(conn: psycopg.Connection) -> None:
    s = CorpusSettings(corpus_fake_apis=True)
    now = datetime(2026, 12, 17, 18, tzinfo=UTC)
    first = sweep(conn, s, now)
    assert set(first) == {
        "corpus.collect youtube",
        "corpus.collect instagram",
        "corpus.refresh",
        "build.patterns",
    }
    assert sweep(conn, s, now + timedelta(hours=1)) == []
    nxt = sweep(conn, s, now + timedelta(days=1))
    assert set(nxt) == {"corpus.collect youtube", "corpus.collect instagram", "corpus.refresh"}
    # Without API credentials only the refresh (which then purges at expiry) and the build are scheduled.
    assert sweep(conn, CorpusSettings(), now + timedelta(days=2)) == ["corpus.refresh"]


def test_jobs_run_through_the_worker(
    conn: psycopg.Connection, db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CORPUS_FAKE_APIS", "1")
    corpus.get_corpus_settings.cache_clear()
    corpus._fake_http = None
    try:
        for t, payload in (
            ("corpus.collect", {"platform": "youtube", "niche": "fitness", "max_units": 400}),
            ("corpus.refresh", {}),
            ("build.patterns", {"bootstrap": 100}),
            ("corpus.collect", {"platform": "youtube", "niche": "not_a_niche"}),
        ):
            conn.execute("select public.enqueue_job(%s, %s::jsonb)", (t, json.dumps(payload)))
        conn.commit()
        drain(
            conn,
            Settings(database_url=db_url),
            "pytest",
            ["corpus.collect", "corpus.refresh", "build.patterns"],
        )
        rows = conn.execute("select type, status, result, payload from jobs order by created_at").fetchall()
        by = {(r[0], r[3].get("niche")): r for r in rows if r[0] != "extract.features"}
        ok = by[("corpus.collect", "fitness")]
        assert ok[1] == "succeeded" and 0 < ok[2]["units"] <= 400 and ok[2]["inserted"] > 0
        assert by[("corpus.refresh", None)][1] == "succeeded"
        assert by[("build.patterns", None)][1] == "succeeded"
        assert by[("corpus.collect", "not_a_niche")][1] == "failed"
    finally:
        corpus.get_corpus_settings.cache_clear()
