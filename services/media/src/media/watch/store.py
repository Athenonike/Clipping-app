"""Dataset on disk: one folder per video with its frames and the capture's measurements."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Video:
    id: str
    root: Path
    capture: dict[str, Any]  # capture minus the jpeg payloads

    @property
    def frames(self) -> list[tuple[float, Path]]:
        return [(f["t"], self.root / f["file"]) for f in self.capture.get("frames", [])]

    @property
    def duration(self) -> float:
        return float(self.capture.get("duration") or 0.0)

    @property
    def title(self) -> str:
        return str((self.capture.get("meta") or {}).get("title") or "")


def import_batches(paths: list[Path], root: Path) -> tuple[int, int]:
    """Unpack capture batch files into root/videos/<id>/. Returns (imported, skipped_failed)."""
    ok = bad = 0
    for p in paths:
        data = json.loads(p.read_text())
        for v in data.get("videos", []):
            if not v.get("ok"):
                bad += 1
                continue
            d = root / "videos" / v["id"]
            d.mkdir(parents=True, exist_ok=True)
            frames = []
            for i, f in enumerate(v.get("frames", [])):
                name = f"frame_{i:02d}.jpg"
                (d / name).write_bytes(base64.b64decode(f["jpeg"].split(",", 1)[1]))
                frames.append({"t": f["t"], "file": name})
            cap = {k: val for k, val in v.items() if k != "frames"}
            cap["frames"] = frames
            (d / "capture.json").write_text(json.dumps(cap))
            ok += 1
    return ok, bad


def load(root: Path, vid: str) -> Video | None:
    p = root / "videos" / vid / "capture.json"
    if not p.exists():
        return None
    return Video(vid, p.parent, json.loads(p.read_text()))


def load_pairs(root: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (root / "pairs.jsonl").read_text().splitlines() if line.strip()]
