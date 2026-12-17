"""Which library patterns a candidate uses.

A V2 pattern is a conjunction of discrete facets (cluster_key "hook_type=pov|named_pain=true"), so
membership is deterministic. When V2's own matcher (media.corpus.patterns.match) is importable we use it,
so both sides agree on facet definitions; otherwise we derive the same facets from the candidate text with
V1's text rules.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable
from typing import Any

from ..features.text import _CTA, _PAIN, _RESULT, _SECOND_PERSON, tokens
from .retrieval import PatternRef

_QUESTION = re.compile(r"^(why|how|what|who|did|do|does|is|are|can|would)\b")
_NUMBER = re.compile(r"\d")


def candidate_signals(
    hook_text: str, hook_type: str, on_screen: str | None, caption: str | None, fmt: str, length_s: float
) -> dict[str, Any]:
    """A partial video_features.signals row for a not-yet-filmed variant (same keys V1 writes)."""
    low = " ".join(x for x in (hook_text, on_screen) if x).lower()
    toks = tokens(low)
    return {
        "hook": {"spoken_first_line": hook_text, "onscreen_text_3s": on_screen, "hook_type": hook_type},
        "transcript": {
            "named_pain": bool(_PAIN.search(low)),
            "named_result": bool(_RESULT.search(low)),
            "question_in_first_line": "?" in hook_text or bool(_QUESTION.match(hook_text.lower().strip())),
            "second_person_rate": (sum(1 for t in toks if t in _SECOND_PERSON) / len(toks)) if toks else None,
        },
        "caption": {
            "text": caption,
            "cta": next((k for k, rx in _CTA.items() if rx.search((caption or "").lower())), None),
        },
        "format": fmt,
        "duration_s": length_s,
    }


def facets(signals: dict[str, Any]) -> dict[str, str]:
    """Flat facet values, lower-case strings, matching how V2 writes cluster keys."""
    h, t = signals.get("hook", {}), signals.get("transcript", {})
    text = " ".join(x for x in (h.get("spoken_first_line"), h.get("onscreen_text_3s")) if x)
    out = {
        "hook_type": h.get("hook_type"),
        "named_pain": t.get("named_pain"),
        "named_result": t.get("named_result"),
        "question_in_first_line": t.get("question_in_first_line"),
        "second_person": (t.get("second_person_rate") or 0) > 0,
        "has_number": bool(_NUMBER.search(text)),
        "format": signals.get("format"),
        "cta": (signals.get("caption") or {}).get("cta"),
    }
    return {k: str(v).lower() for k, v in out.items() if v is not None}


def _v2_matcher() -> Callable[[dict[str, Any]], list[str]] | None:
    try:
        mod = importlib.import_module("media.corpus.patterns")
    except ImportError:
        return None
    fn = getattr(mod, "match", None)
    return fn if callable(fn) else None


def matched_patterns(signals: dict[str, Any], patterns: list[PatternRef]) -> list[PatternRef]:
    if not patterns:
        return []
    v2 = _v2_matcher()
    if v2 is not None:
        keys = set(v2(signals))
        return [p for p in patterns if p.cluster_key in keys]
    f = facets(signals)
    out = []
    for p in patterns:
        need = p.facets()
        # Unknown facet names never match: better to miss a pattern than to claim one we cannot check.
        if need and all(f.get(k) == v for k, v in need.items()):
            out.append(p)
    return out
