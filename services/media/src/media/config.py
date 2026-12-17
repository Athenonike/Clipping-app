from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables (see .env.example at the repo root)."""

    model_config = SettingsConfigDict(env_file=(".env", "../../.env"), extra="ignore")

    database_url: str = Field(..., description="Postgres connection string; same database as the web app.")

    # Cloudflare R2 (S3-compatible). For local dev, point S3_ENDPOINT_URL at MinIO instead.
    r2_account_id: str | None = None
    r2_access_key_id: str | None = None
    r2_secret_access_key: SecretStr | None = None
    r2_bucket: str = "clipping-media"
    s3_endpoint_url: str | None = Field(
        None, description="Overrides the R2 endpoint, e.g. http://localhost:9000."
    )

    anthropic_api_key: SecretStr | None = None
    token_encryption_key: SecretStr | None = Field(
        None, description="base64 of 32 random bytes; same as web."
    )

    # Workstream 2: ingest and moments.
    transcriber: str = Field("faster-whisper", description="faster-whisper, or none to skip speech.")
    whisper_model: str = Field("base", description="base keeps a 10-minute video under 5 minutes on 4 CPUs.")
    whisper_compute_type: str = "int8"
    embedding_model: str = Field(
        "BAAI/bge-small-en-v1.5", description="fastembed model name, or 'hash' for offline tests."
    )
    moments_llm_model: str = "claude-opus-5-5"
    moments_llm_effort: str = "medium"
    max_source_seconds: float = Field(1800, description="Longer uploads are rejected (30 minutes).")
    normalize_preset: str = "veryfast"

    # Render step (workstream 3): finished videos from briefs.
    render_on_generate: bool = Field(
        True, description="Queue a render.brief job for every brief a generate.briefs run creates."
    )
    render_preset: str = "veryfast"

    # Outcome tracking (virality brief V3). Developer-app credentials for token refresh; see the README.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    tiktok_client_key: str | None = None
    tiktok_client_secret: SecretStr | None = None
    instagram_graph_host: str = "https://graph.instagram.com"
    instagram_api_version: str = "v26.0"
    outcomes_fake_platforms: bool = Field(
        False, description="Use deterministic fake platform data instead of the real APIs (local dev, CI)."
    )

    worker_id: str | None = None
    worker_concurrency: int = 1
    worker_lease_seconds: int = 300
    worker_poll_seconds: float = 5.0

    @property
    def s3_endpoint(self) -> str | None:
        if self.s3_endpoint_url:
            return self.s3_endpoint_url
        if self.r2_account_id:
            return f"https://{self.r2_account_id}.r2.cloudflarestorage.com"
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
