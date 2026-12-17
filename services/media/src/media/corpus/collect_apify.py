"""corpus.collect for Instagram through the Apify scraper (CORPUS_IG_SCRAPER_ENABLED=1). See apify.py.

Per niche:
  1. Discover: the niche's hashtags, least-recently-scraped first (CORPUS_APIFY_HASHTAGS_PER_NICHE of them),
     CORPUS_APIFY_HASHTAG_REELS recent Reels each. Hashtag posts are only used to find accounts: they are a
     sample biased towards posts that already took off, and many lack a view count, so they are not stored.
  2. Pick up to CORPUS_APIFY_ACCOUNTS_PER_NICHE accounts not read in the last CORPUS_CHANNEL_RECHECK_DAYS
     (seeded accounts first, then in order of discovery; English captions only unless switched off).
  3. One profile-details run for their follower counts (private profiles are dropped), then each account's
     last CORPUS_APIFY_REELS_PER_ACCOUNT Reels from the last CORPUS_MAX_AGE_DAYS days.
  4. Store every Reel (source 'apify_ig_profile') and relabel the account: each post against the median views
     of the same account's other recent posts, exactly like YouTube and Business Discovery.

Rows use the Reel's shortcode as platform_video_id and 'igpk:<owner id>' as the account, so they never merge
with Graph API rows (whose media and account ids are numbered differently).
"""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import Connection

from .apify import ApifyInstagramClient, ScrapedProfile, ScrapedReel
from .collect import CollectResult
from .config import CorpusSettings
from .niches import NICHES, Niche
from .quota import QuotaExhausted
from .store import PublicRecord, enqueue_features, relabel_account, upsert

log = logging.getLogger("media.corpus")

SOURCE = "apify_ig_profile"


def account_key(owner_id: str | None, username: str) -> str:
    return f"igpk:{owner_id}" if owner_id else f"iguser:{username.lower()}"


def mostly_latin(text: str | None, min_share: float = 0.8) -> bool:
    """True when at least `min_share` of the letters are Latin script (a cheap English-ish filter: the hook
    traits in traits.py are English rules). Text with no letters passes."""
    letters = [c for c in (text or "") if c.isalpha()]
    if not letters:
        return True
    latin = sum(1 for c in letters if "LATIN" in unicodedata.name(c, ""))
    return latin / len(letters) >= min_share


def reel_record(
    r: ScrapedReel,
    niche: str | None,
    owner_id: str | None,
    username: str,
    followers: int | None,
    with_video: bool = True,
) -> PublicRecord:
    return PublicRecord(
        platform="instagram",
        platform_video_id=r.short_code or r.id,
        source=SOURCE,
        niche=niche,
        account_platform_id=account_key(owner_id or r.owner_id, username),
        account_handle=username,
        url=r.url,
        title=None,
        caption=r.caption,
        published_at=r.timestamp,
        duration_s=r.duration_s,
        stats={
            "views": r.views,
            "likes": r.likes,
            "comments": r.comments,
            "shares": r.shares,
            "account_followers": followers,
            "duration_s": r.duration_s,
            "pinned": r.pinned or None,
            "paid_partnership": r.paid_partnership or None,
            "via": "apify",
            # The extract.features job downloads this once, analyses the video, deletes it and drops the link.
            "video_url": r.video_url if with_video else None,
        },
    )


def _save(conn: Connection[Any], rec: PublicRecord, s: CorpusSettings, res: CollectResult) -> None:
    pid, inserted = upsert(conn, rec, s.corpus_apify_raw_ttl_days)
    if inserted:
        res.inserted += 1
        enqueue_features(conn, pid)
    else:
        res.updated += 1


def _recently_read(conn: Connection[Any], usernames: list[str], days: int) -> set[str]:
    if not usernames:
        return set()
    rows = conn.execute(
        "select distinct lower(account_handle) from public.public_videos where platform = 'instagram'"
        " and source = %s and lower(account_handle) = any(%s)"
        " and refreshed_at > now() - make_interval(days => %s)",
        (SOURCE, [u.lower() for u in usernames], days),
    ).fetchall()
    return {r[0] for r in rows}


@dataclass
class _Candidate:
    username: str
    owner_id: str | None


def _discover(
    client: ApifyInstagramClient, led: Any, niche: Niche, s: CorpusSettings, res: CollectResult
) -> list[_Candidate]:
    tags = list(niche.instagram_hashtags)
    last = led.last_used("instagram", "apify:hashtag_reels", tags)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    out: list[_Candidate] = []
    for tag in sorted(tags, key=lambda t: last.get(t, epoch))[: s.corpus_apify_hashtags_per_niche]:
        for r in client.hashtag_reels(tag, s.corpus_apify_hashtag_reels):
            if not r.is_video or not r.owner_username:
                continue
            res.videos_seen += 1
            if s.corpus_apify_latin_only and not mostly_latin(r.caption):
                continue
            out.append(_Candidate(r.owner_username, r.owner_id))
        res.hashtags.append(tag)
    return out


def _read_account(
    conn: Connection[Any],
    client: ApifyInstagramClient,
    s: CorpusSettings,
    niche: str,
    prof: ScrapedProfile,
    res: CollectResult,
) -> None:
    reels = client.profile_reels(prof.username, s.corpus_apify_reels_per_account, s.corpus_max_age_days)
    aid = account_key(prof.id, prof.username)
    for r in reels:
        if not r.is_video:
            continue
        res.videos_seen += 1
        _save(
            conn,
            reel_record(r, niche, prof.id, prof.username, prof.followers, s.corpus_apify_analyze_video),
            s,
            res,
        )
    res.labelled_posts += relabel_account(conn, "instagram", aid, s)
    res.accounts_labelled += 1


def collect_instagram_scraper(
    conn: Connection[Any],
    client: ApifyInstagramClient,
    s: CorpusSettings,
    niches: list[Niche] | None = None,
    extra_accounts: dict[str, list[str]] | None = None,
    heartbeat: Callable[[], Any] = lambda: None,
) -> CollectResult:
    res = CollectResult()
    led = client.ledger
    try:
        for niche in niches or list(NICHES.values()):
            seeded = [
                _Candidate(h.lstrip("@"), None)
                for h in list(niche.instagram_accounts) + (extra_accounts or {}).get(niche.key, [])
            ]
            found = _discover(client, led, niche, s, res) if s.corpus_apify_accounts_per_niche else []
            heartbeat()
            seen: set[str] = set()
            order: list[str] = []
            for c in seeded + found:
                if c.username.lower() not in seen:
                    seen.add(c.username.lower())
                    order.append(c.username)
            fresh = _recently_read(conn, order, s.corpus_channel_recheck_days)
            pick = [u for u in order if u.lower() not in fresh][
                : max(s.corpus_apify_accounts_per_niche, len(seeded))
            ]
            profiles = client.profiles(pick)
            for u in pick:
                prof = profiles.get(u.lower())
                if prof is None or prof.private:
                    continue  # not found, or private: never read
                _read_account(conn, client, s, niche.key, prof, res)
                res.queries += 1
                heartbeat()
    except QuotaExhausted as exc:
        res.stopped = str(exc)
    return res


def import_items(
    conn: Connection[Any],
    s: CorpusSettings,
    niche: str,
    reels: list[dict[str, Any]],
    profiles: list[dict[str, Any]],
) -> CollectResult:
    """Store actor output fetched elsewhere (Apify console, the Apify MCP connector, a saved dataset):
    `reels` are profile Reels items, `profiles` the matching profile-details items. Same parsing, records and
    labels as collect_instagram_scraper."""
    from .apify import parse_profile, parse_reel

    res = CollectResult()
    profs = {p.username.lower(): p for p in map(parse_profile, profiles) if p is not None}
    accounts: set[str] = set()
    for it in reels:
        r = parse_reel(it)
        if r is None or not r.is_video or not r.owner_username:
            continue
        prof = profs.get(r.owner_username.lower())
        if prof is not None and prof.private:
            continue
        res.videos_seen += 1
        rec = reel_record(
            r,
            niche,
            prof.id if prof else r.owner_id,
            r.owner_username,
            prof.followers if prof else None,
            s.corpus_apify_analyze_video,
        )
        _save(conn, rec, s, res)
        accounts.add(rec.account_platform_id or "")
    for aid in sorted(a for a in accounts if a):
        res.labelled_posts += relabel_account(conn, "instagram", aid, s)
        res.accounts_labelled += 1
    return res
