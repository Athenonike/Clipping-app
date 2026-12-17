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
from pydantic.json_schema import SkipJsonSchema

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
        default=False,
        description="Source already has captions burned in (they show whenever its frames show).",
    )
    caption_band: tuple[float, float] = Field(
        (0.54, 0.63), description="Vertical band (fraction of height) where burned captions sit."
    )
    words: list[Word] = []
    sentences: list[tuple[float, float]] = Field(
        default=[], description="Spoken sentences or phrases (start, end), split at real pauses in the audio."
    )
    shots: list[Shot] = []
    beats: list[Beat] = []
    summary: str = ""
    comments: list[str] = Field(
        default=[], description="Audience comments on the original post: objections, questions."
    )
    brand: str = ""

    def words_between(self, a: float, b: float) -> list[Word]:
        return [w for w in self.words if w.start < b and w.end > a]

    def transcript(self) -> str:
        return " ".join(w.text for w in self.words)


# ---------------------------------------------------------------------------------------------------------
# Concept: the edit decision list.

Focus = Literal["top", "center", "bottom"]
TextStyle = Literal["hook", "label", "caption", "meme", "sticker", "big_number", "subtitle", "clean"]
Position = Literal["top", "upper", "lower", "bottom", "center"]
Sfx = Literal["whoosh", "pop", "ding", "riser", "hit", "scratch", "tick"]
Voice = Literal["male_casual", "male_deep", "female_casual", "female_bright"]


class Clip(BaseModel):
    kind: Literal["clip"] = "clip"
    src_in: float
    src_out: float
    speed: float = Field(default=1.0, description="1.0 to 1.5. Speech is sped up with its pitch kept.")
    zoom: float = Field(default=1.0, description="1.0 full frame to 1.4 punch-in.")
    focus: Focus = "center"
    reverse: bool = False
    mute: bool = False
    freeze_end: float = Field(default=0.0, description="Hold the last frame this many seconds (0 to 0.5).")


class Still(BaseModel):
    kind: Literal["still"] = "still"
    src_t: float
    duration: float
    zoom: float = 1.0
    focus: Focus = "center"
    push_in: bool = Field(default=False, description="Slow zoom while holding.")


class Card(BaseModel):
    kind: Literal["card"] = "card"
    duration: float
    text: str = Field(description="Big centred text, at most 12 words.")
    bg: Literal["black", "white", "brand", "blur"] = "black"
    src_t: float | None = Field(
        default=None, description="For bg=blur: blurred source frame behind the text."
    )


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
    # Exact placement, for copying a reference edit (0 = not set). Hidden from the director's schema: the
    # full concept schema is at the structured-output grammar limit. CopyOverlay exposes them.
    y: SkipJsonSchema[float] = 0.0
    size: SkipJsonSchema[int] = 0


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
    meme_caption: str = Field(default="", description="For layout meme_top: the caption in the white bar.")
    hide_source_captions: bool = Field(
        default=False,
        description="Blur out the source's burned-in captions (do this when the source audio is muted).",
    )
    source_audio: Literal["keep", "duck", "mute"] = "keep"
    voice: Voice = "male_casual"
    timeline: list[Segment]
    overlays: list[Overlay] = []
    voiceover: list[VoiceLine] = []
    sfx: list[SfxCue] = []
    caption: str = Field(default="", description="Post caption, with #ad for a paid partnership.")
    parents: list[str] = []
    generation: int = 0


class ConceptBatch(BaseModel):
    concepts: list[Concept]


class CopyOverlay(BaseModel):
    start: float = Field(description="Seconds on the finished video's clock.")
    end: float
    text: str
    style: TextStyle = "label"
    y: float = Field(description="Vertical centre as a fraction of frame height, copied from the reference.")
    size: int = Field(description="Font size in px on a 1080x1920 frame, copied from the reference.")


class CopyConcept(BaseModel):
    """A smaller concept schema for copying a reference edit: clips and cards, exactly placed titles."""

    name: str
    strategy: str = Field(description="The reference's structure in one line, plus what had to change.")
    hook: str = Field(description="What the viewer sees and hears in the first second.")
    timeline: list[Clip | Card]
    overlays: list[CopyOverlay] = []
    sfx: list[SfxCue] = []
    caption: str = Field(default="", description="Post caption, with #ad for a paid partnership.")

    def to_concept(self) -> Concept:
        return Concept(
            name=self.name,
            strategy=self.strategy,
            format="imitation",
            hook=self.hook,
            timeline=list(self.timeline),
            overlays=[Overlay(position="upper", **o.model_dump()) for o in self.overlays],
            sfx=self.sfx,
            caption=self.caption,
        )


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


# Clean-edit limits. Earlier versions allowed 3x ramps, reversing, muting and blurring the burned-in captions;
# viewers read all of those as glitches: dead air, flashing captions, a smeared band across the chin.
SPEED_RANGE = (1.0, 1.5)  # pitch-preserved speech stays natural up to ~1.5x
MAX_ZOOM = 1.4  # tighter crops of a 1080p source turn soft
MAX_FREEZE = 0.5
MAX_STILL = 0.8
MAX_CARD = 1.2
SNAP_WINDOW = 0.45  # move a cut up to this far to land between words


def _boundaries(src: SourceMap) -> list[float]:
    """Points where a cut doesn't clip a word: before the first word, between words, after the last."""
    if not src.words:
        return []
    pts = [max(0.0, src.words[0].start - 0.05)]
    for a, b in zip(src.words, src.words[1:], strict=False):
        pts.append((a.end + b.start) / 2 if b.start > a.end else b.start)
    pts.append(min(src.duration, src.words[-1].end + 0.05))
    return pts


def _snap(t: float, pts: list[float]) -> float:
    if not pts:
        return t
    best = min(pts, key=lambda p: abs(p - t))
    return best if abs(best - t) <= SNAP_WINDOW else t


SENTENCE_PULL_IN, SENTENCE_PULL_OUT = 1.6, 1.2


def _whole_sentences(seg: Clip, src: SourceMap, first: bool, last: bool) -> None:
    """Start a clip where a sentence starts and end it where one ends, unless that means a big change.

    A clip that starts deep inside a sentence skips ahead to the next one when that is close.

    Opening mid-clause read as a flop signal in watched Shorts, and so did ending mid-sentence. The
    opening clip and the closing clip always get whole sentences.
    """
    if not src.sentences:
        return
    starts = [a for a, _ in src.sentences]
    for a, b in src.sentences:
        if a < seg.src_in < b:
            nxt = next((x for x in starts if x > seg.src_in), None)
            if first or seg.src_in - a <= SENTENCE_PULL_IN:
                seg.src_in = a
            elif nxt is not None and nxt - seg.src_in <= SENTENCE_PULL_IN and nxt < seg.src_out - 1.0:
                seg.src_in = nxt  # skip the half sentence instead of starting on it
        if a < seg.src_out < b and (last or b - seg.src_out <= SENTENCE_PULL_OUT):
            seg.src_out = b


END_TAIL = 0.7  # breathing room after the last word, so the video doesn't stop on the word


def _land_the_ending(timeline: list[Segment], src: SourceMap) -> None:
    """Give the last clip a beat after its final word: the pause that follows in the source, then a hold.

    Ending the instant the last word ends reads as the video cutting out early.
    """
    if not timeline or not isinstance(timeline[-1], Clip):
        return
    last = timeline[-1] = timeline[-1].model_copy()
    words_after = [w.start for w in src.words if w.start >= last.src_out - 0.05]
    starts_after = [a for a, _ in src.sentences if a >= last.src_out - 0.05]
    limit = min([src.duration, *words_after[:1], *starts_after[:1]]) - 0.05
    cuts = [s.start for s in src.shots[1:] if s.start > last.src_out]
    if cuts:
        limit = min(limit, cuts[0] - SHOT_EDGE)
    extra = _clamp(limit - last.src_out, 0.0, END_TAIL * last.speed)
    last.src_out += extra
    last.freeze_end = max(last.freeze_end, _clamp(END_TAIL - extra / last.speed, 0.0, MAX_FREEZE))


SHOT_EDGE = 0.17  # transition frames the source's own editor left around its cuts


def _no_repeat(seg: Clip, earlier: list[Clip]) -> bool:
    """Viewers hear a replayed stretch of speech as a stutter. Trim this clip off any footage an earlier
    clip already used (whole-sentence snapping can stretch neighbours over the same words); False = drop."""
    for e in earlier:
        if seg.src_in < e.src_out - 0.05 and seg.src_out > e.src_in + 0.05:
            if seg.src_in >= e.src_in:
                seg.src_in = e.src_out
            else:
                seg.src_out = e.src_in
    return seg.src_out - seg.src_in >= MIN_SEG


def _clear_of_shot_changes(seg: Clip, src: SourceMap) -> None:
    """Keep a clip from grabbing a stray frame or a dissolve from the neighbouring source shot."""
    for shot in src.shots[1:]:
        cut = shot.start
        if seg.src_in - 0.05 <= cut <= seg.src_in + SHOT_EDGE:
            seg.src_in = min(cut + 0.07, seg.src_out - MIN_SEG)
        if seg.src_out - SHOT_EDGE <= cut <= seg.src_out + 0.05:
            seg.src_out = max(cut - SHOT_EDGE, seg.src_in + MIN_SEG)


def repair(c: Concept, src: SourceMap) -> Concept:
    """Clamp a concept into a clean, renderable edit of `src`. Returns a new concept.

    Finished-clock times (overlays, voiceover, sfx) are remapped segment by segment, so a clip that gets
    shorter or longer keeps its text and sounds attached to the same moment.
    """
    c = _open_on_content(c)
    d = src.duration
    pts = _boundaries(src)
    old_spans: list[tuple[float, float]] = []
    out: list[Segment] = []
    t_old = 0.0
    clip_idx = [i for i, x in enumerate(c.timeline) if isinstance(x, Clip)]
    last_clip = clip_idx[-1] if clip_idx and clip_idx[-1] == len(c.timeline) - 1 else -1
    for i, seg in enumerate(c.timeline):
        od = segment_duration(seg)
        seg = seg.model_copy()
        if isinstance(seg, Clip):
            _whole_sentences(seg, src, first=i == 0, last=i == last_clip)
            seg.src_in = _clamp(_snap(seg.src_in, pts), 0.0, d - MIN_SEG)
            seg.src_out = _clamp(_snap(seg.src_out, pts), seg.src_in + MIN_SEG, d)
            _clear_of_shot_changes(seg, src)
            if not _no_repeat(seg, [x for x in out if isinstance(x, Clip)]):
                t_old += od
                continue
            seg.speed = _clamp(seg.speed, *SPEED_RANGE)
            seg.zoom = _clamp(seg.zoom, 1.0, MAX_ZOOM)
            seg.freeze_end = _clamp(seg.freeze_end, 0.0, MAX_FREEZE)
            seg.reverse = False
            seg.mute = False
        elif isinstance(seg, Still):
            seg.src_t = _clamp(seg.src_t, 0.0, d - 0.05)
            seg.duration = _clamp(seg.duration, MIN_SEG, MAX_STILL)
            seg.zoom = _clamp(seg.zoom, 1.0, MAX_ZOOM)
        elif isinstance(seg, Card):
            seg.duration = _clamp(seg.duration, MIN_SEG, MAX_CARD)
            seg.text = " ".join(seg.text.split()[:12])
            if seg.src_t is not None:
                seg.src_t = _clamp(seg.src_t, 0.0, d - seg.duration - 0.05)
        elif isinstance(seg, Split):
            seg.top_speed = _clamp(seg.top_speed, *SPEED_RANGE)
            seg.bottom_speed = _clamp(seg.bottom_speed, *SPEED_RANGE)
            seg.top_in = _clamp(seg.top_in, 0.0, d - MIN_SEG)
            seg.bottom_in = _clamp(seg.bottom_in, 0.0, d - MIN_SEG)
            room = min((d - seg.top_in) / seg.top_speed, (d - seg.bottom_in) / seg.bottom_speed)
            seg.duration = _clamp(seg.duration, MIN_SEG, max(MIN_SEG, min(room, 6.0)))
            if seg.audio == "none":
                seg.audio = "bottom"
        if segment_duration(seg) >= MIN_SEG:
            old_spans.append((t_old, od))
            out.append(seg)
        t_old += od
    # Trim the tail so the whole video stays under MAX_SECONDS.
    total, kept, new_spans = 0.0, [], []
    for seg, span in zip(out, old_spans, strict=False):
        nd = segment_duration(seg)
        if total + nd > MAX_SECONDS:
            break
        kept.append(seg)
        new_spans.append((span, (total, nd)))
        total += nd
    if not kept:
        kept = [Clip(src_in=0.0, src_out=min(d, 10.0))]
        total = segment_duration(kept[0])
        new_spans = [((0.0, total), (0.0, total))]

    def remap(t: float) -> float | None:
        for (os_, od), (ns, nd) in new_spans:
            if os_ <= t < os_ + od or (t == os_ + od and od > 0):
                return ns + (t - os_) / od * nd if od > 0 else ns
        return None

    fixed = c.model_copy(update={"timeline": kept, "hide_source_captions": False})
    ovs = []
    for o in c.overlays:
        a, b = remap(o.start), remap(min(o.end, t_old) - 1e-6)
        if a is None:
            continue
        b = b if b is not None and b > a else min(total, a + (o.end - o.start))
        pos = "upper" if o.position == "center" else o.position  # the face lives in the centre
        ovs.append(
            o.model_copy(
                update={
                    "start": a,
                    "end": max(a + 0.8, min(b, total)),
                    "position": pos,
                    "text": " ".join(o.text.split()[:16]),
                    "y": _clamp(o.y, 0.13, 0.74) if o.y else 0.0,
                    "size": int(_clamp(o.size, 36, 240)) if o.size else 0,
                }
            )
        )
    fixed.overlays = ovs
    vos = []
    for v in c.voiceover:
        a = remap(v.start)
        if a is None or a > total - 0.3 or not v.text.strip():
            continue
        vos.append(v.model_copy(update={"start": a}))
    fixed.voiceover = vos
    if src.burned_captions:
        # The creator's captions are in the picture: the creator's voice must be what is heard, or the words
        # on screen contradict the audio. Narration only plays over segments without source captions (cards).
        fixed.source_audio = "keep"
        fixed.voiceover = [v for v in vos if _over_card(v.start, kept)]
    fixed.sfx = [x.model_copy(update={"at": remap(x.at)}) for x in c.sfx if remap(x.at) is not None]
    # The tail is added last: it only appends time, so nothing already placed moves. Text that ran to the
    # end stays up through the hold.
    old_total = total_duration(fixed)
    _land_the_ending(fixed.timeline, src)
    new_total = total_duration(fixed)
    if new_total > old_total:
        fixed.overlays = [
            o.model_copy(update={"end": new_total}) if o.end >= old_total - 0.05 else o
            for o in fixed.overlays
        ]
    fixed.overlays = _one_title_per_spot(fixed.overlays)
    return fixed


def _one_title_per_spot(overlays: list[Overlay]) -> list[Overlay]:
    """Two titles in the same spot read as a glitch: the earlier one ends where the next begins."""
    out = sorted((o.model_copy() for o in overlays), key=lambda o: o.start)
    for i, a in enumerate(out):
        for b in out[i + 1 :]:
            same = abs(a.y - b.y) < 0.05 if (a.y and b.y) else a.position == b.position
            if same and b.start < a.end:
                a.end = max(a.start + 0.3, b.start)
                break
    return out


def _open_on_content(c: Concept) -> Concept:
    """Frame 1 must be real footage: leading title cards become a hook line over the first shot.

    Black or blurred title-card openings showed up only in flops when real Shorts were compared.
    """
    lead, texts = 0.0, []
    timeline = list(c.timeline)
    while len(timeline) > 1 and isinstance(timeline[0], Card):
        card = timeline.pop(0)
        assert isinstance(card, Card)
        lead += segment_duration(card)
        texts.append(card.text)
    if not lead:
        return c

    def shift(t: float) -> float:
        return max(0.0, t - lead)

    overlays = [
        o.model_copy(update={"start": shift(o.start), "end": shift(o.end)})
        for o in c.overlays
        if o.end - lead > 0.3
    ]
    hook = " ".join(" ".join(texts).split()[:10])
    if hook and not any(o.start < 0.5 and o.position in ("top", "upper") for o in overlays):
        overlays.insert(0, Overlay(start=0.0, end=2.4, text=hook, style="hook", position="upper"))
    return c.model_copy(
        update={
            "timeline": timeline,
            "overlays": overlays,
            "voiceover": [
                v.model_copy(update={"start": shift(v.start)}) for v in c.voiceover if v.start >= lead
            ],
            "sfx": [x.model_copy(update={"at": shift(x.at)}) for x in c.sfx if x.at >= lead],
        }
    )


def _over_card(t: float, timeline: list[Segment]) -> bool:
    cur = 0.0
    for seg in timeline:
        dur = segment_duration(seg)
        if cur <= t < cur + dur:
            return isinstance(seg, Card) and seg.bg != "blur"
        cur += dur
    return False


def total_duration(c: Concept) -> float:
    return sum(segment_duration(s) for s in c.timeline)
