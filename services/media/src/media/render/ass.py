"""Write a render plan's text (hook, card, title, CTA, captions) as one ASS subtitle file for libass.

One file, one ffmpeg `ass` filter: libass does the line wrapping, outlines, boxes and per-word colour, and
the text lands exactly where the plan's safe margins say.
"""

from __future__ import annotations

from .looks import WHITE, Look, TextStyle
from .plan import OUT_H, OUT_W, SAFE_BOTTOM, SAFE_LEFT, SAFE_RIGHT, SAFE_TOP, RenderPlan

# Numpad alignment: 8 top centre, 5 middle centre, 2 bottom centre.
_TOP, _MID, _BOTTOM = 8, 5, 2


def _ts(t: float) -> str:
    cs = max(0, round(t * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, c = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{c:02d}"


def escape(text: str) -> str:
    """Text as literal ASS: no override blocks, no forced breaks, no hard-space codes."""
    return text.replace("\\", "\u29f5").replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def _style(name: str, st: TextStyle, align: int, margin_v: int, size: int | None = None) -> str:
    return (
        f"Style: {name},{st.font},{size or st.size},{st.primary},{WHITE},{st.outline_colour},{st.back},"
        f"{-1 if st.bold else 0},0,0,0,100,100,0,0,{st.border_style},{st.outline},{st.shadow},{align},"
        f"{SAFE_LEFT},{SAFE_RIGHT},{margin_v},1"
    )


def build_ass(plan: RenderPlan, look: Look) -> str:
    cap_margin = max(look.caption_margin_v, SAFE_BOTTOM)
    styles = [
        _style("Hook", look.hook, _TOP, SAFE_TOP + 40),
        _style("Card", look.hook, _MID, 0, size=round(look.hook.size * 1.25)),
        _style("Title", look.title, _TOP, SAFE_TOP),
        _style("CTA", look.hook, _TOP, SAFE_TOP + 40, size=round(look.hook.size * 0.85)),
        _style("Caption", look.caption, _BOTTOM, cap_margin),
    ]
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {OUT_W}",
        f"PlayResY: {OUT_H}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        *styles,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    style_for = {"hook": "Hook", "card": "Card", "title": "Title", "cta": "CTA"}
    for ov in plan.overlays:
        text = escape(ov.text)
        if ov.kind == "card":
            text = "{\\fad(0,150)}" + text
        elif ov.kind == "hook":
            text = "{\\fad(80,120)}" + text
        lines.append(f"Dialogue: 2,{_ts(ov.start)},{_ts(ov.end)},{style_for[ov.kind]},,0,0,0,,{text}")
    for ev in plan.captions:
        words = [escape(w.upper() if look.uppercase else w) for w in ev.words]
        if ev.active is not None and look.active:
            words[ev.active] = f"{{\\c&H{look.active[-6:]}&}}{words[ev.active]}{{\\r}}"
        lines.append(f"Dialogue: 1,{_ts(ev.start)},{_ts(ev.end)},Caption,,0,0,0,,{' '.join(words)}")
    return "\n".join(lines) + "\n"
