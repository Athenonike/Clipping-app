"""Time ingest + moment finding on a long synthetic video (the build plan's "10-minute video in under
5 minutes on CPU" check).

    uv run python scripts/bench_ingest.py [minutes] [--transcriber faster-whisper|none] [--keep DIR]

With --transcriber none (the default here, since Whisper's model must be downloaded) speech time is not
included; run it with faster-whisper on a machine that can reach Hugging Face for the full number.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from media.analysis.transcribe import get_transcriber  # noqa: E402
from media.handlers.ingest import analyze_file  # noqa: E402
from media.handlers.moments import find_moments  # noqa: E402

SCENES = ["testsrc2", "smptebars", "rgbtestsrc", "yuvtestsrc", "pal75bars", "testsrc"]


def make_video(path: str, minutes: float) -> None:
    seg = 20.0
    n = int(minutes * 60 / seg)
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for i in range(n):
        args += ["-f", "lavfi", "-i", f"{SCENES[i % len(SCENES)]}=s=1920x1080:r=30:d={seg}"]
    args += ["-f", "lavfi", "-i", f"sine=f=220:d={n * seg}"]
    fc = "".join(f"[{i}:v]format=yuv420p[s{i}];" for i in range(n))
    fc += "".join(f"[s{i}]" for i in range(n)) + f"concat=n={n}:v=1[v]"
    args += ["-filter_complex", fc, "-map", "[v]", "-map", f"{n}:a", "-c:v", "libx264", "-preset",
             "ultrafast", "-crf", "28", "-c:a", "aac", path]  # fmt: skip
    subprocess.run(args, check=True)  # noqa: S603


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("minutes", type=float, nargs="?", default=10)
    ap.add_argument("--transcriber", default="none")
    ap.add_argument("--whisper-model", default="small")
    ap.add_argument("--preset", default="veryfast")
    ap.add_argument("--keep")
    a = ap.parse_args()
    work = a.keep or tempfile.mkdtemp(prefix="bench-")
    os.makedirs(work, exist_ok=True)
    src = os.path.join(work, "source.mp4")
    if not os.path.exists(src):
        t = time.monotonic()
        make_video(src, a.minutes)
        print(f"made {a.minutes:g}-minute source in {time.monotonic() - t:.0f}s")
    t = time.monotonic()
    res = analyze_file(src, work, get_transcriber(a.transcriber, a.whisper_model), preset=a.preset)
    ingest_s = time.monotonic() - t
    t = time.monotonic()
    moments = find_moments(res.transcript, res.analysis_json([]), res.probe.duration_s, 10)
    took = time.monotonic() - t
    print(f"ingest {ingest_s:.0f}s, moments {took:.1f}s, {len(moments)} moments, cores {os.cpu_count()}")
    print("step timings:", {k: round(v, 1) for k, v in res.timings.items()})


if __name__ == "__main__":
    main()
