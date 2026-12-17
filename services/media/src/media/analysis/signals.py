"""Per-second loudness and motion, and shot boundaries, from cheap low-resolution decodes.

Shot detection compares grayscale histograms of consecutive frames at ANALYSIS_FPS (content-based, the
same idea as PySceneDetect's ContentDetector) without pulling in OpenCV.
"""

from __future__ import annotations

import math
import shutil
import subprocess  # noqa: S404
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

ANALYSIS_FPS = 10
FRAME_W, FRAME_H = 72, 128
SAMPLE_RATE = 16_000
SILENCE_DB = -90.0


@dataclass
class VisualSignals:
    motion: list[float]  # per second, mean absolute luma change between frames, 0..1
    cuts: list[float]  # shot boundaries in seconds (excluding 0)
    fps: int = ANALYSIS_FPS
    frame_scores: list[float] = field(default_factory=list, repr=False)


def decode_audio(path: str, sample_rate: int = SAMPLE_RATE) -> npt.NDArray[np.float32]:
    """Mono float32 PCM at `sample_rate`. Empty if the file has no audio."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path, "-vn", "-ac", "1",
           "-ar", str(sample_rate), "-f", "f32le", "-"]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RuntimeError(f"audio decode failed: {proc.stderr.decode(errors='replace')[-1000:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def loudness_per_second(
    audio: npt.NDArray[np.float32], duration_s: float, sr: int = SAMPLE_RATE
) -> list[float]:
    """RMS level in dBFS for each whole or partial second of the video."""
    n = max(1, math.ceil(duration_s))
    out: list[float] = []
    for i in range(n):
        chunk = audio[i * sr : (i + 1) * sr]
        if chunk.size == 0:
            out.append(SILENCE_DB)
            continue
        rms = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64))))
        out.append(round(max(SILENCE_DB, 20 * math.log10(rms)) if rms > 0 else SILENCE_DB, 2))
    return out


def visual_signals(
    path: str,
    duration_s: float,
    *,
    cut_threshold: float = 0.35,
    min_shot_s: float = 0.6,
) -> VisualSignals:
    """Stream low-res grayscale frames from ffmpeg and derive motion per second and shot cuts."""
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    vf = f"fps={ANALYSIS_FPS},scale={FRAME_W}:{FRAME_H}:flags=area,format=gray"
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", path, "-an", "-vf", vf,
           "-f", "rawvideo", "-"]  # fmt: skip
    frame_bytes = FRAME_W * FRAME_H
    diffs: list[float] = []
    hist_dist: list[float] = []
    prev: npt.NDArray[np.int16] | None = None
    prev_hist: npt.NDArray[np.float64] | None = None
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:  # noqa: S603
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(frame_bytes * 64)
            if not buf:
                break
            usable = len(buf) - len(buf) % frame_bytes
            frames = np.frombuffer(buf[:usable], dtype=np.uint8).reshape(-1, FRAME_H, FRAME_W)
            for f in frames:
                cur = f.astype(np.int16)
                hist = np.bincount(f.ravel() >> 3, minlength=32).astype(np.float64) / frame_bytes
                if prev is None or prev_hist is None:
                    diffs.append(0.0)
                    hist_dist.append(0.0)
                else:
                    diffs.append(float(np.mean(np.abs(cur - prev))) / 255.0)
                    hist_dist.append(float(np.sum(np.abs(hist - prev_hist))) / 2.0)
                prev, prev_hist = cur, hist
        _, err = proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"video decode failed: {err.decode(errors='replace')[-1000:]}")

    n_sec = max(1, math.ceil(duration_s))
    motion = []
    for i in range(n_sec):
        window = diffs[i * ANALYSIS_FPS : (i + 1) * ANALYSIS_FPS]
        motion.append(round(float(np.mean(window)), 4) if window else 0.0)

    # A cut is a frame whose histogram jumps both absolutely and relative to its neighbourhood, so
    # steady camera motion or a slow fade does not register as a string of cuts.
    cuts: list[float] = []
    scores = [0.0] * len(diffs)
    for i, (hd, pd) in enumerate(zip(hist_dist, diffs, strict=True)):
        lo, hi = max(1, i - 2 * ANALYSIS_FPS), min(len(hist_dist), i + 2 * ANALYSIS_FPS)
        neighbours = [hist_dist[j] for j in range(lo, hi) if j != i]
        baseline = float(np.median(neighbours)) if neighbours else 0.0
        score = 0.7 * hd + 0.3 * min(1.0, pd * 4)
        scores[i] = round(score, 4)
        if score >= cut_threshold and hd > 3 * baseline + 0.05:
            t = round(i / ANALYSIS_FPS, 2)
            if t > 0 and (not cuts or t - cuts[-1] >= min_shot_s):
                cuts.append(t)
            elif cuts and scores[int(cuts[-1] * ANALYSIS_FPS)] < score:
                cuts[-1] = t
    return VisualSignals(motion=motion, cuts=cuts, frame_scores=scores)


def shots_from_cuts(cuts: list[float], duration_s: float) -> list[tuple[float, float]]:
    bounds = [0.0, *[c for c in cuts if 0 < c < duration_s], round(duration_s, 3)]
    return [(a, b) for a, b in zip(bounds, bounds[1:], strict=False) if b > a]


def decode_audio_empty() -> npt.NDArray[np.float32]:
    return np.zeros(0, dtype=np.float32)
