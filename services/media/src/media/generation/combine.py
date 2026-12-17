"""Cross moments x hooks x formats (+ opening, length, caption, CTA) into ~300 candidates.

The full cross product is far bigger than 300 and mostly filler, so each hook is paired only with the few
formats that suit its hook type (taxonomy.HOOK_FORMATS), rotated so that the hooks of one type cover
different formats and openings. Every candidate carries a structure key (moment, opening, format): the
selector never picks two candidates with the same key, so two briefs always differ in source moment,
opening or edit format, never only in hook and caption text.
"""

from __future__ import annotations

from dataclasses import dataclass

from .source import MomentInfo
from .taxonomy import CTAS, HOOK_FORMATS, pick_opening
from .writer import CaptionDraft, HookDraft, MomentDraft

# Formats that need setup time (a scene, a talking-head explanation) get the longer cut.
_LONG_FORMATS = {"skit", "talking_head_screen"}
_SHORT_FORMATS = {"clip_edit", "voiceover_broll"}


@dataclass
class CandidateDraft:
    moment: MomentInfo
    hook_index: int  # index into the moment's draft.hooks
    hook: HookDraft
    format: str
    opening: str
    length_s: float
    caption_style: str
    caption_text: str
    cta_type: str

    @property
    def structure_key(self) -> str:
        return f"{self.moment.id}|{self.opening}|{self.format}"


def lengths_for(m: MomentInfo) -> tuple[float, float]:
    """(tight, full) target lengths in seconds around the moment: tight is the clip plus a hook, full adds
    setup and a reaction or CTA beat."""
    d = m.duration_s
    tight = float(min(20, max(8, round(d + 3))))
    full = float(min(45, max(tight + 5, round(d + 12))))
    return tight, full


def _length(fmt: str, m: MomentInfo, salt: int) -> float:
    tight, full = lengths_for(m)
    if fmt in _LONG_FORMATS:
        return full
    if fmt in _SHORT_FORMATS:
        return tight
    return tight if salt % 2 == 0 else full


def _caption(caps: list[CaptionDraft], salt: int) -> CaptionDraft:
    if not caps:
        return CaptionDraft(style="punchline", text="#ad")
    return caps[salt % len(caps)]


def combine(
    moments: list[MomentInfo], drafts: dict[str, MomentDraft], target: int = 300
) -> list[CandidateDraft]:
    usable = [(m, drafts[m.id]) for m in moments if m.id in drafts and drafts[m.id].hooks]
    n_hooks = sum(len(d.hooks) for _, d in usable)
    if n_hooks == 0:
        return []
    per_hook = max(1, min(4, round(target / n_hooks)))
    cta_types = list(CTAS)
    rows: list[tuple[int, CandidateDraft]] = []  # (preference position, candidate)
    counter = 0
    for mi, (m, d) in enumerate(usable):
        seen_of_type: dict[str, int] = {}
        for hi, h in enumerate(d.hooks):
            k = seen_of_type.get(h.hook_type, 0)
            seen_of_type[h.hook_type] = k + 1
            prefs = HOOK_FORMATS[h.hook_type]
            # The first hook of a type starts at the best format; later ones (and later moments) rotate so
            # the set covers more formats.
            start = (k + mi) % len(prefs) if k else mi % 2
            for pos in range(per_hook):
                fmt = prefs[(start + pos) % len(prefs)]
                salt = hi + mi + pos
                cap = _caption(d.captions, hi + pos)
                rows.append(
                    (
                        pos,
                        CandidateDraft(
                            moment=m,
                            hook_index=hi,
                            hook=h,
                            format=fmt,
                            opening=pick_opening(fmt, h.opening, salt),
                            length_s=_length(fmt, m, salt),
                            caption_style=cap.style,
                            caption_text=cap.text,
                            cta_type=cta_types[counter % len(cta_types)],
                        ),
                    )
                )
                counter += 1
    if len(rows) > target:
        # Trim the least-preferred pairings first, keeping every hook at least once.
        keep = sorted(range(len(rows)), key=lambda i: (rows[i][0], i))[:target]
        rows = [rows[i] for i in sorted(keep)]
    return [c for _, c in rows]
