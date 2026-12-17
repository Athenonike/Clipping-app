"""Public corpus and pattern library (virality brief V2). See corpus/README.md."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from psycopg import Connection

from .apify import ApifyInstagramClient
from .config import CorpusSettings, get_corpus_settings
from .instagram import InstagramClient
from .patterns import facets, items_of, match
from .quota import Ledger
from .traits import hook_text, traits_from_text
from .youtube import YouTubeClient

# httpx logs full request URLs at INFO; Instagram tokens travel in the query string.
logging.getLogger("httpx").setLevel(logging.WARNING)


class NotConfigured(Exception):
    pass


_fake_http: httpx.Client | None = None


def _http(s: CorpusSettings) -> httpx.Client | None:
    global _fake_http
    if not s.corpus_fake_apis:
        return None
    if _fake_http is None:
        from .fake import FakeWorld

        _fake_http = FakeWorld().client()
    return _fake_http


def ledger(conn: Connection[Any], s: CorpusSettings, run_cap: int | None = None) -> Ledger:
    """`conn` should be an autocommit connection, so the call log survives a rolled-back job."""
    return Ledger(conn, s.corpus_youtube_daily_units, s.corpus_ig_hashtags_per_week, run_cap)


def youtube_client(s: CorpusSettings, led: Ledger) -> YouTubeClient:
    if s.corpus_fake_apis:
        return YouTubeClient("fake", led, _http(s))
    if s.youtube_api_key is None:
        raise NotConfigured("YOUTUBE_API_KEY is not set")
    return YouTubeClient(s.youtube_api_key.get_secret_value(), led)


def instagram_client(s: CorpusSettings, led: Ledger) -> InstagramClient:
    if s.corpus_fake_apis:
        return InstagramClient("fake_ig_user", "fake", led, s.corpus_graph_version, _http(s))
    if not s.instagram_user_id or s.instagram_access_token is None:
        raise NotConfigured("INSTAGRAM_USER_ID and INSTAGRAM_ACCESS_TOKEN are not set")
    return InstagramClient(
        s.instagram_user_id, s.instagram_access_token.get_secret_value(), led, s.corpus_graph_version
    )


def scraper_client(s: CorpusSettings, led: Ledger, http: httpx.Client | None = None) -> ApifyInstagramClient:
    """Apify Instagram Scraper client. Built only from the CORPUS_APIFY_* / APIFY_TOKEN settings: the Meta
    app's INSTAGRAM_* credentials are never passed to it."""
    if not s.corpus_ig_scraper_enabled:
        raise NotConfigured("the Instagram scraper is switched off (CORPUS_IG_SCRAPER_ENABLED=0)")
    if s.corpus_fake_apis:
        return ApifyInstagramClient("fake", led, s.corpus_apify_actor, http=http or _http(s))
    if s.apify_token is None:
        raise NotConfigured("APIFY_TOKEN is not set")
    return ApifyInstagramClient(
        s.apify_token.get_secret_value(),
        led,
        s.corpus_apify_actor,
        s.corpus_apify_max_usd_per_run,
        s.corpus_apify_monthly_results,
        http,
    )


__all__ = [
    "CorpusSettings",
    "NotConfigured",
    "facets",
    "get_corpus_settings",
    "hook_text",
    "instagram_client",
    "items_of",
    "ledger",
    "match",
    "scraper_client",
    "traits_from_text",
    "youtube_client",
]
