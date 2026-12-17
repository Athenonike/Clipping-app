"""Decide what a render shows, second by second, from a brief, its source clip and the transcript.

No ffmpeg and no database here, so every rule is unit-testable. The plan is stored on the render row
(renders.plan) so a reviewer can see exactly what was burned in and when.

What the renderer does with each part of a brief:

* Source clip: cut from the 1080x1920 master at the brief's timestamps (capped at MAX_CLIP_S).
* Hook line: burned in as text at the open, held long enough to read.
* On-screen text: a title held near the top after the hook, until the end (or the CTA).
* Captions: the words spoken in the clip, from the word-timed transcript, a few words at a time with the
  spoken word highlighted. If the transcript has no words in the clip, there are no captions.
* Opening: rendered only where the source footage can do it (RENDERABLE_OPENINGS). Openings that need the
  creator on camera are left as a first-shot instruction in creator_todo, and the video opens on the clip.
* Format: only clip_edit is a complete edit of source footage. Every other format needs the creator (face,
  voice, reaction, skit), so the render is the clip layer they build on and creator_todo says what to film.
* CTA: burned in over the last seconds only when it holds no per-creator placeholder ({tracking_link},
  {promo_code}); otherwise the creator adds it in the post caption.

Everything stays inside the area the Reels, TikTok and Shorts interfaces leave clear (SAFE_*).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .looks import Look

OUT_W, OUT_H = 1080, 1920
# Approximate clear area across Reels, TikTok and Shorts at 1080x1920: the top tabs, the right-hand action
# buttons and the bottom caption/username block cover the rest.
SAFE_TOP = 250
SAFE_BOTTOM = 440
SAFE_LEFT = 80
SAFE_RIGHT = 170

MAX_CLIP_S = 90.0
MIN_CLIP_S = 1.0
TEASER_S = 1.5  # result_first: how much of the payoff plays before the clip starts
PUNCH_S = 0.5  # motion_hook: length of the opening punch-in
CTA_S = 2.2

RENDERABLE_OPENINGS = {"result_first", "text_card", "motion_hook"}

# What the creator still has to film when the brief's opening or format needs them.
OPENING_TODO = {
    "face_cam": "Film the first shot: your face close to camera, already mid-sentence, saying the hook.",
    "screen_first": "Film the first shot: a screen recording of the product, thumb already moving.",
    "reaction_cold_open": "Film the first shot: your genuine reaction before the viewer sees why.",
    "in_scene": "Film the first shot: the situation already in progress (POV or skit), no intro.",
}
FORMAT_TODO = {
    "talking_head_screen": "Film yourself saying the hook to camera; put it before this video or show this "
    "video picture-in-picture while you talk.",
    "green_screen": "Green-screen yourself over this video and say the hook.",
    "reaction_split": "Film your reaction and stack it under this video (split screen).",
    "voiceover_broll": "Record the hook as a voiceover and open on B-roll from your own day before this "
    "clip.",
    "skit": "Film the skit setup in character; this video is the payoff that follows it.",
}
_PLACEHOLDER = re.compile(r"\{[a-z_]+\}")
_PUNCT_END = re.compile(r"[.!?,;:]$")


@dataclass
class Overlay:
    kind: str  # hook | card | title | cta
    text: str
    start: float
    end: float


@dataclass
class CaptionEvent:
    start: float
    end: float
    words: list[str]
    active: int | None  # index of the word being spoken, None for no highlight


@dataclass
class TodoItem:
    kind: str  # film_first_shot | film_format | voiceover | tracking | disclosure
    text: str


@dataclass
class RenderPlan:
    look: str
    format: str
    opening: str | None
    opening_rendered: str  # what the video actually opens with
    clip_start: float
    clip_end: float
    segments: list[tuple[float, float]]  # source time ranges, played in order
    duration: float
    punch_in_s: float
    dim_until: float
    overlays: list[Overlay]
    captions: list[CaptionEvent]
    caption_source: str  # transcript | none | source_has_captions
    word_timings: str  # real | estimated | none
    ready_to_post: bool
    creator_todo: list[TodoItem]
    post_caption: str
    warnings: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        d = asdict(self)
        d["segments"] = [[round(a, 3), round(b, 3)] for a, b in self.segments]
        d["captions"] = len(self.captions)  # the events themselves are in the ASS file; keep the row small
        return d


def read_time(text: str) -> float:
    """Seconds to hold a line of on-screen text: ~0.28 s a word plus a beat, 2.2 to 4.5 s."""
    n = len(text.split())
    return min(4.5, max(2.2, 1.2 + 0.28 * n))


def _words_in(words: list[dict[str, Any]], start: float, end: float) -> list[tuple[str, float, float]]:
    out: list[tuple[str, float, float]] = []
    for w in words:
        try:
            s = float(w.get("s", 0))
            e = float(w.get("e", s))
        except (TypeError, ValueError):
            continue
        text = str(w.get("w", "")).strip()
        if text and start <= (s + e) / 2 <= end:
            out.append((text, max(s, start), min(max(e, s + 0.05), end)))
    return out


def chunk_captions(
    words: list[tuple[str, float, float]], per_chunk: int, *, max_chunk_s: float = 1.6, gap_s: float = 0.35
) -> list[list[tuple[str, float, float]]]:
    """Group timed words into caption chunks: at most `per_chunk` words, broken at punctuation, pauses and
    `max_chunk_s`, so a chunk is always something a viewer reads in one glance."""
    chunks: list[list[tuple[str, float, float]]] = []
    cur: list[tuple[str, float, float]] = []
    for w in words:
        if cur and (
            len(cur) >= per_chunk
            or w[1] - cur[-1][2] > gap_s
            or w[2] - cur[0][1] > max_chunk_s
            or _PUNCT_END.search(cur[-1][0])
        ):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def caption_events(
    words: list[tuple[str, float, float]], look: Look, offset: float, hide_before: float, end: float
) -> list[CaptionEvent]:
    """Caption events in output time. Each chunk stays up until the next one starts (or 0.3 s after its last
    word); with a highlight colour, one event per spoken word so the highlight follows the voice."""
    out: list[CaptionEvent] = []
    chunks = chunk_captions(words, look.words_per_chunk)
    for ci, ch in enumerate(chunks):
        c_start = ch[0][1] + offset
        nxt = chunks[ci + 1][0][1] + offset if ci + 1 < len(chunks) else ch[-1][2] + offset + 0.3
        c_end = min(nxt, ch[-1][2] + offset + 0.6, end)
        texts = [t for t, _, _ in ch]
        spans: list[tuple[float, float, int | None]]
        if look.active is None or len(ch) == 1:
            spans = [(c_start, c_end, None)]
        else:
            spans = []
            for wi, (_, s, _) in enumerate(ch):
                ws = s + offset if wi else c_start
                we = ch[wi + 1][1] + offset if wi + 1 < len(ch) else c_end
                spans.append((ws, we, wi))
        for s, e, active in spans:
            s = max(s, hide_before)
            if e - s >= 0.04:
                out.append(CaptionEvent(round(s, 3), round(e, 3), texts, active))
    return out


def _norm(x: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", x.lower()).strip()


def _same_text(a: str, b: str) -> bool:
    return _norm(a) == _norm(b) or _norm(b) in _norm(a)


def build_plan(
    content: dict[str, Any],
    *,
    look: Look,
    opening: str | None,
    words: list[dict[str, Any]],
    word_timings: str = "real",
    source_duration: float | None = None,
    burn_captions: bool = True,
) -> RenderPlan:
    """Plan one render. `content` is a BriefContent dict; `words` the source video's transcript words
    ({w, s, e}); `word_timings` says whether those times came from speech recognition ("real") or were
    spread evenly over the text ("estimated"). `burn_captions=False` is for sources that already carry
    burned-in captions, where a second set would sit on top of them."""
    warnings: list[str] = []
    clip = content["source_clip"]
    start = max(0.0, float(clip["start_s"]))
    end = float(clip["end_s"])
    if source_duration is not None and end > source_duration:
        warnings.append(f"clip end {end:.2f}s is past the video's end; cut at {source_duration:.2f}s")
        end = source_duration
    if end - start > MAX_CLIP_S:
        warnings.append(f"clip is {end - start:.1f}s; cut to {MAX_CLIP_S:.0f}s")
        end = start + MAX_CLIP_S
    if end - start < MIN_CLIP_S:
        raise ValueError(f"clip {start:.2f}-{end:.2f}s is shorter than {MIN_CLIP_S}s")
    clip_len = end - start
    fmt = str(content.get("format") or "clip_edit")
    hook = str(content.get("hook_line") or "").strip()
    titles = [t.strip() for t in content.get("on_screen_text") or [] if t and t.strip()]
    title = titles[0] if titles else ""
    if title and hook and _same_text(hook, title):
        title = ""

    # Opening.
    segments: list[tuple[float, float]] = [(start, end)]
    teaser = 0.0
    punch = 0.0
    dim_until = 0.0
    rendered = "cold_open_on_clip"
    if opening == "result_first" and clip_len >= 4.0:
        teaser = min(TEASER_S, clip_len * 0.3)
        segments = [(end - teaser, end), (start, end)]
        rendered = "result_first"
    elif opening == "text_card":
        dim_until = min(read_time(hook), clip_len)
        rendered = "text_card"
    elif opening == "motion_hook":
        punch = PUNCH_S
        rendered = "motion_hook (punch-in zoom)"
    elif opening == "result_first":
        warnings.append("clip too short for a payoff teaser; opened on the clip")
    duration = round(sum(b - a for a, b in segments), 3)

    # Text overlays (output time).
    overlays: list[Overlay] = []
    hook_end = 0.0
    if hook:
        hook_end = min(duration, max(read_time(hook), teaser))
        overlays.append(Overlay("card" if dim_until else "hook", hook, 0.0, round(hook_end, 3)))
    cta = str(content.get("cta") or "").strip()
    cta_ok = bool(cta) and not _PLACEHOLDER.search(cta) and duration - hook_end >= CTA_S + 1.0
    cta_start = duration - CTA_S if cta_ok else duration
    if title and cta_start - hook_end >= 1.0:
        overlays.append(Overlay("title", title, round(hook_end, 3), round(cta_start, 3)))
    if cta_ok:
        overlays.append(Overlay("cta", cta, round(cta_start, 3), duration))

    # Captions: only the main clip's words, shifted by the teaser.
    captions: list[CaptionEvent] = []
    if burn_captions:
        timed = _words_in(words, start, end)
        captions = caption_events(
            timed, look, offset=teaser - start, hide_before=max(dim_until, teaser), end=duration
        )
    caption_source = "transcript" if captions else ("none" if burn_captions else "source_has_captions")
    if not burn_captions:
        word_timings = "none"
    elif not captions:
        word_timings = "none"
        warnings.append("no transcript words in this clip: rendered without captions")

    # What is left for a creator.
    todo: list[TodoItem] = []
    if opening and opening not in RENDERABLE_OPENINGS and opening in OPENING_TODO:
        todo.append(TodoItem("film_first_shot", OPENING_TODO[opening]))
    if fmt in FORMAT_TODO:
        todo.append(TodoItem("film_format", FORMAT_TODO[fmt]))
    ready = not todo
    if fmt == "clip_edit":
        todo.append(TodoItem("voiceover", "Optional: say the hook in your own voice over the first seconds."))
    if cta and not cta_ok:
        todo.append(TodoItem("tracking", f"Put the call to action in the post caption: {cta}"))
    todo.append(
        TodoItem(
            "disclosure",
            str(content.get("disclosure") or "Turn on the platform's paid-partnership label and keep #ad."),
        )
    )

    return RenderPlan(
        look=look.name,
        format=fmt,
        opening=opening,
        opening_rendered=rendered,
        clip_start=round(start, 3),
        clip_end=round(end, 3),
        segments=segments,
        duration=duration,
        punch_in_s=punch,
        dim_until=round(dim_until, 3),
        overlays=overlays,
        captions=captions,
        caption_source=caption_source,
        word_timings=word_timings,
        ready_to_post=ready,
        creator_todo=todo,
        post_caption=str(content.get("caption") or ""),
        warnings=warnings,
    )


_OPENING_LABEL = re.compile(r"^Opening \(([a-z ]+)\)")


def opening_from_shots(content: dict[str, Any]) -> str | None:
    """Recover the opening from the first shot's label ("Opening (result first): ...") for briefs that come
    without their variant row, as in `media-render file`."""
    shots = content.get("shots") or []
    if shots:
        m = _OPENING_LABEL.match(str(shots[0].get("description", "")))
        if m:
            return m.group(1).replace(" ", "_")
    return None
