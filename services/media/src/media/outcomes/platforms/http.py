"""Shared HTTP handling: map status codes to the outcome errors."""

from __future__ import annotations

from typing import Any

import httpx

from .base import AuthExpired, PlatformError, PostNotFound, RateLimited

TIMEOUT = httpx.Timeout(20.0, connect=10.0)


def new_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=transport)


def check(resp: httpx.Response, *, what: str) -> dict[str, Any]:
    """Raise the right error for a failed response, else return its JSON body."""
    if resp.status_code == 429:
        retry = resp.headers.get("retry-after")
        raise RateLimited(f"{what}: rate limited", float(retry) if retry and retry.isdigit() else None)
    if resp.status_code == 401:
        raise AuthExpired(f"{what}: 401")
    if resp.status_code == 404:
        raise PostNotFound(f"{what}: 404")
    if resp.status_code >= 500:
        raise PlatformError(f"{what}: HTTP {resp.status_code}")
    try:
        body: dict[str, Any] = resp.json()
    except ValueError as exc:
        raise PlatformError(f"{what}: HTTP {resp.status_code}, body is not JSON") from exc
    if resp.status_code >= 400:
        # Callers inspect platform-specific error bodies first; anything left is unexpected.
        raise PlatformError(f"{what}: HTTP {resp.status_code}: {str(body)[:300]}")
    return body


def to_int(v: Any) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
