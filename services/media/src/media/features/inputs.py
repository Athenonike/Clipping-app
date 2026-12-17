"""What the extractor is given. The job handler builds this from the database (store.py); the CLI builds
it from a local file. Anything already computed upstream (ingest's probe, shots, loudness, transcript) is
passed in so the extractor does not redo it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Word:
    w: str
    s: float
    e: float
    p: float | None = None


@dataclass
class KnownTranscript:
    text: str
    words: list[Word]
    language: str | None = None
    model: str | None = None


@dataclass
class KnownAnalysis:
    """Subset of source_videos.analysis written by ingest (workstream 2)."""

    duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool | None = None
    cuts: list[float] | None = None
    shots: list[tuple[float, float]] | None = None
    loudness_db: list[float] | None = None
    motion: list[float] | None = None

    @classmethod
    def from_analysis_json(cls, a: dict[str, Any]) -> KnownAnalysis:
        probe = a.get("probe") or {}
        return cls(
            duration_s=_f(probe.get("duration_s")),
            width=probe.get("width"),
            height=probe.get("height"),
            has_audio=probe.get("has_audio"),
            cuts=[float(c) for c in a["cuts"]] if isinstance(a.get("cuts"), list) else None,
            shots=[(float(s), float(e)) for s, e in a["shots"]] if isinstance(a.get("shots"), list) else None,
            loudness_db=[float(x) for x in a["loudness_db"]]
            if isinstance(a.get("loudness_db"), list)
            else None,
            motion=[float(x) for x in a["motion"]] if isinstance(a.get("motion"), list) else None,
        )


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


@dataclass
class SubjectInput:
    subject_type: str
    subject_id: str
    org_id: str | None
    video_path: str | None = (
        None  # local file; None for metadata-only subjects (public videos without a file)
    )
    transcript: KnownTranscript | None = None
    analysis: KnownAnalysis | None = None
    caption: str | None = None
    title: str | None = None
    platform: str | None = None
    posted_at: datetime | None = None
    timezone: str | None = None
    previous_post_at: datetime | None = None
    followers: int | None = None
    median_views_last20: float | None = None
    posts_per_week: float | None = None
    niche: list[str] = field(default_factory=list)
