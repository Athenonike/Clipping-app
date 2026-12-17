"""Word-level transcripts. faster-whisper in production; a null transcriber for silent videos and dev.

Words match the `transcripts.words` column: {"w": word, "s": start_s, "e": end_s, "p": probability}.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from .signals import SAMPLE_RATE


@dataclass(frozen=True)
class Word:
    w: str
    s: float
    e: float
    p: float = 1.0

    def as_json(self) -> dict[str, Any]:
        return {"w": self.w, "s": round(self.s, 3), "e": round(self.e, 3), "p": round(self.p, 3)}


@dataclass
class Transcript:
    text: str
    words: list[Word]
    language: str | None
    model: str
    meta: dict[str, Any] = field(default_factory=dict)

    def words_json(self) -> list[dict[str, Any]]:
        return [w.as_json() for w in self.words]

    @staticmethod
    def from_row(
        text: str, words: list[dict[str, Any]], language: str | None, model: str | None
    ) -> Transcript:
        return Transcript(
            text=text,
            words=[Word(str(x["w"]), float(x["s"]), float(x["e"]), float(x.get("p", 1.0))) for x in words],
            language=language,
            model=model or "unknown",
        )


class Transcriber(Protocol):
    model: str

    def transcribe(self, audio: npt.NDArray[np.float32]) -> Transcript:
        """`audio` is mono float32 PCM at 16 kHz (signals.decode_audio)."""
        ...


class NullTranscriber:
    """Returns an empty transcript. For videos with no speech pipeline configured (TRANSCRIBER=none)."""

    model = "none"

    def transcribe(self, audio: npt.NDArray[np.float32]) -> Transcript:
        return Transcript(text="", words=[], language=None, model=self.model)


class FasterWhisperTranscriber:
    """CTranslate2 Whisper on CPU (int8). The model downloads from Hugging Face on first use and is cached."""

    _lock = threading.Lock()
    _models: dict[tuple[str, str, str], Any] = {}

    def __init__(self, model_size: str = "small", device: str = "cpu", compute_type: str = "int8") -> None:
        self.size, self.device, self.compute_type = model_size, device, compute_type
        self.model = f"faster-whisper/{model_size}"

    def _load(self) -> Any:
        key = (self.size, self.device, self.compute_type)
        with self._lock:
            if key not in self._models:
                from faster_whisper import WhisperModel  # type: ignore[import-untyped]  # heavy, lazy

                self._models[key] = WhisperModel(
                    self.size, device=self.device, compute_type=self.compute_type
                )
            return self._models[key]

    def transcribe(self, audio: npt.NDArray[np.float32]) -> Transcript:
        if audio.size < SAMPLE_RATE // 2:
            return Transcript(text="", words=[], language=None, model=self.model)
        segments, info = self._load().transcribe(
            audio,
            beam_size=1,
            word_timestamps=True,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        words: list[Word] = []
        texts: list[str] = []
        for seg in segments:
            texts.append(seg.text.strip())
            for w in seg.words or []:
                token = w.word.strip()
                if token:
                    words.append(Word(token, float(w.start), float(w.end), float(w.probability)))
        return Transcript(
            text=" ".join(t for t in texts if t),
            words=words,
            language=info.language,
            model=self.model,
            meta={"language_probability": round(float(info.language_probability), 3)},
        )


def get_transcriber(kind: str, model_size: str = "small", compute_type: str = "int8") -> Transcriber:
    if kind == "none":
        return NullTranscriber()
    if kind == "faster-whisper":
        return FasterWhisperTranscriber(model_size, compute_type=compute_type)
    raise ValueError(f"unknown transcriber {kind!r} (use faster-whisper or none)")
