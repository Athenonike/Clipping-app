"""Brief engine settings (workstream 3). Environment variables, see .env.example."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class GenerationSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../../.env"), extra="ignore")

    # Hook and caption writer. auto = anthropic when ANTHROPIC_API_KEY is set, else the offline template
    # writer (tests and local dev only: its hooks are fill-in-the-blank and should never reach a creator).
    gen_writer: Literal["auto", "anthropic", "template"] = "auto"
    # Hook quality is the product, so generation uses the strongest model by default; one call per moment
    # keeps a 6-moment video at roughly $0.30-0.50. claude-sonnet-5-5 is the cheaper option.
    gen_model: str = "claude-opus-5-5"
    gen_effort: Literal["low", "medium", "high", "xhigh"] = "medium"
    gen_max_parallel: int = Field(default=8, ge=1, le=32)
    anthropic_api_key: SecretStr | None = None

    # Hooks per hook type per moment (8 types x 2 = 16 hooks per moment).
    gen_hooks_per_type: int = Field(default=2, ge=1, le=4)
    # Candidates to build before scoring. The design doc's range is 200-300.
    gen_target_candidates: int = Field(default=300, ge=20, le=600)
    gen_max_moments: int = Field(default=10, ge=1, le=20)


@lru_cache
def get_generation_settings() -> GenerationSettings:
    return GenerationSettings()
