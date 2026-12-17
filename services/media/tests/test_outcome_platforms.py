"""Platform pollers against recorded-shape responses (httpx.MockTransport); no network, no keys."""

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from media.outcomes.platforms import (
    AuthExpired,
    AuthRevoked,
    Credentials,
    PlatformError,
    PostNotFound,
    RateLimited,
)
from media.outcomes.platforms.instagram import InstagramClient
from media.outcomes.platforms.tiktok import TikTokClient
from media.outcomes.platforms.youtube import YouTubeClient, parse_duration

CREDS = Credentials("tok", "refresh", "acct")


def transport(fn: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(fn)


# ---- YouTube


def yt_handler(req: httpx.Request) -> httpx.Response:
    assert req.headers["authorization"] == "Bearer tok"
    if req.url.path.endswith("/videos"):
        ids = req.url.params["id"].split(",")
        items = [
            {
                "id": i,
                "snippet": {"publishedAt": "2026-12-14T10:00:00Z"},
                "contentDetails": {"duration": "PT45S" if i != "longvideo01" else "PT12M3S"},
                "statistics": {"viewCount": "12345", "likeCount": "678", "commentCount": "9"},
            }
            for i in ids
            if i != "missing0000"
        ]
        return httpx.Response(200, json={"items": items})
    if "youtubeanalytics" in req.url.host:
        assert req.url.params["filters"].startswith("video==")
        return httpx.Response(
            200,
            json={
                "columnHeaders": [
                    {"name": n} for n in ["views", "shares", "averageViewDuration", "averageViewPercentage"]
                ],
                "rows": [[12000, 55, 21, 87.5]],
            },
        )
    if req.url.path.endswith("/channels"):
        return httpx.Response(
            200, json={"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}
        )
    if req.url.path.endswith("/playlistItems"):
        return httpx.Response(
            200,
            json={"items": [{"contentDetails": {"videoId": v}} for v in ["abcdefghijk", "longvideo01"]]},
        )
    raise AssertionError(req.url)


def test_youtube_fetch_post_combines_data_and_analytics() -> None:
    m = YouTubeClient("id", "secret", transport(yt_handler)).fetch_post(CREDS, "abcdefghijk")
    assert (m.views, m.likes, m.comments, m.shares) == (12345, 678, 9, 55)
    assert m.avg_watch_s == 21 and m.completion_rate == 0.875
    assert m.published_at == datetime(2026, 12, 14, 10, tzinfo=UTC)


def test_youtube_missing_video_and_quota() -> None:
    c = YouTubeClient("id", "secret", transport(yt_handler))
    with pytest.raises(PostNotFound):
        c.fetch_post(CREDS, "missing0000")
    quota = transport(
        lambda r: httpx.Response(403, json={"error": {"errors": [{"reason": "quotaExceeded"}]}})
    )
    with pytest.raises(RateLimited):
        YouTubeClient("id", "secret", quota).fetch_post(CREDS, "abcdefghijk")
    with pytest.raises(AuthExpired):
        YouTubeClient("id", "secret", transport(lambda r: httpx.Response(401, json={}))).fetch_post(
            CREDS, "x"
        )


def test_youtube_recent_posts_marks_shorts() -> None:
    posts = YouTubeClient("id", "secret", transport(yt_handler)).list_recent_posts(CREDS, 40)
    assert [(p.platform_post_id, p.is_short_form, p.views) for p in posts] == [
        ("abcdefghijk", True, 12345),
        ("longvideo01", False, 12345),
    ]


def test_youtube_refresh_and_revoked() -> None:
    ok = transport(lambda r: httpx.Response(200, json={"access_token": "new", "expires_in": 3599}))
    t = YouTubeClient("id", "secret", ok).refresh(CREDS)
    assert (t.access_token, t.refresh_token, t.expires_in_s) == ("new", None, 3599)
    bad = transport(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(AuthRevoked):
        YouTubeClient("id", "secret", bad).refresh(CREDS)


def test_youtube_url_and_duration_parsing() -> None:
    c = YouTubeClient(None, None)
    assert c.resolve_url(CREDS, "https://youtube.com/shorts/abcdefghijk?feature=share") == "abcdefghijk"
    assert c.resolve_url(CREDS, "https://www.youtube.com/watch?v=abcdefghijk&t=3") == "abcdefghijk"
    assert c.resolve_url(CREDS, "https://youtu.be/abcdefghijk") == "abcdefghijk"
    assert c.resolve_url(CREDS, "https://example.com") is None
    assert parse_duration("PT1M5S") == 65 and parse_duration("P1DT1S") == 86401 and parse_duration("") is None


# ---- Instagram


def ig_handler(insights: list[dict] | None = None) -> Callable[[httpx.Request], httpx.Response]:  # type: ignore[type-arg]
    def fn(req: httpx.Request) -> httpx.Response:
        assert req.url.params["access_token"] == "tok"
        path = req.url.path
        if path.endswith("/insights"):
            data = (
                insights
                if insights is not None
                else [
                    {"name": "views", "period": "lifetime", "values": [{"value": 5400}]},
                    {"name": "reach", "period": "lifetime", "values": [{"value": 4000}]},
                    {"name": "shares", "period": "lifetime", "values": [{"value": 31}]},
                    {"name": "saved", "period": "lifetime", "values": [{"value": 12}]},
                    {"name": "ig_reels_avg_watch_time", "period": "lifetime", "values": [{"value": 6400}]},
                    {"name": "reels_skip_rate", "period": "lifetime", "values": [{"value": 41.5}]},
                ]
            )
            return httpx.Response(200, json={"data": data})
        if path.endswith("/me/media"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "1801",
                            "media_product_type": "REELS",
                            "timestamp": "2026-12-10T08:00:00+0000",
                            "permalink": "https://www.instagram.com/reel/DAbc123/",
                        },
                        {
                            "id": "1802",
                            "media_product_type": "FEED",
                            "timestamp": "2026-12-09T08:00:00+0000",
                            "permalink": "https://www.instagram.com/p/DXyz/",
                        },
                    ]
                },
            )
        if path.endswith("/1801"):
            return httpx.Response(
                200,
                json={
                    "id": "1801",
                    "media_product_type": "REELS",
                    "timestamp": "2026-12-14T18:03:11+0000",
                    "like_count": 300,
                    "comments_count": 7,
                },
            )
        if path.endswith("/gone"):
            return httpx.Response(400, json={"error": {"code": 100, "error_subcode": 33, "message": "nope"}})
        if path.endswith("/expired"):
            return httpx.Response(400, json={"error": {"code": 190, "message": "Session has expired"}})
        if path.endswith("/busy"):
            return httpx.Response(400, json={"error": {"code": 4, "message": "too many calls"}})
        raise AssertionError(req.url)

    return fn


def test_instagram_fetch_post_reads_insights() -> None:
    m = InstagramClient(transport=transport(ig_handler())).fetch_post(CREDS, "1801")
    assert (m.views, m.reach, m.shares, m.saves, m.likes, m.comments) == (5400, 4000, 31, 12, 300, 7)
    assert m.avg_watch_s == 6.4 and m.skip_rate_3s == pytest.approx(0.415)
    assert m.published_at == datetime(2026, 12, 14, 18, 3, 11, tzinfo=UTC)


def test_instagram_insights_not_ready_gives_no_views() -> None:
    m = InstagramClient(transport=transport(ig_handler(insights=[]))).fetch_post(CREDS, "1801")
    assert m.views is None and m.likes == 300  # falls back to the media object's counters


def test_instagram_errors_map() -> None:
    c = InstagramClient(transport=transport(ig_handler()))
    with pytest.raises(PostNotFound):
        c.fetch_post(CREDS, "gone")
    with pytest.raises(AuthExpired):
        c.fetch_post(CREDS, "expired")
    with pytest.raises(RateLimited):
        c.fetch_post(CREDS, "busy")


def test_instagram_recent_posts_and_permalink_resolution() -> None:
    c = InstagramClient(transport=transport(ig_handler()))
    posts = c.list_recent_posts(CREDS, 40)
    assert [(p.platform_post_id, p.is_short_form, p.views) for p in posts] == [
        ("1801", True, 5400),
        ("1802", False, None),
    ]
    assert c.resolve_url(CREDS, "https://www.instagram.com/reel/DAbc123/?igsh=xyz") == "1801"
    assert c.resolve_url(CREDS, "https://www.instagram.com/reel/Unknown/") is None


# ---- TikTok


def tt_handler(req: httpx.Request) -> httpx.Response:
    assert req.headers["authorization"] == "Bearer tok"
    assert "view_count" in req.url.params["fields"]
    body = httpx.Request("POST", req.url, content=req.content).read()
    if req.url.path.endswith("/video/query/"):
        ids = __import__("json").loads(body)["filters"]["video_ids"]
        videos = [
            {
                "id": i,
                "create_time": 1765900000,
                "view_count": 8800,
                "like_count": 400,
                "comment_count": 12,
                "share_count": 77,
            }
            for i in ids
            if i != "404"
        ]
        return httpx.Response(200, json={"data": {"videos": videos}, "error": {"code": "ok", "message": ""}})
    if req.url.path.endswith("/video/list/"):
        cursor = __import__("json").loads(body).get("cursor")
        page = [
            {"id": f"{cursor or 0}{n}", "create_time": 1765000000 - n, "view_count": n} for n in range(20)
        ]
        return httpx.Response(
            200,
            json={"data": {"videos": page, "cursor": 1, "has_more": cursor is None}, "error": {"code": "ok"}},
        )
    raise AssertionError(req.url)


def test_tiktok_query_and_list() -> None:
    c = TikTokClient("k", "s", transport(tt_handler))
    m = c.fetch_post(CREDS, "7300000000000000001")
    assert (m.views, m.likes, m.comments, m.shares) == (8800, 400, 12, 77)
    with pytest.raises(PostNotFound):
        c.fetch_post(CREDS, "404")
    assert len(c.list_recent_posts(CREDS, 30)) == 30


def test_tiktok_errors_and_refresh() -> None:
    expired = transport(
        lambda r: httpx.Response(401, json={"error": {"code": "access_token_invalid", "message": ""}})
    )
    with pytest.raises(AuthExpired):
        TikTokClient("k", "s", expired).fetch_post(CREDS, "1")
    limited = transport(lambda r: httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}}))
    with pytest.raises(RateLimited):
        TikTokClient("k", "s", limited).fetch_post(CREDS, "1")
    broken = transport(lambda r: httpx.Response(200, json={"data": {}, "error": {"code": "internal_error"}}))
    with pytest.raises(PlatformError):
        TikTokClient("k", "s", broken).fetch_post(CREDS, "1")
    rotated = transport(
        lambda r: httpx.Response(200, json={"access_token": "a2", "refresh_token": "r2", "expires_in": 86400})
    )
    t = TikTokClient("k", "s", rotated).refresh(CREDS)
    assert (t.access_token, t.refresh_token) == ("a2", "r2")
    with pytest.raises(AuthRevoked):
        TikTokClient(
            "k", "s", transport(lambda r: httpx.Response(200, json={"error": "invalid_grant"}))
        ).refresh(CREDS)
    assert TikTokClient(None, None).resolve_url(
        CREDS, "https://www.tiktok.com/@me/video/7300000000000000001"
    ) == ("7300000000000000001")
