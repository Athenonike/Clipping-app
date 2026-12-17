"""Copy a real edit onto new footage, then measure how close the copy came.

study(reference) -> recipe -> director.imitate(recipe) -> render -> measure(render) -> fidelity.
If the copy misses (cuts in the wrong places, titles missing or misplaced, wrong ending), the misses go
back to the director for one more try, and the closer copy is kept. A side-by-side sheet (reference on
top, copy below, shot by shot) is written next to the video for a person to check.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass

from ..analysis.ffmpeg import run
from . import compose, qc
from .director import Director
from .llm import Claude
from .spec import Concept, SourceMap, repair
from .study import Fidelity, Recipe, fidelity, measure, study

GOOD_ENOUGH = 80.0


@dataclass
class CopyResult:
    recipe: Recipe
    concept: Concept
    video: str
    fidelity: Fidelity
    glitches: list[str]
    sheet: str


def side_by_side(recipe: Recipe, copy_video: str, copy_duration: float, out: str, tmp: str) -> str:
    """Reference frames (top row) against the copy at the same relative moments (bottom row)."""
    k = copy_duration / max(0.1, recipe.duration)
    tiles = []
    for i, s in enumerate(recipe.shots[:16]):
        t = (s.start + s.end) / 2
        a, b = os.path.join(tmp, f"r{i}.jpg"), os.path.join(tmp, f"c{i}.jpg")
        run(["-y", "-ss", f"{t:.3f}", "-i", recipe.source, "-frames:v", "1", "-vf", "scale=180:320", a])
        run(["-y", "-ss", f"{t * k:.3f}", "-i", copy_video, "-frames:v", "1", "-vf", "scale=180:320", b])
        if os.path.exists(a) and os.path.exists(b):
            tiles.append((a, b))
    if not tiles:
        return ""
    inputs: list[str] = []
    for a, b in tiles:
        inputs += ["-i", a, "-i", b]
    n = len(tiles)
    cols = "".join(f"[{2 * i}:v][{2 * i + 1}:v]vstack=inputs=2[c{i}];" for i in range(n))
    stack = "".join(f"[c{i}]" for i in range(n)) + (f"hstack=inputs={n}[v]" if n > 1 else "null[v]")
    run(["-y", *inputs, "-filter_complex", cols + stack, "-map", "[v]", "-frames:v", "1", out])
    return out


def copy_edit(
    claude: Claude,
    src: SourceMap,
    reference: str,
    out_dir: str,
    *,
    tries: int = 2,
    recipe: Recipe | None = None,
    log: Callable[[str], None] = print,
) -> CopyResult:
    say = log
    os.makedirs(out_dir, exist_ok=True)
    name = os.path.splitext(os.path.basename(reference))[0]
    if recipe is None:
        say(f"Studying {name}...")
        recipe = study(reference, claude)
    with open(os.path.join(out_dir, f"{name}.recipe.json"), "w") as f:
        f.write(recipe.model_dump_json(indent=1))
    director = Director(claude, src)
    best: CopyResult | None = None
    notes = ""
    for attempt in range(1, tries + 1):
        concept = repair(director.imitate(recipe.summary(), name, notes), src)
        concept.id = f"copy-{name}-{attempt}"
        video = os.path.join(out_dir, f"{concept.id}.mp4")
        work = video + ".work"
        with open(video[:-4] + ".json", "w") as f:
            f.write(concept.model_dump_json(indent=1))
        pb = compose.render(concept, src, video, work)
        compose.cleanup(work)
        copy = measure(video)
        fid = fidelity(recipe, copy)
        glitches = qc.check(video, concept, pb.duration)
        with tempfile.TemporaryDirectory() as tmp:
            sheet = side_by_side(recipe, video, pb.duration, video[:-4] + ".compare.jpg", tmp)
        say(f"  try {attempt}: fidelity {fid.score} | {fid.notes[:3]} | glitches {glitches or 'none'}")
        result = CopyResult(recipe, concept, video, fid, glitches, sheet)
        if best is None or (fid.score - 12 * len(glitches)) > (best.fidelity.score - 12 * len(best.glitches)):
            best = result
        if fid.score >= GOOD_ENOUGH and not glitches:
            break
        notes = "\n".join(fid.notes + [f"glitch: {g}" for g in glitches])
    assert best is not None
    with open(os.path.join(out_dir, f"{name}.copy.json"), "w") as f:
        json.dump(
            {
                "reference": reference,
                "video": best.video,
                "fidelity": best.fidelity.model_dump(),
                "glitches": best.glitches,
                "concept": best.concept.model_dump(),
            },
            f,
            indent=1,
        )
    return best
