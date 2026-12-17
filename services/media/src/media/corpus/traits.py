"""Content-only traits of a public video, computed from its hook text and duration.

For a Short or Reel found through an API we have no video file, so the hook we can read is the title (YouTube,
where it usually repeats the on-screen hook) or the caption's first line (Instagram). These traits are stored
in public_videos.derived and kept after raw API fields are purged. Scorer code can call `traits_from_text` on
its own candidate hooks so they are described the same way.
"""

from __future__ import annotations

import re
from typing import Any

from ..features.inputs import KnownTranscript
from ..features.text import caption_signals, tokens, transcript_signals

TRAITS_VERSION = 1

_HASHTAG = re.compile(r"#\w+")
_URL = re.compile(r"https?://\S+")
_NUMBER = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty|hundred|thousand|million)\b", re.I
)


def hook_text(title: str | None, caption: str | None) -> str | None:
    """Title if there is one, else the caption's first line, with hashtags and links removed."""
    raw = title if title and title.strip() else (caption or "").strip().split("\n", 1)[0]
    text = _URL.sub("", _HASHTAG.sub("", raw or "")).strip(" -|:")
    return " ".join(text.split()) or None


def duration_bucket(duration_s: float | None) -> str | None:
    if duration_s is None:
        return None
    if duration_s <= 15:
        return "le15"
    if duration_s <= 30:
        return "16_30"
    if duration_s <= 60:
        return "31_60"
    return "gt60"


def length_bucket(n_words: int) -> str:
    return "short" if n_words <= 6 else "medium" if n_words <= 12 else "long"


def traits_from_text(
    hook: str | None, caption: str | None = None, duration_s: float | None = None
) -> dict[str, Any]:
    """Traits for public_videos.derived. Booleans are only meaningful when `hook` is not None."""
    out: dict[str, Any] = {"v": TRAITS_VERSION, "duration_bucket": duration_bucket(duration_s)}
    if hook:
        ts = transcript_signals(KnownTranscript(text=hook, words=[]), None)
        toks = tokens(hook)
        out.update(
            hook_words=length_bucket(len(toks)),
            hook_question=bool(ts.question_in_first_line),
            hook_named_pain=bool(ts.named_pain),
            hook_named_result=bool(ts.named_result),
            hook_second_person=bool(ts.second_person_rate),
            hook_number=bool(_NUMBER.search(hook)),
        )
    if caption is not None:
        cs = caption_signals(caption)
        out["cta"] = cs.cta_type or "none"
        out["hashtags"] = "many" if (cs.hashtag_count or 0) >= 5 else "few" if cs.hashtag_count else "none"
    return out
