"""Voiceover synthesis. Uses Kokoro (an open-weights TTS model, runs on CPU) when its files are present,
otherwise espeak-ng (robotic, last resort), otherwise no voice.

Kokoro files: set KOKORO_MODEL and KOKORO_VOICES to the paths of kokoro-v1.0(.int8).onnx and voices-v1.0.bin
(github.com/thewh1teagle/kokoro-onnx releases; pip install kokoro-onnx soundfile). The voice is clearly
synthetic narration, never a clone of the creator or any real person.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell
import threading
from functools import lru_cache
from typing import Any

KOKORO_VOICES = {
    "male_casual": "am_puck",
    "male_deep": "am_onyx",
    "female_casual": "af_heart",
    "female_bright": "af_nova",
}
ESPEAK_VOICES = {
    "male_casual": "en-us",
    "male_deep": "en-us+m3",
    "female_casual": "en-us+f3",
    "female_bright": "en-us+f4",
}
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _kokoro() -> Any | None:
    model, voices = os.environ.get("KOKORO_MODEL"), os.environ.get("KOKORO_VOICES")
    if not (model and voices and os.path.exists(model) and os.path.exists(voices)):
        return None
    try:
        from kokoro_onnx import Kokoro  # type: ignore[import-not-found]
    except ImportError:
        return None
    return Kokoro(model, voices)


def engine() -> str:
    if _kokoro() is not None:
        return "kokoro"
    if shutil.which("espeak-ng"):
        return "espeak-ng"
    return "none"


def synthesize(text: str, voice: str, out_wav: str, speed: float = 1.12) -> float:
    """Write `text` spoken in `voice` to `out_wav`; return its duration in seconds (0 if no engine)."""
    k = _kokoro()
    if k is not None:
        import soundfile as sf  # type: ignore[import-not-found]

        with _lock:  # the ONNX session is not safe to share across threads
            samples, sr = k.create(text, voice=KOKORO_VOICES.get(voice, "am_puck"), speed=speed, lang="en-us")
        sf.write(out_wav, samples, sr)
        return float(len(samples) / sr)
    if shutil.which("espeak-ng"):
        v = ESPEAK_VOICES.get(voice, "en-us")
        subprocess.run(  # noqa: S603
            [shutil.which("espeak-ng") or "espeak-ng", "-v", v, "-s", "185", "-w", out_wav, text],
            check=True,  # noqa: S603,S607
            capture_output=True,
        )
        out = subprocess.run(  # noqa: S603
            [
                shutil.which("ffprobe") or "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                out_wav,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return float(out.stdout.strip() or 0)
    return 0.0
