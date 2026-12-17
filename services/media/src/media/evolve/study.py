"""Study a finished short video and write down every editing choice as a recipe that can be copied.

Measured, not guessed: cut times (scene changes), every piece of on-screen text with its timing, position and
size (OCR on frames 4x a second), when speech starts and stops, how long the video runs after the last word,
whether the sound fades out, and loudness. Claude then labels what each shot does (hook, step, payoff...)
from a frame per shot, so the recipe can be rebuilt beat for beat on other footage.

The same measurement runs on our own rebuild, which is how `fidelity()` scores a copy against its original.
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from ..analysis.ffmpeg import probe, run
from .llm import Claude, image_block
from .sourcemap import mean_volume, speech_spans

OCR_FPS = 4
CUT_TOLERANCE = 0.35  # seconds, after scaling the copy to the original's length
OCR_WIDTH = 540  # frames are OCR'd at this width; positions are stored as fractions, so size doesn't matter


class TextBlock(BaseModel):
    start: float
    end: float
    text: str
    x: float = Field(description="Centre, fraction of frame width.")
    y: float = Field(description="Centre, fraction of frame height.")
    w: float
    h: float
    line_h: float = Field(description="Height of one line of text, fraction of frame height.")
    lines: int
    dark_text: bool = Field(description="Dark letters (usually on a light box) rather than light letters.")
    upper: bool = Field(description="Set in capitals.")
    kind: Literal["caption", "title", "scene"] = Field(
        default="title",
        description="caption = speech subtitles; title = text the editor added; scene = text in the footage "
        "itself (a product label, a shirt print, a sign).",
    )


class TitleSeen(BaseModel):
    text: str = Field(description="Exact on-screen text (not speech subtitles), as written.")
    y: float = Field(description="Vertical centre as a fraction of frame height (0 top, 1 bottom).")
    size: Literal["small", "medium", "large", "huge"] = Field(
        description="Letter height: small ~2.5% of frame height, medium ~3.5%, large ~5%, huge 8%+."
    )
    dark_text: bool
    upper: bool


class ShotRole(BaseModel):
    index: int
    titles: list[TitleSeen] = Field(
        default=[], description="Every title, label, number or sticker visible in this shot's frame."
    )
    role: Literal["hook", "setup", "step", "proof", "payoff", "reaction", "cta", "broll", "other"]
    shows: str = Field(description="What is on screen, in a few words.")
    framing: Literal["close", "medium", "wide", "screen", "product", "text_only"]
    motion: str = Field(description="Camera or edit motion: static, punch-in, zoom, handheld, speed ramp...")


class ShotLabels(BaseModel):
    shots: list[ShotRole]
    scene_text: list[int] = Field(
        default=[],
        description="Indexes (from the numbered on-screen text list) of text that is part of the footage "
        "(printed on a product, clothing or the background), not added by the editor.",
    )
    text_look: str = Field(
        default="",
        description="How the editor's titles look: font weight, colour, box or none, outline or shadow, "
        "which words are highlighted and in what colour, how they animate in.",
    )
    structure: str = Field(description="The edit's structure in one sentence, beat by beat.")
    why_it_works: str = Field(
        description="One or two sentences: the craft choices that make it hold attention."
    )


class Shot(BaseModel):
    start: float
    end: float
    role: str = "other"
    shows: str = ""
    framing: str = ""
    motion: str = ""


class Recipe(BaseModel):
    source: str
    duration: float
    width: int
    height: int
    shots: list[Shot]
    texts: list[TextBlock]
    speech: list[tuple[float, float]]
    first_speech: float | None
    last_speech_end: float | None
    tail: float = Field(description="Seconds the video runs after the last speech ends.")
    end_fade: bool = Field(description="Sound fades out over the last half second rather than stopping.")
    loudness: float = Field(description="Mean volume in dB.")
    structure: str = ""
    why_it_works: str = ""
    text_look: str = ""

    def summary(self) -> str:
        """Plain-text recipe, for a director to follow and for people to read."""
        lines = [
            f"Length {self.duration:.1f}s, {len(self.shots)} shots, average shot "
            f"{self.duration / max(1, len(self.shots)):.1f}s. Speech starts at "
            f"{self.first_speech if self.first_speech is not None else '-'}s; "
            f"the video runs {self.tail:.1f}s "
            f"after the last word{', sound fades out' if self.end_fade else ''}.",
        ]
        if self.structure:
            lines.append(f"Structure: {self.structure}")
        if self.why_it_works:
            lines.append(f"Why it works: {self.why_it_works}")
        if self.text_look:
            lines.append(f"Title look: {self.text_look}")
        lines.append("Shots:")
        for i, s in enumerate(self.shots):
            lines.append(
                f"  {i:2d}. {s.start:5.2f}-{s.end:5.2f}s ({s.end - s.start:.2f}s) [{s.role}] {s.framing} "
                f"{s.motion}: {s.shows}"
            )
        lines.append("On-screen text (y = centre as fraction of height, size = line height in px at 1920):")
        for t in self.texts:
            lines.append(
                f"  {t.start:5.2f}-{t.end:5.2f}s {t.kind:7s} y={t.y:.2f} size={t.line_h * 1920:.0f}px "
                f"{'dark' if t.dark_text else 'light'}{' CAPS' if t.upper else ''} {t.lines} line(s): "
                f'"{t.text}"'
            )
        return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------
# On-screen text


_engine: Any = None
_engine_lock = threading.Lock()


def _ocr(img: Image.Image) -> list[dict[str, Any]]:
    """Text lines with boxes from one frame (RapidOCR: text detector + recogniser, good on video text)."""
    global _engine
    with _engine_lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR  # optional extra "evolve"

            _engine = RapidOCR()
        engine = _engine
    import numpy as np

    res, _ = engine(np.asarray(img))
    out: list[dict[str, Any]] = []
    for box, text, conf in res or []:
        if float(conf) < 0.75 or not re.search(r"[A-Za-z0-9]", text):
            continue
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        out.append({"w": text.strip(), "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys)})
    return out


def _lines(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group words into lines (similar top, similar height), then lines into blocks (stacked, close)."""
    rows: list[list[dict[str, Any]]] = []
    for w in sorted(words, key=lambda w: (w["y0"], w["x0"])):
        h = w["y1"] - w["y0"]
        for row in rows:
            r0 = row[0]
            if abs(r0["y0"] - w["y0"]) < 0.5 * h and abs((r0["y1"] - r0["y0"]) - h) < 0.6 * h:
                row.append(w)
                break
        else:
            rows.append([w])
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def _blocks(words: list[dict[str, Any]], fw: int, fh: int, img: Image.Image) -> list[dict[str, Any]]:
    rows = sorted(_lines(words), key=lambda r: min(w["y0"] for w in r))
    blocks: list[list[list[dict[str, Any]]]] = []
    for row in rows:
        top = min(w["y0"] for w in row)
        h = max(w["y1"] - w["y0"] for w in row)
        if blocks:
            prev = blocks[-1][-1]
            pb = max(w["y1"] for w in prev)
            ph = max(w["y1"] - w["y0"] for w in prev)
            if top - pb < 0.8 * max(h, ph) and abs(h - ph) < 0.5 * max(h, ph):
                blocks[-1].append(row)
                continue
        blocks.append([row])
    out = []
    gray = ImageOps.grayscale(img)
    for b in blocks:
        ws = [w for row in b for w in row]
        x0, y0 = min(w["x0"] for w in ws), min(w["y0"] for w in ws)
        x1, y1 = max(w["x1"] for w in ws), max(w["y1"] for w in ws)
        text = "\n".join(" ".join(w["w"] for w in row) for row in b)
        letters = re.sub(r"[^A-Za-z]", "", text)
        inside = list(gray.crop((x0, y0, x1, y1)).getdata())
        light = sum(1 for v in inside if v > 180)
        dark = sum(1 for v in inside if v < 75)
        line_h = sum(max(w["y1"] - w["y0"] for w in row) for row in b) / len(b)
        out.append(
            {
                "text": text,
                "x": (x0 + x1) / 2 / fw,
                "y": (y0 + y1) / 2 / fh,
                "w": (x1 - x0) / fw,
                "h": (y1 - y0) / fh,
                "line_h": line_h / fh,
                "lines": len(b),
                # Letter strokes are the minority of a text box: few light pixels means light letters.
                "dark_text": light > dark,
                "upper": bool(letters) and letters.upper() == letters,
            }
        )
    return out


def on_screen_text(path: str, duration: float, tmp: str) -> list[TextBlock]:
    run(["-y", "-i", path, "-vf", f"fps={OCR_FPS},scale={OCR_WIDTH}:-2", "-q:v", "3", f"{tmp}/o_%05d.jpg"])
    frames = sorted(f for f in os.listdir(tmp) if f.startswith("o_"))

    def read(name: str) -> tuple[float, list[dict[str, Any]]]:
        t = (int(name[2:7]) - 1) / OCR_FPS
        img = Image.open(os.path.join(tmp, name)).convert("RGB")
        return t, _blocks(_ocr(img), img.width, img.height, img)

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        seen = list(ex.map(read, frames))
    step = 1 / OCR_FPS
    open_: list[dict[str, Any]] = []
    done: list[dict[str, Any]] = []
    for t, blocks in seen:
        still: list[dict[str, Any]] = []
        for b in blocks:
            match = next(
                (
                    o
                    for o in open_
                    if abs(o["y"] - b["y"]) < 0.04
                    and difflib.SequenceMatcher(None, o["text"], b["text"]).ratio() > 0.6
                ),
                None,
            )
            if match:
                match["end"] = t + step
                if len(b["text"]) > len(match["text"]):
                    match.update({k: v for k, v in b.items()})
                still.append(match)
                open_.remove(match)
            else:
                still.append({**b, "start": t, "end": t + step})
        done += open_
        open_ = still
    done += open_
    blocks_ = [
        TextBlock(**{**b, "end": min(b["end"], duration)}) for b in done if b["end"] - b["start"] >= 0.45
    ]
    return sorted(blocks_, key=lambda b: (b.start, b.y))


def _mark_captions(texts: list[TextBlock], speech: list[tuple[float, float]]) -> None:
    """Text that changes every second or so at one height while someone is talking is subtitles."""
    by_band: dict[int, list[TextBlock]] = {}
    for t in texts:
        by_band.setdefault(round(t.y * 20), []).append(t)
    for band in by_band.values():
        short = [t for t in band if t.end - t.start < 1.6 and t.lines <= 2]
        talking = [t for t in short if any(a - 0.3 <= t.start <= b + 0.3 for a, b in speech)]
        if len(talking) >= 4 and len(talking) >= 0.6 * len(band):
            for t in band:
                t.kind = "caption"


# ---------------------------------------------------------------------------------------------------------
# Sound


def _end_fade(path: str, duration: float) -> bool:
    """Is the last half second clearly quieter at its end than at its start?"""
    levels = []
    for a in (duration - 0.5, duration - 0.15):
        proc = subprocess.run(  # noqa: S603
            [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-ss", f"{max(0.0, a):.3f}", "-t", "0.15"]
            + ["-i", path, "-af", "volumedetect", "-vn", "-f", "null", "-"],
            capture_output=True,
            text=True,
            check=False,
        )
        m = re.search(r"mean_volume: (-?[0-9.]+) dB", proc.stderr)
        levels.append(float(m.group(1)) if m else -91.0)
    return levels[1] < levels[0] - 6 or levels[1] < -45


def cut_times(path: str, floor: float = 0.09, ratio: float = 4.0) -> list[float]:
    """Cuts, including jump cuts inside one setup, which a fixed scene threshold misses.

    A frame is a cut when its change score is well above the frames around it, so steady motion (hands,
    camera shake) doesn't count but a jump in the same framing does.
    """
    with tempfile.NamedTemporaryFile(suffix=".txt") as f:
        run(
            [
                "-y",
                "-i",
                path,
                "-vf",
                f"scale=160:-2,select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file={f.name}",
                "-an",
                "-f",
                "null",
                "-",
            ]
        )
        txt = Path(f.name).read_text()
    ts = [float(x) for x in re.findall(r"pts_time:([0-9.]+)", txt)]
    sc = [float(x) for x in re.findall(r"scene_score=([0-9.]+)", txt)]
    cuts = []
    for i, (t, s) in enumerate(zip(ts, sc, strict=False)):
        around = sorted(sc[max(0, i - 6) : i] + sc[i + 1 : i + 7])
        med = around[len(around) // 2] if around else 0.0
        if s >= floor and s > ratio * med + 0.02:
            cuts.append(t)
    return cuts


def measure(path: str) -> Recipe:
    """Everything that can be measured without a model."""
    pr = probe(path)
    dur = pr.duration_s
    cuts = [c for c in cut_times(path) if 0.15 < c < dur - 0.15]
    merged: list[float] = []
    for c in cuts:  # a dissolve shows up as two or three changes a frame apart
        if not merged or c - merged[-1] > 0.2:
            merged.append(c)
    bounds = [0.0, *merged, dur]
    shots = [Shot(start=a, end=b) for a, b in zip(bounds, bounds[1:], strict=False)]
    speech = speech_spans(path) if pr.has_audio else []
    first = speech[0][0] if speech else None
    last = speech[-1][1] if speech else None
    with tempfile.TemporaryDirectory() as tmp:
        texts = on_screen_text(path, dur, tmp)
    _mark_captions(texts, speech)
    return Recipe(
        source=os.path.abspath(path),
        duration=dur,
        width=pr.width,
        height=pr.height,
        shots=shots,
        texts=texts,
        speech=speech,
        first_speech=first,
        last_speech_end=last,
        tail=max(0.0, dur - last) if last is not None else 0.0,
        end_fade=_end_fade(path, dur) if pr.has_audio else False,
        loudness=mean_volume(path) if pr.has_audio else -91.0,
    )


LABEL_SYSTEM = """You are a senior short-form video editor breaking down a viral edit so it can be copied
exactly. You get one frame from the middle of each shot (numbered), the measured cut list, the on-screen text
and the speech timing. Label every shot's job in the edit and describe what it shows and how it moves.
Be concrete and literal; don't praise."""


def label(claude: Claude, recipe: Recipe, model: str = "claude-opus-5-5") -> Recipe:
    content: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, s in enumerate(recipe.shots):
            t = (s.start + s.end) / 2
            jpg = os.path.join(tmp, f"s{i}.jpg")
            run(["-y", "-ss", f"{t:.3f}", "-i", recipe.source, "-frames:v", "1", "-vf", "scale=360:-2", jpg])
            if os.path.exists(jpg):
                content += [
                    {"type": "text", "text": f"Shot {i} ({s.start:.2f}-{s.end:.2f}s):"},
                    image_block(jpg),
                ]
        content.append({"type": "text", "text": recipe.summary()})
        found = "\n".join(
            f"  [{i}] {t.start:.2f}s y={t.y:.2f}: {t.text!r}" for i, t in enumerate(recipe.texts)
        )
        content.append({"type": "text", "text": f"Numbered on-screen text found by OCR:\n{found}"})
        labels = claude.parse(
            stage="study.label",
            model=model,
            system=LABEL_SYSTEM,
            content=content,
            schema=ShotLabels,
            effort="medium",
            max_tokens=8000,
        )
    for i in labels.scene_text:
        if 0 <= i < len(recipe.texts):
            recipe.texts[i].kind = "scene"
    size_h = {"small": 0.025, "medium": 0.035, "large": 0.05, "huge": 0.1}
    for lab in labels.shots:
        if 0 <= lab.index < len(recipe.shots):
            s = recipe.shots[lab.index]
            s.role, s.shows, s.framing, s.motion = lab.role, lab.shows, lab.framing, lab.motion
            for seen in lab.titles:
                # OCR gives exact geometry; Claude catches what it misses (big single numbers, stylised text).
                known = any(
                    t.start < s.end
                    and t.end > s.start
                    and difflib.SequenceMatcher(None, t.text.lower(), seen.text.lower()).ratio() > 0.6
                    for t in recipe.texts
                )
                if not known:
                    recipe.texts.append(
                        TextBlock(
                            start=s.start,
                            end=s.end,
                            text=seen.text,
                            x=0.5,
                            y=seen.y,
                            w=0.5,
                            h=size_h[seen.size],
                            line_h=size_h[seen.size],
                            lines=1,
                            dark_text=seen.dark_text,
                            upper=seen.upper,
                        )
                    )
    recipe.texts.sort(key=lambda t: (t.start, t.y))
    recipe.structure, recipe.why_it_works = labels.structure, labels.why_it_works
    recipe.text_look = labels.text_look
    return recipe


def study(path: str, claude: Claude | None) -> Recipe:
    recipe = measure(path)
    return label(claude, recipe) if claude is not None else recipe


# ---------------------------------------------------------------------------------------------------------
# How close is a copy?


class Fidelity(BaseModel):
    score: float = Field(description="0-100, how closely the copy follows the original's edit.")
    shot_count: tuple[int, int]
    cut_match: float = Field(description="Share of the original's cuts the copy has within 0.25 s (scaled).")
    length_ratio: float
    title_match: float = Field(description="Share of the original's titles the copy has at a similar place.")
    tail_diff: float
    notes: list[str]


def fidelity(original: Recipe, copy: Recipe) -> Fidelity:
    """Compare two measured recipes. Times are compared after scaling the copy to the original's length."""
    k = original.duration / max(0.1, copy.duration)
    oc = [s.start for s in original.shots[1:]]
    cc = [s.start * k for s in copy.shots[1:]]
    hit = sum(1 for c in oc if any(abs(c - x) <= CUT_TOLERANCE for x in cc))
    extra = sum(1 for x in cc if not any(abs(c - x) <= CUT_TOLERANCE for c in oc))
    cut_match = hit / max(1, len(oc) + extra) if oc or cc else 1.0
    ot = [t for t in original.texts if t.kind == "title"]
    ct = [t for t in copy.texts if t.kind == "title"]
    notes: list[str] = []
    matched = 0
    for t in ot:
        m = next(
            (
                c
                for c in ct
                if abs(c.y - t.y) < 0.06
                and abs(c.start * k - t.start) < 0.5
                and 0.6 < c.line_h / max(1e-6, t.line_h) < 1.6
            ),
            None,
        )
        if m:
            matched += 1
        else:
            notes.append(f'title "{t.text[:40]}" at {t.start:.1f}s y={t.y:.2f} has no counterpart')
    title_match = matched / len(ot) if ot else (1.0 if not ct else 0.5)
    length_ratio = copy.duration / max(0.1, original.duration)
    tail_diff = copy.tail - original.tail
    if (
        tail_diff < -0.4
    ):  # a longer landing than the reference is on purpose (cut-off endings read as glitches)
        notes.append(f"ending: copy runs {copy.tail:.1f}s after the last word, original {original.tail:.1f}s")
    if abs(length_ratio - 1) > 0.15:
        notes.append(f"length: copy {copy.duration:.1f}s vs original {original.duration:.1f}s")
    score = 100 * (
        0.4 * cut_match
        + 0.3 * title_match
        + 0.15 * max(0.0, 1 - abs(length_ratio - 1) * 2)
        + 0.15 * max(0.0, 1 - max(0.0, -tail_diff))
    )
    return Fidelity(
        score=round(score, 1),
        shot_count=(len(original.shots), len(copy.shots)),
        cut_match=round(cut_match, 2),
        length_ratio=round(length_ratio, 2),
        title_match=round(title_match, 2),
        tail_diff=round(tail_diff, 2),
        notes=notes,
    )
