"""Read a creator's connected account: recent posts with views and engagement, for vetting.

Tokens are stored encrypted by the web app (apps/web/src/lib/creator/social-accounts.ts) with no
associated data, the same format the outcome-tracking pollers read. Accounts whose platform_account_id starts
with "mock_" were connected in OAUTH_MODE=mock and get deterministic synthetic posts instead of
API calls, so the portal runs end to end without platform keys.

Endpoints (checked Dec 2026): Instagram API with Instagram Login (graph.instagram.com, media and
media insights "views"), TikTok Display API (v2/video/list), YouTube Data API v3 (uploads playlist,
videos.list statistics).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .crypto import decrypt, encrypt
from .vetting import PostStat

IG_GRAPH = "https://graph.instagram.com"
MAX_POSTS = 30


class SocialApiError(Exception):
    """A platform call failed. retryable=False when retrying can't help (revoked token, bad scope)."""

    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class Account:
    id: str
    platform: str
    platform_account_id: str
    handle: str | None
    follower_count: int | None
    access_token_enc: bytes | None
    refresh_token_enc: bytes | None
    token_expires_at: datetime | None


def token_aad(platform: str, platform_account_id: str) -> bytes:
    """Associated data for token encryption: none, shared with apps/web and media.outcomes."""
    return b""


def is_mock(account: Account) -> bool:
    return account.platform_account_id.startswith("mock_")


def _http(
    url: str,
    *,
    method: str = "GET",
    data: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    form: bool = False,
) -> Any:
    body: bytes | None = None
    hdrs = dict(headers or {})
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            hdrs["content-type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            hdrs["content-type"] = "application/json"
    req = urllib.request.Request(url, data=body, method=method, headers=hdrs)  # noqa: S310 (https URLs we build)
    try:
        with urllib.request.urlopen(req, timeout=30) as res:  # noqa: S310
            return json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        # 400/401/403 mean the token or scopes are wrong: the creator has to reconnect.
        raise SocialApiError(
            f"{e.code} from {urllib.parse.urlsplit(url).netloc}: {detail}", retryable=e.code >= 429
        ) from e
    except urllib.error.URLError as e:
        raise SocialApiError(f"network error: {e.reason}") from e


def _parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00").replace("+0000", "+00:00"))


# --- token handling -------------------------------------------------------------------------


@dataclass
class Tokens:
    access: str
    refresh: str | None
    expires_at: datetime | None
    changed: bool = False


def _refresh(platform: str, tokens: Tokens) -> Tokens:
    env = os.environ
    if platform == "instagram":
        r = _http(
            f"{IG_GRAPH}/refresh_access_token?"
            + urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": tokens.access})
        )
        refresh = None
    elif platform == "tiktok":
        if not tokens.refresh:
            raise SocialApiError(
                "TikTok account has no refresh token; the creator must reconnect", retryable=False
            )
        r = _http(
            "https://open.tiktokapis.com/v2/oauth/token/",
            method="POST",
            form=True,
            data={
                "client_key": env.get("TIKTOK_CLIENT_KEY", ""),
                "client_secret": env.get("TIKTOK_CLIENT_SECRET", ""),
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh,
            },
        )
        refresh = r.get("refresh_token") or tokens.refresh
    else:
        if not tokens.refresh:
            raise SocialApiError(
                "YouTube account has no refresh token; the creator must reconnect", retryable=False
            )
        r = _http(
            "https://oauth2.googleapis.com/token",
            method="POST",
            form=True,
            data={
                "client_id": env.get("GOOGLE_CLIENT_ID", ""),
                "client_secret": env.get("GOOGLE_CLIENT_SECRET", ""),
                "grant_type": "refresh_token",
                "refresh_token": tokens.refresh,
            },
        )
        refresh = tokens.refresh
    if "access_token" not in r:
        raise SocialApiError(f"token refresh failed for {platform}", retryable=False)
    expires = datetime.now(UTC) + timedelta(seconds=int(r["expires_in"])) if r.get("expires_in") else None
    return Tokens(access=r["access_token"], refresh=refresh, expires_at=expires, changed=True)


def usable_tokens(account: Account, key_b64: str) -> Tokens:
    """Decrypt the account's tokens, refreshing them if they expire within 5 minutes."""
    if not account.access_token_enc:
        raise SocialApiError("account has no token (disconnected)", retryable=False)
    aad = token_aad(account.platform, account.platform_account_id)
    tokens = Tokens(
        access=decrypt(bytes(account.access_token_enc), key_b64, aad),
        refresh=decrypt(bytes(account.refresh_token_enc), key_b64, aad)
        if account.refresh_token_enc
        else None,
        expires_at=account.token_expires_at,
    )
    if tokens.expires_at and tokens.expires_at - datetime.now(UTC) < timedelta(minutes=5):
        tokens = _refresh(account.platform, tokens)
    return tokens


def encrypt_tokens(account: Account, tokens: Tokens, key_b64: str) -> tuple[bytes, bytes | None]:
    aad = token_aad(account.platform, account.platform_account_id)
    return encrypt(tokens.access, key_b64, aad), (
        encrypt(tokens.refresh, key_b64, aad) if tokens.refresh else None
    )


# --- recent posts ---------------------------------------------------------------------------


def _instagram_posts(token: str) -> tuple[list[PostStat], int | None]:
    q = urllib.parse.urlencode({"fields": "followers_count", "access_token": token})
    me = _http(f"{IG_GRAPH}/me?{q}")
    q = urllib.parse.urlencode(
        {
            "fields": "id,media_product_type,timestamp,like_count,comments_count",
            "limit": MAX_POSTS,
            "access_token": token,
        }
    )
    media = _http(f"{IG_GRAPH}/me/media?{q}").get("data", [])
    posts: list[PostStat] = []
    for m in media:
        if m.get("media_product_type") not in ("REELS", "FEED"):
            continue
        views: int | None = None
        shares = 0
        try:
            q = urllib.parse.urlencode({"metric": "views,shares", "access_token": token})
            for item in _http(f"{IG_GRAPH}/{m['id']}/insights?{q}").get("data", []):
                value = (
                    item.get("values", [{}])[0].get("value")
                    if item.get("values")
                    else item.get("total_value", {}).get("value")
                )
                if item.get("name") == "views":
                    views = int(value or 0)
                elif item.get("name") == "shares":
                    shares = int(value or 0)
        except SocialApiError:
            continue  # insights unavailable for this media (e.g. posted before switching to professional)
        posts.append(
            PostStat(
                _parse_ts(m["timestamp"]),
                views,
                int(m.get("like_count") or 0),
                int(m.get("comments_count") or 0),
                shares,
            )
        )
    return posts, me.get("followers_count")


def _tiktok_posts(token: str) -> tuple[list[PostStat], int | None]:
    auth = {"authorization": f"Bearer {token}"}
    user = _http("https://open.tiktokapis.com/v2/user/info/?fields=follower_count", headers=auth)
    fields = "id,create_time,view_count,like_count,comment_count,share_count"
    r = _http(
        f"https://open.tiktokapis.com/v2/video/list/?fields={fields}",
        method="POST",
        data={"max_count": 20},
        headers=auth,
    )
    posts = [
        PostStat(
            datetime.fromtimestamp(int(v["create_time"]), UTC),
            int(v.get("view_count") or 0),
            int(v.get("like_count") or 0),
            int(v.get("comment_count") or 0),
            int(v.get("share_count") or 0),
        )
        for v in r.get("data", {}).get("videos", [])
    ]
    return posts, user.get("data", {}).get("user", {}).get("follower_count")


def _youtube_posts(token: str) -> tuple[list[PostStat], int | None]:
    auth = {"authorization": f"Bearer {token}"}
    api = "https://www.googleapis.com/youtube/v3"
    ch = _http(f"{api}/channels?part=contentDetails,statistics&mine=true", headers=auth).get("items", [])
    if not ch:
        raise SocialApiError("no YouTube channel on this account", retryable=False)
    stats = ch[0].get("statistics", {})
    subs = None if stats.get("hiddenSubscriberCount") else int(stats.get("subscriberCount") or 0)
    uploads = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items = _http(
        f"{api}/playlistItems?part=contentDetails&maxResults={MAX_POSTS}&playlistId={uploads}", headers=auth
    ).get("items", [])
    ids = ",".join(i["contentDetails"]["videoId"] for i in items)
    if not ids:
        return [], subs
    vids = _http(f"{api}/videos?part=statistics,snippet&id={ids}", headers=auth).get("items", [])
    posts = [
        PostStat(
            _parse_ts(v["snippet"]["publishedAt"]),
            int(v["statistics"].get("viewCount") or 0),
            int(v["statistics"].get("likeCount") or 0),
            int(v["statistics"].get("commentCount") or 0),
            0,
        )
        for v in vids
    ]
    return posts, subs


def mock_posts(account: Account, now: datetime) -> tuple[list[PostStat], int | None]:
    """Deterministic synthetic history. 'bot' in the handle gives bought-looking views."""
    handle = (account.handle or account.platform_account_id).lower()
    rng = random.Random(int(hashlib.sha256(handle.encode()).hexdigest()[:12], 16))  # noqa: S311 (test data)
    followers = account.follower_count or 5_000
    posts: list[PostStat] = []
    for i in range(20):
        posted = now - timedelta(days=3 * i + rng.random())
        if "bot" in handle:
            views = int(followers * rng.uniform(0.002, 0.01)) if i % 5 else int(followers * 2.5)
            posts.append(PostStat(posted, views, int(views * 0.001), 0, 0))
        else:
            views = int(followers * rng.uniform(0.08, 0.6))
            er = rng.uniform(0.03, 0.08)
            likes = int(views * er * 0.85)
            posts.append(PostStat(posted, views, likes, int(views * er * 0.1), int(views * er * 0.05)))
    return posts, followers


def recent_posts(
    account: Account, access_token: str | None, now: datetime
) -> tuple[list[PostStat], int | None]:
    """Recent posts and the current follower count."""
    if is_mock(account):
        return mock_posts(account, now)
    if not access_token:
        raise SocialApiError("no access token", retryable=False)
    if account.platform == "instagram":
        return _instagram_posts(access_token)
    if account.platform == "tiktok":
        return _tiktok_posts(access_token)
    if account.platform == "youtube":
        return _youtube_posts(access_token)
    raise SocialApiError(f"unknown platform {account.platform}", retryable=False)
