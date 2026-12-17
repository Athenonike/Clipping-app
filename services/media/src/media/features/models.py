"""Optional heavy analyzers: face detection, OCR, image and audio embeddings, tempo.

Each loader returns None when its package (or model file) is missing, and the extractor records the
analyzer as unavailable instead of failing. Install them with `uv sync --extra vision --extra audio`.
Models load once per worker process. Swapping a model means changing one class.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from .config import FeatureSettings

log = logging.getLogger("media.features")

Frame = npt.NDArray[np.uint8]  # H x W x 3 RGB


@dataclass
class FaceResult:
    count: int
    largest_area: float  # share of the frame, 0..1


class FaceDetector(Protocol):
    name: str

    def detect(self, frame: Frame) -> FaceResult: ...


class OCR(Protocol):
    name: str

    def read(self, frame: Frame) -> str: ...


class ImageEmbedder(Protocol):
    model: str
    dims: int

    def embed(self, frames: list[Frame]) -> list[list[float]]: ...


class AudioEmbedder(Protocol):
    model: str
    dims: int

    def embed(self, audio_16k: npt.NDArray[np.float32]) -> list[float]: ...


class TempoEstimator(Protocol):
    name: str

    def tempo(self, audio_16k: npt.NDArray[np.float32]) -> float | None: ...


@dataclass
class Analyzers:
    face: FaceDetector | None
    ocr: OCR | None
    image: ImageEmbedder | None
    audio: AudioEmbedder | None
    tempo: TempoEstimator | None
    unavailable: dict[str, str]


# --- MediaPipe face detector (tasks API) --------------------------------------------------------------------
class MediaPipeFaces:
    name = "mediapipe-face-detector"

    def __init__(self, model_path: str) -> None:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision

        self._mp = mp
        opts = vision.FaceDetectorOptions(base_options=BaseOptions(model_asset_path=model_path))
        self._det = vision.FaceDetector.create_from_options(opts)

    def detect(self, frame: Frame) -> FaceResult:
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(frame))
        res = self._det.detect(img)
        h, w = frame.shape[:2]
        areas = [d.bounding_box.width * d.bounding_box.height / float(w * h) for d in res.detections]
        return FaceResult(count=len(areas), largest_area=max(areas, default=0.0))


# --- PaddleOCR (3.x predict API, 2.x ocr API) -------------------------------------------------------------
class PaddleText:
    name = "paddleocr"

    def __init__(self) -> None:
        from paddleocr import PaddleOCR

        self._ocr: Any = PaddleOCR(lang="en")

    def read(self, frame: Frame) -> str:
        if hasattr(self._ocr, "predict"):
            texts: list[str] = []
            for page in self._ocr.predict(frame):
                texts.extend(page.get("rec_texts", []) if hasattr(page, "get") else [])
            return " ".join(texts).strip()
        res = self._ocr.ocr(frame) or []
        return " ".join(line[1][0] for page in res if page for line in page).strip()


# --- SigLIP image embeddings --------------------------------------------------------------------------------
class SigLIPImages:
    def __init__(self, model_name: str) -> None:
        import torch
        from transformers import AutoModel, AutoProcessor

        self._torch = torch
        self._model = AutoModel.from_pretrained(model_name).eval()
        self._proc = AutoProcessor.from_pretrained(model_name)
        self.model = model_name
        self.dims = int(self._model.config.vision_config.hidden_size)

    def embed(self, frames: list[Frame]) -> list[list[float]]:
        with self._torch.no_grad():
            inputs = self._proc(images=list(frames), return_tensors="pt")
            v = self._model.get_image_features(**inputs)
            v = v / v.norm(dim=-1, keepdim=True)
        return [list(map(float, row)) for row in v.tolist()]


# --- CLAP audio embeddings ----------------------------------------------------------------------------------
class CLAPAudio:
    def __init__(self, model_name: str) -> None:
        import torch
        from transformers import ClapModel, ClapProcessor

        self._torch = torch
        self._model = ClapModel.from_pretrained(model_name).eval()
        self._proc = ClapProcessor.from_pretrained(model_name)
        self.model = model_name
        self.dims = int(self._model.config.projection_dim)

    def embed(self, audio_16k: npt.NDArray[np.float32]) -> list[float]:
        import librosa

        sr = int(self._proc.feature_extractor.sampling_rate)
        clip = librosa.resample(audio_16k[: 16_000 * 30], orig_sr=16_000, target_sr=sr)  # first 30 s
        with self._torch.no_grad():
            inputs = self._proc(audios=[clip], sampling_rate=sr, return_tensors="pt")
            v = self._model.get_audio_features(**inputs)
            v = v / v.norm(dim=-1, keepdim=True)
        return list(map(float, v[0].tolist()))


class LibrosaTempo:
    name = "librosa-beat-track"

    def __init__(self) -> None:
        import librosa

        self._librosa = librosa

    def tempo(self, audio_16k: npt.NDArray[np.float32]) -> float | None:
        if audio_16k.size < 16_000 * 2:
            return None
        t, _ = self._librosa.beat.beat_track(y=audio_16k[: 16_000 * 60], sr=16_000)
        val = float(np.atleast_1d(t)[0])
        return round(val, 1) if val > 0 else None


def _try(name: str, unavailable: dict[str, str], fn: Any) -> Any:
    try:
        return fn()
    except ImportError as exc:
        unavailable[name] = f"unavailable: package not installed ({exc.name})"
    except Exception as exc:  # noqa: BLE001 - a broken model must not stop the worker
        log.warning("could not load %s", name, exc_info=True)
        unavailable[name] = f"unavailable: {type(exc).__name__}: {exc}"[:200]
    return None


def _load(s: FeatureSettings) -> Analyzers:
    un: dict[str, str] = {}
    face = None
    if s.features_face == "none":
        un["face"] = "unavailable: disabled"
    elif not s.features_face_model_path:
        un["face"] = "unavailable: FEATURES_FACE_MODEL_PATH not set"
    else:
        face = _try("face", un, lambda: MediaPipeFaces(str(s.features_face_model_path)))
    ocr = _try("ocr", un, PaddleText) if s.features_ocr != "none" else None
    image = (
        _try("image_embedding", un, lambda: SigLIPImages(s.features_siglip_model))
        if s.features_image_embedder != "none"
        else None
    )
    audio = (
        _try("audio_embedding", un, lambda: CLAPAudio(s.features_clap_model))
        if s.features_audio_embedder != "none"
        else None
    )
    tempo = _try("tempo", un, LibrosaTempo) if s.features_tempo != "none" else None
    for key, val in (
        ("ocr", s.features_ocr),
        ("image_embedding", s.features_image_embedder),
        ("audio_embedding", s.features_audio_embedder),
        ("tempo", s.features_tempo),
    ):
        if val == "none":
            un[key] = "unavailable: disabled"
    return Analyzers(face, ocr, image, audio, tempo, un)


_CACHE: dict[str, Analyzers] = {}


def load_analyzers(s: FeatureSettings) -> Analyzers:
    key = s.model_dump_json()
    if key not in _CACHE:
        _CACHE[key] = _load(s)
    return _CACHE[key]
