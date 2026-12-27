"""Images for the Stream Deck +: 8 keys (120x120) and the touch strip (800x100), drawn with Pillow.

Icons are drawn as shapes, so they don't depend on a font having the symbols.
"""
from __future__ import annotations

import io
import math
from functools import lru_cache

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

from mvpi.panel import ACCENT, BG, CARD, DIM, GREY, RED, TEXT, TRACK, Fonts, Painter, fmt_time

KEY = 120
STRIP = (800, 100)
ZONE = 200            # the strip is 4 zones of 200 px, one above each dial

# The icon set (iconset.IconSet, deck.icons): its pictures replace the drawn keys it has. None: all drawn.
ICONS = None
SET_NAMES = {"prev": "previous", "repeat1": "repeat", "heart": "favorite", "heart_on": "favorite"}


def use_icons(icons) -> None:
    """Use this icon set (or None) from now on."""
    global ICONS
    ICONS = icons or None
    for fn in (key_icon, key_ha, key_cover):
        fn.cache_clear()


SET_ON = (255, 176, 64)      # "selected" on the icon set's frame: the forge glow's orange


def frame_tile(dim: bool = False) -> Image.Image | None:
    """The icon set's empty frame (cover_frame), a copy to draw text or an icon in; None without one."""
    f = ICONS.key("cover_frame", None, dim) if ICONS else None
    return f.copy() if f is not None else None


def _framed_text(fonts: Fonts, img: Image.Image, title: str, sub: str, color, sub_color) -> Image.Image:
    """Up to two lines of title and a sub line inside the frame's window, with a shadow to read on it."""
    d = ImageDraw.Draw(img)
    p = Painter(img, fonts)
    win = KEY - 44                                   # the window is ~86 px: keep clear of its edges
    words, lines = str(title).split(), []
    for w in words:
        if lines and d.textlength(lines[-1] + " " + w, font=fonts.get(17, True)) <= win:
            lines[-1] += " " + w
        else:
            lines.append(w)
    lines = lines[:2] if len(lines) <= 2 else [lines[0], " ".join(lines[1:])]
    y0 = 58 - (9 if sub else 0) - (10 if len(lines) == 2 else 0)
    for i, ln in enumerate(lines):
        for off, c in ((2, (0, 0, 0)), (0, color)):
            p.text((KEY / 2 + off, y0 + i * 20 + off), ln, 17, c, bold=True, anchor="mm", width=win)
    if sub:
        for off, c in ((1, (0, 0, 0)), (0, sub_color)):
            p.text((KEY / 2 + off, 88 + off), sub, 13, c, bold=True, anchor="mm", width=win)
    return img


def set_key(name: str, on: bool | None = None, dim: bool = False) -> Image.Image | None:
    """The icon set's picture for `name` (a drawn icon's name, an HA key's icon or label), or None."""
    return ICONS.key(SET_NAMES.get(name, name), on, dim) if ICONS else None


# ---------------------------------------------------------------- icons
def _tri(d, cx, cy, s, color, left=False):
    if left:
        d.polygon([(cx + s / 2, cy - s / 2), (cx + s / 2, cy + s / 2), (cx - s / 2, cy)], fill=color)
    else:
        d.polygon([(cx - s / 2, cy - s / 2), (cx - s / 2, cy + s / 2), (cx + s / 2, cy)], fill=color)


def icon(d: ImageDraw.ImageDraw, name: str, cx: float, cy: float, s: float, color=TEXT):
    """Draw icon `name` centred on (cx, cy), about s px wide."""
    w = max(2, int(s / 9))
    if name == "play":
        _tri(d, cx + s * 0.06, cy, s * 0.8, color)
    elif name == "pause":
        b = s * 0.24
        d.rectangle((cx - s * 0.32, cy - s * 0.4, cx - s * 0.32 + b, cy + s * 0.4), fill=color)
        d.rectangle((cx + s * 0.32 - b, cy - s * 0.4, cx + s * 0.32, cy + s * 0.4), fill=color)
    elif name == "stop":
        b = s * 0.32
        d.rounded_rectangle((cx - b, cy - b, cx + b, cy + b), radius=max(2, s * 0.06), fill=color)
    elif name in ("next", "prev"):
        left = name == "prev"
        _tri(d, cx + (s * 0.17 if left else -s * 0.17), cy, s * 0.5, color, left)
        _tri(d, cx + (-s * 0.12 if left else s * 0.12), cy, s * 0.5, color, left)
        x = cx - s * 0.42 if left else cx + s * 0.37
        d.rectangle((x, cy - s * 0.25, x + w, cy + s * 0.25), fill=color)
    elif name == "shuffle":
        r = s * 0.42
        d.line([(cx - r, cy - r * 0.6), (cx - r * 0.3, cy - r * 0.6), (cx + r * 0.3, cy + r * 0.6), (cx + r, cy + r * 0.6)],
               fill=color, width=w, joint="curve")
        d.line([(cx - r, cy + r * 0.6), (cx - r * 0.3, cy + r * 0.6), (cx + r * 0.3, cy - r * 0.6), (cx + r, cy - r * 0.6)],
               fill=color, width=w, joint="curve")
        for y in (cy - r * 0.6, cy + r * 0.6):
            _tri(d, cx + r, y, s * 0.22, color)
    elif name in ("repeat", "repeat1"):
        rx, ry = s * 0.44, s * 0.28                     # a loop: two rounded ends, open top-right and bottom-left
        d.arc((cx - rx, cy - ry, cx - rx + 2 * ry, cy + ry), 90, 270, fill=color, width=w)
        d.arc((cx + rx - 2 * ry, cy - ry, cx + rx, cy + ry), -90, 90, fill=color, width=w)
        top, bot = cy - ry + w / 2, cy + ry - w / 2
        d.line([(cx - rx + ry, top), (cx + s * 0.06, top)], fill=color, width=w)
        d.line([(cx + rx - ry, bot), (cx - s * 0.06, bot)], fill=color, width=w)
        d.line([(cx + s * 0.2, top), (cx + rx - ry, top)], fill=color, width=w)
        d.line([(cx - s * 0.2, bot), (cx - rx + ry, bot)], fill=color, width=w)
        _tri(d, cx + s * 0.12, top, s * 0.24, color)
        _tri(d, cx - s * 0.12, bot, s * 0.24, color, left=True)
        # repeat1: key_icon adds the "1" in the middle
    elif name in ("heart", "heart_on"):
        r = s * 0.22
        pts = []
        for i in range(60):
            t = math.pi * 2 * i / 60
            x = 16 * math.sin(t) ** 3
            y = 13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)
            pts.append((cx + x * r / 8, cy - y * r / 8 - r * 0.1))
        if name == "heart_on":
            d.polygon(pts, fill=color)
        else:
            d.line(pts + [pts[0], pts[1]], fill=color, width=w, joint="curve")
    elif name == "speaker":
        b = s * 0.18
        d.rectangle((cx - s * 0.42, cy - b, cx - s * 0.42 + b * 1.2, cy + b), fill=color)
        d.polygon([(cx - s * 0.42 + b * 1.2, cy - b), (cx - s * 0.05, cy - s * 0.38),
                   (cx - s * 0.05, cy + s * 0.38), (cx - s * 0.42 + b * 1.2, cy + b)], fill=color)
        for k in (0.22, 0.38):
            d.arc((cx - s * k, cy - s * k, cx + s * k, cy + s * k), -45, 45, fill=color, width=w)
    elif name == "back":
        d.line([(cx + s * 0.35, cy), (cx - s * 0.3, cy)], fill=color, width=w + 1)
        _tri(d, cx - s * 0.25, cy, s * 0.4, color, left=True)
    elif name == "bulb":
        r = s * 0.3
        d.ellipse((cx - r, cy - s * 0.46, cx + r, cy - s * 0.46 + 2 * r), fill=color)
        d.polygon([(cx - r * 0.62, cy + s * 0.02), (cx + r * 0.62, cy + s * 0.02),
                   (cx + r * 0.45, cy + s * 0.2), (cx - r * 0.45, cy + s * 0.2)], fill=color)
        for k in (0.27, 0.38):
            d.rectangle((cx - r * 0.45, cy + s * k - w * 0.4, cx + r * 0.45, cy + s * k + w * 0.4), fill=color)
    elif name == "power":
        r = s * 0.38
        d.arc((cx - r, cy - r, cx + r, cy + r), -60, 240, fill=color, width=w + 1)
        d.line([(cx, cy - r - w * 0.6), (cx, cy - r * 0.05)], fill=color, width=w + 1)
    elif name == "bolt":
        d.polygon([(cx + s * 0.08, cy - s * 0.46), (cx - s * 0.3, cy + s * 0.06), (cx - s * 0.02, cy + s * 0.06),
                   (cx - s * 0.1, cy + s * 0.46), (cx + s * 0.3, cy - s * 0.08), (cx + s * 0.02, cy - s * 0.08)],
                  fill=color)
    elif name == "star":
        pts = []
        for i in range(10):
            a = -math.pi / 2 + i * math.pi / 5
            rr = s * (0.46 if i % 2 == 0 else 0.2)
            pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a) + s * 0.03))
        d.polygon(pts, fill=color)
    elif name == "dot":
        r = s * 0.3
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=w + 1)
        d.ellipse((cx - r * 0.45, cy - r * 0.45, cx + r * 0.45, cy + r * 0.45), fill=color)
    elif name == "playlist":
        for k in (-0.32, -0.04):
            d.rectangle((cx - s * 0.44, cy + s * k - w / 2, cx + s * 0.2, cy + s * k + w / 2), fill=color)
        d.rectangle((cx - s * 0.44, cy + s * 0.24 - w / 2, cx - s * 0.04, cy + s * 0.24 + w / 2), fill=color)
        d.ellipse((cx + s * 0.06, cy + s * 0.14, cx + s * 0.3, cy + s * 0.38), fill=color)
        d.rectangle((cx + s * 0.3 - w, cy - s * 0.36, cx + s * 0.3, cy + s * 0.26), fill=color)
        d.line([(cx + s * 0.3, cy - s * 0.36), (cx + s * 0.46, cy - s * 0.24)], fill=color, width=w)
    elif name == "list":
        for k in (-0.3, 0, 0.3):
            d.rectangle((cx - s * 0.4, cy + s * k - w / 2, cx + s * 0.4, cy + s * k + w / 2), fill=color)


# ---------------------------------------------------------------- keys
# Tile colours: (top, bottom) of a vertical gradient.
TINTS = {
    "purple": ((140, 92, 236), (98, 56, 196)),
    "violet": ((118, 96, 214), (84, 66, 178)),
    "pink": ((240, 70, 160), (184, 26, 116)),
    "magenta": ((214, 72, 214), (150, 40, 176)),
    "blue": ((40, 160, 240), (22, 104, 206)),
    "teal": ((32, 200, 200), (14, 128, 160)),
    "green": ((52, 206, 120), (16, 140, 84)),
    "yellow": ((255, 200, 40), (236, 130, 20)),
    "orange": ((255, 140, 50), (226, 76, 40)),
    "red": ((255, 72, 90), (190, 24, 60)),
    "indigo": ((96, 98, 236), (60, 52, 180)),
    "slate": ((48, 50, 64), (28, 28, 38)),        # off / neutral
    "grey": ((36, 38, 44), (24, 25, 30)),         # unavailable
}


def _rgb(c) -> tuple[int, int, int]:
    if isinstance(c, str) and c.startswith("#") and len(c) == 7:
        return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    return tuple(c)


def tile(tint="slate") -> Image.Image:
    return _tile(tint if isinstance(tint, str) else tuple(map(tuple, tint))).copy()


@lru_cache(maxsize=32)
def _tile(tint) -> Image.Image:
    """A key background filling the whole key (the deck's bezel rounds it): a diagonal gradient.
    tint: a TINTS name, a "#rrggbb" colour, or a (top, bottom) pair."""
    if isinstance(tint, str) and tint in TINTS:
        top, bot = TINTS[tint]
    elif isinstance(tint, str):
        base = _rgb(tint)
        top, bot = base, tuple(int(v * 0.7) for v in base)
    else:
        top, bot = tint
    img = Image.new("RGB", (KEY, KEY))
    px = img.load()
    for y in range(KEY):
        for x in range(KEY):
            t = (x + y) / (2 * (KEY - 1))
            px[x, y] = tuple(int(a + (b - a) * t) for a, b in zip(top, bot))
    return img


def _shadowed(img: Image.Image, draw_fn) -> None:
    """Draw with a faint dark offset copy first, so white icons stand out on bright tiles."""
    sh = Image.new("L", img.size, 0)
    draw_fn(ImageDraw.Draw(sh), 255, 2)
    img.paste((0, 0, 0), None, sh.point(lambda v: int(v * 0.25)))
    draw_fn(ImageDraw.Draw(img), None, 0)


def key_icon(fonts: Fonts, name: str, label: str = "", on: bool = False, active_color=ACCENT,
             tint: str | None = None, off_tint: str = "slate", framed: bool = False) -> Image.Image:
    """An icon key. With `tint`, the tile takes that colour (when `on`, or always if off_tint is None).
    From the icon set when it has the picture (a switch, unless off_tint is None: its on/off picture);
    framed: else drawn inside the set's frame."""
    pic = set_key(name, None if (tint and off_tint is None) else on)
    if pic is not None:
        if name == "repeat1":                  # repeat one: a "1" badge on the repeat picture
            pic = pic.copy()
            d = ImageDraw.Draw(pic)
            d.ellipse((KEY - 40, 6, KEY - 8, 38), fill=(255, 150, 40), outline=(20, 12, 8), width=2)
            d.text((KEY - 24, 22), "1", fill=(20, 12, 8), font=fonts.get(20, True), anchor="mm")
        return pic
    if framed:
        img = frame_tile()
        if img is not None:                    # no picture for it: drawn inside the set's frame
            def paint_framed(d, fill, off):
                icon(d, name, KEY / 2 + off, (52 if label else KEY / 2) + off, 44,
                     fill if fill is not None else (SET_ON if on else TEXT))
            _shadowed(img, paint_framed)
            if label:
                _framed_text(fonts, img, "", label, TEXT, (225, 228, 235))
            return img
    if tint:
        img = tile(tint if (on or off_tint is None) else off_tint)
        color = TEXT if (on or off_tint is None) else (200, 208, 218)
    else:
        img = tile("slate")
        color = active_color if on else TEXT
    cy = KEY / 2 - (11 if label else 0)

    def paint(d, fill, off):
        icon(d, name, KEY / 2 + off, cy + off, 54, fill if fill is not None else color)
        if name == "repeat1":
            d.text((KEY / 2 + off, cy + 1 + off), "1", fill=fill if fill is not None else color,
                   font=fonts.get(20, True), anchor="mm")
    _shadowed(img, paint)
    if label:
        p = Painter(img, fonts)
        p.text((KEY / 2, KEY - 19), label, 16, TEXT if tint and on else (200, 208, 218), bold=True, anchor="mm",
               width=KEY - 14)
    return img


def key_ha(fonts: Fonts, label: str, sub: str, glyph: str | None, tint: str, dim: bool = False) -> Image.Image:
    """A Home Assistant key: coloured tile, icon on top, label and state below."""
    img = tile("grey" if dim else tint)
    fg = (120, 126, 134) if dim else TEXT
    if glyph:
        _shadowed(img, lambda d, fill, off: icon(d, glyph, KEY / 2 + off, 40 + off, 40,
                                                   fill if fill is not None else fg))
    p = Painter(img, fonts)
    p.text((KEY / 2, 84 if glyph else 52), label, 18, fg, bold=True, anchor="mm", width=KEY - 12)
    if sub:
        p.text((KEY / 2, 105 if glyph else 80), sub, 14, (110, 116, 124) if dim else (235, 240, 245), anchor="mm",
               width=KEY - 12)
    return img


def key_text(fonts: Fonts, title: str, sub: str = "", on: bool = False, dim: bool = False,
             tint: str | None = None, framed: bool = False) -> Image.Image:
    """A text key. framed: inside the icon set's frame (cover_frame) when it has one; `on` turns it orange."""
    if framed:
        img = frame_tile(dim)
        if img is not None:
            if dim:
                return _framed_text(fonts, img, title, sub, (130, 134, 140), (110, 114, 120))
            return _framed_text(fonts, img, title, sub, SET_ON if on else TEXT, SET_ON if on else (225, 228, 235))
    img = tile("grey" if dim else tint if tint and (on or tint != "slate") else "blue" if on else "slate")
    d = ImageDraw.Draw(img)
    p = Painter(img, fonts)
    words, lines = str(title).split(), []
    for w in words:                          # two lines of the title, then cut
        if lines and d.textlength(lines[-1] + " " + w, font=fonts.get(19, True)) <= KEY - 18:
            lines[-1] += " " + w
        else:
            lines.append(w)
    lines = lines[:2] if len(lines) <= 2 else [lines[0], " ".join(lines[1:])]
    y0 = KEY / 2 - (12 if sub else 0) - (11 if len(lines) == 2 else 0)
    for i, ln in enumerate(lines):
        p.text((KEY / 2, y0 + i * 23), ln, 19, DIM if dim else TEXT, bold=True, anchor="mm", width=KEY - 14)
    if sub:
        p.text((KEY / 2, KEY - 22), sub, 15, (235, 240, 245) if (on or tint) and not dim else GREY, anchor="mm",
               width=KEY - 14)
    return img


def key_cover(fonts: Fonts, cover: bytes | None, playing: bool, liked: bool | None = None) -> Image.Image:
    """The cover; press it to like. liked: a heart badge in the corner (filled when liked); None: no badge.
    In the icon set's cover_frame when it has one."""
    framed = ICONS.cover(cover) if ICONS else None
    img = framed if framed is not None else Image.new("RGB", (KEY, KEY), BG)
    if cover and framed is None:
        try:
            art = Image.open(io.BytesIO(cover)).convert("RGB")
            art.thumbnail((KEY, KEY))
            img.paste(art, ((KEY - art.width) // 2, (KEY - art.height) // 2))
        except OSError:
            cover = None
    d = ImageDraw.Draw(img)
    if not cover and framed is None:
        img = tile("indigo")
        d = ImageDraw.Draw(img)
        d.ellipse((28, 28, 92, 92), fill=(30, 30, 40))
        d.ellipse((38, 38, 82, 82), outline=(70, 70, 90), width=2)
        d.ellipse((52, 52, 68, 68), fill=(210, 80, 120))
    if not playing:                          # paused: darken and show the pause mark
        img = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), 0.45)
        icon(ImageDraw.Draw(img), "pause", KEY / 2, KEY / 2, 40, TEXT)
    if liked is not None:
        d = ImageDraw.Draw(img)
        d.ellipse((KEY - 42, KEY - 42, KEY - 4, KEY - 4), fill=(20, 12, 30))
        icon(d, "heart_on" if liked else "heart", KEY - 23, KEY - 21, 34, (255, 70, 140) if liked else TEXT)
    return img


def key_blank() -> Image.Image:
    return Image.new("RGB", (KEY, KEY), BG)


# ---------------------------------------------------------------- touch strip
# Pink -> purple -> blue, as on Elgato's own strip.
STRIP_STOPS = ((0, (196, 44, 150)), (0.5, (112, 62, 206)), (1, (54, 104, 214)))
SOFT = (246, 236, 255)          # secondary text
FAINT = (222, 206, 244)         # hints
BAR_TRACK = (58, 30, 96)
SEP = (190, 160, 230)
_STRIP_BG = None


def strip_bg() -> Image.Image:
    global _STRIP_BG
    if _STRIP_BG is None:
        w, h = STRIP
        row = Image.new("RGB", (w, 1))
        for x in range(w):
            t = x / (w - 1)
            for (t0, c0), (t1, c1) in zip(STRIP_STOPS, STRIP_STOPS[1:]):
                if t0 <= t <= t1:
                    k = (t - t0) / (t1 - t0)
                    row.putpixel((x, 0), tuple(int(a + (b - a) * k) for a, b in zip(c0, c1)))
                    break
        img = row.resize(STRIP)
        shade = Image.new("L", STRIP)               # a little darker towards the bottom
        ImageDraw.Draw(shade)
        for y in range(h):
            ImageDraw.Draw(shade).line((0, y, w, y), fill=int(60 * y / (h - 1)))
        img.paste((10, 4, 30), None, shade)
        _STRIP_BG = img
    return _STRIP_BG.copy()


def cover_bg(cover: bytes | None) -> Image.Image:
    """The strip's background from the album cover: a band across the cover, softened and darkened so
    white text reads over it (darker on the left, where the title is). Falls back to the gradient."""
    if not cover:
        return strip_bg()
    try:
        return _cover_bg(cover).copy()
    except OSError:
        return strip_bg()


@lru_cache(maxsize=4)
def _cover_bg(cover: bytes) -> Image.Image:
    w, h = STRIP
    art = Image.open(io.BytesIO(cover)).convert("RGB")
    art = art.resize((w, max(h, round(art.height * w / art.width))))
    y = int((art.height - h) * 0.45)                  # a little above the middle: faces, titles
    band = art.crop((0, y, w, y + h)).filter(ImageFilter.GaussianBlur(3))
    band = ImageEnhance.Color(band).enhance(1.35)
    band.paste((0, 0, 0), None, _cover_shade())
    return band


@lru_cache(maxsize=1)
def _cover_shade() -> Image.Image:
    """Darker on the left, where the title is (0 = keep, 255 = black). The same for every cover."""
    w, h = STRIP
    row = Image.new("L", (w, 1))
    row.putdata([int(165 - 45 * x / (w - 1)) for x in range(w)])
    return row.resize(STRIP)


def sbar(p: Painter, x, y, w, h, frac, on=True):
    """A white slider on the strip."""
    p.bar(x, y, w, h, frac, color=(255, 255, 255) if on else FAINT, track=BAR_TRACK)


def ring(d: ImageDraw.ImageDraw, cx, cy, r, frac, on=True, width=5):
    """A knob-style gauge: a 270-degree track with the value in white."""
    box = (cx - r, cy - r, cx + r, cy + r)
    d.arc(box, 135, 405, fill=(104, 84, 136), width=width)
    frac = max(0.0, min(1.0, frac or 0))
    if frac > 0:
        d.arc(box, 135, 135 + 270 * frac, fill=(255, 255, 255) if on else FAINT, width=width)


def _zone_box(d, z, active):
    x = (z - 1) * ZONE
    if active:
        d.rounded_rectangle((x + 4, 34, x + ZONE - 4, 77), 8, fill=(22, 12, 38))
    elif z > 1:
        d.line((x, 38, x, 75), fill=SEP, width=1)
    return x


ACT = (255, 214, 120)          # "Push", "Hold"


def actions(p: Painter, acts: list | None):
    """The line at the bottom of the strip: what each dial does when pushed or held.
    acts: one list of (verb, what) per dial, e.g. [("Push", "page"), ("Hold", "sound")]."""
    if not acts:
        return
    p.img.paste((14, 8, 28), (0, 79, STRIP[0], STRIP[1]), Image.new("L", (STRIP[0], STRIP[1] - 79), 215))
    font = p.f.get(13, True)
    for z, dial in enumerate(acts):
        if z:
            p.d.line((z * ZONE, 82, z * ZONE, 96), fill=SEP, width=1)
        bits = [b for n, (verb, what) in enumerate(dial)
                for b in (("   " if n else "") + verb + " ", what)]
        x = z * ZONE + (ZONE - sum(p.d.textlength(b, font=font) for b in bits)) / 2
        for n, b in enumerate(bits):
            p.d.text((x, 89), b, font=font, fill=TEXT if n % 2 else ACT, anchor="lm")
            x += p.d.textlength(b, font=font)


def _volume_zone(p: Painter, s: dict):
    """Dial 1's zone: the volume knob (volume, muted, vol_label, over1 of strip())."""
    d = p.d
    ov = s.get("over1")
    x = _zone_box(d, 1, bool(ov))
    vol = s.get("volume")
    try:
        vol = int(ov["frac"] * 100) if ov else int(vol)
    except (TypeError, ValueError):
        vol = None
    muted = bool(s.get("muted")) and not ov
    icon(d, "speaker", x + 26, 56, 24, (255, 214, 120) if muted else TEXT)
    label = s.get("vol_label") or "Volume"              # "PC volume" while dial 1 turns the PC's
    pc = label != "Volume"
    p.text((x + 48, 46), ("PC muted" if pc else "Muted") if muted else label, 13,
           (255, 214, 120) if muted else (120, 200, 255) if pc else FAINT, anchor="lm")
    p.text((x + 48, 65), "%d%%" % vol if vol is not None else "–", 18, TEXT, bold=True, anchor="lm")
    ring(d, x + 166, 57, 17, (vol or 0) / 100, on=not muted)


def strip(fonts: Fonts, s: dict) -> Image.Image:
    """Top row: what is playing. Middle row: one control above each dial (volume, position, queue,
    playlists), lit while that dial is being turned. Bottom row: what pushing and holding it does.
    s: speaker, title, artist, pos, dur, volume, muted, cover, and
         over1 {"label","value","frac"} the volume being dialled in
         over2 {"label","value","frac"} the seek target
         queue {"label","title","sub","active"}   dial 3
         lists {"label","title","sub","active"}   dial 4
         acts  the bottom row, see actions()
         msg   a line that replaces the whole strip for a few seconds"""
    img = cover_bg(s.get("cover"))
    p = Painter(img, fonts)
    d = p.d
    if s.get("msg"):
        p.text((400, 50), s["msg"], 30, TEXT, bold=True, anchor="mm", width=760)
        return img

    # top row: title · artist, speaker on the right
    spk = s.get("speaker") or "No speaker"
    title = s.get("title")
    if title:
        tf = fonts.get(22, True)
        tw = min(d.textlength(title, font=tf), 500)
        p.text((14, 17), title, 22, TEXT, bold=True, anchor="lm", width=500)
        if s.get("artist") and tw < 480:
            p.text((14 + tw + 12, 18), s["artist"], 17, SOFT, anchor="lm", width=600 - tw - 12)
    else:
        p.text((14, 17), "Nothing playing", 22, TEXT, bold=True, anchor="lm")
    p.text((786, 18), spk, 14, FAINT, anchor="rm", width=170)

    _volume_zone(p, s)

    # dial 2: position / seek
    ov = s.get("over2")
    x = _zone_box(d, 2, bool(ov))
    pos, dur = (s.get("pos") or 0), (s.get("dur") or 0)
    if ov:
        p.text((x + 14, 46), "Seek to", 13, (255, 255, 255), anchor="lm")
        p.text((x + ZONE - 14, 46), ov["value"], 16, TEXT, bold=True, anchor="rm")
        sbar(p, x + 14, 60, ZONE - 28, 10, ov.get("frac", 0))
    else:
        p.text((x + 14, 46), fmt_time(pos) if title else "", 14, SOFT, anchor="lm")
        p.text((x + ZONE - 14, 46), "-" + fmt_time(max(0, dur - pos)) if title and dur else "", 14, SOFT,
               anchor="rm")
        sbar(p, x + 14, 60, ZONE - 28, 10, (pos / dur) if dur and title else 0)

    # dials 3 and 4: queue and playlists
    for z, key, glyph in ((3, "queue", "list"), (4, "lists", "playlist")):
        zz = s.get(key) or {}
        x = _zone_box(d, z, bool(zz.get("active")))
        icon(d, glyph, x + 24, 56, 22, TEXT)
        p.text((x + 44, 45), zz.get("label", ""), 12, (255, 255, 255) if zz.get("active") else FAINT, anchor="lm",
               width=ZONE - 52)
        p.text((x + 44, 64), " · ".join(v for v in (zz.get("title"), zz.get("sub")) if v), 15, TEXT, bold=True,
               anchor="lm", width=ZONE - 52)
    actions(p, s.get("acts"))
    return img


def eq_strip(fonts: Fonts, s: dict) -> Image.Image:
    """The Sound page: what is on, then the volume and one slider with its zero in the middle above
    each dial. s: head, note, acts, on, max (dB), bands [(label, dB, active)] and strip()'s volume, msg."""
    img = strip_bg()
    p = Painter(img, fonts)
    d = p.d
    if s.get("msg"):
        p.text((400, 50), s["msg"], 30, TEXT, bold=True, anchor="mm", width=760)
        return img
    p.text((14, 17), s.get("head", ""), 22, TEXT, bold=True, anchor="lm", width=270)
    p.text((786, 18), s.get("note", ""), 14, ACT, anchor="rm", width=400)
    _volume_zone(p, s)
    on = s.get("on")
    for z, (label, db, active) in enumerate(s["bands"], 2):
        x = _zone_box(d, z, active)
        p.text((x + 14, 46), label, 14, TEXT if active else SOFT, anchor="lm")
        p.text((x + ZONE - 14, 46), "%+d dB" % db if db else "0 dB", 16, TEXT if on else FAINT, bold=True, anchor="rm")
        x0, x1, y = x + 14, x + ZONE - 14, 65
        mid = (x0 + x1) / 2
        end = mid + (x1 - x0) / 2 * db / s["max"]
        d.rounded_rectangle((x0, y - 5, x1, y + 5), 5, fill=BAR_TRACK)
        if db:
            d.rounded_rectangle((min(mid, end), y - 5, max(mid, end), y + 5), 3, fill=TEXT if on else FAINT)
        d.line((mid, y - 8, mid, y + 8), fill=TEXT if on else FAINT, width=2)
    actions(p, s.get("acts"))
    return img


def speaker_off_strip(fonts: Fonts, text: str) -> Image.Image:
    img = strip_bg()
    Painter(img, fonts).text((400, 50), text, 26, TEXT, bold=True, anchor="mm", width=760)
    return img


# The keys are worked out again every second, but rarely change: drawing them (fonts, shadows) is what
# cost the Pi 2 most. The same arguments give the same, shared picture: callers must not draw on it.
key_icon = lru_cache(maxsize=96)(key_icon)
key_text = lru_cache(maxsize=96)(key_text)
key_ha = lru_cache(maxsize=96)(key_ha)
key_cover = lru_cache(maxsize=8)(key_cover)
