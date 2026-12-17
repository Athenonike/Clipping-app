"""Build the SourceMap the director works from: probe, shot cuts, speech with timings, and a beat map.

Speech timing comes from a transcript when one exists. For videos that already have word-by-word captions
burned in (most Reels), it can also be read straight off the frames with Tesseract OCR, which gives real
timings without a speech model (Hugging Face downloads are blocked in some environments).
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell
import tempfile
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel

from ..analysis.ffmpeg import probe, run
from .llm import Claude, image_block
from .spec import Beat, Shot, SourceMap, Word


def shot_cuts(path: str, threshold: float = 0.25) -> list[float]:
    cmd = [
        shutil.which("ffmpeg") or "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-i",
        path,
        "-vf",
        f"select='gt(scene,{threshold})',showinfo",
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    return [float(x) for x in re.findall(r"pts_time:([0-9.]+)", proc.stderr)]


def mean_volume(path: str) -> float:
    cmd = [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-i", path]
    cmd += ["-af", "volumedetect", "-vn", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    m = re.search(r"mean_volume: (-?[0-9.]+) dB", proc.stderr)
    return float(m.group(1)) if m else -20.0


def speech_spans(path: str, below_mean_db: float = 7.0, min_pause: float = 0.1) -> list[tuple[float, float]]:
    """Stretches of speech separated by real pauses in the audio.

    The pause threshold sits a fixed distance below the clip's mean loudness, because creator audio often has
    a room tone or a quiet music bed that a fixed silence level never drops under.
    """
    noise_db = mean_volume(path) - below_mean_db
    cmd = [
        shutil.which("ffmpeg") or "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-i",
        path,
        "-af",
        f"silencedetect=noise={noise_db}dB:d={min_pause}",
        "-vn",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", proc.stderr)]
    dur = probe(path).duration_s
    spans, cur = [], 0.0
    for a, b in zip(starts, [*ends, dur], strict=False):
        if a - cur > 0.15:
            spans.append((round(cur, 2), round(a, 2)))
        cur = b
    if dur - cur > 0.15:
        spans.append((round(cur, 2), round(dur, 2)))
    return spans


def ocr_captions(path: str, band: tuple[float, float], width: int, height: int, fps: int = 10) -> list[Word]:
    """Read burned-in captions from the caption band, `fps` samples a second; returns timed caption chunks."""
    if not shutil.which("tesseract"):
        return []
    y0, y1 = band
    with tempfile.TemporaryDirectory() as tmp:
        crop = f"crop={int(width * 0.7)}:{int(height * (y1 - y0))}:{int(width * 0.15)}:{int(height * y0)}"
        run(
            [
                "-y",
                "-i",
                path,
                "-vf",
                f"fps={fps},{crop},format=gray,lutyuv=y='if(gt(val,225),0,255)'",
                os.path.join(tmp, "c%05d.png"),
            ]
        )
        files = sorted(os.listdir(tmp))
        env = dict(os.environ, OMP_THREAD_LIMIT="1")  # tesseract's own threading oversubscribes badly

        def read(f: str) -> str:
            out = subprocess.run(  # noqa: S603 - fixed binary, argument list
                ["tesseract", os.path.join(tmp, f), "-", "--psm", "7"],  # noqa: S603,S607
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            return out.stdout.strip()

        with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
            texts = list(pool.map(read, files))
    words: list[Word] = []
    for i, raw in enumerate(texts):
        t = i / fps
        txt = re.sub(r"[^A-Za-z0-9'’ ,.?!-]", "", raw).replace("’", "'").strip(" -.,")
        letters = sum(ch.isalpha() for ch in txt)
        if not txt or letters < max(2, 0.6 * len(txt.replace(" ", ""))):
            continue
        if words and (
            difflib.SequenceMatcher(None, words[-1].text.lower(), txt.lower()).ratio() > 0.7
            and t - words[-1].end < 0.35
        ):
            words[-1].end = t + 1 / fps
            continue
        words.append(Word(text=txt, start=t, end=t + 1 / fps))
    return words


class _Beats(BaseModel):
    summary: str
    beats: list[Beat]


BEAT_SYSTEM = """You map short vertical videos for a video editor. Given frames (one per second, timestamped)
and the timed speech, split the video into beats: contiguous spans with one job each (before state, intro,
each step, product shot, reveal/after, payoff). Describe what is visibly on screen and said, concretely
(hair state, hands, product, framing). Also write a 2-3 sentence summary of the whole video."""


def beat_map(
    claude: Claude, path: str, duration: float, words: list[Word], model: str = "claude-sonnet-5-5"
) -> _Beats:
    with tempfile.TemporaryDirectory() as tmp:
        content: list[dict[str, Any]] = []
        t = 0.5
        while t < duration - 0.2:
            p = os.path.join(tmp, f"b{int(t * 10):04d}.jpg")
            run(
                ["-y", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "5", p]
            )
            content += [{"type": "text", "text": f"t={t:.1f}s"}, image_block(p)]
            t += 1.0
        speech = " ".join(f"[{w.start:.1f}] {w.text}" for w in words) or "(no speech available)"
        content.append({"type": "text", "text": f"Duration {duration:.1f}s. Timed speech:\n{speech}"})
        return claude.parse(
            stage="sourcemap",
            model=model,
            system=BEAT_SYSTEM,
            content=content,
            schema=_Beats,
            effort="low",
            max_tokens=8000,
        )


def build(
    path: str,
    claude: Claude | None,
    *,
    words: list[Word] | None = None,
    burned_captions: bool = False,
    caption_band: tuple[float, float] = (0.54, 0.63),
    comments: list[str] | None = None,
    brand: str = "",
) -> SourceMap:
    pr = probe(path)
    cuts = [0.0] + [c for c in shot_cuts(path) if 0.3 < c < pr.duration_s - 0.3] + [pr.duration_s]
    shots = [Shot(start=a, end=b) for a, b in zip(cuts, cuts[1:], strict=False)]
    if words is None:
        words = ocr_captions(path, caption_band, pr.width, pr.height) if burned_captions else []
    sm = SourceMap(
        sentences=speech_spans(path) if pr.has_audio else [],
        path=os.path.abspath(path),
        duration=pr.duration_s,
        width=pr.width,
        height=pr.height,
        has_audio=pr.has_audio,
        burned_captions=burned_captions,
        caption_band=caption_band,
        words=words,
        shots=shots,
        comments=comments or [],
        brand=brand,
    )
    if claude is not None:
        b = beat_map(claude, path, pr.duration_s, words)
        sm.beats, sm.summary = b.beats, b.summary
    return sm
