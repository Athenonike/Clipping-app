"""The fixed creative vocabulary the brief engine combines: hook types, formats, openings, captions, CTAs.

Hook types and formats are the contract enums (the learning loop scores types, not strings). Openings are new
here: what the viewer sees in the first one to two seconds. The build plan's rule is that two briefs must
differ in source moment, opening or edit format, never only in hook and caption text, so the opening is a
first-class field on every variant (variants.opening) and part of the selector's distinctness key.
"""

from __future__ import annotations

HOOK_TYPES: tuple[str, ...] = (
    "curiosity",
    "problem",
    "pov",
    "demo_first",
    "challenge",
    "comparison",
    "reaction",
    "list",
)

FORMATS: tuple[str, ...] = (
    "talking_head_screen",
    "green_screen",
    "reaction_split",
    "voiceover_broll",
    "skit",
    "clip_edit",
)

# What the first 1-2 seconds show. Keep in sync with the check constraint on variants.opening.
OPENINGS: dict[str, str] = {
    "face_cam": "creator's face close to camera, already mid-sentence",
    "result_first": "the payoff frame from the source clip before any context",
    "screen_first": "phone screen recording of the app, thumb already moving",
    "text_card": "bold on-screen text over a frozen first frame",
    "reaction_cold_open": "creator's genuine reaction before the viewer sees why",
    "in_scene": "a situation already in progress (POV or skit), no intro",
    "motion_hook": "fast movement or prop in frame (a pattern interrupt) in the first second",
}

# Which openings each format can physically start with, in order of preference.
FORMAT_OPENINGS: dict[str, tuple[str, ...]] = {
    "talking_head_screen": ("face_cam", "screen_first", "result_first"),
    "green_screen": ("face_cam", "result_first", "text_card"),
    "reaction_split": ("reaction_cold_open", "result_first"),
    "voiceover_broll": ("result_first", "text_card", "motion_hook", "screen_first"),
    "skit": ("in_scene", "face_cam"),
    "clip_edit": ("result_first", "text_card", "motion_hook"),
}

# Formats that suit each hook type, best first. A hook is crossed with the first few that fit.
HOOK_FORMATS: dict[str, tuple[str, ...]] = {
    "curiosity": ("green_screen", "voiceover_broll", "talking_head_screen", "clip_edit"),
    "problem": ("skit", "talking_head_screen", "voiceover_broll", "green_screen"),
    "pov": ("skit", "voiceover_broll", "clip_edit", "talking_head_screen"),
    "demo_first": ("talking_head_screen", "clip_edit", "voiceover_broll", "green_screen"),
    "challenge": ("talking_head_screen", "skit", "reaction_split", "clip_edit"),
    "comparison": ("green_screen", "talking_head_screen", "clip_edit", "voiceover_broll"),
    "reaction": ("reaction_split", "green_screen", "talking_head_screen", "skit"),
    "list": ("voiceover_broll", "talking_head_screen", "green_screen", "clip_edit"),
}

CAPTION_STYLES: tuple[str, ...] = ("question", "story", "punchline", "how_to")

# CTA types and how the brief words them. {brand} is the brand name; tracking placeholders are filled per
# assignment (workstream 7), never per brief.
CTAS: dict[str, str] = {
    "link_in_bio": "Link in bio to try {brand}",
    "comment_keyword": 'Comment "{keyword}" and I\'ll send you the link',
    "search_app_store": 'Search "{brand}" in the App Store',
    "promo_code": "Use code {{promo_code}} in {brand}",
}

# Moment kinds from find.moments (workstream 2), with a hint for the hook writer.
MOMENT_KINDS: dict[str, str] = {
    "demo_result": "the app producing a visible result",
    "surprising_claim": "a claim that runs against what viewers expect",
    "before_after": "a clear before and after",
    "problem": "someone hitting the pain the app solves",
    "how_to": "a step-by-step use of the app",
    "reaction": "a person reacting to something on screen",
    "story": "a short personal story",
    "other": "a self-contained moment",
}


def openings_for(fmt: str) -> tuple[str, ...]:
    return FORMAT_OPENINGS.get(fmt, ("face_cam",))


def pick_opening(fmt: str, suggested: str | None, salt: int) -> str:
    """The hook writer's suggested opening when the format can start that way, else one the format allows,
    rotated by `salt` so sibling variants spread across openings."""
    allowed = openings_for(fmt)
    if suggested in allowed:
        return str(suggested)
    return allowed[salt % len(allowed)]
