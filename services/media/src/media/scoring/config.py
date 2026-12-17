"""Scorer and selector settings (virality brief V4). Environment variables, see .env.example."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ScoringSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../../.env"), extra="ignore")

    # Stage A LLM judge. auto = anthropic when ANTHROPIC_API_KEY is set, else the offline rules judge (tests
    # and local dev only: it cannot tell a good hook from a bad one beyond the hard rules).
    scorer_judge: Literal["auto", "anthropic", "rules"] = "auto"
    # The design doc's middle stack: Sonnet 5.5 judge. claude-haiku-5-5 is the cheap stack (about 20x
    # cheaper).
    scorer_judge_model: str = "claude-sonnet-5-5"
    scorer_judge_effort: Literal["low", "medium", "high"] = "low"
    # Candidates per listwise call. Smaller chunks run in parallel, so they finish sooner; bigger chunks let
    # the judge compare more candidates side by side.
    scorer_chunk_size: int = Field(default=25, ge=5, le=100)
    scorer_max_parallel: int = Field(default=12, ge=1, le=32)
    anthropic_api_key: SecretStr | None = None

    # Stage A has no outcome data, so its lift prediction is a small, deliberately cautious mapping from the
    # rubric score: overall 10 -> +slope, overall 0 -> -slope (log scale; 0.3 is about +35% views).
    scorer_lift_slope: float = 0.3
    # Spread of real lift around any Stage A prediction. Typical creator-level log-lift std; replace with a
    # measured value once V3 has labels.
    scorer_base_uncertainty: float = Field(default=0.8, ge=0)
    scorer_untested_uncertainty: float = Field(default=0.25, ge=0)
    # A candidate passes the rubric (eligible for any slot, random ones included) at this overall score with
    # no veto.
    scorer_min_pass: float = Field(default=4.5, ge=0, le=10)

    # Selector.
    selector_lambda: float = Field(default=0.7, ge=0, le=1, description="MMR: score weight vs diversity")
    # Two picks whose composite similarity is at or above this are "too similar" (platform duplicate rules).
    selector_max_similarity: float = Field(default=0.75, gt=0, le=1)
    selector_min_hook_types: int = Field(default=4, ge=1)
    selector_min_formats: int = Field(default=3, ge=1)
    # Similarity = text * w_text + moment * w_moment + format * w_format (weights sum to 1).
    sim_w_text: float = 0.6
    sim_w_moment: float = 0.25
    sim_w_format: float = 0.15

    # Retrieval.
    retrieval_viral_examples: int = 20
    retrieval_patterns: int = 15
    retrieval_own_examples: int = 10
    # Our own past hits and misses: 'org' keeps one brand's results inside its own campaigns. 'all' pools
    # across brands, which needs the consent language in the creator and customer terms first.
    retrieval_own_scope: Literal["org", "all"] = "org"


@lru_cache
def get_scoring_settings() -> ScoringSettings:
    return ScoringSettings()
