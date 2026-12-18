"""The storage pages' and tiles' bars and rings, brought in: they grow from empty to their value, then a
soft shine runs across them once. Then the overlay goes and the panel underneath shows them still.

The panel lists what it drew in img.info["meters"] (gadgets.animated): ("bar", x, y, w, h, frac, colour,
track) as Painter.bar draws them, ("ring", cx, cy, r, frac, colour, width) as gadgets.ring does. Each
frame redraws them exactly the same way over a crop of the panel, so the last one matches it.
"""
from __future__ import annotations

from PIL import Image, ImageChops, ImageDraw

from .panel import TRACK

GROW_S = 1.1        # empty to full
SHINE_S = 1.3       # then the shine crosses
DONE_S = GROW_S + SHINE_S
FPS = 15
SHINE = 80          # the shine's brightness at its middle (of 255)
BAND = 0.18         # its width, as a share of the area


def box(meters: list, size: tuple[int, int], pad: int = 2) -> tuple[int, int, int, int]:
    """The area all the meters are in, inside the panel."""
    xs, ys = [], []
    for m in meters:
        if m[0] == "bar":
            _, x, y, w, h = m[:5]
            xs += [x, x + w]
            ys += [y, y + h]
        else:
            _, cx, cy, r = m[:4]
            xs += [cx - r, cx + r]
            ys += [cy - r, cy + r]
    W, H = size
    return (max(0, int(min(xs)) - pad), max(0, int(min(ys)) - pad),
            min(W, int(max(xs)) + pad + 1), min(H, int(max(ys)) + pad + 1))


def _ease(k: float) -> float:
    k = max(0.0, min(1.0, k))
    return 1 - (1 - k) ** 3


def _draw(d: ImageDraw.ImageDraw, m: tuple, ox: int, oy: int, k: float, mask: ImageDraw.ImageDraw | None) -> None:
    if m[0] == "bar":
        _, x, y, w, h, frac, colour, track = m
        x, y = x - ox, y - oy
        r = h // 2
        d.rounded_rectangle((x, y, x + w, y + h), r, fill=track)
        frac = max(0.0, min(1.0, frac or 0)) * k
        if frac > 0:
            d.rounded_rectangle((x, y, x + max(h, int(w * frac)), y + h), r, fill=colour)
            if mask is not None:
                mask.rounded_rectangle((x, y, x + max(h, int(w * frac)), y + h), r, fill=255)
    else:
        _, cx, cy, r, frac, colour, width = m
        b = (cx - r - ox, cy - r - oy, cx + r - ox, cy + r - oy)
        d.arc(b, 135, 405, fill=TRACK, width=width)
        frac = min(1.0, frac or 0) * k
        if frac > 0:
            d.arc(b, 135, 135 + 270 * frac, fill=colour, width=width)
            if mask is not None:
                mask.arc(b, 135, 135 + 270 * frac, fill=255, width=width)


def frame(base: Image.Image, meters: list, origin: tuple[int, int], t: float) -> Image.Image:
    """The meters `t` seconds into the animation, over `base` (the panel cropped at `origin`)."""
    img = base.copy()
    d = ImageDraw.Draw(img)
    ox, oy = origin
    shine = GROW_S <= t < DONE_S
    mask = Image.new("L", img.size, 0) if shine else None
    md = ImageDraw.Draw(mask) if mask is not None else None
    k = _ease(t / GROW_S)
    for m in meters:
        _draw(d, m, ox, oy, k, md)
    if mask is not None:
        w, h = img.size
        s = (t - GROW_S) / SHINE_S                       # 0..1: the band's middle from off left to off right
        band = max(8, int(w * BAND))
        mid = -band + s * (w + 2 * band)
        row = Image.new("L", (w, 1), 0)
        row.putdata([max(0, int(SHINE * (1 - abs(i - mid) / band))) for i in range(w)])
        glow = ImageChops.multiply(row.resize((w, h)), mask)
        img.paste((255, 255, 255), (0, 0), glow)
    return img
