"""Visual looks for rendered videos: typography, caption rhythm, colours, framing and grade.

Every brief of a batch gets a different look (assigned by its place in the batch), so forty renders of one
source video do not read as forty copies of one template. A look is a real creative choice a human editor
would make (how captions are set, how tight the framing is, how the hook card looks); nothing here is meant to
hide reuse from platform duplicate detection. Distinctness of the content itself comes from the brief engine
(different moment, opening, format and hook).

Colours are ASS &HAABBGGRR (alpha 00 = opaque). Fonts must exist on the worker: the Dockerfile installs
fonts-inter, fonts-dejavu-core and fonts-liberation.
"""

from __future__ import annotations

from dataclasses import dataclass

WHITE = "&H00FFFFFF"
BLACK = "&H00000000"


@dataclass(frozen=True)
class TextStyle:
    font: str
    size: int
    primary: str = WHITE
    outline_colour: str = BLACK
    back: str = "&H80000000"
    bold: bool = True
    outline: float = 0.0
    shadow: float = 0.0
    # 1 = outline + shadow, 3 = opaque box behind the text (outline_colour is the box colour).
    border_style: int = 1


@dataclass(frozen=True)
class Look:
    name: str
    caption: TextStyle
    hook: TextStyle
    title: TextStyle
    # Colour of the word being spoken (karaoke-style highlight). None = no highlight.
    active: str | None
    words_per_chunk: int
    uppercase: bool
    # Distance of the caption block's bottom edge from the frame's bottom (px at 1080x1920).
    caption_margin_v: int
    # Centre crop zoom applied to the master (1.0 = full frame).
    zoom: float
    # ffmpeg eq filter for a light grade, or "" for none.
    grade: str


LOOKS: tuple[Look, ...] = (
    Look(
        name="bold_pop",
        caption=TextStyle("Inter Black", 82, outline=7, shadow=2),
        hook=TextStyle("Inter Black", 72, primary=BLACK, outline_colour=WHITE, border_style=3, outline=18),
        title=TextStyle("Inter ExtraBold", 58, outline=5),
        active="&H0000E5FF",  # yellow
        words_per_chunk=3,
        uppercase=True,
        caption_margin_v=560,
        zoom=1.0,
        grade="",
    ),
    Look(
        name="clean_box",
        caption=TextStyle("Inter ExtraBold", 62, outline_colour="&H50000000", border_style=3, outline=14),
        hook=TextStyle("Inter Black", 80, outline=8, shadow=3),
        title=TextStyle("Inter ExtraBold", 54, outline_colour="&H50000000", border_style=3, outline=12),
        active="&H0098F5A0",  # mint
        words_per_chunk=4,
        uppercase=False,
        caption_margin_v=600,
        zoom=1.08,
        grade="eq=contrast=1.05:saturation=1.08",
    ),
    Look(
        name="one_word",
        caption=TextStyle("Inter Black", 120, outline_colour="&H00B4148C", outline=9, shadow=0),
        hook=TextStyle(
            "Inter Black", 70, primary=BLACK, outline_colour="&H0000E5FF", border_style=3, outline=18
        ),
        title=TextStyle("Inter Black", 56, outline=5),
        active=None,
        words_per_chunk=1,
        uppercase=True,
        caption_margin_v=720,
        zoom=1.0,
        grade="eq=saturation=1.15",
    ),
    Look(
        name="editorial",
        caption=TextStyle("DejaVu Serif", 64, outline=0, shadow=4, back="&H60000000"),
        hook=TextStyle("DejaVu Serif", 70, outline_colour="&H20000000", border_style=3, outline=20),
        title=TextStyle("DejaVu Serif", 52, outline=0, shadow=3),
        active="&H004FA5FF",  # warm orange
        words_per_chunk=4,
        uppercase=False,
        caption_margin_v=520,
        zoom=1.12,
        grade="eq=contrast=1.06:saturation=0.92:gamma=0.98",
    ),
    Look(
        name="neon",
        caption=TextStyle("Liberation Sans", 76, outline_colour="&H00FF7A1E", outline=8, shadow=0),
        hook=TextStyle("Liberation Sans", 74, outline_colour="&H002B2BE6", border_style=3, outline=18),
        title=TextStyle("Liberation Sans", 56, outline_colour="&H00FF7A1E", outline=5),
        active="&H0000E5FF",
        words_per_chunk=2,
        uppercase=True,
        caption_margin_v=640,
        zoom=1.04,
        grade="eq=contrast=1.08:saturation=1.1",
    ),
    Look(
        name="minimal",
        caption=TextStyle("Inter SemiBold", 62, outline=0, shadow=3, back="&H70000000"),
        hook=TextStyle("Inter Black", 76, outline=6, shadow=2),
        title=TextStyle("Inter SemiBold", 50, outline=0, shadow=3),
        active="&H00F0C850",  # sky blue
        words_per_chunk=5,
        uppercase=False,
        caption_margin_v=470,
        zoom=1.0,
        grade="eq=saturation=1.06:gamma=1.02",
    ),
)

LOOKS_BY_NAME = {lk.name: lk for lk in LOOKS}


def look_for(index: int) -> Look:
    """The look for the brief at `index` (0-based) in its batch: consecutive briefs never share a look."""
    return LOOKS[index % len(LOOKS)]


def get_look(name: str) -> Look:
    try:
        return LOOKS_BY_NAME[name]
    except KeyError:
        raise ValueError(f"unknown look {name!r}; choose from {', '.join(LOOKS_BY_NAME)}") from None
