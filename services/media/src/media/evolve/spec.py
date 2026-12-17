"""The edit language the creative director writes in, and the map of the source it reads.

A `Concept` is a complete, renderable video: an ordered timeline of segments cut from the source (at any
speed, zoom or crop, in any order), generated cards and split screens, text overlays, a voiceover script and
sound effects. Concepts are produced and mutated by the director (an LLM) and rendered by `compose`.
Validation here keeps every concept renderable: times are clamped to the source, durations are bounded, and
text is length-limited, so a creative but sloppy concept is repaired instead of crashing the renderer.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------------------------------------
# Source map: what the director and the audience panel know about the uploaded video.


class Word(BaseModel):
    text: str
    start: float
    end: float


class Shot(BaseModel):
    start: float
    end: float


class Beat(BaseModel):
    start: float
    end: float
    what: str = Field(description="What is on screen and said, in a few words.")
    role: str = Field(description="before | intro | step | product | reveal | payoff | other")


class SourceMap(BaseModel):
    path: str
    duration: float
    width: int
    height: int
    has_audio: bool
    burned_captions: bool = Field(
        False, description="Source already has captions burned in (they show whenever its frames show)."
    )
    caption_band: tuple[float, float] = Field(
        (0.54, 0.63), description="Vertical band (fraction of height) where burned captions sit."
    )
    words: list[Word] = []
    shots: list[Shot] = []
    beats: list[Beat] = []
    summary: str = ""
    comments: list[str] = Field(
        [], description="Audience comments on the original post: objections, questions."
    )
    brand: str = ""

    def words_between(self, a: float, b: float) -> list[Word]:
        return [w for w in self.words if w.start < b and w.end > a]

    def transcript(self) -> str:
        return " ".join(w.text for w in self.words)


# ---------------------------------------------------------------------------------------------------------
# Concept: the edit decision list.

Focus = Literal["top", "center", "bottom"]
TextStyle = Literal["hook", "label", "caption", "meme", "sticker", "big_number", "subtitle"]
Position = Literal["top", "upper", "lower", "bottom", "center"]
Sfx = Literal["whoosh", "pop", "ding", "riser", "hit", "scratch", "tick"]
Voice = Literal["male_casual", "male_deep", "female_casual", "female_bright"]


class Clip(BaseModel):
    kind: Literal["clip"] = "clip"
    src_in: float
    src_out: float
    speed: float = Field(1.0, description="0.5 slow motion to 3.0 speed ramp. Audio is muted when not 1.0.")
    zoom: float = Field(1.0, description="1.0 full frame to 2.2 tight crop.")
    focus: Focus = "center"
    reverse: bool = False
    mute: bool = False
    freeze_end: float = Field(0.0, description="Hold the last frame this many seconds (0 to 2).")


class Still(BaseModel):
    kind: Literal["still"] = "still"
    src_t: float
    duration: float
    zoom: float = 1.0
    focus: Focus = "center"
    push_in: bool = Field(False, description="Slow zoom while holding.")


class Card(BaseModel):
    kind: Literal["card"] = "card"
    duration: float
    text: str = Field(description="Big centred text, at most 12 words.")
    bg: Literal["black", "white", "brand", "blur"] = "black"
    src_t: float | None = Field(None, description="For bg=blur: blurred source frame behind the text.")


class Split(BaseModel):
    kind: Literal["split"] = "split"
    duration: float
    top_in: float
    bottom_in: float
    top_speed: float = 1.0
    bottom_speed: float = 1.0
    top_label: str = ""
    bottom_label: str = ""
    audio: Literal["top", "bottom", "none"] = "none"


Segment = Clip | Still | Card | Split


class Overlay(BaseModel):
    start: float = Field(description="Seconds on the finished video's clock.")
    end: float
    text: str
    style: TextStyle = "label"
    position: Position = "upper"


class VoiceLine(BaseModel):
    start: float = Field(description="Seconds on the finished video's clock.")
    text: str


class SfxCue(BaseModel):
    at: float
    kind: Sfx


class Concept(BaseModel):
    id: str = ""
    name: str = Field(description="Short memorable name for the concept.")
    strategy: str = Field(
        description="The creative idea in one or two sentences: why a viewer stops and stays."
    )
    format: str = Field(
        description="e.g. objection_reply, before_after_split, meme, myth_bust, speedrun, pov"
    )
    hook: str = Field(description="What the viewer sees and hears in the first second.")
    layout: Literal["full", "meme_top"] = "full"
    meme_caption: str = Field("", description="For layout meme_top: the caption in the white bar.")
    hide_source_captions: bool = Field(
        False,
        description="Blur out the source's burned-in captions (do this when the source audio is muted).",
    )
    source_audio: Literal["keep", "duck", "mute"] = "keep"
    voice: Voice = "male_casual"
    timeline: list[Segment]
    overlays: list[Overlay] = []
    voiceover: list[VoiceLine] = []
    sfx: list[SfxCue] = []
    caption: str = Field("", description="Post caption, with #ad for a paid partnership.")
    parents: list[str] = []
    generation: int = 0


class ConceptBatch(BaseModel):
    concepts: list[Concept]


# ---------------------------------------------------------------------------------------------------------
# Repair: keep LLM-written concepts renderable.

MAX_SECONDS = 45.0
MIN_SEG = 0.25


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def segment_duration(seg: Segment) -> float:
    if isinstance(seg, Clip):
        return (seg.src_out - seg.src_in) / seg.speed + seg.freeze_end
    return seg.duration


def repair(c: Concept, src: SourceMap) -> Concept:
    """Clamp a concept into what the renderer can make from `src`. Returns a new concept."""
    d = src.duration
    out: list[Segment] = []
    for seg in c.timeline:
        seg = seg.model_copy()
        if isinstance(seg, Clip):
            seg.src_in = _clamp(seg.src_in, 0.0, d - MIN_SEG)
            seg.src_out = _clamp(seg.src_out, seg.src_in + MIN_SEG, d)
            seg.speed = _clamp(seg.speed, 0.5, 3.0)
            seg.zoom = _clamp(seg.zoom, 1.0, 2.2)
            seg.freeze_end = _clamp(seg.freeze_end, 0.0, 2.0)
            if seg.reverse:  # reversing buffers every frame in memory: cap the span
                seg.src_in = max(seg.src_in, seg.src_out - 6.0)
        elif isinstance(seg, Still):
            seg.src_t = _clamp(seg.src_t, 0.0, d - 0.05)
            seg.duration = _clamp(seg.duration, MIN_SEG, 4.0)
            seg.zoom = _clamp(seg.zoom, 1.0, 2.2)
        elif isinstance(seg, Card):
            seg.duration = _clamp(seg.duration, MIN_SEG, 4.0)
            seg.text = " ".join(seg.text.split()[:14])
            if seg.src_t is not None:
                seg.src_t = _clamp(seg.src_t, 0.0, d - 0.05)
        elif isinstance(seg, Split):
            seg.top_speed = _clamp(seg.top_speed, 0.5, 3.0)
            seg.bottom_speed = _clamp(seg.bottom_speed, 0.5, 3.0)
            longest = max(seg.top_speed, seg.bottom_speed)
            seg.top_in = _clamp(seg.top_in, 0.0, d - MIN_SEG)
            seg.bottom_in = _clamp(seg.bottom_in, 0.0, d - MIN_SEG)
            room = min((d - seg.top_in) / seg.top_speed, (d - seg.bottom_in) / seg.bottom_speed)
            seg.duration = _clamp(seg.duration, MIN_SEG, max(MIN_SEG, min(room, 8.0 / max(1.0, longest / 2))))
        if segment_duration(seg) >= MIN_SEG:
            out.append(seg)
    # Trim the tail so the whole video stays under MAX_SECONDS.
    total, kept = 0.0, []
    for seg in out:
        if total + segment_duration(seg) > MAX_SECONDS:
            break
        kept.append(seg)
        total += segment_duration(seg)
    if not kept:
        kept = [Clip(src_in=0.0, src_out=min(d, 10.0))]
        total = segment_duration(kept[0])
    fixed = c.model_copy(update={"timeline": kept})
    fixed.overlays = [
        o.model_copy(
            update={
                "start": _clamp(o.start, 0, total),
                "end": _clamp(o.end, o.start + 0.2, total),
                "text": " ".join(o.text.split()[:16]),
            }
        )
        for o in c.overlays
        if o.start < total
    ]
    fixed.voiceover = [v for v in c.voiceover if v.start < total - 0.3 and v.text.strip()]
    fixed.sfx = [s for s in c.sfx if 0 <= s.at < total]
    return fixed


def total_duration(c: Concept) -> float:
    return sum(segment_duration(s) for s in c.timeline)
