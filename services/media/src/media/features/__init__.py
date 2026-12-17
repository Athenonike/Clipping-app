"""Virality feature extractor (brief V1). See features/README.md.

from media.features import Extractor
row = Extractor.from_env().run(subject_input)   # -> FeatureRow(signals, hook_type, structure, embeddings)
"""

from __future__ import annotations

from dataclasses import dataclass

from .analysis_adapter import Toolkit
from .config import FeatureSettings, get_feature_settings
from .extract import EmbeddingOut, FeatureRow, extract, keyframe_times
from .inputs import KnownAnalysis, KnownTranscript, SubjectInput, Word
from .labels import Labeler, get_labeler
from .models import Analyzers, load_analyzers
from .schema import EXTRACTOR_VERSION, FeatureSignals


@dataclass
class Extractor:
    settings: FeatureSettings
    toolkit: Toolkit
    analyzers: Analyzers
    labeler: Labeler

    @classmethod
    def from_env(cls, settings: FeatureSettings | None = None) -> Extractor:
        s = settings or get_feature_settings()
        toolkit = Toolkit(
            transcriber_kind=s.transcriber,
            whisper_model=s.whisper_model,
            whisper_compute_type=s.whisper_compute_type,
            embedding_model=s.embedding_model,
        )
        return cls(s, toolkit, load_analyzers(s), get_labeler(s))

    def run(self, subject: SubjectInput) -> FeatureRow:
        return extract(subject, self.settings, self.toolkit, self.analyzers, self.labeler)


__all__ = [
    "EXTRACTOR_VERSION",
    "EmbeddingOut",
    "Extractor",
    "FeatureRow",
    "FeatureSettings",
    "FeatureSignals",
    "KnownAnalysis",
    "KnownTranscript",
    "SubjectInput",
    "Word",
    "extract",
    "keyframe_times",
]
