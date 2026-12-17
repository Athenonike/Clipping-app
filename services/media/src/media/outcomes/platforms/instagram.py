"""Instagram Reels through the Instagram API with Instagram Login (graph.instagram.com).

Insights need instagram_business_basic + instagram_business_manage_insights on a professional account.
Meta says insights can lag up to 48 hours and come back as an empty list (not zero) until ready, so an early
snapshot may have no views; the 72 h label waits for them.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import httpx

from .base import (
    AccountPost,
    AuthExpired,
    AuthRevoked,
    Credentials,
    PlatformError,
    PostMetrics,
    PostNotFound,
    RateLimited,
    RefreshedTokens,
)
from .http import check, new_client, to_int

REELS_METRICS = [
    "views",
    "reach",
    "likes",
    "comments",
    "shares",
    "saved",
    "ig_reels_avg_watch_time",
    "reels_skip_rate",
]
BASIC_METRICS = ["views", "reach", "likes", "comments", "shares", "saved"]
_SHORTCODE = re.compile(r"instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:reels?|p|tv)/([A-Za-z0-9_-]+)")
_RATE_LIMIT_CODES = {4, 17, 32, 613, 80002}


class InstagramClient:
    platform = "instagram"

    def __init__(
        self,
        host: str = "https://graph.instagram.com",
        version: str = "v26.0",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._base = f"{host.rstrip('/')}/{version}"
        self._host = host.rstrip("/")
        self._http = new_client(transport)

    def _get(self, path: str, creds: Credentials, params: dict[str, Any], what: str) -> dict[str, Any]:
        resp = self._http.get(f"{self._base}/{path}", params={**params, "access_token": creds.access_token})
        if resp.status_code in (400, 403):
            _raise_graph_error(resp, what)
        return check(resp, what=what)

    def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
        media = self._get(
            platform_post_id,
            creds,
            {"fields": "id,media_type,media_product_type,timestamp,like_count,comments_count,permalink"},
            "instagram media",
        )
        insights = self._insights(creds, platform_post_id, media.get("media_product_type") == "REELS")
        watch_ms = insights.get("ig_reels_avg_watch_time")
        skip = insights.get("reels_skip_rate")
        return PostMetrics(
            views=to_int(insights.get("views")),
            reach=to_int(insights.get("reach")),
            likes=to_int(insights.get("likes", media.get("like_count"))),
            comments=to_int(insights.get("comments", media.get("comments_count"))),
            shares=to_int(insights.get("shares")),
            saves=to_int(insights.get("saved")),
            avg_watch_s=watch_ms / 1000.0 if isinstance(watch_ms, int | float) else None,
            skip_rate_3s=_fraction(skip),
            published_at=_ts(media.get("timestamp")),
            raw={"media": media, "insights": insights},
        )

    def _insights(self, creds: Credentials, media_id: str, is_reel: bool) -> dict[str, Any]:
        metrics = REELS_METRICS if is_reel else BASIC_METRICS
        try:
            body = self._get(
                f"{media_id}/insights", creds, {"metric": ",".join(metrics)}, "instagram insights"
            )
        except PlatformError:
            if metrics is BASIC_METRICS:
                raise
            # A metric this media type does not support fails the whole call; retry with the core set.
            body = self._get(
                f"{media_id}/insights", creds, {"metric": ",".join(BASIC_METRICS)}, "instagram insights"
            )
        out: dict[str, Any] = {}
        for item in body.get("data", []):
            value = (item.get("total_value") or {}).get("value")
            if value is None and item.get("values"):
                value = item["values"][0].get("value")
            out[item["name"]] = value
        return out

    def list_recent_posts(self, creds: Credentials, limit: int) -> list[AccountPost]:
        body = self._get(
            "me/media",
            creds,
            {"fields": "id,media_product_type,timestamp", "limit": min(limit, 100)},
            "instagram media list",
        )
        out = []
        for m in body.get("data", [])[:limit]:
            published = _ts(m.get("timestamp"))
            if published is None:
                continue
            is_reel = m.get("media_product_type") == "REELS"
            views = shares = None
            if is_reel:
                ins = self._insights(creds, m["id"], True)
                views, shares = to_int(ins.get("views")), to_int(ins.get("shares"))
            out.append(AccountPost(m["id"], published, views, shares, is_short_form=is_reel))
        return out

    def resolve_url(self, creds: Credentials, url: str) -> str | None:
        """Instagram URLs carry a shortcode, not the media id: match it against the account's recent media."""
        m = _SHORTCODE.search(url)
        if not m:
            return None
        body = self._get("me/media", creds, {"fields": "id,permalink", "limit": 100}, "instagram media list")
        for media in body.get("data", []):
            pm = _SHORTCODE.search(media.get("permalink") or "")
            if pm and pm.group(1) == m.group(1):
                return str(media["id"])
        return None

    def refresh(self, creds: Credentials) -> RefreshedTokens:
        # Long-lived Instagram tokens last 60 days and refresh themselves; an expired one cannot be refreshed.
        resp = self._http.get(
            f"{self._host}/refresh_access_token",
            params={"grant_type": "ig_refresh_token", "access_token": creds.access_token},
        )
        if resp.status_code in (400, 401, 403):
            raise AuthRevoked(f"instagram token refresh: {resp.text[:200]}")
        body = check(resp, what="instagram token refresh")
        return RefreshedTokens(body["access_token"], None, to_int(body.get("expires_in")))


def _raise_graph_error(resp: httpx.Response, what: str) -> None:
    try:
        err = resp.json().get("error", {})
    except ValueError:
        return
    code, sub = err.get("code"), err.get("error_subcode")
    msg = f"{what}: {err.get('message', '')[:200]} (code {code}/{sub})"
    if code == 190:
        raise AuthExpired(msg)
    if code in _RATE_LIMIT_CODES:
        raise RateLimited(msg)
    if code == 100 and sub == 33:
        raise PostNotFound(msg)
    if code in (10, 200) or (isinstance(code, int) and 200 <= code < 300):
        raise AuthRevoked(msg)
    raise PlatformError(msg)


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    # Graph timestamps look like 2026-12-14T18:03:11+0000.
    if len(s) > 5 and s[-5] in "+-" and s[-3] != ":":
        s = s[:-2] + ":" + s[-2:]
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _fraction(v: Any) -> float | None:
    if not isinstance(v, int | float):
        return None
    f = float(v) / 100.0 if v > 1 else float(v)
    return min(max(f, 0.0), 1.0)
