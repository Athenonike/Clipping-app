"""Feature-extractor settings (environment variables, see .env.example). Separate from media.config so the
extractor's knobs stay in its own file."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class FeatureSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../../.env"), extra="ignore")

    # Hook-type and structure labels. auto = anthropic if ANTHROPIC_API_KEY is set, else gemini if
    # GEMINI_API_KEY is set, else the offline keyword rules (only good enough for tests and local dev).
    features_labeler: Literal["auto", "anthropic", "gemini", "rules"] = "auto"
    features_anthropic_model: str = "claude-haiku-5-5"
    features_gemini_model: str = "gemini-2.5-flash-lite"
    anthropic_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None

    # Optional heavy analyzers. Each is skipped (and recorded as unavailable) when its package is not
    # installed: `uv sync --extra vision --extra audio` installs them.
    features_face: Literal["mediapipe", "none"] = "mediapipe"
    features_face_model_path: str | None = Field(
        default=None, description="MediaPipe face detector .tflite (blaze_face_short_range.tflite)"
    )
    features_ocr: Literal["paddle", "none"] = "paddle"
    features_image_embedder: Literal["siglip", "none"] = "siglip"
    features_siglip_model: str = "google/siglip-base-patch16-224"
    features_audio_embedder: Literal["clap", "none"] = "clap"
    features_clap_model: str = "laion/clap-htsat-unfused"
    features_tempo: Literal["librosa", "none"] = "librosa"
    # Text embeddings come from media.analysis.embed (EMBEDDING_MODEL); "none" skips them.
    features_text_embedder: str | None = None

    features_keyframes: int = Field(default=8, ge=4, le=32)
    # For the per-video cost figure: what one CPU-second of the media host costs. Default $0.10/core-hour.
    features_usd_per_cpu_second: float = 0.10 / 3600


@lru_cache
def get_feature_settings() -> FeatureSettings:
    return FeatureSettings()
