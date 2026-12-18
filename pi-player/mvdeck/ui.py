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
             tint: str | None = None, off_tint: str = "slate") -> Image.Image:
    """An icon key. With `tint`, the tile takes that colour (when `on`, or always if off_tint is None)."""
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
             tint: str | None = None) -> Image.Image:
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


def key_cover(fonts: Fonts, cover: bytes | None, playing: bool) -> Image.Image:
    img = Image.new("RGB", (KEY, KEY), BG)
    if cover:
        try:
            art = Image.open(io.BytesIO(cover)).convert("RGB")
            art.thumbnail((KEY, KEY))
            img.paste(art, ((KEY - art.width) // 2, (KEY - art.height) // 2))
        except OSError:
            cover = None
    d = ImageDraw.Draw(img)
    if not cover:
        img = tile("indigo")
        d = ImageDraw.Draw(img)
        d.ellipse((28, 28, 92, 92), fill=(30, 30, 40))
        d.ellipse((38, 38, 82, 82), outline=(70, 70, 90), width=2)
        d.ellipse((52, 52, 68, 68), fill=(210, 80, 120))
    if not playing:                          # paused: darken and show the pause mark
        img = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), 0.45)
        icon(ImageDraw.Draw(img), "pause", KEY / 2, KEY / 2, 40, TEXT)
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
    shade = Image.new("L", STRIP)                     # 0 = keep, 255 = black
    sd = ImageDraw.Draw(shade)
    for x in range(w):
        sd.line((x, 0, x, h), fill=int(175 - 70 * x / (w - 1)))
    band.paste((0, 0, 0), None, shade)
    return band


def sbar(p: Painter, x, y, w, h, frac, on=True):
    """A white slider on the strip."""
    p.bar(x, y, w, h, frac, color=(255, 255, 255) if on else FAINT, track=BAR_TRACK)


def strip(fonts: Fonts, s: dict) -> Image.Image:
    """s: speaker, state, title, artist, pos, dur, volume, muted, zones overrides:
         over1 {"label","value","frac"} shown in zone 1 while turning the volume dial
         over2 {"label","value","frac"} seek target
         queue {"label","title","sub"}   zone 3
         lists {"label","title","sub"}   zone 4
         msg   a line that replaces the whole strip for a few seconds"""
    img = cover_bg(s.get("cover"))
    p = Painter(img, fonts)
    d = p.d
    if s.get("msg"):
        p.text((400, 50), s["msg"], 30, TEXT, bold=True, anchor="mm", width=760)
        return img

    # zones 1+2: now playing, or the volume/seek being dialled in
    for z in (1, 2):
        ov = s.get("over%d" % z)
        if ov:
            x = (z - 1) * ZONE
            d.rounded_rectangle((x + 4, 4, x + ZONE - 4, 96), 12, fill=(22, 12, 38))
            p.text((x + 14, 24), ov["label"], 16, SOFT, anchor="lm")
            p.text((x + ZONE - 14, 24), ov["value"], 22, TEXT, bold=True, anchor="rm")
            sbar(p, x + 14, 58, ZONE - 28, 14, ov.get("frac", 0))
    if not s.get("over1") and not s.get("over2"):
        title = s.get("title")
        if title:
            p.text((12, 22), title, 24, TEXT, bold=True, anchor="lm", width=376)
            p.text((12, 50), s.get("artist") or "", 18, SOFT, anchor="lm", width=376)
            pos, dur = s.get("pos") or 0, s.get("dur") or 0
            p.text((12, 82), fmt_time(pos), 15, SOFT, anchor="lm")
            sbar(p, 62, 76, 266, 10, (pos / dur) if dur else 0)
            p.text((388, 82), "-" + fmt_time(max(0, dur - pos)) if dur else "", 15, SOFT, anchor="rm")
        else:
            p.text((12, 34), s.get("speaker") or "No speaker", 24, TEXT, bold=True, anchor="lm", width=376)
            p.text((12, 66), "Nothing playing", 18, SOFT, anchor="lm")
    elif not s.get("over1"):
        p.text((12, 34), s.get("title") or "", 20, TEXT, bold=True, anchor="lm", width=176)
        p.text((12, 64), "Vol %s%s" % (s.get("volume", "?"), " (muted)" if s.get("muted") else ""), 16, SOFT,
               anchor="lm")
    elif not s.get("over2"):
        p.text((212, 34), s.get("title") or "", 20, TEXT, bold=True, anchor="lm", width=176)
        p.text((212, 64), fmt_time(s.get("pos")) + " / " + fmt_time(s.get("dur")), 16, SOFT, anchor="lm")

    # zones 3 and 4: queue and playlists
    for z, key in ((3, "queue"), (4, "lists")):
        x = (z - 1) * ZONE
        zz = s.get(key) or {}
        d.line((x, 12, x, 88), fill=SEP, width=1)
        p.text((x + 12, 18), zz.get("label", ""), 14, (255, 255, 255) if zz.get("active") else FAINT, anchor="lm", width=ZONE - 20)
        p.text((x + 12, 48), zz.get("title", ""), 19, TEXT, bold=True, anchor="lm", width=ZONE - 20)
        p.text((x + 12, 76), zz.get("sub", ""), 15, SOFT, anchor="lm", width=ZONE - 20)
    return img


def speaker_off_strip(fonts: Fonts, text: str) -> Image.Image:
    img = strip_bg()
    Painter(img, fonts).text((400, 50), text, 26, TEXT, bold=True, anchor="mm", width=760)
    return img
