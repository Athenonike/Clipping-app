"""What every platform poller returns, and the errors the outcome jobs know how to handle."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True)
class PostMetrics:
    """One reading of a post's public and owner-only counters. None means the platform did not report it."""

    views: int | None = None
    reach: int | None = None
    likes: int | None = None
    comments: int | None = None
    shares: int | None = None
    saves: int | None = None
    avg_watch_s: float | None = None
    completion_rate: float | None = None
    skip_rate_3s: float | None = None
    published_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountPost:
    """One of the account's own recent posts, used for its baseline."""

    platform_post_id: str
    published_at: datetime
    views: int | None
    shares: int | None
    is_short_form: bool


@dataclass(frozen=True)
class Credentials:
    access_token: str
    refresh_token: str | None
    platform_account_id: str


class PlatformError(Exception):
    """A retryable platform failure (5xx, timeouts, data not ready yet)."""


class RateLimited(PlatformError):
    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class AuthExpired(Exception):
    """The access token was rejected. The caller refreshes once and retries."""


class AuthRevoked(Exception):
    """The refresh failed for good (app disconnected, password changed). The creator must reconnect."""


class PostNotFound(Exception):
    """The platform says the post does not exist or is not visible to this account."""


@dataclass(frozen=True)
class RefreshedTokens:
    access_token: str
    refresh_token: str | None
    expires_in_s: int | None


class PlatformClient(Protocol):
    platform: str

    def fetch_post(self, creds: Credentials, platform_post_id: str) -> PostMetrics: ...

    def list_recent_posts(self, creds: Credentials, limit: int) -> list[AccountPost]: ...

    def refresh(self, creds: Credentials) -> RefreshedTokens: ...

    def resolve_url(self, creds: Credentials, url: str) -> str | None:
        """The platform's post id for a post URL the creator submitted, or None if it can't be found."""
        ...
