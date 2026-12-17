"""corpus.refresh: keep raw API fields no older than CORPUS_RAW_TTL_DAYS (YouTube's 30-day rule for unaudited
apps), by refreshing them before they expire or purging them.

1. YouTube rows due within CORPUS_REFRESH_MARGIN_DAYS: videos.list + channels.list again (1 unit per 50 each),
   so 10,000 stored Shorts cost about 400 units a month. Videos the API no longer returns (deleted, private)
   are purged. Each touched account is relabelled from the fresh numbers.
2. Instagram Business Discovery rows: their account is read again (one call per account); media no longer
   returned are purged. Hashtag top-media rows cannot be refreshed (no account, no direct media read).
3. Anything past raw_expires_at is purged: title, caption, url, handle, account id, stats and the
   stats-derived view_ratio / is_viral are cleared, and the same raw text and account numbers are
   scrubbed from the row's video_features.signals.
   Kept: platform_video_id, niche, source, derived (content traits), video_features labels and embeddings.
   Manual (hand-logged) rows have no expiry.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from psycopg import Connection

from .collect import _ig_record, _yt_record
from .config import CorpusSettings
from .instagram import InstagramClient
from .quota import QuotaExhausted
from .store import relabel_account, upsert
from .youtube import YouTubeClient

log = logging.getLogger("media.corpus")


@dataclass
class RefreshResult:
    refreshed: int = 0
    gone: int = 0
    purged: int = 0
    accounts_relabelled: int = 0
    stopped: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


_SCRUB_SIGNALS = """
update public.video_features set signals = signals || jsonb_build_object(
  'caption', coalesce(signals->'caption', '{}'::jsonb) || '{"text": null, "hashtags": []}'::jsonb,
  'hook', coalesce(signals->'hook', '{}'::jsonb)
    || '{"spoken_first_line": null, "onscreen_text_3s": null}'::jsonb,
  'transcript', coalesce(signals->'transcript', '{}'::jsonb) || '{"text": null}'::jsonb,
  'account', coalesce(signals->'account', '{}'::jsonb)
    || '{"followers": null, "median_views_last20": null}'::jsonb
) where subject_type = 'public_video' and subject_id = any(%s)"""


def purge(conn: Connection[Any], ids: list[str]) -> int:
    if not ids:
        return 0
    conn.execute(
        "update public.public_videos set title = null, caption = null, url = null, account_handle = null,"
        " account_platform_id = null, stats = '{}'::jsonb, view_ratio = null, is_viral = null,"
        " purged_at = now() where id = any(%s::uuid[])",
        (ids,),
    )
    conn.execute(_SCRUB_SIGNALS, (ids,))
    return len(ids)


def purge_expired(conn: Connection[Any]) -> int:
    rows = conn.execute(
        "select id::text from public.public_videos where purged_at is null and raw_expires_at is not null"
        " and raw_expires_at <= now()"
    ).fetchall()
    return purge(conn, [r[0] for r in rows])


def _due(
    conn: Connection[Any], platform: str, source: str, s: CorpusSettings, limit: int
) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select id::text, platform_video_id, account_platform_id, account_handle from public.public_videos"
        " where platform = %s and source = %s and purged_at is null and raw_expires_at is not null"
        " and raw_expires_at <= now() + make_interval(days => %s) order by raw_expires_at limit %s",
        (platform, source, s.corpus_refresh_margin_days, limit),
    ).fetchall()


def refresh(
    conn: Connection[Any],
    s: CorpusSettings,
    yt: YouTubeClient | None,
    ig: InstagramClient | None,
    limit: int = 5000,
    heartbeat: Callable[[], Any] = lambda: None,
) -> RefreshResult:
    res = RefreshResult()
    try:
        if yt is not None:
            due = _due(conn, "youtube", "yt_search", s, limit) + _due(conn, "youtube", "yt_channel", s, limit)
            for i in range(0, len(due), 50):
                batch = due[i : i + 50]
                vids = {v.id: v for v in yt.videos([r[1] for r in batch])}
                chans = {c.id: c for c in yt.channels(sorted({v.channel_id for v in vids.values()}))}
                niches = dict(
                    conn.execute(
                        "select platform_video_id, niche from public.public_videos where platform = 'youtube'"
                        " and platform_video_id = any(%s)",
                        (list(vids),),
                    ).fetchall()
                )
                gone = [r[0] for r in batch if r[1] not in vids]
                res.gone += purge(conn, gone)
                for v in vids.values():
                    upsert(
                        conn,
                        _yt_record(v, chans.get(v.channel_id), niches.get(v.id), "yt_search"),
                        s.corpus_raw_ttl_days,
                    )
                    res.refreshed += 1
                for cid in {v.channel_id for v in vids.values() if v.channel_id}:
                    relabel_account(conn, "youtube", cid, s)
                    res.accounts_relabelled += 1
                heartbeat()
        if ig is not None:
            due = _due(conn, "instagram", "ig_business_discovery", s, limit)
            by_handle: dict[str, list[tuple[Any, ...]]] = {}
            for r in due:
                if r[3]:
                    by_handle.setdefault(r[3], []).append(r)
            for handle, rows in by_handle.items():
                acct = ig.business_discovery(handle)
                aid = acct.id or f"username:{acct.username}"
                niche = conn.execute(
                    "select niche from public.public_videos where id = %s", (rows[0][0],)
                ).fetchone()
                returned = {m.id for m in acct.media}
                for m in acct.media:
                    if m.is_video:
                        upsert(
                            conn,
                            _ig_record(
                                m,
                                niche[0] if niche else None,
                                "ig_business_discovery",
                                aid,
                                acct.username,
                                acct.followers,
                            ),
                            s.corpus_raw_ttl_days,
                        )
                        res.refreshed += 1
                res.gone += purge(conn, [r[0] for r in rows if r[1] not in returned])
                relabel_account(conn, "instagram", aid, s)
                res.accounts_relabelled += 1
                heartbeat()
    except QuotaExhausted as exc:
        res.stopped = str(exc)
    res.purged = purge_expired(conn)
    return res
