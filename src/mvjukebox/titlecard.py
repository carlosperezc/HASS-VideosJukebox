"""A picture for Home Assistant when Kodi has none for what is playing: artist, title and year on a
dark gradient, 16:9. Without it the artwork entity kept the previous item's picture."""
from __future__ import annotations

import io
import os

from PIL import Image, ImageDraw, ImageFont

FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF", "C:/Windows/Fonts"]
REGULAR = ["DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"]
BOLD = ["DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"]
W, H = 960, 540


def _font(names: list[str], size: int):
    for d in FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def _fit(d: ImageDraw.ImageDraw, text: str, names: list[str], size: int, width: int):
    """The font at `size` or smaller so the text fits `width`; the text cut with … below 60 %."""
    for s in range(size, int(size * 0.6) - 1, -2):
        f = _font(names, s)
        if d.textlength(text, font=f) <= width:
            return text, f
    while text and d.textlength(text + "…", font=f) > width:
        text = text[:-1]
    return text.rstrip() + "…", f


def render(artist: str, title: str, year=None, kind: str = "video") -> bytes:
    img = Image.new("RGB", (W, H))
    top, bottom = (38, 24, 74), (8, 10, 20)
    d = ImageDraw.Draw(img)
    for y in range(H):
        k = y / (H - 1)
        d.line((0, y, W, y), fill=tuple(int(a + (b - a) * k) for a, b in zip(top, bottom)))
    for i, r in enumerate((300, 220, 140)):                        # faint rings, a record's grooves
        d.ellipse((W - 170 - r, H // 2 - r, W - 170 + r, H // 2 + r), outline=(90, 70, 150), width=2 + i)
    x, width = 60, W - 120
    label = "TV" if kind == "episode" else "MUSIC VIDEO"
    d.text((x, 70), label, font=_font(BOLD, 26), fill=(79, 195, 247))
    t, f = _fit(d, title or "", BOLD, 64, width)
    d.text((x, 200), t, font=f, fill=(240, 242, 246), anchor="ls")
    a, f = _fit(d, artist or "", REGULAR, 44, width)
    d.text((x, 290), a, font=f, fill=(186, 104, 200), anchor="ls")
    if year:
        d.text((x, 360), str(year), font=_font(REGULAR, 34), fill=(150, 156, 170), anchor="ls")
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()
