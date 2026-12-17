"""Automatic quality control: catch what viewers read as glitches before anyone (or the panel) sees a render.

Checks the finished file, not the plan: dead air, frozen picture, black frames, clipped audio, and text
overlays stacked on top of each other. Each issue costs fitness in the tournament and goes back to the
director as a note, so glitchy ideas die even if the simulated audience happens to like them.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell

from .spec import Concept, Still, segment_duration

PENALTY = 12.0  # fitness points per issue


ABRUPT_END_DB = -32.0
FLASH_WINDOW = 0.1  # 3 frames at 30 fps


def _ffmpeg_stderr(args: list[str]) -> str:
    cmd = [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stderr  # noqa: S603


def check(video: str, concept: Concept, duration: float) -> list[str]:
    issues: list[str] = []
    err = _ffmpeg_stderr(["-i", video, "-af", "silencedetect=noise=-42dB:d=0.9", "-vn", "-f", "null", "-"])
    for a, b in re.findall(r"silence_start: ([0-9.]+).*?silence_end: ([0-9.]+)", err, re.S):
        issues.append(f"dead air {float(a):.1f}-{float(b):.1f}s (no speech, voice or sound)")
    # Intentional holds (stills, freeze_end) are allowed up to their planned length.
    planned = max([s.duration for s in concept.timeline if isinstance(s, Still)] + [0.0]) + 0.6
    err = _ffmpeg_stderr(
        ["-i", video, "-vf", f"freezedetect=n=-55dB:d={max(1.2, planned):.2f}", "-an", "-f", "null", "-"]
    )
    for a in re.findall(r"freeze_start: ([0-9.]+)", err):
        issues.append(f"picture frozen from {float(a):.1f}s")
    # The last word needs room to land: sound still loud in the final quarter second means it was cut off.
    tail = max(0.0, duration - 0.25)
    err = _ffmpeg_stderr(["-ss", f"{tail:.3f}", "-i", video, "-af", "volumedetect", "-vn", "-f", "null", "-"])
    m = re.search(r"mean_volume: (-?[0-9.]+) dB", err)
    if m and float(m.group(1)) > ABRUPT_END_DB:
        issues.append(f"ends abruptly: sound still at {float(m.group(1)):.0f} dB in the last quarter second")
    # A flash: two picture changes a frame or two apart, i.e. a stray frame from the next or previous shot.
    err = _ffmpeg_stderr(["-i", video, "-vf", "select='gt(scene,0.2)',showinfo", "-an", "-f", "null", "-"])
    changes = [float(x) for x in re.findall(r"pts_time:([0-9.]+)", err)]
    for a, b in zip(changes, changes[1:], strict=False):
        if b - a <= FLASH_WINDOW:
            issues.append(f"stray flash frame at {a:.2f}s")
    err = _ffmpeg_stderr(["-i", video, "-vf", "blackdetect=d=0.3:pix_th=0.06", "-an", "-f", "null", "-"])
    cards_black = any(getattr(s, "bg", "") == "black" for s in concept.timeline)
    if not cards_black:
        for a in re.findall(r"black_start:([0-9.]+)", err):
            issues.append(f"black frames at {float(a):.1f}s")
    err = _ffmpeg_stderr(["-i", video, "-af", "astats=metadata=0", "-vn", "-f", "null", "-"])
    m = re.search(r"Peak level dB: ([-0-9.]+)", err)
    if m and float(m.group(1)) > -0.3:
        issues.append("audio clips (too loud)")
    ovs = sorted(concept.overlays, key=lambda o: o.start)
    for a, b in zip(ovs, ovs[1:], strict=False):
        same_place = abs(a.y - b.y) < 0.05 if (a.y and b.y) else a.position == b.position
        if b.start < a.end - 0.15 and same_place:
            issues.append(f"two text overlays on top of each other at {b.start:.1f}s")
    for o in concept.overlays:
        # Top Reels flash one- and two-word titles for ~0.5 s; longer lines need ~0.25 s per extra word.
        words = len(o.text.split())
        if not any(ch.isalnum() for ch in o.text):  # a lone "=" or "+" between stacked lines
            continue
        if o.end - o.start < max(0.5, 0.45 + 0.25 * (words - 1)):
            issues.append(f'text "{o.text.replace("*", "")[:30]}" on screen too briefly to read')
    total = sum(segment_duration(s) for s in concept.timeline)
    if abs(total - duration) > 0.5:
        issues.append(f"length mismatch: planned {total:.1f}s, got {duration:.1f}s")
    return issues
