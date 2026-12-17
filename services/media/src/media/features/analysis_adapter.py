"""The one place the extractor touches media.analysis (workstream 2: ingest and moments).

Probe, audio decoding, loudness, motion/cuts, transcription and text embeddings are built there and
reused here, so there is one implementation of each. If that package is not importable yet (its PR not
merged), the probe and audio decoding fall back to a minimal ffprobe/ffmpeg call so the extractor still runs;
the other steps are reported as unavailable. Delete the fallbacks once media.analysis is on main.
"""

from __future__ import annotations

import importlib
import json
import logging
import subprocess  # noqa: S404
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import numpy as np
import numpy.typing as npt

from .inputs import KnownTranscript, Word

log = logging.getLogger("media.features")

SAMPLE_RATE = 16_000


@dataclass
class ProbeInfo:
    duration_s: float
    width: int | None
    height: int | None
    has_audio: bool


@dataclass
class TextEmbedder:
    model: str
    dims: int
    _impl: Any

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._impl.embed(texts)]


def _load(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(f"media.analysis.{name}")
    except ImportError:
        return None


class Toolkit:
    """Shared media analysis. Tests replace methods on an instance to avoid FFmpeg or models."""

    def __init__(self, transcriber_kind: str | None = None, text_embedder: str | None = None) -> None:
        self._ffmpeg = _load("ffmpeg")
        self._signals = _load("signals")
        self._transcribe = _load("transcribe")
        self._embed = _load("embed")
        self._transcriber_kind = transcriber_kind
        self._text_embedder_name = text_embedder
        self._transcriber: Any = None
        self._text_embedder: TextEmbedder | None = None

    # --- probe and audio -----------------------------------------------------------------------------------
    def probe(self, path: str) -> ProbeInfo:
        if self._ffmpeg is not None:
            p = self._ffmpeg.probe(path)
            return ProbeInfo(float(p.duration_s), p.width, p.height, bool(p.has_audio))
        return _fallback_probe(path)

    def decode_audio(self, path: str) -> npt.NDArray[np.float32]:
        if self._signals is not None:
            return np.asarray(self._signals.decode_audio(path), dtype=np.float32)
        return _fallback_decode_audio(path)

    def loudness_per_second(self, audio: npt.NDArray[np.float32], duration_s: float) -> list[float] | None:
        if self._signals is not None:
            return [float(x) for x in self._signals.loudness_per_second(audio, duration_s)]
        return None

    def motion_and_cuts(self, path: str, duration_s: float) -> tuple[list[float], list[float]] | None:
        if self._signals is None:
            return None
        v = self._signals.visual_signals(path, duration_s)
        return [float(x) for x in v.motion], [float(c) for c in v.cuts]

    # --- transcription ------------------------------------------------------------------------------------
    def transcriber_name(self) -> str | None:
        if self._transcribe is None or self._transcriber_kind == "none":
            return None
        return self._transcriber_kind or "default"

    def transcribe(self, audio: npt.NDArray[np.float32]) -> KnownTranscript | None:
        if self._transcribe is None or self._transcriber_kind == "none":
            return None
        if self._transcriber is None:
            if self._transcriber_kind:
                self._transcriber = self._transcribe.get_transcriber(self._transcriber_kind)
            else:
                self._transcriber = self._transcribe.get_transcriber()
        t = self._transcriber.transcribe(audio)
        words = [Word(w=x.w, s=float(x.s), e=float(x.e), p=getattr(x, "p", None)) for x in t.words]
        return KnownTranscript(text=t.text, words=words, language=t.language, model=getattr(t, "model", None))

    # --- text embeddings ----------------------------------------------------------------------------------
    def text_embedder(self) -> TextEmbedder | None:
        if self._embed is None or self._text_embedder_name == "none":
            return None
        if self._text_embedder is None:
            e = (
                self._embed.get_embedder(self._text_embedder_name)
                if self._text_embedder_name
                else self._embed.get_embedder()
            )
            self._text_embedder = TextEmbedder(model=e.model, dims=int(e.dims), _impl=e)
        return self._text_embedder

    def missing(self) -> list[str]:
        return [
            n
            for n, m in (
                ("ffmpeg", self._ffmpeg),
                ("signals", self._signals),
                ("transcribe", self._transcribe),
                ("embed", self._embed),
            )
            if m is None
        ]


# --- keyframes (only the extractor needs images, so this lives here) --------------------------------------
def grab_frames(path: str, times: list[float], width: int = 384) -> list[npt.NDArray[np.uint8] | None]:
    """RGB uint8 frames at the given timestamps, scaled to `width` (height keeps the aspect, even)."""
    out: list[npt.NDArray[np.uint8] | None] = []
    for t in times:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{max(t, 0):.3f}",
            "-i",
            path,
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:-2",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        res = subprocess.run(cmd, capture_output=True, check=False, timeout=60)  # noqa: S603
        if res.returncode != 0 or not res.stdout:
            out.append(None)
            continue
        n = len(res.stdout) // 3
        h = n // width
        if h * width * 3 != len(res.stdout):
            out.append(None)
            continue
        out.append(np.frombuffer(res.stdout, dtype=np.uint8).reshape(h, width, 3))
    return out


# --- fallbacks until media.analysis is merged -------------------------------------------------------------
def _fallback_probe(path: str) -> ProbeInfo:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]
    res = subprocess.run(cmd, capture_output=True, check=True, timeout=60)  # noqa: S603
    info = json.loads(res.stdout)
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    duration = float(info.get("format", {}).get("duration") or (video or {}).get("duration") or 0)
    w, h = (video or {}).get("width"), (video or {}).get("height")
    rot = 0
    for sd in (video or {}).get("side_data_list", []) or []:
        rot = int(sd.get("rotation", 0) or 0)
    if w and h and abs(rot) % 180 == 90:
        w, h = h, w
    return ProbeInfo(duration, w, h, has_audio)


def _fallback_decode_audio(path: str) -> npt.NDArray[np.float32]:
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        path,
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "f32le",
        "pipe:1",
    ]
    res = subprocess.run(cmd, capture_output=True, check=False, timeout=600)  # noqa: S603
    if res.returncode != 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(res.stdout, dtype=np.float32).copy()


def fallback_loudness_per_second(audio: npt.NDArray[np.float32], duration_s: float) -> list[float]:
    """RMS dBFS per second, floor -90 (same definition as media.analysis.signals)."""
    out = []
    for i in range(max(int(np.ceil(duration_s)), 0)):
        chunk = audio[i * SAMPLE_RATE : (i + 1) * SAMPLE_RATE]
        rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64)))) if chunk.size else 0.0
        out.append(max(20 * np.log10(rms), -90.0) if rms > 0 else -90.0)
    return out
