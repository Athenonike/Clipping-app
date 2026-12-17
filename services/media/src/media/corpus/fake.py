"""Deterministic fake YouTube Data API and Instagram Graph API (CORPUS_FAKE_APIS=1): an httpx transport that
serves a made-up world, so the real clients, parsing, quota ledger, labelling and pattern mining can all run
without API access. One effect is planted: a POV hook that names a pain gets about 3x the account's normal
views, and list hooks do worse. A working pipeline must find those two and nothing much else."""

from __future__ import annotations

import hashlib
import json
import math
import random
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

N_CHANNELS = 80
VIDEOS_PER_CHANNEL = 40

_OPENERS = {
    "pov": ["POV: you finally {x}", "POV: your friend shows you {x}", "POV: it's 2am and you {x}"],
    "list": ["3 apps that {x}", "5 tools to {x}", "7 websites that {x}"],
    "curiosity": ["Nobody tells you how to {x}", "The secret to {x}", "Why nobody can {x}"],
    "challenge": ["I tried to {x} for 30 days", "Can you {x} in one minute?"],
    "comparison": ["Cheap vs expensive way to {x}", "This vs that: {x}"],
    "demo_first": ["Watch this {x}", "This is how I {x}"],
}
_X = ["plan my week", "save money", "learn faster", "edit videos", "get fit at home", "track habits"]
_PAIN = ["tired of wasting hours", "stuck and frustrated", "making this mistake"]


def _rng(*parts: object) -> random.Random:
    h = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return random.Random(int(h[:16], 16))  # noqa: S311 - fake data, not security


def _video(vid: str, now: datetime) -> dict[str, Any]:
    ch, k = vid.rsplit("_", 1)
    r = _rng("v", vid)
    kind = r.choice(list(_OPENERS))
    pain = r.random() < 0.35
    title = r.choice(_OPENERS[kind]).format(x=r.choice(_X))
    if pain:
        title += f", {r.choice(_PAIN)}"
    base = math.exp(_rng("c", ch).uniform(7.5, 12.0))  # channel's normal views
    mult = math.exp(r.gauss(0, 0.45))
    if kind == "pov" and pain:
        mult *= 3.0
    if kind == "list":
        mult *= 0.6
    published = now - timedelta(days=8 + int(k) * 4 + r.randint(0, 3))
    dur = r.choice([12, 22, 28, 45, 58])
    return {
        "id": vid,
        "snippet": {
            "channelId": ch,
            "channelTitle": f"Fake {ch}",
            "title": title + " #shorts",
            "description": f"{title}. Link in bio #tips",
            "publishedAt": published.isoformat().replace("+00:00", "Z"),
        },
        "statistics": {
            "viewCount": str(int(base * mult)),
            "likeCount": str(int(base * mult / 25)),
            "commentCount": "12",
        },
        "contentDetails": {"duration": f"PT{dur}S"},
        "player": {"embedWidth": "405", "embedHeight": "720"},
    }


def _ids_for_query(q: str) -> list[str]:
    r = _rng("q", q)
    return [f"UCfake{r.randrange(N_CHANNELS):03d}_{r.randrange(VIDEOS_PER_CHANNEL)}" for _ in range(50)]


class FakeWorld:
    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime.now(UTC)
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlparse(str(request.url))
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        path = url.path.rstrip("/").split("/")[-1]
        self.calls.append(path)
        if url.netloc == "www.googleapis.com":
            return httpx.Response(200, json=self._youtube(path, q))
        if url.netloc == "graph.facebook.com":
            return httpx.Response(200, json=self._instagram(url.path, q))
        if url.netloc == "api.apify.com":
            if not request.headers.get("authorization", "").startswith("Bearer "):
                return httpx.Response(401, json={"error": {"type": "token-not-provided"}})
            items = self._apify(json.loads(request.content or b"{}"))
            return httpx.Response(200, json=items[: int(q.get("maxItems", len(items)))])
        return httpx.Response(404, json={"error": "unknown host"})

    def _youtube(self, op: str, q: dict[str, str]) -> dict[str, Any]:
        if op == "search":
            return {"items": [{"id": {"videoId": i}} for i in _ids_for_query(q.get("q", ""))]}
        if op == "videos":
            # Ids outside the fake world behave like deleted or private videos: not returned.
            return {
                "items": [_video(i, self.now) for i in q["id"].split(",") if i.startswith("UC") and "_" in i]
            }
        if op == "channels":
            return {
                "items": [
                    {
                        "id": c,
                        "snippet": {"title": f"Fake {c}", "customUrl": f"@{c.lower()}"},
                        "statistics": {"subscriberCount": str(_rng("s", c).randint(1_000, 900_000))},
                        "contentDetails": {"relatedPlaylists": {"uploads": "UU" + c[2:]}},
                    }
                    for c in q["id"].split(",")
                    if c
                ]
            }
        if op == "playlistItems":
            ch = "UC" + q["playlistId"][2:]
            return {
                "items": [{"contentDetails": {"videoId": f"{ch}_{k}"}} for k in range(VIDEOS_PER_CHANNEL)]
            }
        return {"items": []}

    def _instagram(self, path: str, q: dict[str, str]) -> dict[str, Any]:
        if path.endswith("/ig_hashtag_search"):
            return {"data": [{"id": "h" + hashlib.sha1(q["q"].encode()).hexdigest()[:10]}]}  # noqa: S324
        if path.endswith("/top_media"):
            tag = path.split("/")[-2]
            return {"data": [self._ig_media(f"{tag}_{i}") for i in range(20)]}
        fields = q.get("fields", "")
        if fields.startswith("business_discovery.username("):
            user = fields[len("business_discovery.username(") : fields.index(")")]
            return {
                "business_discovery": {
                    "id": "ig_" + user,
                    "username": user,
                    "followers_count": _rng("f", user).randint(5_000, 500_000),
                    "media": {"data": [self._ig_media(f"{user}_{i}") for i in range(30)]},
                }
            }
        return {}

    def _ig_media(self, mid: str) -> dict[str, Any]:
        v = _video("UCig" + mid.replace("_", "x") + "_" + str(int(_rng("k", mid).random() * 30)), self.now)
        views = int(v["statistics"]["viewCount"])
        return {
            "id": mid,
            "caption": v["snippet"]["title"].replace(" #shorts", "") + "\n#tips #apps",
            "like_count": views // 20,
            "comments_count": 9,
            "view_count": views,
            "media_type": "VIDEO",
            "permalink": f"https://www.instagram.com/reel/{mid}/",
            "timestamp": v["snippet"]["publishedAt"].replace("Z", "+0000"),
        }

    # Apify Instagram Scraper (apify/instagram-scraper) items. Hashtag pages surface 12 accounts per tag; each
    # account's Reels follow the same planted effects as the YouTube world. Accounts whose name ends in "7"
    # are private, those ending in "5" caption in Arabic script.
    def _apify(self, inp: dict[str, Any]) -> list[dict[str, Any]]:
        urls = inp.get("directUrls") or []
        kind = inp.get("resultsType", "posts")
        limit = int(inp.get("resultsLimit") or 20)
        out: list[dict[str, Any]] = []
        for u in urls:
            parts = [p for p in urlparse(u).path.split("/") if p]
            if parts[:2] == ["explore", "tags"]:
                tag = parts[2]
                r = _rng("tag", tag)
                for _ in range(limit):
                    user = f"ap_{tag[:6]}_{r.randrange(12)}"
                    out.append(self._apify_reel(user, r.randrange(VIDEOS_PER_CHANNEL)))
            elif kind == "details":
                user = parts[0]
                out.append(
                    {
                        "id": "pk" + hashlib.sha1(user.encode()).hexdigest()[:8],  # noqa: S324
                        "username": user,
                        "followersCount": _rng("f", user).randint(2_000, 400_000),
                        "private": user.endswith("7"),
                    }
                )
            else:
                user = parts[0]
                out.extend(self._apify_reel(user, k) for k in range(min(limit, VIDEOS_PER_CHANNEL)))
        return out

    def _apify_reel(self, user: str, k: int) -> dict[str, Any]:
        v = _video(f"UCap{user}_{k}", self.now)
        views = int(v["statistics"]["viewCount"])
        cap = v["snippet"]["title"].replace(" #shorts", "")
        if user.endswith("5"):
            cap = "اسم التطبيق دراسة"
        code = "C" + hashlib.sha1(f"{user}_{k}".encode()).hexdigest()[:10]  # noqa: S324
        return {
            "id": str(int(hashlib.sha1(code.encode()).hexdigest()[:15], 16)),  # noqa: S324
            "shortCode": code,
            "type": "Video",
            "productType": "clips",
            "url": f"https://www.instagram.com/reel/{code}/",
            "caption": cap + "\n#tips #apps",
            "timestamp": v["snippet"]["publishedAt"],
            "videoPlayCount": views,
            "likesCount": views // 20,
            "commentsCount": 9,
            "videoDuration": float(v["contentDetails"]["duration"][2:-1]),
            "ownerUsername": user,
            "ownerId": "pk" + hashlib.sha1(user.encode()).hexdigest()[:8],  # noqa: S324
            "isPinned": False,
        }

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))
