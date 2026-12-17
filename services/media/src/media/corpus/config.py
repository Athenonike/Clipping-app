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
