"""Animated weather scenes: a weather photo, gently panned, with the weather drawn over it (rain, snow,
twinkling stars, sun glow, drifting fog, wind streaks, lightning flashes), the text of the weather
card on top and the animated weather icon.

The photos are display3's backgrounds (lcd_notifier assets/bg/bg_w_*.png). They are not part of this
repo: install.sh does not ship them. Put them in /usr/local/share/mvpi/weather (or $MVPI_WEATHER_BG);
without them a plain sky gradient is used.

A scene is two layers. Underneath, the photo made wider than the card (strip()), which the agent slides
slowly left and right by only changing where mpv starts reading it: no drawing at all. On top, FRAMES
transparent pictures (the weather, the text, the icon, the rounded corners) that loop without a jump;
the agent works them out once (a second or two on a Pi 2) and hands them to mpv FPS times a second.
"""
from __future__ import annotations

import math
import os
import random
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

FRAMES = 32
FPS = 8

BG_DIRS = [os.environ.get("MVPI_WEATHER_BG", ""), "/usr/local/share/mvpi/weather",
           os.path.join(os.path.dirname(__file__), "..", "weather")]

# HA condition -> (photo for day, photo for night, effects)
SCENES = {
    "sunny": ("sunny", "clear_night", ("glow",)),
    "clear-night": ("clear_night", "clear_night", ("stars",)),
    "partlycloudy": ("partly_day", "partly_night", ("drift",)),
    "cloudy": ("cloudy", "cloudy", ("drift",)),
    "fog": ("fog", "fog", ("fog",)),
    "rainy": ("rain", "rain", ("rain",)),
    "pouring": ("rain", "rain", ("pour",)),
    "lightning": ("lightning", "lightning", ("flash",)),
    "lightning-rainy": ("storm", "storm", ("rain", "flash")),
    "snowy": ("snow", "snow", ("snow",)),
    "snowy-rainy": ("snow", "snow", ("snow", "rain")),
    "hail": ("snow", "snow", ("hail",)),
    "windy": ("wind", "wind", ("wind",)),
    "windy-variant": ("wind", "wind", ("wind", "drift")),
    "exceptional": ("storm", "storm", ("flash",)),
}
SKY = {"day": ((40, 86, 140), (14, 30, 52)), "night": ((10, 16, 40), (4, 6, 14)), "grey": ((60, 66, 74), (20, 22, 26))}


@dataclass
class Spec:
    """What to animate: where (x, y, w, h on the landscape layout), the weather, the card's text (RGBA,
    w x h), the icon (x, y, size inside the box, or None), rounded corners and the colour around them."""
    cond: str
    night: bool
    x: int
    y: int
    w: int
    h: int
    fg: Image.Image | None = None
    icon: tuple | None = None
    radius: int = 18
    outside: object = (0, 0, 0)  # around the rounded card: a colour, or the page under it (RGB w x h, a photo)
    key: tuple = field(default=(), compare=False)

    def __post_init__(self):
        fgk = hash(self.fg.tobytes()) if self.fg is not None else 0
        ok = hash(self.outside.tobytes()) if isinstance(self.outside, Image.Image) else self.outside
        self.key = (self.cond, self.night, self.x, self.y, self.w, self.h, fgk, self.icon, self.radius, ok)

    def around(self) -> Image.Image:
        """What shows in the card's corners: the colour, or the page under the card."""
        if isinstance(self.outside, Image.Image):
            return self.outside.convert("RGB").resize((self.w, self.h)) if self.outside.size != (self.w, self.h) \
                else self.outside.convert("RGB")
        return Image.new("RGB", (self.w, self.h), tuple(self.outside))


def scene_for(cond: str, night: bool) -> tuple[str, tuple]:
    day, nite, fx = SCENES.get(cond, ("cloudy", "cloudy", ("drift",)))
    if cond == "partlycloudy" and night:
        fx = ("drift", "stars")
    return (nite if night else day), fx


def _photo_path(name: str) -> str | None:
    for d in BG_DIRS:
        if d:
            f = os.path.join(d, f"bg_w_{name}.png")
            if os.path.isfile(f):
                return f
    return None


PAD = 14                                            # pan margin, each side
SLIDE = 1.6                                         # the sliding photo is at least this many cards wide
SLIDE_SPEED = 4                                     # its average speed, pixels a second (slow: it turns rarely)


@lru_cache(maxsize=6)
def _backdrop(name: str, w: int, h: int, night: bool) -> Image.Image:
    """The photo scaled to cover (w + 2 PAD) x (h + 2 PAD), centre-cropped; or a sky gradient."""
    W, H = w + 2 * PAD, h + 2 * PAD
    f = _photo_path(name)
    if f:
        im = Image.open(f).convert("RGB")
        s = max(W / im.width, H / im.height)
        im = im.resize((math.ceil(im.width * s), math.ceil(im.height * s)), Image.Resampling.BICUBIC)
        l, t = (im.width - W) // 2, (im.height - H) // 2
        return im.crop((l, t, l + W, t + H))
    top, bot = SKY["night" if night else "grey" if name in ("cloudy", "fog", "rain", "storm", "snow") else "day"]
    g = Image.new("RGB", (1, H))
    for yy in range(H):
        k = yy / max(1, H - 1)
        g.putpixel((0, yy), tuple(int(top[i] + (bot[i] - top[i]) * k) for i in range(3)))
    return g.resize((W, H))


@lru_cache(maxsize=4)
def _strip(name: str, w: int, h: int, night: bool) -> Image.Image:
    """The photo scaled to exactly h high and at least SLIDE * w wide (its middle 3 w at most); or the
    sky gradient."""
    f = _photo_path(name)
    W = math.ceil(w * SLIDE)
    if f:
        im = Image.open(f).convert("RGB")
        s = max(h / im.height, W / im.width)
        im = im.resize((math.ceil(im.width * s), math.ceil(im.height * s)), Image.Resampling.BICUBIC)
        t = (im.height - h) // 2
        cw = min(im.width, 3 * w)
        l = (im.width - cw) // 2
        return im.crop((l, t, l + cw, t + h))
    return _backdrop(name, W - 2 * PAD, h - 2 * PAD, night)


def strip(spec: "Spec") -> Image.Image:
    """The wide photo the agent slides under the scene's frames."""
    name, _ = scene_for(spec.cond, spec.night)
    return _strip(name, spec.w, spec.h, spec.night)


def slide_x(travel: int, now: float) -> int:
    """Where the card's window starts on the strip at time `now`: slowly there and back, easing at the ends."""
    if travel <= 0:
        return 0
    period = 2 * travel / SLIDE_SPEED
    return round(travel * (1 - math.cos(_tau((now % period) / period))) / 2)


def _tau(t):
    return 2 * math.pi * t


class _Fx:
    """Particles worked out once; draw(t) gives the RGBA layer for loop phase t in [0, 1)."""

    def __init__(self, fx: tuple, w: int, h: int, seed: int):
        self.fx, self.w, self.h = fx, w, h
        r = random.Random(seed)
        area = w * h
        self.rain = [(r.uniform(0, w + h * 0.3), r.uniform(0, 1), r.choice((2, 3)), r.uniform(14, 28), r.randint(70, 150))
                     for _ in range(int(area / (1300 if "pour" in fx or "hail" in fx else 2600)))] \
            if {"rain", "pour", "hail"} & set(fx) else []
        self.snow = [(r.uniform(0, w), r.uniform(0, 1), r.uniform(1.6, 4.2), r.uniform(0, 1), r.uniform(6, 16),
                      r.randint(150, 235)) for _ in range(int(area / 2600))] if {"snow", "hail"} & set(fx) else []
        self.stars = [(r.uniform(0, w), r.uniform(0, h * 0.62), r.choice((1, 2)), r.uniform(0, 1), r.choice((1, 1, 2)))
                      for _ in range(int(area / 1700))] if "stars" in fx else []
        self.wind = [(r.uniform(0, 1), r.uniform(0, h), r.uniform(60, 150), r.randint(35, 90), r.choice((2, 3)),
                      r.uniform(0, 1)) for _ in range(28)] if "wind" in fx else []
        self.fog = self._fog_band(r) if "fog" in fx else None
        self.glow = self._glow() if "glow" in fx else None

    def _fog_band(self, r) -> Image.Image:
        """A 2w-wide band of soft white blobs that wraps around: scrolled by w per loop."""
        w, h = self.w, self.h
        m = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(m)
        for _ in range(14):
            cx, cy = r.uniform(0, w), r.uniform(h * 0.35, h * 1.0)
            rx, ry = r.uniform(w * 0.12, w * 0.3), r.uniform(h * 0.05, h * 0.12)
            a = r.randint(40, 90)
            for off in (-w, 0, w):
                d.ellipse((cx + off - rx, cy - ry, cx + off + rx, cy + ry), fill=a)
        m = m.filter(ImageFilter.GaussianBlur(h / 14))
        band = Image.new("L", (2 * w, h))
        band.paste(m, (0, 0))
        band.paste(m, (w, 0))
        return band

    def _glow(self) -> Image.Image:
        s = 256
        g = Image.new("L", (s, s), 0)
        d = ImageDraw.Draw(g)
        for i in range(48, 0, -1):
            d.ellipse((s / 2 - i * 2.6, s / 2 - i * 2.6, s / 2 + i * 2.6, s / 2 + i * 2.6), fill=int(110 * (1 - i / 48) ** 1.6))
        return g.filter(ImageFilter.GaussianBlur(6))

    def draw(self, t: float) -> Image.Image | None:
        w, h = self.w, self.h
        layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        drew = False
        for x0, y0, k, ln, a in self.rain:              # slanted streaks, k screens per loop
            span = h + ln
            y = (y0 * span + t * k * span) % span - ln
            x = x0 - (y + ln) * 0.3
            d.line((x, y, x + ln * 0.3, y + ln), fill=(205, 222, 255, a), width=2 if "pour" in self.fx else 1)
            drew = True
        for x0, y0, rad, ph, sway, a in self.snow:     # flakes falling once a loop, swaying
            span = h + 10
            y = (y0 * span + t * span * (2 if "hail" in self.fx else 1)) % span - 5
            x = x0 + sway * math.sin(_tau(2 * t + ph))
            d.ellipse((x - rad, y - rad, x + rad, y + rad), fill=(255, 255, 255, a))
            drew = True
        for x, y, sz, ph, m in self.stars:              # twinkling
            a = int(40 + 200 * (0.5 + 0.5 * math.sin(_tau(m * t + ph))))
            d.ellipse((x - sz, y - sz, x + sz, y + sz), fill=(255, 255, 240, a))
            drew = True
        for x0, y, ln, a, k, ph in self.wind:            # gusts left to right
            span = w + ln
            x = (x0 * span + t * k * span) % span - ln
            yy = y + 8 * math.sin(_tau(t + ph))
            d.line((x, yy, x + ln, yy - ln * 0.06), fill=(230, 236, 240, a), width=2)
            drew = True
        if self.fog is not None:
            off = int(t * w) % w
            m = self.fog.crop((off, 0, off + w, h))
            fog = Image.new("RGBA", (w, h), (215, 222, 228, 0))
            fog.putalpha(m)
            layer = Image.alpha_composite(layer, fog)
            drew = True
        if self.glow is not None:                       # the sun breathing, rays turning
            cx, cy = w * 0.5, h * 0.34
            r = int(min(w, h) * 0.55 * (1 + 0.07 * math.sin(_tau(t))))
            g = self.glow.resize((2 * r, 2 * r))
            sun = Image.new("RGBA", (2 * r, 2 * r), (255, 236, 170, 0))
            sun.putalpha(g)
            layer.alpha_composite(sun, (int(cx - r), int(cy - r)))
            d = ImageDraw.Draw(layer)
            ang = t * (360 / 12)
            for i in range(12):
                a1 = math.radians(ang + i * 30)
                a2 = math.radians(ang + i * 30 + 6)
                rr = min(w, h) * 0.75
                d.polygon([(cx, cy), (cx + rr * math.cos(a1), cy + rr * math.sin(a1)),
                           (cx + rr * math.cos(a2), cy + rr * math.sin(a2))], fill=(255, 240, 190, 7))
            drew = True
        return layer if drew else None


def _flash(i: int) -> float:
    """Lightning: a double flash early in the loop, a weaker one later."""
    return {3: 0.5, 4: 0.18, 6: 0.32, 20: 0.22}.get(i, 0.0)


def _shadow(fg: Image.Image) -> Image.Image:
    a = fg.getchannel("A").filter(ImageFilter.GaussianBlur(3))
    a = a.point(lambda v: min(255, int(v * 1.6)))
    sh = Image.new("RGBA", fg.size, (0, 0, 0, 0))
    sh.putalpha(a)
    return sh


def frames(spec: Spec, n: int = FRAMES, only: int | None = None, layer: bool = False) -> list[Image.Image]:
    """The scene's pictures (RGB, w x h), or just picture `only`. With layer=True: without the photo,
    transparent (RGBA), to go over the sliding strip()."""
    from .gadgets import ANIM_FRAMES, weather_icon
    name, fx = scene_for(spec.cond, spec.night)
    w, h = spec.w, spec.h
    bd = _backdrop(name, w, h, spec.night)
    eff = _Fx(fx, w, h, seed=hash((spec.cond, w, h)) & 0xFFFF)
    amp = PAD if "drift" in fx or "wind" in fx else PAD * 0.6
    top = None
    if spec.fg is not None:
        top = Image.alpha_composite(_shadow(spec.fg), spec.fg)
    mask = None
    if spec.radius:
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), spec.radius, fill=255)
    out = []
    for i in ([only] if only is not None else range(n)):
        t = i / n
        ox = PAD + amp * math.sin(_tau(t))
        oy = PAD + amp * 0.45 * math.cos(_tau(t))
        if layer:
            fr = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        else:
            fr = bd.crop((int(ox), int(oy), int(ox) + w, int(oy) + h)).convert("RGBA")
        lay = eff.draw(t)
        if lay is not None:
            fr.alpha_composite(lay)
        if "flash" in fx and _flash(i):
            fr.alpha_composite(Image.new("RGBA", (w, h), (215, 215, 255, int(255 * _flash(i)))))
        if top is not None:
            fr.alpha_composite(top)
        if spec.icon:
            ix, iy, sz = spec.icon
            pic = weather_icon(spec.cond, sz, spec.night, i % ANIM_FRAMES)
            fr.alpha_composite(pic.convert("RGBA"), (int(ix), int(iy)))
        if layer:
            if mask is not None:                    # the corners: what is around the card, opaque
                corners = spec.around().convert("RGBA")
                corners.putalpha(mask.point(lambda v: 255 - v))
                fr.alpha_composite(corners)
            out.append(fr)
            continue
        fr = fr.convert("RGB")
        if mask is not None:
            base = spec.around()
            base.paste(fr, (0, 0), mask)
            fr = base
        out.append(fr)
    return out
