"""The signal row written to video_features.signals (virality brief V1).

One schema for every subject (brand source videos, creator submissions, posts, public examples). Every
field is optional: a value is None when its analyzer is not installed or the input does not carry it, and
`provenance.components` says why. Downstream code (scorer V4, ranker V6) must treat None as "unknown",
never as 0.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

EXTRACTOR_VERSION = "v1.0"

HookType = Literal["curiosity", "problem", "pov", "demo_first", "challenge", "comparison", "reaction", "list"]
HOOK_TYPES: tuple[HookType, ...] = (
    "curiosity",
    "problem",
    "pov",
    "demo_first",
    "challenge",
    "comparison",
    "reaction",
    "list",
)
Structure = Literal["list", "story", "tutorial", "before_after", "reveal", "other"]
Payoff = Literal["promised", "shown", "none"]


class HookSignals(BaseModel):
    """The first 3 seconds."""

    spoken_first_line: str | None = None
    onscreen_text_3s: str | None = None
    hook_type: HookType | None = None
    hook_type_source: str | None = Field(
        default=None, description="labeler that set hook_type, e.g. 'llm:claude-haiku-5-5'"
    )
    time_to_first_face_s: float | None = None
    time_to_first_cut_s: float | None = None
    payoff: Payoff | None = None


class TranscriptSignals(BaseModel):
    text: str | None = None
    language: str | None = None
    word_count: int | None = None
    words_per_second: float | None = None
    second_person_rate: float | None = Field(
        default=None, description="share of words that are you/your/you're..."
    )
    question_in_first_line: bool | None = None
    named_pain: bool | None = None
    named_result: bool | None = None


class PacingSignals(BaseModel):
    cut_count: int | None = None
    cuts_per_10s: float | None = None
    mean_shot_s: float | None = None
    structure: Structure | None = None
    loop_ending: bool | None = Field(
        default=None, description="last frame looks like the first (seamless loop)"
    )


class VisualSignals(BaseModel):
    width: int | None = None
    height: int | None = None
    aspect_ratio: float | None = None
    duration_s: float | None = None
    face_present_share: float | None = Field(default=None, description="share of keyframes with a face")
    face_area_mean: float | None = Field(
        default=None, description="mean largest-face area / frame area, frames with a face"
    )
    people_count_max: int | None = None
    onscreen_words_per_s: float | None = None
    brightness_mean: float | None = Field(default=None, description="mean luma 0..1 over keyframes")
    motion_mean: float | None = None
    motion_first_3s: float | None = None
    keyframe_times: list[float] = Field(default_factory=list)


class AudioSignals(BaseModel):
    speech_share: float | None = Field(
        default=None, description="share of the duration covered by transcribed words"
    )
    nonspeech_active_share: float | None = Field(
        default=None,
        description="share of seconds that are loud (> -40 dBFS) without speech; a proxy for music until a "
        "speech/music classifier exists",
    )
    tempo_bpm: float | None = None
    loudness_first_1s_db: float | None = None
    loudness_mean_db: float | None = None
    trending_sound_id: str | None = None


class CaptionSignals(BaseModel):
    text: str | None = None
    length_chars: int | None = None
    hashtags: list[str] = Field(default_factory=list)
    hashtag_count: int | None = None
    has_cta: bool | None = None
    cta_type: str | None = None


class PostingSignals(BaseModel):
    platform: str | None = None
    posted_at: str | None = None
    timezone: str | None = None
    hour_local: int | None = None
    weekday_local: int | None = Field(default=None, description="0 = Monday")
    days_since_last_post: float | None = None


class AccountSignals(BaseModel):
    followers: int | None = None
    median_views_last20: float | None = None
    posts_per_week: float | None = None
    niche: list[str] = Field(default_factory=list)


class EmbeddingRef(BaseModel):
    kind: str
    model: str
    dims: int
    index: int | None = Field(
        default=None, description="keyframe order; keyframe_times[index] is its timestamp"
    )


class Provenance(BaseModel):
    extractor_version: str = EXTRACTOR_VERSION
    subject_has_video: bool = True
    components: dict[str, str] = Field(
        default_factory=dict, description="analyzer -> model used, or 'unavailable: <why>'"
    )
    timings_s: dict[str, float] = Field(default_factory=dict)
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    cost_usd: dict[str, float] = Field(default_factory=dict, description="llm, compute, total")
    embeddings: list[EmbeddingRef] = Field(default_factory=list)


class FeatureSignals(BaseModel):
    hook: HookSignals = Field(default_factory=lambda: HookSignals())
    transcript: TranscriptSignals = Field(default_factory=lambda: TranscriptSignals())
    pacing: PacingSignals = Field(default_factory=lambda: PacingSignals())
    visual: VisualSignals = Field(default_factory=lambda: VisualSignals())
    audio: AudioSignals = Field(default_factory=lambda: AudioSignals())
    caption: CaptionSignals = Field(default_factory=lambda: CaptionSignals())
    posting: PostingSignals = Field(default_factory=lambda: PostingSignals())
    account: AccountSignals = Field(default_factory=lambda: AccountSignals())
    provenance: Provenance = Field(default_factory=lambda: Provenance())
