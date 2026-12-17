"""Turn a render plan into an MP4 with one ffmpeg run, plus a cover frame.

Input is the 1080x1920 master from ingest (`normalize`), so every render is cut from the same frame size.
Output: H.264 high profile, 30 fps, yuv420p, AAC 48 kHz loudness-normalised to about -14 LUFS (what the
apps play back at), faststart for streaming downloads. These are accepted by Reels, TikTok and Shorts.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from ..analysis.ffmpeg import MediaError, Probe, probe, run
from ..analysis.normalize import OUT_H, OUT_W, normalize
from .ass import build_ass
from .looks import Look
from .plan import RenderPlan

RENDERER_VERSION = "render-1"
FPS = 30
PUNCH_ZOOM = 0.22  # motion_hook starts this much tighter and eases out over plan.punch_in_s


@dataclass
class RenderOutput:
    video_path: str
    cover_path: str
    ass_path: str
    duration_s: float
    bytes: int


def _zoom_expr(look: Look, punch_s: float) -> str | None:
    if punch_s > 0:
        return f"{look.zoom}*(1+{PUNCH_ZOOM}*max(0,1-t/{punch_s}))"
    if look.zoom > 1.0:
        return str(look.zoom)
    return None


def _filter_escape(path: str) -> str:
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render_args(master: str, has_audio: bool, plan: RenderPlan, look: Look, ass_path: str, out: str,
                *, preset: str = "veryfast", crf: int = 20) -> list[str]:  # fmt: skip
    args = ["-y"]
    for a, b in plan.segments:
        args += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", master]
    parts: list[str] = []
    concat_in = ""
    for i, (a, b) in enumerate(plan.segments):
        parts.append(f"[{i}:v]setpts=PTS-STARTPTS,fps={FPS},scale={OUT_W}:{OUT_H},setsar=1[v{i}]")
        if has_audio:
            parts.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
        else:
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{b - a:.3f}[a{i}]")
        concat_in += f"[v{i}][a{i}]"
    parts.append(f"{concat_in}concat=n={len(plan.segments)}:v=1:a=1[vc][ac]")

    chain: list[str] = []
    z = _zoom_expr(look, plan.punch_in_s)
    if z:
        ev = ":eval=frame" if plan.punch_in_s > 0 else ""
        chain.append(f"scale=w='trunc({OUT_W}*{z}/2)*2':h='trunc({OUT_H}*{z}/2)*2'{ev},crop={OUT_W}:{OUT_H}")
    if look.grade:
        chain.append(look.grade)
    if plan.dim_until > 0:
        chain.append(f"drawbox=x=0:y=0:w=iw:h=ih:color=black@0.55:t=fill:enable='lt(t,{plan.dim_until})'")
    chain.append(f"ass=filename='{_filter_escape(ass_path)}'")
    chain.append("format=yuv420p")
    parts.append(f"[vc]{','.join(chain)}[v]")
    parts.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")

    threads = str(max(1, min(os.cpu_count() or 1, 8)))
    args += [
        "-filter_complex_threads", threads,
        "-filter_complex", ";".join(parts),
        "-map", "[v]", "-map", "[a]",
        "-t", f"{plan.duration:.3f}",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-profile:v", "high", "-r", str(FPS),
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", "-map_metadata", "-1", out,
    ]  # fmt: skip
    return args


def ensure_master(src: str, workdir: str, *, preset: str = "veryfast") -> tuple[str, Probe]:
    """The 1080x1920 master for `src`: `src` itself when it already is one, else a normalised copy."""
    p = probe(src)
    if p.width == OUT_W and p.height == OUT_H and p.rotation == 0:
        return src, p
    out = os.path.join(workdir, "master.mp4")
    normalize(src, out, p, preset=preset)
    return out, probe(out)


def render(master: str, master_probe: Probe, plan: RenderPlan, look: Look, workdir: str,
           *, preset: str = "veryfast") -> RenderOutput:  # fmt: skip
    """Render `plan` from `master` (a 1080x1920 file) into `workdir`."""
    ass_path = os.path.join(workdir, "overlay.ass")
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(build_ass(plan, look))
    out = os.path.join(workdir, "render.mp4")
    run(render_args(master, master_probe.has_audio, plan, look, ass_path, out, preset=preset))
    got = probe(out)
    if abs(got.duration_s - plan.duration) > 0.5:
        raise MediaError(f"render is {got.duration_s:.2f}s, planned {plan.duration:.2f}s")
    cover = os.path.join(workdir, "cover.jpg")
    at = min(1.0, plan.duration / 2)
    run(["-y", "-ss", f"{at:.3f}", "-i", out, "-frames:v", "1", "-q:v", "3", cover])
    return RenderOutput(out, cover, ass_path, round(got.duration_s, 3), os.path.getsize(out))
