"""Platform pollers. `client_for(platform)` returns the real API client, or the fake one when
OUTCOMES_FAKE_PLATFORMS is set."""

from __future__ import annotations

from ...config import Settings
from .base import (
    AccountPost,
    AuthExpired,
    AuthRevoked,
    Credentials,
    PlatformClient,
    PlatformError,
    PostMetrics,
    PostNotFound,
    RateLimited,
    RefreshedTokens,
)
from .fake import FakeClient
from .instagram import InstagramClient
from .tiktok import TikTokClient
from .youtube import YouTubeClient

__all__ = [
    "AccountPost",
    "AuthExpired",
    "AuthRevoked",
    "Credentials",
    "PlatformClient",
    "PlatformError",
    "PostMetrics",
    "PostNotFound",
    "RateLimited",
    "RefreshedTokens",
    "client_for",
]


def client_for(platform: str, settings: Settings) -> PlatformClient:
    if settings.outcomes_fake_platforms:
        return FakeClient(platform)
    if platform == "youtube":
        return YouTubeClient(
            settings.google_client_id,
            settings.google_client_secret.get_secret_value() if settings.google_client_secret else None,
        )
    if platform == "instagram":
        return InstagramClient(settings.instagram_graph_host, settings.instagram_api_version)
    if platform == "tiktok":
        return TikTokClient(
            settings.tiktok_client_key,
            settings.tiktok_client_secret.get_secret_value() if settings.tiktok_client_secret else None,
        )
    raise ValueError(f"unknown platform {platform}")
