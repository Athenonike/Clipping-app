"""Sentences, candidate windows, energy and the rules-based moment picker (used without an LLM key,
for silent videos, and to top up an LLM answer that came back short)."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from ..analysis.transcribe import Word

MIN_S, MAX_S = 3.0, 20.0
SWEET_LO, SWEET_HI = 6.0, 15.0

KINDS = (
    "demo_result",
    "surprising_claim",
    "before_after",
    "problem",
    "how_to",
    "reaction",
    "story",
    "other",
)

_HOOK_WORDS = re.compile(
    r"\b(you|your|why|how|what|secret|never|stop|nobody|everyone|best|worst|most|only|first|free|"
    r"actually|mistake|wrong|before|after|crazy|insane|wait|look|watch|imagine|finally)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d|\b(one|two|three|five|ten|hundred|thousand|million|percent)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Sentence:
    idx: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass
class Moment:
    start_s: float
    end_s: float
    topic: str
    reason: str
    kind: str = "other"
    score: float = 0.0
    energy: float = 0.0
    picked_by: str = "rules"
    text: str = ""
    meta: dict[str, float] = field(default_factory=dict)

    @property
    def duration(self) -> float:
        return self.end_s - self.start_s


def sentences(words: Sequence[Word], *, pause_s: float = 0.7, max_s: float = 12.0) -> list[Sentence]:
    """Split words into sentences on end punctuation, long pauses, or runaway length."""
    out: list[Sentence] = []
    cur: list[Word] = []

    def flush() -> None:
        if cur:
            out.append(Sentence(len(out), cur[0].s, cur[-1].e, " ".join(w.w for w in cur).strip()))
            cur.clear()

    for w in words:
        if cur and (w.s - cur[-1].e > pause_s or w.e - cur[0].s > max_s):
            flush()
        cur.append(w)
        if w.w.rstrip("\"')").endswith((".", "?", "!")):
            flush()
    flush()
    return out


class EnergyCurve:
    """Per-second energy in 0..1: ranks of loudness and motion, so quiet videos have peaks too."""

    def __init__(self, loudness_db: Sequence[float], motion: Sequence[float]) -> None:
        n = max(len(loudness_db), len(motion), 1)
        loud = list(loudness_db) + [min(loudness_db, default=-90.0)] * (n - len(loudness_db))
        mot = list(motion) + [0.0] * (n - len(motion))
        self.values = [0.6 * a + 0.4 * b for a, b in zip(_rank(loud), _rank(mot), strict=True)]

    def mean(self, start: float, end: float) -> float:
        lo, hi = int(math.floor(start)), max(int(math.ceil(end)), int(math.floor(start)) + 1)
        window = self.values[lo:hi]
        return round(sum(window) / len(window), 4) if window else 0.0


def _rank(xs: Sequence[float]) -> list[float]:
    if not xs:
        return []
    if max(xs) - min(xs) < 1e-9:
        return [0.5] * len(xs)
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    for r, i in enumerate(order):
        out[i] = r / (len(xs) - 1)
    return out


def snap(start: float, end: float, cuts: Sequence[float], duration: float) -> tuple[float, float]:
    """Move edges onto a nearby shot cut so a clip doesn't open or close a few frames into a new shot."""
    s = min((c for c in cuts if start - 0.5 <= c <= start + 0.3), key=lambda c: abs(c - start), default=start)
    e = min((c for c in cuts if end - 0.3 <= c <= end + 0.5), key=lambda c: abs(c - end), default=end)
    s, e = max(0.0, s), min(duration, e)
    return round(s, 3), round(e, 3)


def speech_window(sents: Sequence[Sentence], i: int, j: int, duration: float) -> tuple[float, float]:
    """Sentence i..j inclusive, with a short lead-in and tail that never runs into the neighbours."""
    prev_end = sents[i - 1].end if i > 0 else 0.0
    next_start = sents[j + 1].start if j + 1 < len(sents) else duration
    start = max(prev_end, sents[i].start - 0.15, 0.0)
    end = min(next_start, sents[j].end + 0.25, duration)
    return start, end


def _hook_score(text: str) -> float:
    first = text[:160]
    s = 0.0
    s += 0.35 if "?" in first else 0.0
    s += min(0.35, 0.12 * len(_HOOK_WORDS.findall(first)))
    s += 0.2 if _NUMBER.search(first) else 0.0
    s += 0.1 if text.rstrip().endswith((".", "!", "?")) else 0.0
    return min(1.0, s)


def _length_score(d: float) -> float:
    if SWEET_LO <= d <= SWEET_HI:
        return 1.0
    if d < SWEET_LO:
        return max(0.0, (d - MIN_S) / (SWEET_LO - MIN_S))
    return max(0.0, (MAX_S - d) / (MAX_S - SWEET_HI))


def overlap(a: Moment, b: Moment) -> float:
    """Overlap as a share of the shorter moment."""
    inter = max(0.0, min(a.end_s, b.end_s) - max(a.start_s, b.start_s))
    return inter / max(1e-6, min(a.duration, b.duration))


def select(cands: Sequence[Moment], k: int, *, max_overlap: float = 0.25) -> list[Moment]:
    """Greedy by score, skipping candidates that mostly repeat one already picked."""
    picked: list[Moment] = []
    for c in sorted(cands, key=lambda m: m.score, reverse=True):
        if all(overlap(c, p) <= max_overlap for p in picked):
            picked.append(c)
        if len(picked) >= k:
            break
    return picked


def speech_candidates(
    sents: Sequence[Sentence], energy: EnergyCurve, cuts: Sequence[float], duration: float
) -> list[Moment]:
    out: list[Moment] = []
    for i in range(len(sents)):
        for j in range(i, len(sents)):
            start, end = speech_window(sents, i, j, duration)
            start, end = snap(start, end, cuts, duration)
            d = end - start
            if d > MAX_S:
                break
            if d < MIN_S:
                continue
            text = " ".join(s.text for s in sents[i : j + 1])
            words = len(text.split())
            e = energy.mean(start, end)
            density = min(1.0, words / max(d, 1e-6) / 3.0)  # ~3 words/s is brisk speech
            hook = _hook_score(text)
            score = 0.35 * hook + 0.25 * e + 0.2 * _length_score(d) + 0.2 * density
            out.append(
                Moment(
                    start_s=start,
                    end_s=end,
                    topic=_topic(text),
                    reason=f"rules: hook {hook:.2f}, energy {e:.2f}, {words} words in {d:.1f}s",
                    score=round(score, 4),
                    energy=e,
                    text=text,
                    meta={"first_sentence": float(i), "last_sentence": float(j)},
                )
            )
    return out


def visual_candidates(
    shots: Sequence[tuple[float, float]], energy: EnergyCurve, duration: float
) -> list[Moment]:
    """For videos without speech: windows made of whole shots (long shots are sliced)."""
    pieces: list[tuple[float, float]] = []
    for a, b in shots:
        if b - a <= MAX_S:
            pieces.append((a, b))
        else:
            n = math.ceil((b - a) / 10.0)
            step = (b - a) / n
            pieces += [(a + k * step, a + (k + 1) * step) for k in range(n)]
    out: list[Moment] = []
    for i in range(len(pieces)):
        for j in range(i, len(pieces)):
            start, end = pieces[i][0], pieces[j][1]
            d = end - start
            if d > MAX_S:
                break
            if d < MIN_S:
                continue
            e = energy.mean(start, end)
            n_shots = j - i + 1
            pace = min(1.0, n_shots / max(d / 2.5, 1.0))  # a cut every ~2.5s reads as lively
            score = 0.5 * e + 0.3 * _length_score(d) + 0.2 * pace
            out.append(
                Moment(
                    start_s=round(start, 3),
                    end_s=round(min(end, duration), 3),
                    topic=f"Visual segment, {n_shots} shot{'s' if n_shots > 1 else ''}",
                    reason=f"rules (no speech): energy {e:.2f}, {n_shots} shots in {d:.1f}s",
                    score=round(score, 4),
                    energy=e,
                )
            )
    return out


def _topic(text: str, n: int = 8) -> str:
    words = text.split()
    t = " ".join(words[:n])
    return t + ("…" if len(words) > n else "")
