"""Transcript and caption signals that need no model: counts, rates and keyword rules."""

from __future__ import annotations

import re

from .inputs import KnownTranscript, Word
from .schema import CaptionSignals, TranscriptSignals

_WORD = re.compile(r"[a-z0-9']+")
_SECOND_PERSON = {"you", "your", "yours", "you're", "youre", "you'll", "you've", "yourself", "ya", "u"}
_PAIN = re.compile(
    r"\b(tired of|struggl\w*|hate|annoy\w*|problem|stuck|can't|cannot|stop (wasting|doing)|mistake\w*|"
    r"waste\w*|broke|expensive|hard to|frustrat\w*|pain|worst)\b"
)
_RESULT = re.compile(
    r"\b(\d+\s?(%|percent|x|k|dollars|pounds|lbs|kg|days|hours|minutes)|saved?|made \$?\d|lost \d+|doubled|"
    r"tripled|results?|finally|in (one|a) (week|day|month)|went from)\b"
)
_HASHTAG = re.compile(r"#(\w+)")
_CTA = {
    "link": re.compile(r"\b(link in (my )?bio|tap the link|link below|click the link)\b"),
    "download": re.compile(r"\b(download|install|get the app|app store|google play)\b"),
    "follow": re.compile(r"\b(follow (me|for)|subscribe)\b"),
    "comment": re.compile(r"\b(comment|let me know|tell me)\b"),
    "save_share": re.compile(r"\b(save this|share this|send this to)\b"),
    "try": re.compile(r"\b(try it|try this|sign up|use code|free trial)\b"),
}


def tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def first_line(t: KnownTranscript, seconds: float = 3.0) -> str | None:
    """The first spoken sentence, max 25 words; without punctuation, the words up to 3 s past the hook."""
    if not t.words:
        return (t.text.split(".")[0].strip() or None) if t.text else None
    out: list[str] = []
    for w in t.words:
        # Unpunctuated speech: stop 3 s past the hook window.
        if len(out) >= 25 or (out and w.s >= seconds + 3.0):
            break
        word = w.w.strip()
        out.append(word)
        if word.endswith((".", "?", "!")):
            break
    return " ".join(x for x in out if x) or None


def speech_seconds(words: list[Word], duration_s: float) -> float:
    covered = 0.0
    end = 0.0
    for w in sorted(words, key=lambda x: x.s):
        s, e = max(w.s, end), min(w.e, duration_s)
        if e > s:
            covered += e - s
        end = max(end, w.e)
    return covered


def transcript_signals(t: KnownTranscript | None, duration_s: float | None) -> TranscriptSignals:
    if t is None:
        return TranscriptSignals()
    toks = tokens(t.text)
    line = first_line(t) or ""
    low = t.text.lower()
    return TranscriptSignals(
        text=t.text,
        language=t.language,
        word_count=len(toks),
        words_per_second=round(len(toks) / duration_s, 3) if duration_s else None,
        second_person_rate=round(sum(1 for x in toks if x in _SECOND_PERSON) / len(toks), 4)
        if toks
        else None,
        question_in_first_line="?" in line
        or bool(re.match(r"^(why|how|what|who|did|do|does|is|are|can|would)\b", line.lower())),
        named_pain=bool(_PAIN.search(low)) if toks else None,
        named_result=bool(_RESULT.search(low)) if toks else None,
    )


def caption_signals(caption: str | None) -> CaptionSignals:
    if caption is None:
        return CaptionSignals()
    tags = [t.lower() for t in _HASHTAG.findall(caption)]
    low = caption.lower()
    cta = next((name for name, rx in _CTA.items() if rx.search(low)), None)
    return CaptionSignals(
        text=caption,
        length_chars=len(caption),
        hashtags=tags,
        hashtag_count=len(tags),
        has_cta=cta is not None,
        cta_type=cta,
    )
