"""Pattern-library settings (environment variables, see .env.example)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class CorpusSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../../.env"), extra="ignore")

    # Deterministic fake YouTube and Instagram responses (local dev, tests, demos without API access).
    corpus_fake_apis: bool = False

    # YouTube Data API v3: an API key from the Google Cloud project (no OAuth needed for public data).
    youtube_api_key: SecretStr | None = None
    # Default project quota is 10,000 units a day (resets at midnight Pacific). Leave headroom for refreshes.
    corpus_youtube_daily_units: int = Field(default=9000, ge=1)
    # Instagram Graph API (Instagram API with Facebook Login): our own professional account and a user token
    # with instagram_basic + pages_read_engagement, plus Instagram Public Content Access for hashtags.
    instagram_user_id: str | None = None
    instagram_access_token: SecretStr | None = None
    corpus_graph_version: str = "v25.0"
    # Meta allows 30 unique hashtags per rolling 7 days per account.
    corpus_ig_hashtags_per_week: int = Field(default=30, ge=0, le=30)

    # Apify Instagram Scraper (apify.py): third-party scraper of public Reels, separate from the Meta app.
    # It never uses the INSTAGRAM_* credentials. Off unless switched on; APIFY_TOKEN from console.apify.com.
    corpus_ig_scraper_enabled: bool = False
    apify_token: SecretStr | None = None
    corpus_apify_actor: str = "apify/instagram-scraper"
    # Hard ceiling Apify enforces on each actor run, in USD ($0.0027 per result on the free tier).
    corpus_apify_max_usd_per_run: float = Field(default=0.5, gt=0, le=20)
    # Results (= billed items) per calendar month across all runs; 4,000 is about $11 at free-tier prices,
    # enough for four weekly runs at the defaults below (~890 results, ~$2.40 each).
    corpus_apify_monthly_results: int = Field(default=4000, ge=0)
    corpus_apify_hashtag_reels: int = Field(default=30, ge=1, le=200)  # per hashtag, to discover accounts
    corpus_apify_hashtags_per_niche: int = Field(default=1, ge=0, le=6)  # rotated least-recently-used
    corpus_apify_accounts_per_niche: int = Field(default=3, ge=0, le=50)  # new accounts read per run
    # The account's baseline window. Creators who post daily need ~48 to reach posts older than 7 days (the
    # first real pull: with 20, 4 of 12 accounts had no post old enough to label).
    corpus_apify_reels_per_account: int = Field(default=48, ge=6, le=100)
    # Skip discovered accounts whose caption is mostly non-Latin script (hook traits are English rules).
    corpus_apify_latin_only: bool = True
    # Let extract.features download each new Reel from Instagram's CDN once and analyse the video itself
    # (hook frames, transcript, pacing, audio). The file is deleted after extraction; nothing is stored.
    corpus_apify_analyze_video: bool = True
    # Scraped rows are not refreshed (that costs credits); captions, handles and stats are purged after this.
    corpus_apify_raw_ttl_days: int = Field(default=180, ge=1, le=365)

    # How long raw API fields may be kept without a refresh (YouTube unaudited apps: 30 days).
    corpus_raw_ttl_days: int = Field(default=30, ge=1, le=30)
    # Refresh records this many days before they expire.
    corpus_refresh_margin_days: int = Field(default=5, ge=1, le=20)

    # Labelling: views ratio against the same account's other recent posts.
    corpus_viral_ratio: float = 2.0  # matches the creator "hit" definition: at least double the normal
    corpus_normal_ratio: float = 1.25  # at or below this is a clearly normal post; in between is left out
    corpus_min_baseline_posts: int = 5  # same floor as outcome tracking (V3)
    corpus_min_age_days: int = 7  # younger posts are still gaining views
    corpus_max_age_days: int = 180
    corpus_max_short_s: float = 180.0  # YouTube Shorts can be up to 3 minutes
    corpus_channel_recheck_days: int = 7  # don't re-read the same channel's uploads more often

    # Pattern write-ups (a handful of calls a week, so a stronger model is affordable).
    corpus_writeup_model: str = "claude-sonnet-5-5"
    anthropic_api_key: SecretStr | None = None


@lru_cache
def get_corpus_settings() -> CorpusSettings:
    return CorpusSettings()
