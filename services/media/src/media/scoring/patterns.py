"""Which library patterns a candidate uses.

A V2 pattern is a conjunction of facet items, e.g. cluster_key "hook_type=pov|hook_named_pain", and a video
matches when it has every item. Candidates are described with V2's own functions (media.corpus.facets and
traits_from_text) when that package is importable, so both sides agree on what each item means. Until V2 is
merged, a local copy of the same item rules is used (same names and buckets, built on V1's text rules); delete
it once media.corpus is on main.
"""

from __future__ import annotations

import importlib
import re
from typing import Any

from ..features.inputs import KnownTranscript
from ..features.text import caption_signals, tokens, transcript_signals
from .retrieval import PatternRef

_NUMBER = re.compile(
    r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty|hundred|thousand|million)\b", re.I
)


def _corpus() -> Any | None:
    try:
        return importlib.import_module("media.corpus")
    except ImportError:
        return None


def _duration_bucket(d: float | None) -> str | None:
    if d is None:
        return None
    return "le15" if d <= 15 else "16_30" if d <= 30 else "31_60" if d <= 60 else "gt60"


def _local_items(hook: str, hook_type: str, caption: str | None, duration_s: float | None) -> frozenset[str]:
    items = {f"hook_type={hook_type}"}
    ts = transcript_signals(KnownTranscript(text=hook, words=[]), None)
    n = len(tokens(hook))
    items.add("hook_words=" + ("short" if n <= 6 else "medium" if n <= 12 else "long"))
    for name, on in (
        ("hook_question", ts.question_in_first_line),
        ("hook_named_pain", ts.named_pain),
        ("hook_named_result", ts.named_result),
        ("hook_second_person", bool(ts.second_person_rate)),
        ("hook_number", bool(_NUMBER.search(hook))),
    ):
        if on is True:
            items.add(name)
    if (b := _duration_bucket(duration_s)) is not None:
        items.add(f"duration={b}")
    if caption is not None:
        cs = caption_signals(caption)
        if cs.cta_type:
            items.add(f"cta={cs.cta_type}")
        n_tags = cs.hashtag_count or 0
        if n_tags:
            items.add("hashtags=" + ("many" if n_tags >= 5 else "few"))
    return frozenset(items)


def candidate_items(
    hook: str, hook_type: str, caption: str | None, duration_s: float | None
) -> frozenset[str]:
    """The facet items a not-yet-filmed variant has. Structure and payoff are unknown before filming, so
    patterns that need them never match a candidate."""
    c = _corpus()
    if c is not None:
        return frozenset(c.facets(hook_type, None, None, c.traits_from_text(hook, caption, duration_s)))
    return _local_items(hook, hook_type, caption, duration_s)


def matched_patterns(items: frozenset[str], patterns: list[PatternRef]) -> list[PatternRef]:
    return [p for p in patterns if p.items and p.items <= items]
