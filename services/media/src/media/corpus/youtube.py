"""YouTube Data API v3 client for public data (API key, no OAuth). Every call goes through the quota ledger.

Costs: search.list 100 units per page of 50; videos.list, channels.list and playlistItems.list 1 unit each.
There is no Shorts flag in the API, so a Short is a video of at most CORPUS_MAX_SHORT_S seconds whose player
embed is not landscape (part=player with maxHeight returns embed dimensions in the video's aspect ratio).
Since March 2025 Shorts view counts count every start or replay.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from .quota import Ledger, QuotaExhausted

BASE = "https://www.googleapis.com/youtube/v3"
_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$")


def parse_duration(iso: str | None) -> float | None:
    if not iso:
        return None
    m = _DUR.match(iso)
    if not m:
        return None
    d, h, mi, s = (float(x) if x else 0.0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


@dataclass
class YTVideo:
    id: str
    channel_id: str
    channel_title: str | None
    title: str | None
    description: str | None
    published_at: datetime | None
    duration_s: float | None
    views: int | None
    likes: int | None
    comments: int | None
    embed_w: int | None = None
    embed_h: int | None = None
    tags: list[str] = field(default_factory=list)

    def is_short(self, max_s: float) -> bool:
        if self.duration_s is None or self.duration_s > max_s:
            return False
        # Unknown aspect counts as a Short; a known landscape embed does not.
        return not (self.embed_w and self.embed_h and self.embed_w > self.embed_h)


@dataclass
class YTChannel:
    id: str
    title: str | None
    handle: str | None
    subscribers: int | None
    uploads_playlist: str | None


class YouTubeError(Exception):
    pass


class YouTubeClient:
    def __init__(self, api_key: str, ledger: Ledger, http: httpx.Client | None = None) -> None:
        self._key = api_key
        self.ledger = ledger
        self._http = http or httpx.Client(timeout=30.0)

    def _get(self, op: str, params: dict[str, Any], key: str | None = None) -> dict[str, Any]:
        self.ledger.spend("youtube", op, key)
        r = self._http.get(f"{BASE}/{op}", params=params, headers={"X-goog-api-key": self._key})
        if r.status_code == 403 and "quota" in r.text.lower():
            raise QuotaExhausted("YouTube reported quotaExceeded")
        if r.status_code >= 400:
            raise YouTubeError(f"{op} {r.status_code}: {r.text[:300]}")
        return r.json()  # type: ignore[no-any-return]

    def search(
        self,
        query: str,
        published_after: datetime,
        published_before: datetime,
        page_token: str | None = None,
        region: str | None = "US",
        language: str | None = "en",
    ) -> tuple[list[str], str | None]:
        params: dict[str, Any] = {
            "part": "id",
            "type": "video",
            "q": query,
            "videoDuration": "short",  # under 4 minutes; Shorts are filtered later by length and aspect
            "order": "viewCount",
            "maxResults": 50,
            "publishedAfter": published_after.isoformat().replace("+00:00", "Z"),
            "publishedBefore": published_before.isoformat().replace("+00:00", "Z"),
        }
        if region:
            params["regionCode"] = region
        if language:
            params["relevanceLanguage"] = language
        if page_token:
            params["pageToken"] = page_token
        data = self._get("search", params, key=query)
        ids = [it["id"]["videoId"] for it in data.get("items", []) if it.get("id", {}).get("videoId")]
        return ids, data.get("nextPageToken")

    def videos(self, ids: list[str]) -> list[YTVideo]:
        out: list[YTVideo] = []
        for i in range(0, len(ids), 50):
            batch = ids[i : i + 50]
            data = self._get(
                "videos",
                {
                    "part": "snippet,statistics,contentDetails,player",
                    "id": ",".join(batch),
                    "maxHeight": 8192,
                    "maxResults": 50,
                },
            )
            for it in data.get("items", []):
                sn, st = it.get("snippet", {}), it.get("statistics", {})
                pl = it.get("player", {})
                pub = sn.get("publishedAt")
                out.append(
                    YTVideo(
                        id=it["id"],
                        channel_id=sn.get("channelId", ""),
                        channel_title=sn.get("channelTitle"),
                        title=sn.get("title"),
                        description=sn.get("description"),
                        published_at=datetime.fromisoformat(pub.replace("Z", "+00:00")) if pub else None,
                        duration_s=parse_duration(it.get("contentDetails", {}).get("duration")),
                        views=_int(st.get("viewCount")),
                        likes=_int(st.get("likeCount")),
                        comments=_int(st.get("commentCount")),
                        embed_w=_int(pl.get("embedWidth")),
                        embed_h=_int(pl.get("embedHeight")),
                        tags=list(sn.get("tags") or []),
                    )
                )
        return out

    def channels(self, ids: list[str]) -> list[YTChannel]:
        out: list[YTChannel] = []
        for i in range(0, len(ids), 50):
            data = self._get(
                "channels",
                {
                    "part": "snippet,statistics,contentDetails",
                    "id": ",".join(ids[i : i + 50]),
                    "maxResults": 50,
                },
            )
            for it in data.get("items", []):
                sn, st = it.get("snippet", {}), it.get("statistics", {})
                hidden = st.get("hiddenSubscriberCount")
                out.append(
                    YTChannel(
                        id=it["id"],
                        title=sn.get("title"),
                        handle=sn.get("customUrl"),
                        subscribers=None if hidden else _int(st.get("subscriberCount")),
                        uploads_playlist=it.get("contentDetails", {})
                        .get("relatedPlaylists", {})
                        .get("uploads"),
                    )
                )
        return out

    def recent_uploads(self, playlist_id: str, n: int = 50) -> list[str]:
        data = self._get(
            "playlistItems",
            {"part": "contentDetails", "playlistId": playlist_id, "maxResults": min(n, 50)},
            key=playlist_id,
        )
        return [
            it["contentDetails"]["videoId"]
            for it in data.get("items", [])
            if it.get("contentDetails", {}).get("videoId")
        ]
