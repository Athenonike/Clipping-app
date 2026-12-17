"""Normalize any upload to the 1080x1920 H.264 master that briefs and starter cuts are cut from."""

from __future__ import annotations

import os

from .ffmpeg import Probe, run

OUT_W, OUT_H = 1080, 1920
MAX_FPS = 30.0


def _video_filter(p: Probe) -> str:
    fps = min(p.fps, MAX_FPS)
    tail = f"fps={fps:.3f},setsar=1,format=yuv420p"
    if abs(p.width / p.height - OUT_W / OUT_H) < 0.01:
        return f"[0:v]scale={OUT_W}:{OUT_H}:flags=bicubic,{tail}[v]"
    # Landscape or square source: fit it in the frame over a blurred, zoomed copy of itself.
    # The blur runs at quarter size, which is far cheaper than blurring a 1080x1920 frame.
    return (
        "[0:v]format=yuv420p,split=2[bg][fg];"
        f"[bg]scale={OUT_W // 4}:{OUT_H // 4}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
        f"crop={OUT_W // 4}:{OUT_H // 4},boxblur=10:2,scale={OUT_W}:{OUT_H}:flags=fast_bilinear[bgb];"
        f"[fg]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease:flags=bicubic[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2:format=yuv420,{tail}[v]"
    )


def normalize_args(src: str, dst: str, p: Probe, *, preset: str = "veryfast", crf: int = 21) -> list[str]:
    threads = str(max(1, min(os.cpu_count() or 1, 8)))
    args = [
        "-y",
        "-filter_complex_threads",
        threads,
        "-i",
        src,
        "-filter_complex",
        _video_filter(p),
        "-map",
        "[v]",
    ]
    if p.has_audio:
        args += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    else:
        args += ["-an"]
    args += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high",
        "-movflags", "+faststart", "-map_metadata", "-1", dst,
    ]  # fmt: skip
    return args


def normalize(src: str, dst: str, p: Probe, *, preset: str = "veryfast", crf: int = 21) -> None:
    run(normalize_args(src, dst, p, preset=preset, crf=crf))


def thumbnail(src: str, dst: str, at_s: float, *, width: int = 540) -> None:
    """One JPEG frame at `at_s` seconds (input seeking, so it is fast on long files)."""
    run(["-y", "-ss", f"{max(at_s, 0):.3f}", "-i", src, "-frames:v", "1", "-vf", f"scale={width}:-2",
         "-q:v", "3", dst])  # fmt: skip


def thumbnail_times(duration_s: float, count: int = 3) -> list[float]:
    """Evenly spaced, avoiding the first and last frames (often black)."""
    return [duration_s * (i + 1) / (count + 1) for i in range(count)]
