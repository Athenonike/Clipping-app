"""Thin, typed wrappers around the ffmpeg and ffprobe binaries."""

from __future__ import annotations

import json
import shutil
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell
from dataclasses import dataclass
from fractions import Fraction
from typing import Any


class MediaError(Exception):
    """The file is not a usable video (corrupt, no video stream, unsupported). Not worth retrying."""


def _bin(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"{name} not found on PATH; install FFmpeg")
    return path


def run(args: list[str], *, timeout: float | None = None) -> bytes:
    """Run ffmpeg with `args` and return stdout. Raises RuntimeError with stderr's tail on failure."""
    cmd = [_bin("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", *args]
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg failed ({proc.returncode}): {proc.stderr.decode(errors='replace')[-2000:]}"
        )
    return proc.stdout


@dataclass(frozen=True)
class Probe:
    duration_s: float
    width: int  # display width (rotation applied)
    height: int
    fps: float
    video_codec: str
    has_audio: bool
    audio_codec: str | None
    rotation: int
    format_name: str
    bit_rate: int | None

    def as_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _fps(stream: dict[str, Any]) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = stream.get(key) or "0/0"
        try:
            num, _, den = raw.partition("/")
            if int(den or 1) != 0:
                val = float(Fraction(int(num), int(den or 1)))
                if 0 < val <= 240:
                    return val
        except (ValueError, ZeroDivisionError):
            continue
    return 30.0


def _rotation(stream: dict[str, Any]) -> int:
    rot = stream.get("tags", {}).get("rotate")
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            rot = side["rotation"]
    try:
        return int(float(rot or 0)) % 360
    except ValueError:
        return 0


def probe(path: str) -> Probe:
    cmd = [_bin("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]
    proc = subprocess.run(cmd, capture_output=True, timeout=120, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise MediaError(f"not a readable media file: {proc.stderr.decode(errors='replace')[-500:]}")
    info = json.loads(proc.stdout or b"{}")
    streams = info.get("streams", [])
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise MediaError("file has no video stream")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = info.get("format", {})
    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
    except ValueError:
        duration = 0.0
    if duration <= 0:
        raise MediaError("could not read the video's duration")
    w, h = int(video.get("width") or 0), int(video.get("height") or 0)
    if w <= 0 or h <= 0:
        raise MediaError("could not read the video's dimensions")
    rot = _rotation(video)
    if rot in (90, 270):
        w, h = h, w
    br = fmt.get("bit_rate")
    return Probe(
        duration_s=duration,
        width=w,
        height=h,
        fps=_fps(video),
        video_codec=str(video.get("codec_name") or "unknown"),
        has_audio=audio is not None,
        audio_codec=str(audio.get("codec_name")) if audio else None,
        rotation=rot,
        format_name=str(fmt.get("format_name") or "unknown"),
        bit_rate=int(br) if br and str(br).isdigit() else None,
    )
