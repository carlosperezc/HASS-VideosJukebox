"""Images for the Stream Deck +: 8 keys (120x120) and the touch strip (800x100), drawn with Pillow.

Icons are drawn as shapes, so they don't depend on a font having the symbols.
"""
from __future__ import annotations

import io
import math

from PIL import Image, ImageDraw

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
        rx, ry = s * 0.46, s * 0.3                      # a loop with a gap and an arrow on top and bottom
        d.rounded_rectangle((cx - rx, cy - ry, cx + rx, cy + ry), ry * 0.9, outline=color, width=w)
        for sign in (-1, 1):
            y = cy + sign * ry
            d.rectangle((cx - s * 0.12, y - w, cx + s * 0.12, y + w), fill=CARD)
            _tri(d, cx + sign * -s * 0.02, y + (w / 2 if sign < 0 else -w / 2 + 1), s * 0.26, color, left=sign > 0)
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
            d.line(pts + [pts[0]], fill=color, width=w)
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
    elif name == "list":
        for k in (-0.3, 0, 0.3):
            d.rectangle((cx - s * 0.4, cy + s * k - w / 2, cx + s * 0.4, cy + s * k + w / 2), fill=color)


# ---------------------------------------------------------------- keys
def key_icon(fonts: Fonts, name: str, label: str = "", on: bool = False, active_color=ACCENT) -> Image.Image:
    img = Image.new("RGB", (KEY, KEY), BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, KEY - 5, KEY - 5), 16, fill=CARD)
    color = active_color if on else TEXT
    cy = KEY / 2 - (10 if label else 0)
    icon(d, name, KEY / 2, cy, 52, color)
    if name == "repeat1":
        d.text((KEY / 2, cy + 1), "1", fill=color, font=fonts.get(20, True), anchor="mm")
    if label:
        p = Painter(img, fonts)
        p.text((KEY / 2, KEY - 20), label, 16, active_color if on else GREY, anchor="mm", width=KEY - 14)
    return img


def key_text(fonts: Fonts, title: str, sub: str = "", on: bool = False, dim: bool = False) -> Image.Image:
    img = Image.new("RGB", (KEY, KEY), BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, KEY - 5, KEY - 5), 16, fill=(31, 71, 102) if on else CARD,
                        outline=ACCENT if on else None, width=3 if on else 0)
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
        p.text((KEY / 2, KEY - 22), sub, 15, ACCENT if on else GREY, anchor="mm", width=KEY - 14)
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
        d.rounded_rectangle((4, 4, KEY - 5, KEY - 5), 16, fill=CARD)
        d.ellipse((30, 30, 90, 90), outline=DIM, width=5)
        d.ellipse((54, 54, 66, 66), fill=DIM)
    if not playing:                          # paused: darken and show the pause mark
        img = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), 0.45)
        icon(ImageDraw.Draw(img), "pause", KEY / 2, KEY / 2, 40, TEXT)
    return img


def key_blank() -> Image.Image:
    return Image.new("RGB", (KEY, KEY), BG)


# ---------------------------------------------------------------- touch strip
def strip(fonts: Fonts, s: dict) -> Image.Image:
    """s: speaker, state, title, artist, pos, dur, volume, muted, zones overrides:
         over1 {"label","value","frac"} shown in zone 1 while turning the volume dial
         over2 {"label","value","frac"} seek target
         queue {"label","title","sub"}   zone 3
         lists {"label","title","sub"}   zone 4
         msg   a line that replaces the whole strip for a few seconds"""
    img = Image.new("RGB", STRIP, BG)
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
            d.rounded_rectangle((x + 4, 4, x + ZONE - 4, 96), 12, fill=CARD)
            p.text((x + 14, 24), ov["label"], 16, GREY, anchor="lm")
            p.text((x + ZONE - 14, 24), ov["value"], 22, TEXT, bold=True, anchor="rm")
            p.bar(x + 14, 58, ZONE - 28, 14, ov.get("frac", 0))
    if not s.get("over1") and not s.get("over2"):
        title = s.get("title")
        if title:
            p.text((12, 22), title, 24, TEXT, bold=True, anchor="lm", width=376)
            p.text((12, 50), s.get("artist") or "", 18, GREY, anchor="lm", width=376)
            pos, dur = s.get("pos") or 0, s.get("dur") or 0
            p.text((12, 82), fmt_time(pos), 15, GREY, anchor="lm")
            p.bar(62, 76, 266, 10, (pos / dur) if dur else 0)
            p.text((388, 82), "-" + fmt_time(max(0, dur - pos)) if dur else "", 15, GREY, anchor="rm")
        else:
            p.text((12, 34), s.get("speaker") or "No speaker", 24, TEXT, bold=True, anchor="lm", width=376)
            p.text((12, 66), "Nothing playing", 18, GREY, anchor="lm")
    elif not s.get("over1"):
        p.text((12, 34), s.get("title") or "", 20, TEXT, bold=True, anchor="lm", width=176)
        p.text((12, 64), "Vol %s%s" % (s.get("volume", "?"), " (muted)" if s.get("muted") else ""), 16, GREY,
               anchor="lm")
    elif not s.get("over2"):
        p.text((212, 34), s.get("title") or "", 20, TEXT, bold=True, anchor="lm", width=176)
        p.text((212, 64), fmt_time(s.get("pos")) + " / " + fmt_time(s.get("dur")), 16, GREY, anchor="lm")

    # zones 3 and 4: queue and playlists
    for z, key in ((3, "queue"), (4, "lists")):
        x = (z - 1) * ZONE
        zz = s.get(key) or {}
        d.line((x, 12, x, 88), fill=TRACK, width=2)
        p.text((x + 12, 18), zz.get("label", ""), 14, ACCENT if zz.get("active") else DIM, anchor="lm", width=ZONE - 20)
        p.text((x + 12, 48), zz.get("title", ""), 19, TEXT, bold=True, anchor="lm", width=ZONE - 20)
        p.text((x + 12, 76), zz.get("sub", ""), 15, GREY, anchor="lm", width=ZONE - 20)
    return img


def speaker_off_strip(fonts: Fonts, text: str) -> Image.Image:
    img = Image.new("RGB", STRIP, BG)
    Painter(img, fonts).text((400, 50), text, 26, RED, bold=True, anchor="mm", width=760)
    return img
