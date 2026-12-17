"""YouTube Shorts: Data API v3 for counters (near real time), Analytics API for shares and watch time.

Analytics reports lag by a day or more, so at the 1 h and 24 h horizons they are usually empty; the snapshot
then carries Data API counters only. Scopes: youtube.readonly and yt-analytics.readonly.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from .base import (
    AccountPost,
    AuthRevoked,
    Credentials,
    PostMetrics,
    PostNotFound,
    RateLimited,
    RefreshedTokens,
)
from .http import check, new_client, to_int

DATA_API = "https://www.googleapis.com/youtube/v3"
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2/reports"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - a URL, not a secret
SHORTS_MAX_S = 180  # Shorts can be up to 3 minutes since October 2024.

_VIDEO_ID = re.compile(r"(?:youtu\.be/|/shorts/|/live/|[?&]v=)([A-Za-z0-9_-]{11})")
_DURATION = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


def parse_duration(iso: str | None) -> int | None:
    m = _DURATION.match(iso or "")
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


class YouTubeClient:
    platform = "youtube"

    def __init__(
        self,
        client_id: str | None,
        client_secret: str | None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client_id, self._client_secret = client_id, client_secret
        self._http = new_client(transport)

    def _get(self, url: str, creds: Credentials, params: dict[str, Any], what: str) -> dict[str, Any]:
        resp = self._http.get(url, params=params, headers={"Authorization": f"Bearer {creds.access_token}"})
        if resp.status_code == 403:
            reason = _error_reason(resp)
            if reason in {"quotaExceeded", "rateLimitExceeded", "userRateLimitExceeded"}:
                raise RateLimited(f"{what}: {reason}")
            raise AuthRevoked(f"{what}: forbidden ({reason or 'no reason'})")
        return check(resp, what=what)

    def _videos(self, creds: Credentials, ids: list[str]) -> list[dict[str, Any]]:
        body = self._get(
            f"{DATA_API}/videos",
            creds,
            {"part": "statistics,contentDetails,snippet", "id": ",".join(ids), "maxResults": 50},
            "youtube videos.list",
        )
        items: list[dict[str, Any]] = body.get("items", [])
        return items

    def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
        items = self._videos(creds, [platform_post_id])
        if not items:
            raise PostNotFound(f"youtube video {platform_post_id}")
        item = items[0]
        stats = item.get("statistics", {})
        published = _ts(item.get("snippet", {}).get("publishedAt"))
        analytics = self._analytics(creds, platform_post_id, published)
        avg_pct = analytics.get("averageViewPercentage")
        return PostMetrics(
            views=to_int(stats.get("viewCount")),
            likes=to_int(stats.get("likeCount")),
            comments=to_int(stats.get("commentCount")),
            shares=to_int(analytics.get("shares")),
            avg_watch_s=analytics.get("averageViewDuration"),
            completion_rate=min(avg_pct / 100.0, 1.0) if isinstance(avg_pct, int | float) else None,
            published_at=published,
            raw={"statistics": stats, "analytics": analytics},
        )

    def _analytics(self, creds: Credentials, video_id: str, published: datetime | None) -> dict[str, Any]:
        start = (published or datetime.now(UTC) - timedelta(days=30)).date().isoformat()
        end = datetime.now(UTC).date().isoformat()
        try:
            body = self._get(
                ANALYTICS_API,
                creds,
                {
                    "ids": "channel==MINE",
                    "startDate": start,
                    "endDate": end,
                    "metrics": "views,shares,averageViewDuration,averageViewPercentage",
                    "filters": f"video=={video_id}",
                },
                "youtube analytics",
            )
        except (AuthRevoked, PostNotFound):
            return {}  # Analytics scope missing or no data: counters from the Data API still stand.
        rows = body.get("rows") or []
        if not rows:
            return {}
        names = [h["name"] for h in body.get("columnHeaders", [])]
        return dict(zip(names, rows[0], strict=False))

    def list_recent_posts(self, creds: Credentials, limit: int) -> list[AccountPost]:
        ch = self._get(
            f"{DATA_API}/channels", creds, {"part": "contentDetails", "mine": "true"}, "youtube channels.list"
        )
        items = ch.get("items") or []
        if not items:
            return []
        uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        pl = self._get(
            f"{DATA_API}/playlistItems",
            creds,
            {"part": "contentDetails", "playlistId": uploads, "maxResults": min(limit, 50)},
            "youtube playlistItems.list",
        )
        ids = [i["contentDetails"]["videoId"] for i in pl.get("items", [])]
        if not ids:
            return []
        out = []
        for v in self._videos(creds, ids):
            published = _ts(v.get("snippet", {}).get("publishedAt"))
            if published is None:
                continue
            dur = parse_duration(v.get("contentDetails", {}).get("duration"))
            out.append(
                AccountPost(
                    platform_post_id=v["id"],
                    published_at=published,
                    views=to_int(v.get("statistics", {}).get("viewCount")),
                    shares=None,  # Data API has no share count; the baseline uses tracked posts for shares.
                    is_short_form=dur is not None and dur <= SHORTS_MAX_S,
                )
            )
        return out

    def resolve_url(self, creds: Credentials, url: str) -> str | None:
        m = _VIDEO_ID.search(url)
        return m.group(1) if m else None

    def refresh(self, creds: Credentials) -> RefreshedTokens:
        if not (self._client_id and self._client_secret and creds.refresh_token):
            raise AuthRevoked("youtube: no refresh token or GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET not set")
        resp = self._http.post(
            TOKEN_URL,
            data={
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "refresh_token": creds.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if resp.status_code in (400, 401):
            raise AuthRevoked(f"youtube token refresh: {resp.text[:200]}")
        body = check(resp, what="youtube token refresh")
        # Google keeps the same refresh token unless it returns a new one.
        return RefreshedTokens(
            body["access_token"], body.get("refresh_token"), to_int(body.get("expires_in"))
        )


def _error_reason(resp: httpx.Response) -> str | None:
    try:
        errors = resp.json().get("error", {}).get("errors") or [{}]
        reason = errors[0].get("reason")
        return str(reason) if reason else None
    except ValueError:
        return None
