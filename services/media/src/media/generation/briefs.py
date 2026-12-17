"""Turn a selected candidate into the BriefContent a creator films from (contracts.BriefContent).

The shot list is built from the format and opening templates plus the hook writer's concrete first shot, with
the source clip's timestamps, so every brief says exactly what to film, which clip to use and when the hook
lands. Tracking fields are placeholders that the assignment step fills per creator ({tracking_link},
{promo_code}); a brief is shared by every creator it is offered to, so it never holds one creator's link.
"""

from __future__ import annotations

from typing import Any

from clipping_contracts.models import BriefContent

from .combine import CandidateDraft
from .taxonomy import CTAS, OPENINGS

TRACKING_LINK = "{tracking_link}"
PROMO_CODE = "{promo_code}"

# Middle shots per format. {clip} is the source clip description, {hook} the spoken hook.
_BODY: dict[str, list[str]] = {
    "talking_head_screen": [
        'Say the hook straight to camera: "{hook}"',
        "Show the source clip ({clip}) on your phone or picture-in-picture while you narrate what happens",
        "One honest line on why it mattered to you",
    ],
    "green_screen": [
        'Green-screen yourself over the source clip ({clip}) and say: "{hook}"',
        "Let the clip play; point at the key moment when it happens",
        "Your takeaway in one sentence",
    ],
    "reaction_split": [
        'Split screen: source clip ({clip}) on top, you below. Say: "{hook}"',
        "React live while the clip plays; don't narrate over the payoff",
        "Say what surprised you",
    ],
    "voiceover_broll": [
        'Voiceover the hook over B-roll from your own day: "{hook}"',
        "Cut to the source clip ({clip}) as the voiceover continues",
        "Back to your own footage for the takeaway",
    ],
    "skit": [
        'Act out the problem in character, then deliver the hook: "{hook}"',
        "Cut to the source clip ({clip}) as the fix",
        "Payoff reaction in character",
    ],
    "clip_edit": [
        'Hook in your own voice over the first frames: "{hook}"',
        "Source clip ({clip}), cut tight, with your own captions",
        "Freeze on the result for a beat",
    ],
}

CREATOR_RULES = (
    "Film it yourself: your face, voice or reaction must be in it. Don't re-upload the source clip "
    "on its own, and don't post the same cut as another creator."
)


def disclosure_text(brand: str) -> str:
    return (
        f"Paid partnership with {brand}. Turn on the platform's paid-partnership or branded-content label "
        "and keep #ad in the caption."
    )


def cta_text(cta_type: str, brand: str, keyword: str) -> str:
    tpl = CTAS.get(cta_type, CTAS["link_in_bio"])
    return tpl.replace("{{promo_code}}", PROMO_CODE).replace("{brand}", brand).replace("{keyword}", keyword)


def _split(total: float, clip: float, n_body: int) -> list[float]:
    """Durations: opening 1.5 s, hook shot 2.5 s, clip shot = clip length (capped), rest spread, CTA 2.5 s."""
    opening, hook, cta = 1.5, 2.5, 2.5
    clip = min(clip, max(3.0, total - opening - hook - cta))
    rest = max(0.0, total - opening - hook - clip - cta)
    extra = [rest / max(1, n_body - 2)] * max(0, n_body - 2)
    return [opening, hook, clip, *extra, cta]


def build_brief(c: CandidateDraft, *, source_video_id: str, brand: str, keyword: str) -> dict[str, Any]:
    m = c.moment
    clip_desc = f"{m.start_s:.1f}s to {m.end_s:.1f}s" + (f", {m.topic}" if m.topic else "")
    body = [x.format(hook=c.hook.text, clip=clip_desc) for x in _BODY.get(c.format, _BODY["clip_edit"])]
    first = c.hook.first_shot if c.hook.opening == c.opening and c.hook.first_shot else OPENINGS[c.opening]
    cta = cta_text(c.cta_type, brand, keyword)
    descs = [f"Opening ({c.opening.replace('_', ' ')}): {first}", *body, f"CTA: {cta}"]
    durs = _split(c.length_s, m.duration_s, len(body))
    shots = [{"description": d, "duration_s": round(t, 1)} for d, t in zip(descs, durs, strict=True)]
    shots.append({"description": CREATOR_RULES})
    content = {
        "hook_line": c.hook.text,
        "hook_type": c.hook.hook_type,
        "format": c.format,
        "shots": shots,
        "source_clip": {"source_video_id": source_video_id, "start_s": m.start_s, "end_s": m.end_s},
        "on_screen_text": [t for t in (c.hook.on_screen_text,) if t],
        "caption": c.caption_text,
        "cta": cta,
        "tracking": {"link_placeholder": TRACKING_LINK, "promo_code_placeholder": PROMO_CODE},
        "disclosure": disclosure_text(brand),
        "target_length_s": c.length_s,
    }
    # Validate against the contract before it is written (briefs.content is validated on write).
    return BriefContent.model_validate(content).model_dump(mode="json", exclude_none=True)
