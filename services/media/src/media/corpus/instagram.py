"""Instagram Graph API client (Instagram API with Facebook Login) for public data via our own professional
account: Business Discovery (other business/creator accounts' recent media with counts) and Hashtag Search
(top media for a hashtag; no username, no views). Personal accounts are not reachable.

Business Discovery media fields used: id, caption, like_count, comments_count, view_count, media_type,
permalink, timestamp. view_count includes paid views. GET on a returned media id is not allowed, so a record
can only be refreshed by reading its account again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from .quota import Ledger

MEDIA_FIELDS = "id,caption,like_count,comments_count,view_count,media_type,permalink,timestamp"
HASHTAG_MEDIA_FIELDS = "id,caption,like_count,comments_count,media_type,permalink,timestamp"


@dataclass
class IGMedia:
    id: str
    caption: str | None
    likes: int | None
    comments: int | None
    views: int | None
    media_type: str | None
    permalink: str | None
    timestamp: datetime | None

    @property
    def is_video(self) -> bool:
        return self.media_type == "VIDEO"  # feed videos have been Reels since 2022


@dataclass
class IGAccount:
    username: str
    id: str | None
    followers: int | None
    media: list[IGMedia]


class InstagramError(Exception):
    pass


def _media(it: dict[str, Any]) -> IGMedia:
    ts = it.get("timestamp")
    return IGMedia(
        id=str(it["id"]),
        caption=it.get("caption"),
        likes=it.get("like_count"),
        comments=it.get("comments_count"),
        views=it.get("view_count"),
        media_type=it.get("media_type"),
        permalink=it.get("permalink"),
        timestamp=datetime.fromisoformat(ts.replace("Z", "+00:00").replace("+0000", "+00:00"))
        if ts
        else None,
    )


class InstagramClient:
    def __init__(
        self,
        user_id: str,
        token: str,
        ledger: Ledger,
        version: str = "v25.0",
        http: httpx.Client | None = None,
    ) -> None:
        self.user_id, self._token, self.ledger = user_id, token, ledger
        self.base = f"https://graph.facebook.com/{version}"
        self._http = http or httpx.Client(timeout=30.0)

    def _get(self, path: str, params: dict[str, Any], op: str, key: str | None) -> dict[str, Any]:
        self.ledger.spend("instagram", op, key)
        r = self._http.get(f"{self.base}/{path}", params={**params, "access_token": self._token})
        if r.status_code >= 400:
            raise InstagramError(f"{op} {r.status_code}: {r.text[:300]}")
        return r.json()  # type: ignore[no-any-return]

    def business_discovery(self, username: str, limit: int = 50) -> IGAccount:
        fields = (
            f"business_discovery.username({username})"
            f"{{id,username,followers_count,media.limit({limit}){{{MEDIA_FIELDS}}}}}"
        )
        data = self._get(self.user_id, {"fields": fields}, "business_discovery", username)
        bd = data.get("business_discovery") or {}
        return IGAccount(
            username=bd.get("username", username),
            id=bd.get("id"),
            followers=bd.get("followers_count"),
            media=[_media(m) for m in (bd.get("media") or {}).get("data", [])],
        )

    def hashtag_top_media(self, tag: str) -> list[IGMedia]:
        found = self._get("ig_hashtag_search", {"user_id": self.user_id, "q": tag}, "hashtag_search", tag)
        items = found.get("data") or []
        if not items:
            return []
        data = self._get(
            f"{items[0]['id']}/top_media",
            {"user_id": self.user_id, "fields": HASHTAG_MEDIA_FIELDS, "limit": 50},
            "hashtag_top_media",
            tag,
        )
        return [_media(m) for m in data.get("data", [])]
