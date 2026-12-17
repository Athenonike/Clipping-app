"""API call ledger (public.corpus_api_calls): YouTube units per Pacific day and Instagram's 30 unique hashtags
per rolling 7 days. Every call is recorded before it is sent, so a crash never under-counts."""

from __future__ import annotations

import zoneinfo
from datetime import datetime, timedelta
from typing import Any

from psycopg import Connection

YOUTUBE_COST = {"search": 100, "videos": 1, "channels": 1, "playlistItems": 1}
_PACIFIC = zoneinfo.ZoneInfo("America/Los_Angeles")


class QuotaExhausted(Exception):
    pass


def pacific_day_start(now: datetime) -> datetime:
    local = now.astimezone(_PACIFIC)
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


class Ledger:
    """Records calls and enforces limits. `run_cap` additionally limits what one run may spend."""

    def __init__(
        self, conn: Connection[Any], youtube_daily_units: int, ig_hashtags_per_week: int, run_cap: int | None
    ) -> None:
        self.conn = conn
        self.youtube_daily_units = youtube_daily_units
        self.ig_hashtags_per_week = ig_hashtags_per_week
        self.run_cap = run_cap
        self.spent = 0

    def _now(self) -> datetime:
        row = self.conn.execute("select now()").fetchone()
        assert row is not None
        return row[0]  # type: ignore[no-any-return]

    def youtube_used_today(self) -> int:
        start = pacific_day_start(self._now())
        row = self.conn.execute(
            "select coalesce(sum(units), 0) from public.corpus_api_calls"
            " where platform = 'youtube' and called_at >= %s",
            (start,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _cap(self, units: int) -> None:
        if self.run_cap is not None and self.spent + units > self.run_cap:
            raise QuotaExhausted(f"run cap {self.run_cap} reached")

    def spend(self, platform: str, op: str, key: str | None = None) -> None:
        units = YOUTUBE_COST.get(op, 1) if platform == "youtube" else 1
        self._cap(units)
        if platform == "youtube" and self.youtube_used_today() + units > self.youtube_daily_units:
            raise QuotaExhausted(f"YouTube daily budget of {self.youtube_daily_units} units reached")
        self.conn.execute(
            "insert into public.corpus_api_calls (platform, op, key, units) values (%s, %s, %s, %s)",
            (platform, op, key, units),
        )
        self.spent += units

    # Apify scraper (apify.py): one ledger row per actor run, units = results returned (what Apify bills).
    # Ops start with "apify:", so they never count as Meta hashtag searches.
    def apify_results_this_month(self) -> int:
        row = self.conn.execute(
            "select coalesce(sum(units), 0) from public.corpus_api_calls where platform = 'instagram'"
            " and op like 'apify:%%' and called_at >= date_trunc('month', now())"
        ).fetchone()
        return int(row[0]) if row else 0

    def apify_run_room(self) -> int | None:
        return None if self.run_cap is None else self.run_cap - self.spent

    def record_apify(self, op: str, key: str | None, results: int) -> None:
        self.conn.execute(
            "insert into public.corpus_api_calls (platform, op, key, units) values ('instagram', %s, %s, %s)",
            (op, key, results),
        )
        self.spent += results

    def hashtags_this_week(self) -> set[str]:
        rows = self.conn.execute(
            "select distinct key from public.corpus_api_calls where platform = 'instagram'"
            " and op = 'hashtag_search' and called_at > now() - interval '7 days'"
        ).fetchall()
        return {r[0] for r in rows}

    def last_used(self, platform: str, op: str, keys: list[str]) -> dict[str, datetime]:
        rows = self.conn.execute(
            "select key, max(called_at) from public.corpus_api_calls where platform = %s and op = %s"
            " and key = any(%s) group by key",
            (platform, op, keys),
        ).fetchall()
        return {k: t for k, t in rows}

    def since(self, days: int) -> datetime:
        return self._now() - timedelta(days=days)
