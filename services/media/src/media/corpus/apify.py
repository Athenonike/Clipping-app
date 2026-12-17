"""Instagram public Reels through Apify's Instagram Scraper actor (apify/instagram-scraper).

A second, separate route to Instagram data next to the official Graph API in instagram.py. It is a third-party
scraper, so it is kept apart on purpose:

- Its own settings (CORPUS_IG_SCRAPER_ENABLED, APIFY_TOKEN, CORPUS_APIFY_*). It never reads or sends the Meta
  app's INSTAGRAM_* credentials, and nothing here logs in to Instagram: only public posts and public profiles
  are requested, and private profiles are skipped.
- Its own sources in public_videos ('apify_ig_hashtag', 'apify_ig_profile') and its own ops in the call
  ledger, so it never counts against Meta's 30-hashtags-a-week budget.
- Off unless CORPUS_IG_SCRAPER_ENABLED=1. Every run is capped in dollars by Apify itself (maxTotalChargeUsd)
  and every month in results by the ledger (CORPUS_APIFY_MONTHLY_RESULTS).

The actor is billed per result written to its dataset ($0.0027 each on Apify's free tier, Dec 2026).
Calls go to run-sync-get-dataset-items with the token in an Authorization header, never in the URL.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from .quota import QuotaExhausted

API = "https://api.apify.com/v2"


class ApifyError(Exception):
    pass


@dataclass
class ScrapedReel:
    id: str
    short_code: str | None
    url: str | None
    caption: str | None
    timestamp: datetime | None
    views: int | None
    likes: int | None
    comments: int | None
    shares: int | None
    duration_s: float | None
    owner_id: str | None
    owner_username: str | None
    is_video: bool
    pinned: bool
    paid_partnership: bool
    video_url: str | None = None


@dataclass
class ScrapedProfile:
    id: str | None
    username: str
    followers: int | None
    private: bool


def _int(x: Any) -> int | None:
    if x is None or isinstance(x, bool):
        return None
    try:
        v = int(x)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 else None  # the actor reports -1 for hidden counts


def _ts(x: Any) -> datetime | None:
    if not x:
        return None
    try:
        return datetime.fromisoformat(str(x).replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_reel(it: dict[str, Any]) -> ScrapedReel | None:
    """One post item from the actor; None for error items and items without an id."""
    if it.get("error") or not it.get("id"):
        return None
    views = _int(it.get("videoPlayCount"))
    if views is None:
        views = _int(it.get("igPlayCount"))
    dur = it.get("videoDuration")
    return ScrapedReel(
        id=str(it["id"]),
        short_code=it.get("shortCode"),
        url=it.get("url")
        or (f"https://www.instagram.com/reel/{it['shortCode']}/" if it.get("shortCode") else None),
        caption=it.get("caption"),
        timestamp=_ts(it.get("timestamp")),
        views=views,
        likes=_int(it.get("likesCount")),
        comments=_int(it.get("commentsCount")),
        shares=_int(it.get("sharesCount")),
        duration_s=float(dur) if isinstance(dur, int | float) else None,
        owner_id=str(it["ownerId"]) if it.get("ownerId") else None,
        owner_username=it.get("ownerUsername"),
        # Reels are productType "clips"; plain feed videos have been Reels since 2022.
        is_video=it.get("type") == "Video" or it.get("productType") == "clips",
        pinned=bool(it.get("isPinned")),
        paid_partnership=bool(it.get("paidPartnership")),
        video_url=it.get("videoUrl"),
    )


def parse_profile(it: dict[str, Any]) -> ScrapedProfile | None:
    if it.get("error") or not it.get("username"):
        return None
    return ScrapedProfile(
        id=str(it["id"]) if it.get("id") else None,
        username=str(it["username"]),
        followers=_int(it.get("followersCount")),
        private=bool(it.get("private")),
    )


def hashtag_url(tag: str) -> str:
    return f"https://www.instagram.com/explore/tags/{tag.lstrip('#')}/"


def profile_url(username: str) -> str:
    return f"https://www.instagram.com/{username.lstrip('@')}/"


class ApifyLedger(Protocol):
    """What ApifyInstagramClient needs from the call ledger (quota.Ledger implements it)."""

    def apify_results_this_month(self) -> int: ...

    def apify_run_room(self) -> int | None: ...

    def record_apify(self, op: str, key: str | None, results: int) -> None: ...


class ApifyInstagramClient:
    """Runs the actor synchronously and returns its dataset items.

    `monthly_results` is checked before each run against what the ledger recorded this calendar month; the
    request also caps the run's own charge (`max_usd_per_run`) and item count, so one call can never cost
    more than that whatever the input."""

    def __init__(
        self,
        token: str,
        ledger: ApifyLedger,
        actor: str = "apify/instagram-scraper",
        max_usd_per_run: float = 1.0,
        monthly_results: int = 3000,
        http: httpx.Client | None = None,
    ) -> None:
        self._token = token
        self.ledger = ledger
        self.actor = actor.replace("/", "~")
        self.max_usd_per_run = max_usd_per_run
        self.monthly_results = monthly_results
        self._http = http or httpx.Client(timeout=httpx.Timeout(330.0, connect=15.0))
        self.results = 0  # results returned by this client

    def _room(self, want: int) -> int:
        left = self.monthly_results - self.ledger.apify_results_this_month()
        if left <= 0:
            raise QuotaExhausted(f"Apify monthly budget of {self.monthly_results} results reached")
        run_left = self.ledger.apify_run_room()
        if run_left is not None:
            if run_left <= 0:
                raise QuotaExhausted("run cap reached")
            left = min(left, run_left)
        return min(want, left)

    def run(
        self, actor_input: dict[str, Any], max_items: int, op: str, key: str | None
    ) -> list[dict[str, Any]]:
        max_items = self._room(max_items)
        r = self._http.post(
            f"{API}/acts/{self.actor}/run-sync-get-dataset-items",
            params={
                "maxItems": max_items,
                "maxTotalChargeUsd": self.max_usd_per_run,
                "timeout": 300,
                "clean": "true",
            },
            headers={"Authorization": f"Bearer {self._token}"},
            json=actor_input,
        )
        if r.status_code >= 400:
            raise ApifyError(f"{op} {r.status_code}: {r.text[:300]}")
        items = r.json()
        if not isinstance(items, list):
            raise ApifyError(f"{op}: unexpected response {str(items)[:200]}")
        self.ledger.record_apify(op, key, len(items))
        self.results += len(items)
        return items

    def hashtag_reels(self, tag: str, limit: int) -> list[ScrapedReel]:
        items = self.run(
            {"directUrls": [hashtag_url(tag)], "resultsType": "reels", "resultsLimit": limit},
            limit,
            "apify:hashtag_reels",
            tag,
        )
        return [r for r in map(parse_reel, items) if r is not None]

    def profile_reels(self, username: str, limit: int, newer_than_days: int) -> list[ScrapedReel]:
        items = self.run(
            {
                "directUrls": [profile_url(username)],
                "resultsType": "reels",
                "resultsLimit": limit,
                "onlyPostsNewerThan": f"{newer_than_days} days",
            },
            limit,
            "apify:profile_reels",
            username,
        )
        return [r for r in map(parse_reel, items) if r is not None]

    def profiles(self, usernames: list[str]) -> dict[str, ScrapedProfile]:
        if not usernames:
            return {}
        items = self.run(
            {"directUrls": [profile_url(u) for u in usernames], "resultsType": "details"},
            len(usernames),
            "apify:profile_details",
            ",".join(sorted(usernames))[:200],
        )
        out = {}
        for p in map(parse_profile, items):
            if p is not None:
                out[p.username.lower()] = p
        return out
