"""Deterministic stand-in for all three platforms (OUTCOMES_FAKE_PLATFORMS=1), so the outcome pipeline runs
locally and in CI without developer apps or creator tokens.

Views depend only on the post id and its age, so runs are reproducible.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from .base import AccountPost, Credentials, PostMetrics, RefreshedTokens


def _unit(key: str) -> float:
    return int(hashlib.sha256(key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def fake_lifetime_views(key: str) -> int:
    # Log-uniform between 300 and 300,000: roughly how short-form view counts spread.
    return int(300 * math.exp(_unit(key) * math.log(1000)))


def fake_views_at(key: str, age_h: float) -> int:
    return int(fake_lifetime_views(key) * (1 - math.exp(-max(age_h, 0) / 24)))


class FakeClient:
    def __init__(self, platform: str, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.platform = platform
        self._now = now
        self.published: dict[str, datetime] = {}

    def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics:
        published = self.published.get(platform_post_id, self._now() - timedelta(hours=72))
        age_h = (self._now() - published).total_seconds() / 3600
        views = fake_views_at(platform_post_id, age_h)
        return PostMetrics(
            views=views,
            reach=int(views * 0.8),
            likes=views // 25,
            comments=views // 400,
            shares=views // 150,
            saves=views // 200,
            avg_watch_s=4 + 10 * _unit(platform_post_id + "w"),
            published_at=published,
            raw={"fake": True},
        )

    def list_recent_posts(self, creds: Credentials, limit: int) -> list[AccountPost]:
        now = self._now()
        out = []
        for i in range(limit):
            pid = f"fake-{creds.platform_account_id}-{i}"
            views = fake_lifetime_views(pid)
            out.append(AccountPost(pid, now - timedelta(days=i + 1), views, views // 150, is_short_form=True))
        return out

    def resolve_url(self, creds: Credentials, url: str) -> str | None:
        return "fake-" + hashlib.sha256(url.encode()).hexdigest()[:16]

    def refresh(self, creds: Credentials) -> RefreshedTokens:
        return RefreshedTokens("fake-access", creds.refresh_token, 86400)
