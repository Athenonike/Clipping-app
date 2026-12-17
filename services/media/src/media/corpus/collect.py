"""corpus.collect: find public Shorts and Reels through official APIs and give each a same-account baseline.

YouTube, per niche, least-recently-used query first:
  search (100 units, 50 ids) -> videos.list (1 unit / 50) -> keep Shorts -> for each channel not read in the
  last CORPUS_CHANNEL_RECHECK_DAYS: channels.list + its last 50 uploads -> keep Shorts -> upsert all ->
  relabel the account (each post against the median of its other recent Shorts).
  About 100 + 2 per channel units per query, so the default 9,000-unit budget covers ~40 queries a day.
Instagram, per niche: Business Discovery on the niche's seeded accounts (labelled like YouTube, on views or,
  without view counts, likes), then Hashtag Search top media (no account, so unlabelled examples) within
  Meta's 30 unique hashtags per 7 days.
Stops cleanly when the budget runs out; what was found so far is kept.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import Connection

from .config import CorpusSettings
from .instagram import IGMedia, InstagramClient
from .niches import NICHES, Niche
from .quota import QuotaExhausted
from .store import PublicRecord, enqueue_features, relabel_account, upsert
from .youtube import YouTubeClient, YTChannel, YTVideo

log = logging.getLogger("media.corpus")


@dataclass
class CollectResult:
    queries: int = 0
    videos_seen: int = 0
    inserted: int = 0
    updated: int = 0
    accounts_labelled: int = 0
    labelled_posts: int = 0
    hashtags: list[str] = field(default_factory=list)
    stopped: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _yt_record(v: YTVideo, ch: YTChannel | None, niche: str | None, source: str) -> PublicRecord:
    return PublicRecord(
        platform="youtube",
        platform_video_id=v.id,
        source=source,
        niche=niche,
        account_platform_id=v.channel_id or None,
        account_handle=(ch.handle if ch else None) or v.channel_title,
        url=f"https://www.youtube.com/shorts/{v.id}",
        title=v.title,
        caption=v.description,
        published_at=v.published_at,
        duration_s=v.duration_s,
        stats={
            "views": v.views,
            "likes": v.likes,
            "comments": v.comments,
            "account_followers": ch.subscribers if ch else None,
            "duration_s": v.duration_s,
        },
    )


def _save(conn: Connection[Any], rec: PublicRecord, s: CorpusSettings, res: CollectResult) -> str:
    pid, inserted = upsert(conn, rec, s.corpus_raw_ttl_days)
    if inserted:
        res.inserted += 1
        enqueue_features(conn, pid)
    else:
        res.updated += 1
    return pid


def _recently_read_channels(conn: Connection[Any], ids: list[str], days: int) -> set[str]:
    rows = conn.execute(
        "select distinct account_platform_id from public.public_videos where platform = 'youtube'"
        " and source = 'yt_channel' and account_platform_id = any(%s)"
        " and refreshed_at > now() - make_interval(days => %s)",
        (ids, days),
    ).fetchall()
    return {r[0] for r in rows}


def collect_youtube(
    conn: Connection[Any],
    yt: YouTubeClient,
    s: CorpusSettings,
    niches: list[Niche] | None = None,
    heartbeat: Callable[[], Any] = lambda: None,
    now: datetime | None = None,
) -> CollectResult:
    res = CollectResult()
    now = now or datetime.now(UTC)
    after, before = now - timedelta(days=s.corpus_max_age_days), now - timedelta(days=s.corpus_min_age_days)
    try:
        for niche in niches or list(NICHES.values()):
            last = yt.ledger.last_used("youtube", "search", list(niche.youtube_queries))
            epoch = datetime(1970, 1, 1, tzinfo=UTC)
            for q in sorted(niche.youtube_queries, key=lambda x: last.get(x, epoch)):
                _youtube_query(conn, yt, s, niche.key, q, after, before, res)
                res.queries += 1
                heartbeat()
    except QuotaExhausted as exc:
        res.stopped = str(exc)
    return res


def _youtube_query(
    conn: Connection[Any],
    yt: YouTubeClient,
    s: CorpusSettings,
    niche: str,
    query: str,
    after: datetime,
    before: datetime,
    res: CollectResult,
) -> None:
    ids, _ = yt.search(query, after, before)
    found = [v for v in yt.videos(ids) if v.is_short(s.corpus_max_short_s)]
    res.videos_seen += len(found)
    by_channel: dict[str, list[YTVideo]] = {}
    for v in found:
        if v.channel_id:
            by_channel.setdefault(v.channel_id, []).append(v)
    fresh = _recently_read_channels(conn, list(by_channel), s.corpus_channel_recheck_days)
    to_read = [c for c in by_channel if c not in fresh]
    channels = {c.id: c for c in yt.channels(to_read)} if to_read else {}
    for cid, vids in by_channel.items():
        ch = channels.get(cid)
        for v in vids:
            _save(conn, _yt_record(v, ch, niche, "yt_search"), s, res)
        if ch is not None and ch.uploads_playlist:
            known = {v.id for v in vids}
            upload_ids = [u for u in yt.recent_uploads(ch.uploads_playlist, 50) if u not in known]
            for v in yt.videos(upload_ids):
                if v.is_short(s.corpus_max_short_s):
                    _save(conn, _yt_record(v, ch, niche, "yt_channel"), s, res)
        n = relabel_account(conn, "youtube", cid, s)
        res.accounts_labelled += 1
        res.labelled_posts += n


def _ig_record(
    m: IGMedia,
    niche: str | None,
    source: str,
    account_id: str | None,
    handle: str | None,
    followers: int | None,
) -> PublicRecord:
    return PublicRecord(
        platform="instagram",
        platform_video_id=m.id,
        source=source,
        niche=niche,
        account_platform_id=account_id,
        account_handle=handle,
        url=m.permalink,
        title=None,
        caption=m.caption,
        published_at=m.timestamp,
        duration_s=None,  # not exposed for other accounts' media
        stats={"views": m.views, "likes": m.likes, "comments": m.comments, "account_followers": followers},
    )


def collect_instagram(
    conn: Connection[Any],
    ig: InstagramClient,
    s: CorpusSettings,
    niches: list[Niche] | None = None,
    extra_accounts: dict[str, list[str]] | None = None,
    heartbeat: Callable[[], Any] = lambda: None,
) -> CollectResult:
    res = CollectResult()
    try:
        for niche in niches or list(NICHES.values()):
            for handle in list(niche.instagram_accounts) + (extra_accounts or {}).get(niche.key, []):
                acct = ig.business_discovery(handle)
                aid = acct.id or f"username:{acct.username}"
                for m in acct.media:
                    if m.is_video:
                        res.videos_seen += 1
                        _save(
                            conn,
                            _ig_record(
                                m, niche.key, "ig_business_discovery", aid, acct.username, acct.followers
                            ),
                            s,
                            res,
                        )
                res.labelled_posts += relabel_account(conn, "instagram", aid, s)
                res.accounts_labelled += 1
                heartbeat()
            for tag in niche.instagram_hashtags:
                used = ig.ledger.hashtags_this_week()
                if tag in used:
                    continue  # top media barely changes within a week; read each tag once a week
                if len(used) >= ig.ledger.ig_hashtags_per_week:
                    res.stopped = "Instagram weekly hashtag limit reached"
                    break
                for m in ig.hashtag_top_media(tag):
                    if m.is_video:
                        res.videos_seen += 1
                        _save(conn, _ig_record(m, niche.key, "ig_hashtag_top", None, None, None), s, res)
                res.hashtags.append(tag)
                heartbeat()
    except QuotaExhausted as exc:
        res.stopped = str(exc)
    return res
