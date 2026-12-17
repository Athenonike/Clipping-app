"""Enqueue the pattern library's recurring jobs when due. Safe to run as often as you like: each job has a
per-day (or per-week) key and is enqueued once per period.

    corpus.collect youtube     daily   (when YOUTUBE_API_KEY is set, or CORPUS_FAKE_APIS=1)
    corpus.collect instagram   daily   (when INSTAGRAM_USER_ID/TOKEN are set, or fake); hashtags once a week
    corpus.collect instagram via apify   weekly   (CORPUS_IG_SCRAPER_ENABLED=1 and APIFY_TOKEN set)
    corpus.refresh             daily
    build.patterns             weekly  (ISO week)
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from psycopg import Connection

from .config import CorpusSettings
from .quota import pacific_day_start


def _enqueue_once(conn: Connection[Any], job_type: str, payload: dict[str, Any], key: str) -> bool:
    seen = conn.execute("select 1 from public.jobs where dedupe_key = %s limit 1", (key,)).fetchone()
    if seen:
        return False
    conn.execute(
        "select public.enqueue_job(%s, %s::jsonb, null, now(), %s)", (job_type, json.dumps(payload), key)
    )
    return True


def sweep(conn: Connection[Any], s: CorpusSettings, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(UTC)
    day = pacific_day_start(now).date().isoformat()
    year, week, _ = now.isocalendar()
    done: list[str] = []
    if (s.corpus_fake_apis or s.youtube_api_key) and _enqueue_once(
        conn, "corpus.collect", {"platform": "youtube"}, f"corpus.collect:youtube:{day}"
    ):
        done.append("corpus.collect youtube")
    if (s.corpus_fake_apis or (s.instagram_user_id and s.instagram_access_token)) and _enqueue_once(
        conn, "corpus.collect", {"platform": "instagram"}, f"corpus.collect:instagram:{day}"
    ):
        done.append("corpus.collect instagram")
    if (
        s.corpus_ig_scraper_enabled
        and (s.apify_token or s.corpus_fake_apis)
        and _enqueue_once(
            conn,
            "corpus.collect",
            {"platform": "instagram", "via": "apify"},
            f"corpus.collect:instagram:apify:{year}-W{week:02d}",
        )
    ):
        done.append("corpus.collect instagram via apify")
    if _enqueue_once(conn, "corpus.refresh", {}, f"corpus.refresh:{day}"):
        done.append("corpus.refresh")
    if _enqueue_once(conn, "build.patterns", {}, f"build.patterns:{year}-W{week:02d}"):
        done.append("build.patterns")
    conn.commit()
    return done
