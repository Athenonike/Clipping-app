"""Render a Concept into a finished 1080x1920 MP4, and describe what a viewer sees and hears when.

Each timeline segment is encoded to an intermediate file with identical parameters, the segments are joined
with the concat demuxer, and a final pass lays the text overlays, the meme layout, the voiceover and the sound
effects over the join. Text is drawn with Pillow to transparent PNGs (exact typography, no libass needed).
Sound effects are synthesised with ffmpeg's signal generators, so nothing licensed is used.

The returned `Playback` is what the audience panel reads next to the frames: speech actually audible at each
moment (source words mapped through cuts, speed changes and mutes, plus voiceover lines with their real
timing), on-screen text and sound cues.
"""

from __future__ import annotations

import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from ..analysis.ffmpeg import run
from . import voice
from .spec import Card, Clip, Concept, SourceMap, Split, Still, segment_duration

W, H, FPS = 1080, 1920, 30
ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-r", str(FPS)]
AENC = ["-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2"]
MEME_BAR = 420
FONT_DIRS = ["/usr/share/fonts/opentype/inter", "/usr/share/fonts/truetype/dejavu"]
# Kept inside Instagram's safe zone: the top ~12% holds the Reels header and the bottom ~22% holds the
# username, caption and buttons, so text there gets covered.
SAFE_TOP, SAFE_BOTTOM = 220, 480
END_FADE = 0.35  # the room tone fades out under the held last frame instead of stopping dead
POS_Y = {"top": 0.155, "upper": 0.27, "center": 0.48, "lower": 0.68, "bottom": 0.72}
BRAND_BG = (18, 18, 18)


@dataclass
class Heard:
    start: float
    end: float
    text: str
    who: str  # "creator" (source audio) or "voiceover"


@dataclass
class Playback:
    duration: float
    heard: list[Heard] = field(default_factory=list)
    shown: list[tuple[float, float, str]] = field(default_factory=list)  # (start, end, on-screen text)
    sfx: list[tuple[float, str]] = field(default_factory=list)
    segments: list[tuple[float, float, str]] = field(default_factory=list)  # (start, end, description)

    def describe(self) -> str:
        lines = ["What plays, second by second:"]
        for a, b, d in self.segments:
            lines.append(f"  {a:5.1f}-{b:5.1f}s  picture: {d}")
        for h in sorted(self.heard, key=lambda x: x.start):
            lines.append(f'  {h.start:5.1f}-{h.end:5.1f}s  heard ({h.who}): "{h.text}"')
        for a, b, t in self.shown:
            lines.append(f'  {a:5.1f}-{b:5.1f}s  on-screen text: "{t}"')
        for at, kind in self.sfx:
            lines.append(f"  {at:5.1f}s        sound effect: {kind}")
        if not self.heard:
            lines.append("  (no speech is audible)")
        return "\n".join(lines)


# ---------------------------------------------------------------------------------------------------------
# Text rendering


@lru_cache(maxsize=32)
def _font(weight: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    names = {
        "black": ["Inter-Black.otf", "DejaVuSans-Bold.ttf"],
        "bold": ["Inter-Bold.otf", "DejaVuSans-Bold.ttf"],
        "extra": ["Inter-ExtraBold.otf", "DejaVuSans-Bold.ttf"],
    }[weight]
    for d in FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def _wrap(text: str, font: ImageFont.FreeTypeFont | ImageFont.ImageFont, max_w: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if font.getlength(trial) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def text_png(
    text: str,
    style: str,
    position: str,
    path: str,
    *,
    canvas: tuple[int, int] = (W, H),
    y_frac: float | None = None,
    top_offset: int = 0,
    align: str = "center",
    size: int | None = None,
) -> None:
    """Draw one overlay on a transparent full-frame PNG. `top_offset` reserves a top band (meme bar)."""
    cw, ch = canvas
    img = Image.new("RGBA", canvas, (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    spec = {
        "hook": ("black", 100, (255, 255, 255), None, 9),
        "big_number": ("black", 230, (255, 255, 255), None, 12),
        "label": ("extra", 70, (10, 10, 10), (255, 255, 255, 245), 0),
        "caption": ("bold", 64, (255, 255, 255), (0, 0, 0, 190), 0),
        "sticker": ("black", 70, (10, 10, 10), (255, 214, 0, 255), 0),
        "subtitle": ("extra", 66, (255, 255, 255), None, 6),
        "meme": ("extra", 78, (10, 10, 10), None, 0),
        "clean": ("black", 88, (255, 255, 255), None, 0),
    }.get(style, ("extra", 58, (10, 10, 10), (255, 255, 255, 245), 0))
    weight, base_size, fg, box, stroke = spec
    size = size or base_size
    font = _font(weight, size)
    max_w = int(cw * 0.70)  # keeps clear of the Reels buttons down the right edge
    if style in ("hook", "sticker", "clean"):
        text = text.upper()
    accent: set[str] = set()
    if style == "clean":  # *marked* words, single or a whole *marked phrase*, render red
        for span in re.findall(r"\*([^*]+)\*", text):
            accent.update(w.strip(".,!?") for w in span.split())
    text = text.replace("*", "")
    lines = _wrap(text, font, max_w)
    while len(lines) > 4 and size > 36:
        size = int(size * 0.85)
        font = _font(weight, size)
        lines = _wrap(text, font, max_w)
    lh = int(size * 1.16)
    block_h = lh * len(lines)
    frac = y_frac if y_frac is not None else POS_Y.get(position, 0.27)
    cy = top_offset + int((ch - top_offset) * frac)
    if canvas == (W, H):  # full frame: stay out of the Reels header and the caption/username area
        lo, hi = SAFE_TOP, H - SAFE_BOTTOM - block_h
    else:
        lo, hi = 20, ch - block_h - 20
    y = max(lo, min(hi, cy - block_h // 2))
    pad = 26 if box else 0
    bw = int(max(font.getlength(ln) for ln in lines)) + 2 * pad
    x0 = 48 if align == "left" else (cw - bw) // 2
    if box:
        layer = Image.new("RGBA", canvas, (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle(
            (x0, y - pad // 2, x0 + bw, y + block_h + pad // 2), radius=22, fill=box
        )
        if style == "sticker":
            layer = layer.rotate(-3, center=(cw // 2, y + block_h // 2), resample=Image.Resampling.BICUBIC)
        img.alpha_composite(layer)
        d = ImageDraw.Draw(img)
    if style == "clean":  # creator-style title: plain bold white, soft shadow, *marked* words in red
        shadow = Image.new("RGBA", canvas, (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow)
        for i, ln in enumerate(lines):
            sd.text(((cw - font.getlength(ln)) / 2 + 3, y + i * lh + 5), ln, font=font, fill=(0, 0, 0, 150))
        img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)))
        d = ImageDraw.Draw(img)
        space = font.getlength(" ")
        for i, ln in enumerate(lines):
            x = (cw - font.getlength(ln)) / 2
            for word in ln.split(" "):
                red = word.strip(".,!?") in accent
                d.text(  # a thin dark edge keeps it readable over light hair, which the reference never had
                    (x, y + i * lh),
                    word,
                    font=font,
                    fill=(235, 38, 52) if red else fg,
                    stroke_width=max(2, size // 40),
                    stroke_fill=(0, 0, 0, 170),
                )
                x += font.getlength(word) + space
        img.save(path)
        return
    for i, ln in enumerate(lines):
        tw = font.getlength(ln)
        x = x0 + pad if align == "left" else (cw - tw) / 2
        d.text(
            (x, y + i * lh),
            ln,
            font=font,
            fill=fg,
            stroke_width=stroke,
            stroke_fill=(0, 0, 0) if stroke else None,
        )
    img.save(path)


# ---------------------------------------------------------------------------------------------------------
# Segment encoding


def _hide_band(src: SourceMap, hide: bool) -> str:
    """Filter fragment (input [x] -> output [y]) that blurs the burned-caption band."""
    if not hide or not src.burned_captions:
        return "null"
    y0, y1 = src.caption_band
    blur = "boxblur=lr='min(28,h/3)':lp=3:cr='min(10,ch/3)':cp=3"
    return (
        f"split[hb0][hb1];[hb1]crop=iw:ih*{y1 - y0:.3f}:0:ih*{y0:.3f},{blur}[hbb];"
        f"[hb0][hbb]overlay=0:H*{y0:.3f}"
    )


def _crop(zoom: float, focus: str, zoom_expr: str | None = None) -> str:
    fy = {"top": "0", "center": "(ih-oh)/2", "bottom": "ih-oh"}[focus]
    if zoom_expr is not None:  # animated zoom: rescale every frame, then cut a fixed window
        grow = f"scale=w='trunc({W}*({zoom_expr})/2)*2':h='trunc({H}*({zoom_expr})/2)*2':eval=frame"
        return f"scale={W}:{H},{grow},crop={W}:{H}:(iw-{W})/2:{fy},setsar=1"
    if zoom <= 1.001:
        return f"scale={W}:{H},setsar=1"
    return f"crop=w='iw/{zoom:.4f}':h='ih/{zoom:.4f}':x='(iw-ow)/2':y='{fy}',scale={W}:{H},setsar=1"


def _atempo(speed: float) -> str:
    parts, s = [], speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


def _fades(total: float, d: float = 0.03) -> str:
    """Short fades at every cut so joins never click."""
    return f"afade=t=in:d={d},afade=t=out:st={max(0.0, total - d):.3f}:d={d}"


def _encode_clip(seg: Clip, src: SourceMap, hide: bool, out: str) -> None:
    dur = seg.src_out - seg.src_in
    vf = [_hide_band(src, hide)]
    if seg.reverse:
        vf.append("reverse")
    vf.append(f"setpts=(PTS-STARTPTS)/{seg.speed:.4f}")
    vf.append(f"fps={FPS}")
    vf.append(_crop(seg.zoom, seg.focus))
    if seg.freeze_end > 0:
        vf.append(f"tpad=stop_mode=clone:stop_duration={seg.freeze_end:.3f}")
    total = dur / seg.speed + seg.freeze_end
    keep_audio = src.has_audio and not seg.mute and not seg.reverse and 0.75 <= seg.speed <= 1.6
    fc = f"[0:v]{','.join(vf)}[v]"
    if keep_audio:
        fc += f";[0:a]aresample=48000,{_atempo(seg.speed)},apad,atrim=0:{total:.3f},{_fades(total)}[a]"
    else:
        fc += f";anullsrc=r=48000:cl=stereo,atrim=0:{total:.3f}[a]"
    run(
        [
            "-y",
            "-ss",
            f"{seg.src_in:.3f}",
            "-t",
            f"{dur:.3f}",
            "-i",
            src.path,
            "-filter_complex",
            fc,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            f"{total:.3f}",
            *ENC,
            *AENC,
            out,
        ]
    )


def _encode_still(seg: Still, src: SourceMap, hide: bool, out: str) -> None:
    zexpr = f"{seg.zoom:.3f}*(1+0.10*t/{seg.duration:.3f})" if seg.push_in else None
    vf = (
        f"{_hide_band(src, hide)},loop=-1:1:0,setpts=N/{FPS}/TB,fps={FPS},{_crop(seg.zoom, seg.focus, zexpr)}"
    )
    run(
        [
            "-y",
            "-ss",
            f"{seg.src_t:.3f}",
            "-i",
            src.path,
            "-filter_complex",
            f"[0:v]{vf}[v];anullsrc=r=48000:cl=stereo[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            f"{seg.duration:.3f}",
            *ENC,
            *AENC,
            out,
        ]
    )


def _encode_card(seg: Card, src: SourceMap, work: str, idx: int, out: str) -> None:
    """A full-screen text card. bg=blur plays the source live behind the text (blurred, with its sound),
    so the card never becomes dead air; other backgrounds are silent solid colours."""
    png = os.path.join(work, f"card{idx}.png")
    if seg.bg == "blur" and seg.src_t is not None:
        text_png(seg.text, "hook", "center", png)
        fc = (
            f"[0:v]setpts=PTS-STARTPTS,fps={FPS},scale={W}:{H},gblur=sigma=28,eq=brightness=-0.12,setsar=1[bg];"
            f"[bg][1:v]overlay=0:0[v]"
        )
        if src.has_audio:
            fc += f";[0:a]aresample=48000,apad,atrim=0:{seg.duration:.3f},{_fades(seg.duration)}[a]"
        else:
            fc += f";anullsrc=r=48000:cl=stereo,atrim=0:{seg.duration:.3f}[a]"
        run(
            [
                "-y",
                "-ss",
                f"{seg.src_t:.3f}",
                "-t",
                f"{seg.duration + 0.1:.3f}",
                "-i",
                src.path,
                "-loop",
                "1",
                "-i",
                png,
                "-filter_complex",
                fc,
                "-map",
                "[v]",
                "-map",
                "[a]",
                "-t",
                f"{seg.duration:.3f}",
                *ENC,
                *AENC,
                out,
            ]
        )
        return
    bg_png = os.path.join(work, f"cardbg{idx}.png")
    color = {"black": (8, 8, 8), "white": (250, 250, 250), "brand": BRAND_BG}.get(seg.bg, (8, 8, 8))
    Image.new("RGB", (W, H), color).save(bg_png)
    text_png(seg.text, "meme" if seg.bg == "white" else "hook", "center", png)
    run(
        [
            "-y",
            "-loop",
            "1",
            "-i",
            bg_png,
            "-loop",
            "1",
            "-i",
            png,
            "-filter_complex",
            f"[0:v][1:v]overlay=0:0,fps={FPS},setsar=1[v];anullsrc=r=48000:cl=stereo[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            f"{seg.duration:.3f}",
            *ENC,
            *AENC,
            out,
        ]
    )


def _encode_split(seg: Split, src: SourceMap, hide: bool, work: str, idx: int, out: str) -> None:
    half = H // 2
    inputs, parts = [], []
    for j, (t_in, sp) in enumerate(((seg.top_in, seg.top_speed), (seg.bottom_in, seg.bottom_speed))):
        span = seg.duration * sp
        inputs += ["-ss", f"{t_in:.3f}", "-t", f"{span:.3f}", "-i", src.path]
        # Keep the face/hair region, a 1080x960 window. With burned captions the window ends just above them,
        # so no half-cut caption line shows at the bottom of either half.
        top = max(0.0, src.caption_band[0] - 0.5) if src.burned_captions else 0.08
        parts.append(
            f"[{j}:v]{_hide_band(src, hide)},setpts=(PTS-STARTPTS)/{sp:.4f},fps={FPS},"
            f"scale={W}:{H},crop={W}:{half}:0:{int(H * top)},tpad=stop_mode=clone:stop_duration=2[s{j}]"
        )
    parts.append("[s0][s1]vstack=inputs=2[st]")
    last, k = "st", 2  # inputs 0 and 1 are the two halves; label images follow
    for j, label in enumerate((seg.top_label, seg.bottom_label)):
        if label:
            png = os.path.join(work, f"split{idx}_{j}.png")
            # Beside the face, at eye level: clear of the hair, the burned captions and the app's header.
            text_png(label, "sticker", "top", png, canvas=(W, half), y_frac=0.42, align="left")
            inputs += ["-loop", "1", "-i", png]
            parts.append(f"[{last}][{k}:v]overlay=0:{0 if j == 0 else half}[o{j}]")
            last = f"o{j}"
            k += 1
    parts.append(f"[{last}]trim=0:{seg.duration:.3f},setsar=1[v]")
    src_idx = {"top": 0, "bottom": 1}.get(seg.audio)
    sp = seg.top_speed if seg.audio == "top" else seg.bottom_speed
    if src_idx is not None and src.has_audio and 0.75 <= sp <= 1.6:
        parts.append(
            f"[{src_idx}:a]aresample=48000,{_atempo(sp)},apad,atrim=0:{seg.duration:.3f},{_fades(seg.duration)}[a]"
        )
    else:
        parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{seg.duration:.3f}[a]")
    run(
        [
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(parts),
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-t",
            f"{seg.duration:.3f}",
            *ENC,
            *AENC,
            out,
        ]
    )


# ---------------------------------------------------------------------------------------------------------
# Sound effects


SFX_SRC = {
    "whoosh": "anoisesrc=d=0.45:c=pink:a=0.6,bandpass=f=1200:w=900,afade=t=in:d=0.2,"
    "afade=t=out:st=0.2:d=0.25",
    "pop": "sine=f=880:d=0.09,afade=t=out:st=0.02:d=0.07,volume=0.8",
    "ding": "sine=f=1760:d=0.6,afade=t=out:st=0.05:d=0.55,volume=0.5",
    "riser": "aevalsrc='0.35*sin(2*PI*(180*t+500*t*t))':d=1.0:s=48000,afade=t=in:d=0.9",
    "hit": "aevalsrc='0.9*sin(2*PI*55*t)*exp(-5*t)':d=0.7:s=48000",
    "scratch": "anoisesrc=d=0.3:c=white:a=0.5,bandpass=f=2800:w=1500,afade=t=out:st=0.05:d=0.25",
    "tick": "sine=f=2200:d=0.035,volume=0.6",
}


def sfx_wav(kind: str, cache: str) -> str:
    path = os.path.join(cache, f"sfx_{kind}.wav")
    if not os.path.exists(path):
        run(["-y", "-f", "lavfi", "-i", SFX_SRC[kind], "-ar", "48000", "-ac", "2", path])
    return path


# ---------------------------------------------------------------------------------------------------------
# Whole concept


def _seg_desc(seg: object) -> str:
    if isinstance(seg, Clip):
        mods = [
            f"{seg.speed:g}x" if seg.speed != 1 else "",
            f"zoom {seg.zoom:g}" if seg.zoom > 1 else "",
            "reversed" if seg.reverse else "",
            f"+{seg.freeze_end:g}s freeze" if seg.freeze_end else "",
        ]
        m = ", ".join(x for x in mods if x)
        return f"source {seg.src_in:.1f}-{seg.src_out:.1f}s" + (f" ({m})" if m else "")
    if isinstance(seg, Still):
        return f"freeze frame of source {seg.src_t:.1f}s" + (" with slow push-in" if seg.push_in else "")
    if isinstance(seg, Card):
        return f'{seg.bg} title card: "{seg.text}"'
    if isinstance(seg, Split):
        return (
            f"split screen: top source {seg.top_in:.1f}s ({seg.top_label or 'no label'}), "
            f"bottom source {seg.bottom_in:.1f}s ({seg.bottom_label or 'no label'})"
        )
    return "?"


def render(concept: Concept, src: SourceMap, out_path: str, work: str) -> Playback:
    os.makedirs(work, exist_ok=True)
    hide = concept.hide_source_captions
    seg_files: list[str] = []
    pb = Playback(duration=0.0)
    t = 0.0
    src_level = {"keep": 1.0, "duck": 0.3, "mute": 0.0}[concept.source_audio]

    def enc(i_seg: tuple[int, object]) -> str:
        i, seg = i_seg
        f = os.path.join(work, f"seg{i:02d}.mp4")
        if isinstance(seg, Clip):
            _encode_clip(seg, src, hide, f)
        elif isinstance(seg, Still):
            _encode_still(seg, src, hide, f)
        elif isinstance(seg, Card):
            _encode_card(seg, src, work, i, f)
        elif isinstance(seg, Split):
            _encode_split(seg, src, hide, work, i, f)
        return f

    with ThreadPoolExecutor(max_workers=2) as pool:
        seg_files = list(pool.map(enc, enumerate(concept.timeline)))

    for seg in concept.timeline:
        d = segment_duration(seg)
        pb.segments.append((t, t + d, _seg_desc(seg)))
        if (
            src_level > 0
            and isinstance(seg, Clip)
            and not seg.mute
            and not seg.reverse
            and 0.75 <= seg.speed <= 1.6
        ):
            ws = src.words_between(seg.src_in, seg.src_out)
            if ws:
                a = t + max(0.0, ws[0].start - seg.src_in) / seg.speed
                b = t + min(seg.src_out - seg.src_in, ws[-1].end - seg.src_in) / seg.speed
                who = "creator" if src_level >= 1 else "creator, quiet under voiceover"
                pb.heard.append(Heard(a, b, " ".join(w.text for w in ws), who))
        if isinstance(seg, Card) and seg.bg == "blur" and seg.src_t is not None and src_level > 0:
            ws = src.words_between(seg.src_t, seg.src_t + seg.duration)
            if ws:
                pb.heard.append(
                    Heard(t, t + d, " ".join(w.text for w in ws), "creator, behind a blurred card")
                )
        t += d
    pb.duration = t

    listing = os.path.join(work, "concat.txt")
    with open(listing, "w") as fh:
        fh.writelines(f"file '{os.path.abspath(f)}'\n" for f in seg_files)
    base = os.path.join(work, "base.mp4")
    run(["-y", "-f", "concat", "-safe", "0", "-i", listing, "-c", "copy", base])

    # Voiceover: synthesise each line, push later lines back if an earlier one runs long.
    vo_files: list[tuple[float, str]] = []
    cursor = 0.0
    for i, line in enumerate(concept.voiceover):
        wav = os.path.join(work, f"vo{i}.wav")
        dur = voice.synthesize(line.text, concept.voice, wav)
        if dur <= 0:
            break
        start = max(line.start, cursor)
        if start + dur > pb.duration:
            break
        vo_files.append((start, wav))
        pb.heard.append(Heard(start, start + dur, line.text, "voiceover"))
        cursor = start + dur + 0.08

    inputs = ["-i", base]
    n_in = [1]

    def add(*args: str) -> int:
        inputs.extend(args)
        n_in[0] += 1
        return n_in[0] - 1

    parts: list[str] = []
    vlast = "0:v"
    if concept.layout == "meme_top":
        bar = os.path.join(work, "memebar.png")
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(img).rectangle((0, 0, W, MEME_BAR), fill=(255, 255, 255, 255))
        cap = os.path.join(work, "memecap.png")
        text_png(
            concept.meme_caption or concept.hook,
            "meme",
            "center",
            cap,
            canvas=(W, MEME_BAR),
            y_frac=0.6,  # below the Reels header that covers the top of the screen
        )
        img.alpha_composite(Image.open(cap), (0, 0))
        img.save(bar)
        # Whole frame, scaled to fit under the bar (never crop off the hair), over a blurred fill.
        area = H - MEME_BAR
        parts.append(
            f"[0:v]split[m1][m2];[m1]scale={W}:{H},crop={W}:{area},gblur=sigma=30,eq=brightness=-0.1[mfill];"
            f"[m2]scale=-2:{area}[mfg];[mfill][mfg]overlay=(W-w)/2:0,pad={W}:{H}:0:{MEME_BAR}:white[mv]"
        )
        k = add("-loop", "1", "-i", bar)
        parts.append(f"[mv][{k}:v]overlay=0:0:shortest=1[mb]")
        vlast = "mb"
        pb.shown.append((0.0, pb.duration, f"[meme caption bar] {concept.meme_caption or concept.hook}"))
    for i, ov in enumerate(concept.overlays):
        png = os.path.join(work, f"ov{i}.png")
        text_png(
            ov.text,
            ov.style,
            ov.position,
            png,
            top_offset=MEME_BAR if concept.layout == "meme_top" else 0,
            y_frac=ov.y or None,
            size=ov.size or None,
        )
        k = add("-loop", "1", "-i", png)
        parts.append(
            f"[{vlast}][{k}:v]overlay=0:0:shortest=1:enable='between(t,{ov.start:.3f},{ov.end:.3f})'[ov{i}]"
        )
        vlast = f"ov{i}"
        pb.shown.append((ov.start, ov.end, ov.text))
    parts.append(f"[{vlast}]format=yuv420p[vout]")

    # A -90 dB noise floor keeps loudnorm defined when every other track is digital silence.
    amix = [
        f"[0:a]volume={src_level:.2f}[a0]",
        f"anoisesrc=r=48000:a=0.00003:c=white:d={pb.duration:.3f},aformat=channel_layouts=stereo[nz]",
    ]
    labels = ["[a0]", "[nz]"]
    for j, (start, wav) in enumerate(vo_files):
        k = add("-i", wav)
        ms = int(start * 1000)
        amix.append(
            f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,volume=1.6,adelay={ms}|{ms}[vo{j}]"
        )
        labels.append(f"[vo{j}]")
    for j, cue in enumerate(concept.sfx):
        k = add("-i", sfx_wav(cue.kind, work))
        ms = int(cue.at * 1000)
        amix.append(f"[{k}:a]aresample=48000,volume=0.7,adelay={ms}|{ms}[fx{j}]")
        labels.append(f"[fx{j}]")
        pb.sfx.append((cue.at, cue.kind))
    amix.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:normalize=0,"
        f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,"
        f"afade=t=out:st={max(0.0, pb.duration - END_FADE):.3f}:d={END_FADE}[aout]"
    )
    run(
        [
            "-y",
            *inputs,
            "-filter_complex",
            ";".join(parts + amix),
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-t",
            f"{pb.duration:.3f}",
            *ENC,
            *AENC,
            "-movflags",
            "+faststart",
            out_path,
        ]
    )
    return pb


def cover(video: str, out_jpg: str, t: float = 0.4) -> None:
    run(["-y", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-q:v", "3", out_jpg])


def frames_for_panel(video: str, duration: float, work: str, *, width: int = 288) -> list[tuple[float, str]]:
    """Frames the panel watches: 4 per second for the first 3 s (the swipe decision), then 1 per second."""
    os.makedirs(work, exist_ok=True)
    times = [round(i * 0.25, 2) for i in range(12) if i * 0.25 < duration]
    t = 3.0
    while t + 0.5 < duration - 0.15:
        times.append(round(t + 0.5, 2))
        t += 1.0
    out: list[tuple[float, str]] = []

    def grab(tt: float) -> tuple[float, str]:
        p = os.path.join(work, f"f{int(tt * 100):05d}.jpg")
        run(
            [
                "-y",
                "-ss",
                f"{tt:.2f}",
                "-i",
                video,
                "-frames:v",
                "1",
                "-vf",
                f"scale={width}:-2",
                "-q:v",
                "4",
                p,
            ]
        )
        return tt, p

    with ThreadPoolExecutor(max_workers=4) as pool:
        out = list(pool.map(grab, [x for x in times if x < duration]))
    return out


def cleanup(work: str) -> None:
    shutil.rmtree(work, ignore_errors=True)
