"""TikTok through the Display API (scope video.list): counters for the creator's own public videos.

The Display API has views, likes, comments and shares, but no watch time or reach.
Access tokens last 24 hours; refresh tokens last a year and may rotate on refresh.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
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

API = "https://open.tiktokapis.com/v2"
_VIDEO_ID = re.compile(r"/(?:video|photo)/(\d{8,})")
FIELDS = "id,create_time,duration,view_count,like_count,comment_count,share_count"


class TikTokClient:
    platform = "tiktok"

    def __init__(
        self,
        client_key: str | None,
        client_secret: str | None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._key, self._secret = client_key, client_secret
        self._http = new_client(transport)

    def _post(self, path: str, creds: Credentials, body: dict[str, Any], what: str) -> dict[str, Any]:
        resp = self._http.post(
            f"{API}/{path}",
            params={"fields": FIELDS},
            json=body,
            headers={"Authorization": f"Bearer {creds.access_token}"},
        )
        if resp.status_code in (400, 401, 403):
            _raise_tiktok_error(resp, what)
        out = check(resp, what=what)
        code = (out.get("error") or {}).get("code", "ok")
        if code != "ok":
            _raise_code(code, f"{what}: {code}")
        data: dict[str, Any] = out.get("data") or {}
        return data

    def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
        data = self._post(
            "video/query/", creds, {"filters": {"video_ids": [platform_post_id]}}, "tiktok video query"
        )
        videos = data.get("videos") or []
        if not videos:
            raise PostNotFound(f"tiktok video {platform_post_id}")
        v = videos[0]
        return PostMetrics(
            views=to_int(v.get("view_count")),
            likes=to_int(v.get("like_count")),
            comments=to_int(v.get("comment_count")),
            shares=to_int(v.get("share_count")),
            published_at=_ts(v.get("create_time")),
            raw={"video": v},
        )

    def list_recent_posts(self, creds: Credentials, limit: int) -> list[AccountPost]:
        out: list[AccountPost] = []
        cursor: int | None = None
        while len(out) < limit:
            body: dict[str, Any] = {"max_count": 20}
            if cursor is not None:
                body["cursor"] = cursor
            data = self._post("video/list/", creds, body, "tiktok video list")
            for v in data.get("videos") or []:
                published = _ts(v.get("create_time"))
                if published is not None:
                    out.append(
                        AccountPost(
                            str(v["id"]),
                            published,
                            to_int(v.get("view_count")),
                            to_int(v.get("share_count")),
                            is_short_form=True,
                        )
                    )
            if not data.get("has_more"):
                break
            cursor = data.get("cursor")
        return out[:limit]

    def resolve_url(self, creds: Credentials, url: str) -> str | None:
        # Short links (vm.tiktok.com/...) redirect to the full URL; the creator portal should store that one.
        m = _VIDEO_ID.search(url)
        return m.group(1) if m else None

    def refresh(self, creds: Credentials) -> RefreshedTokens:
        if not (self._key and self._secret and creds.refresh_token):
            raise AuthRevoked("tiktok: no refresh token or TIKTOK_CLIENT_KEY/TIKTOK_CLIENT_SECRET not set")
        resp = self._http.post(
            f"{API}/oauth/token/",
            data={
                "client_key": self._key,
                "client_secret": self._secret,
                "grant_type": "refresh_token",
                "refresh_token": creds.refresh_token,
            },
        )
        body = check(resp, what="tiktok token refresh") if resp.status_code < 400 else {}
        if "access_token" not in body:
            raise AuthRevoked(f"tiktok token refresh: {resp.text[:200]}")
        return RefreshedTokens(
            body["access_token"], body.get("refresh_token"), to_int(body.get("expires_in"))
        )


def _raise_tiktok_error(resp: httpx.Response, what: str) -> None:
    try:
        code = (resp.json().get("error") or {}).get("code", "")
    except ValueError:
        code = ""
    _raise_code(code or f"http_{resp.status_code}", f"{what}: {code or resp.status_code}")


def _raise_code(code: str, msg: str) -> None:
    if code in ("access_token_invalid", "http_401"):
        raise AuthExpired(msg)
    if code == "rate_limit_exceeded":
        raise RateLimited(msg)
    if code in ("scope_not_authorized", "scope_permission_missed", "http_403"):
        raise AuthRevoked(msg)
    raise PlatformError(msg)


def _ts(v: Any) -> datetime | None:
    n = to_int(v)
    return datetime.fromtimestamp(n, UTC) if n else None
