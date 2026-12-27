"""Desktop-gadget style blocks for the info panel: analog clock, weather, network meter, PC.

Shapes are drawn 3x larger and scaled down, so circles and hands come out smooth. Faces and icons
are cached, since the panel is redrawn every few seconds on a Pi 2.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from functools import lru_cache

from PIL import Image, ImageDraw

from .panel import (ACCENT, AMBER, DIM, GREEN, GREY, RED, TEXT, TRACK, Painter, fmt_rate, grid, grid_gap,
                    grid_in, level)

SS = 3   # supersampling

# Line colours, top to bottom, as on the classic gadgets.
RAINBOW = [(255, 214, 70), (255, 160, 60), (255, 96, 104), (236, 112, 236), (172, 136, 255),
           (110, 166, 255), (90, 212, 232), (132, 222, 120)]
LIME = (150, 236, 90)
ORANGE = (255, 120, 40)
UP_C, DOWN_C = (255, 183, 77), (102, 220, 130)


def _smooth(img: Image.Image, size: int) -> Image.Image:
    return img.resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------- analog clock
@lru_cache(maxsize=4)
def _clock_face(size: int) -> Image.Image:
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = S / 2
    for i in range(int(c), 0, -2):                       # red face, lighter towards the top-left
        t = i / c
        col = (int(90 + 130 * (1 - t) ** 0.6), int(8 + 22 * (1 - t)), int(16 + 20 * (1 - t)))
        off = (1 - t) * S * 0.06
        d.ellipse((c - i - off, c - i - off, c + i - off, c + i - off), fill=col)
    rim = S * 0.035
    d.ellipse((rim / 2, rim / 2, S - rim / 2, S - rim / 2), outline=(205, 208, 214), width=int(rim))
    d.ellipse((rim * 1.4, rim * 1.4, S - rim * 1.4, S - rim * 1.4), outline=(120, 30, 36), width=int(rim / 3))
    for k in range(60):
        a = math.radians(k * 6)
        r1 = c - rim * 2.2
        r0 = r1 - (S * 0.07 if k % 5 == 0 else S * 0.025)
        w = int(S * (0.016 if k % 5 == 0 else 0.006))
        if True:
            d.line([(c + r0 * math.sin(a), c - r0 * math.cos(a)), (c + r1 * math.sin(a), c - r1 * math.cos(a))],
                   fill=(245, 236, 236) if k % 5 == 0 else (230, 180, 180), width=max(1, w))
    return img


@lru_cache(maxsize=4)
def _station_face(size: int, bg: tuple | None) -> Image.Image:
    """Station-clock dial: white disc, 60 minute strokes, 12 heavy hour bars (supersampled).
    bg None: transparent around the disc (RGBA), for a page with a background photo."""
    S = size * SS
    face = Image.new("RGBA", (S, S), (0, 0, 0, 0)) if bg is None else Image.new("RGB", (S, S), bg)
    d = ImageDraw.Draw(face)
    c, r = S / 2, S / 2 * 0.98
    d.ellipse((c - r, c - r, c + r, c + r), fill=(250, 250, 250))
    for i in range(60):
        a = math.radians(i * 6)
        hour = i % 5 == 0
        r0, w = (r * 0.70, r * 0.085) if hour else (r * 0.88, r * 0.028)
        r1 = r * 0.95
        dx, dy = math.sin(a), -math.cos(a)
        px, py = -dy * w / 2, dx * w / 2
        d.polygon([(c + dx * r0 + px, c + dy * r0 + py), (c + dx * r1 + px, c + dy * r1 + py),
                   (c + dx * r1 - px, c + dy * r1 - py), (c + dx * r0 - px, c + dy * r0 - py)], fill=(10, 10, 10))
    return face


def station_clock(now: datetime, size: int, seconds: float | None = None, bg=(6, 8, 12)) -> Image.Image:
    """The clock as an RGB square (bg None: RGBA, transparent around the dial). seconds: where the red second hand is (None: no second hand).
    Like a railway clock the minute hand moves once a minute; see second_angle for the sweep."""
    face = _station_face(size, bg).copy()
    S = size * SS
    d = ImageDraw.Draw(face)
    c, r = S / 2, S / 2 * 0.98

    def bar(angle, front, back, w_front, w_back, colour):
        a = math.radians(angle)
        dx, dy = math.sin(a), -math.cos(a)
        px, py = -dy, dx
        d.polygon([(c - dx * back + px * w_back / 2, c - dy * back + py * w_back / 2),
                   (c + dx * front + px * w_front / 2, c + dy * front + py * w_front / 2),
                   (c + dx * front - px * w_front / 2, c + dy * front - py * w_front / 2),
                   (c - dx * back - px * w_back / 2, c - dy * back - py * w_back / 2)], fill=colour)

    black = (10, 10, 10)
    bar((now.hour % 12 + now.minute / 60) * 30, r * 0.64, r * 0.24, r * 0.10, r * 0.13, black)
    bar(now.minute * 6, r * 0.93, r * 0.24, r * 0.07, r * 0.10, black)
    if seconds is not None:
        red = (204, 20, 26)
        a = math.radians(seconds)
        dx, dy = math.sin(a), -math.cos(a)
        bar(seconds, r * 0.62, r * 0.31, r * 0.026, r * 0.026, red)
        cx, cy, dr = c + dx * r * 0.62, c + dy * r * 0.62, r * 0.105
        d.ellipse((cx - dr, cy - dr, cx + dr, cy + dr), fill=red)
    return face.reduce(SS)


def second_angle(now: datetime) -> float:
    """Railway sweep: once round in 58.5 s, then a pause at 12 until the minute hand jumps."""
    s = now.second + now.microsecond / 1e6
    return min(s / 58.5, 1.0) * 360 % 360


def analog_clock(img: Image.Image, now: datetime, cx: int, cy: int, size: int) -> None:
    """The clock on the page. On a background photo it is drawn with transparent corners, and the agent's
    second-hand overlay too (img.info["clock"][3])."""
    x, y = int(cx - size / 2), int(cy - size / 2)
    if img.info.get("photo"):
        face = station_clock(now, size, second_angle(now), None)
        img.paste(face, (x, y), face)
    else:
        img.paste(station_clock(now, size, second_angle(now), img.getpixel((int(cx), int(cy - size / 2 + 1)))),
                  (x, y))
    img.info["clock"] = (x, y, size, bool(img.info.get("photo")))


# ---------------------------------------------------------------- weather icon
def _cloud(d, x, y, w, top=(250, 250, 252), bottom=(176, 184, 198)):
    """A cloud w wide whose bottom-left is (x, y)."""
    h = w * 0.55
    parts = [(x + w * 0.05, y - h * 0.55, w * 0.38), (x + w * 0.3, y - h * 0.95, w * 0.48),
             (x + w * 0.62, y - h * 0.7, w * 0.36)]
    mask = Image.new("L", d.im.size, 0)
    md = ImageDraw.Draw(mask)
    for px, py, r in parts:
        md.ellipse((px, py, px + r, py + r), fill=255)
    md.rounded_rectangle((x, y - h * 0.42, x + w, y), h * 0.21, fill=255)
    grad = Image.new("RGB", d.im.size)
    gd = ImageDraw.Draw(grad)
    y0, y1 = int(y - h), int(y)
    for yy in range(max(0, y0), d.im.size[1]):     # below the base too: the left puff hangs lower
        t = min(1.0, (yy - y0) / max(1, y1 - y0))
        gd.line((0, yy, d.im.size[0], yy), fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return grad, mask


def _sun(d, cx, cy, r, turn=0.0):
    for k in range(12):
        a = math.radians(k * 30 + 15 + turn)
        d.polygon([(cx + r * 1.18 * math.cos(a - 0.12), cy + r * 1.18 * math.sin(a - 0.12)),
                   (cx + r * 1.45 * math.cos(a), cy + r * 1.45 * math.sin(a)),
                   (cx + r * 1.18 * math.cos(a + 0.12), cy + r * 1.18 * math.sin(a + 0.12))], fill=(255, 196, 60))
    for i in range(int(r), 0, -2):
        t = i / r
        col = (255, int(150 + 90 * (1 - t)), int(30 + 80 * (1 - t) ** 2))
        d.ellipse((cx - i - (1 - t) * r * 0.25, cy - i - (1 - t) * r * 0.25,
                   cx + i - (1 - t) * r * 0.25, cy + i - (1 - t) * r * 0.25), fill=col)


def _moon(img, cx, cy, r):
    m = Image.new("L", img.size, 0)
    md = ImageDraw.Draw(m)
    md.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    md.ellipse((cx - r * 0.35, cy - r * 1.15, cx + r * 1.5, cy + r * 0.75), fill=0)
    img.paste((246, 232, 170), (0, 0), m)


ANIM_FRAMES = 8


@lru_cache(maxsize=96)
def weather_icon(cond: str, size: int, night: bool = False, frame: int = -1) -> Image.Image:
    """The icon for a HA weather condition; frame 0..ANIM_FRAMES-1 = one step of its animation
    (rays turning, clouds drifting, rain and snow falling, lightning flashing), -1 = still."""
    S = size * SS
    f = (frame % ANIM_FRAMES) / ANIM_FRAMES if frame >= 0 else 0.0
    sway = math.sin(2 * math.pi * f) * S * 0.03 if frame >= 0 else 0.0
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cond = cond or ""
    clear = cond in ("sunny", "clear-night", "windy", "windy-variant", "exceptional")
    partly = cond == "partlycloudy"
    if clear or partly:
        if night or cond == "clear-night":
            _moon(img, S * (0.5 if clear else 0.38), S * (0.5 if clear else 0.36), S * (0.34 if clear else 0.26))
        else:
            _sun(d, S * (0.5 if clear else 0.4), S * (0.5 if clear else 0.38), S * (0.28 if clear else 0.22),
                 turn=f * 30)
    if not clear:
        dark = cond in ("rainy", "pouring", "lightning", "lightning-rainy", "hail", "snowy-rainy")
        top, bot = ((180, 186, 200), (96, 104, 124)) if dark else ((252, 252, 254), (180, 188, 204))
        grad, mask = _cloud(d, S * 0.08 + sway, S * (0.72 if cond not in ("cloudy", "fog") else 0.7), S * 0.84, top, bot)
        img.paste(grad, (0, 0), mask)
        if cond in ("rainy", "pouring", "lightning-rainy", "snowy-rainy"):
            n = 5 if cond == "pouring" else 3
            for k in range(n):
                x = S * (0.28 + k * 0.48 / max(1, n - 1))
                fall = ((f + k * 0.37) % 1.0) * 0.1 if frame >= 0 else 0.0
                y0 = S * (0.76 + fall)
                d.line([(x - fall * S * 0.3, y0), (x - S * 0.05 - fall * S * 0.3, y0 + S * 0.14)],
                       fill=(90, 170, 255), width=int(S * 0.035))
        if cond in ("snowy", "snowy-rainy", "hail"):
            for k in range(3):
                x = S * (0.32 + k * 0.2) + (S * 0.08 if cond == "snowy-rainy" else 0)
                fall = ((f + k * 0.33) % 1.0) * 0.08 if frame >= 0 else 0.0
                x += math.sin(2 * math.pi * (f + k / 3)) * S * 0.015 if frame >= 0 else 0
                d.ellipse((x - S * 0.035, S * (0.81 + fall), x + S * 0.035, S * (0.88 + fall)), fill=(240, 248, 255))
        if cond in ("lightning", "lightning-rainy") and (frame < 0 or frame % ANIM_FRAMES in (0, 1, 4)):
            d.polygon([(S * 0.52, S * 0.6), (S * 0.4, S * 0.82), (S * 0.5, S * 0.82), (S * 0.44, S * 0.98),
                       (S * 0.64, S * 0.74), (S * 0.53, S * 0.74), (S * 0.6, S * 0.6)], fill=(255, 220, 60))
        if cond == "fog":
            for k in range(3):
                y = S * (0.78 + k * 0.07)
                d.line([(S * 0.16 + k * S * 0.05, y), (S * 0.86 - k * S * 0.03, y)], fill=(200, 206, 216),
                       width=int(S * 0.03))
    if cond in ("windy", "windy-variant"):
        for k, (y, l) in enumerate(((0.36, 0.6), (0.5, 0.75), (0.64, 0.5))):
            dx = math.sin(2 * math.pi * (f + k * 0.3)) * S * 0.05 if frame >= 0 else 0
            d.line([(S * 0.14 + dx, S * y), (S * (0.14 + l) + dx, S * y)], fill=(200, 230, 255), width=int(S * 0.035))
    return img.resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------- moon phase
PHASES = ["New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous",
          "Last quarter", "Waning crescent"]


def moon_phase(now: datetime) -> tuple[str, float]:
    """(name, age 0..1) from a known new moon (6 Jan 2000 18:14 UTC) and the synodic month."""
    ref = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
    t = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    age = ((t - ref).total_seconds() / 86400 / 29.530588853) % 1
    return PHASES[int(age * 8 + 0.5) % 8], age


@lru_cache(maxsize=8)
def moon_icon(age_8: int, size: int) -> Image.Image:
    """A lit moon disc for phase age_8 / 8 (0 new, 4 full)."""
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((2, 2, S - 2, S - 2), fill=(70, 70, 84))
    age = age_8 / 8
    lit = Image.new("L", (S, S), 0)
    ld = ImageDraw.Draw(lit)
    k = math.cos(age * 2 * math.pi)                 # 1 new .. -1 full
    if age_8 % 8 != 0:
        if age < 0.5:      # waxing: right side lit
            ld.pieslice((2, 2, S - 2, S - 2), -90, 90, fill=255)
        else:
            ld.pieslice((2, 2, S - 2, S - 2), 90, 270, fill=255)
        w = abs(k) * (S - 4) / 2
        box = (S / 2 - w, 2, S / 2 + w, S - 2)
        ld.ellipse(box, fill=0 if k > 0 else 255)
    img.paste((236, 232, 214), (0, 0), lit)
    return img.resize((size, size), Image.LANCZOS)


# ---------------------------------------------------------------- blocks
def _compass(deg) -> str:
    if deg is None:
        return ""
    return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW",
            "NNW"][int((float(deg) % 360) / 22.5 + 0.5) % 16]


def _n(v, fmt="%.0f"):
    return fmt % v if isinstance(v, (int, float)) else "–"


COND_NAMES = {"partlycloudy": "Partly cloudy", "clear-night": "Clear", "lightning-rainy": "Thunderstorms",
              "snowy-rainy": "Sleet", "windy-variant": "Windy", "exceptional": "Exceptional"}


def weather_block(p: Painter, wx: dict | None, now: datetime, x, y, w, h, icon=True) -> None:
    if not wx:
        p.text((x + w / 2, y + h / 2), "No weather", 26, DIM, anchor="mm")
        return
    night = bool(wx.get("night"))
    if icon:
        pic = weather_icon(wx.get("cond", ""), 150, night)
        p.img.paste(pic, (x, y + 4), pic)
    unit = wx.get("unit", "°C").replace(" ", "")
    p.text((x + w, y + 2), _n(wx.get("temp")) + unit, 76, LIME, bold=True, anchor="ra")
    hi, lo = wx.get("hi"), wx.get("lo")
    p.text((x + w, y + 96), ("Hi: %s°  Lo: %s°" % (_n(hi), _n(lo))) if hi is not None else "", 22, TEXT,
           anchor="ra")
    p.text((x + w, y + 124), "Feels like: %s°" % _n(wx.get("feels")), 22, TEXT, anchor="ra")
    cond = COND_NAMES.get(wx.get("cond", ""), str(wx.get("cond", "")).replace("-", " ").capitalize())
    p.text((x + w, y + 152), cond, 24, RAINBOW[0], bold=True, anchor="ra", width=w - 160)
    p.text((x + 2, y + 170), wx.get("place", ""), 20, LIME, anchor="la", width=160)
    lines = [
        ("Humidity", "%s%%" % _n(wx.get("humidity"))),
        ("Pressure", "%s %s" % (_n(wx.get("pressure")), wx.get("pressure_unit", "hPa"))),
        ("Wind", "%s %s  %s" % (_n(wx.get("wind")), wx.get("wind_unit", "km/h"), _compass(wx.get("bearing")))),
        ("Precip", "%s%%" % _n(wx.get("precip"))) if wx.get("precip") is not None
        else ("Clouds", "%s%%" % _n(wx.get("clouds"))),
        ("Visibility", "%s %s" % (_n(wx.get("visibility"), "%.1f"), wx.get("visibility_unit", "km"))),
        ("Sunrise", wx.get("sunrise") or "–"),
        ("Sunset", wx.get("sunset") or "–"),
    ]
    ly = y + 200
    step = (h - 200 - 30) / len(lines)
    for i, (k, v) in enumerate(lines):
        p.text((x + 2, ly + i * step), "%s: %s" % (k, v), 21, RAINBOW[(i + 1) % len(RAINBOW)], width=w - 90)
    name, age = moon_phase(now)
    mi = moon_icon(int(age * 8 + 0.5) % 8, 64)
    p.img.paste(mi, (x + w - 70, y + h - 70), mi)
    p.text((x + 2, y + h - 22), "Moon: " + name, 21, (90, 212, 232), width=w)


def big_date(p: Painter, now: datetime, cx, y) -> None:
    p.text((cx, y), now.strftime("%A"), 26, GREY, anchor="ma")
    p.text((cx, y + 30), now.strftime("%H:%M"), 64, TEXT, bold=True, anchor="ma")
    p.text((cx, y + 104), now.strftime("%d %B %Y").lstrip("0"), 24, GREY, anchor="ma")


def net_graph(p: Painter, hist: list, x, y, w, h) -> float:
    """Download (green, filled) and upload (amber) over the last minutes. Returns the peak in kB/s."""
    p.d.rectangle((x, y, x + w, y + h), fill=(14, 22, 16), outline=(46, 70, 50))
    for k in range(1, 4):
        gy = y + h * k / 4
        p.d.line((x + 1, gy, x + w - 1, gy), fill=(30, 46, 34))
    for k in range(1, 8):
        gx = x + w * k / 8
        p.d.line((gx, y + 1, gx, y + h - 1), fill=(30, 46, 34))
    vals = [(d or 0, u or 0) for d, u in hist if d is not None or u is not None]
    peak = max([max(d, u) for d, u in vals] or [0])
    if len(vals) >= 2 and peak > 0:
        top = peak * 1.1
        n = len(vals)

        def pt(i, v):
            return x + 1 + (w - 2) * i / (n - 1), y + h - 1 - (h - 4) * v / top
        down = [pt(i, d) for i, (d, _) in enumerate(vals)]
        p.d.polygon(down + [(x + w - 1, y + h - 1), (x + 1, y + h - 1)], fill=(40, 96, 52))
        p.d.line(down, fill=DOWN_C, width=2)
        p.d.line([pt(i, u) for i, (_, u) in enumerate(vals)], fill=UP_C, width=2)
    return peak


def net_meter(p: Painter, pc: dict | None, hist: list, x, y, w, h) -> None:
    """Network: current speeds, the peak, and a graph of the last minutes."""
    p.text((x, y), "Network", 30, TEXT, bold=True)
    if not pc:
        p.text((x, y + 44), "PC is off", 24, DIM)
        return
    p.text((x, y + 48), "↓ " + fmt_rate(pc.get("down")), 30, DOWN_C, bold=True)
    p.text((x + w, y + 48), "↑ " + fmt_rate(pc.get("up")), 30, UP_C, bold=True, anchor="ra")
    gy = y + 100
    peak = net_graph(p, hist, x, gy, w, h - (gy - y) - 34)
    p.text((x, y + h - 24), "Peak " + fmt_rate(peak), 20, LIME)
    p.text((x + w, y + h - 24), "last %d min" % max(1, round(len(hist) * 5 / 60)), 18, GREY, anchor="ra")


def pc_summary(p: Painter, pc: dict | None, name: str, x, y, w, h) -> None:
    """CPU, RAM and the disks, one colour per line."""
    p.text((x, y), name, 30, TEXT, bold=True)
    if not pc:
        p.text((x, y + 44), "is off", 24, DIM)
        return
    ry = y + 50
    for i, (label, val, extra) in enumerate((
            ("CPU", pc.get("cpu"), ("  %s MHz" % _n(pc.get("freq"))) if pc.get("freq") else ""),
            ("RAM", pc.get("ram"), ("  %.1f / %.0f GB" % (pc["ram_used"], pc["ram_total"]))
             if pc.get("ram_used") is not None and pc.get("ram_total") else ""))):
        col = RAINBOW[i]
        p.text((x, ry), label + extra, 22, col, width=w - 80)
        p.text((x + w, ry), "%s%%" % _n(val), 22, level(val), bold=True, anchor="ra")
        p.bar(x, ry + 30, w, 8, (val or 0) / 100, level(val), track=TRACK)
        ry += 50
    dy = ry + 8
    disks = [dk for dk in pc.get("disks") or [] if dk.get("used") is not None]
    rows = max(1, int((y + h - dy) // 46))
    for i, dk in enumerate(disks[:rows]):
        col = RAINBOW[(i + 3) % len(RAINBOW)]
        yy = dy + i * 46
        label = ("%s %s" % (dk.get("mount", ""), dk.get("label", ""))).strip()
        p.text((x, yy), label, 20, col, width=w * 0.5)
        p.text((x + w, yy), "%s GB free · %s%%" % (_n(dk.get("free")), _n(dk.get("used"))), 20, col, anchor="ra")
        p.bar(x, yy + 27, w, 6, (dk.get("used") or 0) / 100, col, track=TRACK)


# ---------------------------------------------------------------- PC page
def _gb(v) -> str:
    if not isinstance(v, (int, float)):
        return "–"
    return "%.2f TB" % (v / 1024) if v >= 1024 else "%.1f GB" % v


def _mem(mb) -> str:
    return "%.2f GB" % (mb / 1024) if (mb or 0) >= 1024 else "%d MB" % (mb or 0)


def _uptime(iso) -> str:
    try:
        boot = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    secs = (datetime.now(timezone.utc) - boot).total_seconds()
    d, h, m = int(secs // 86400), int(secs % 86400 // 3600), int(secs % 3600 // 60)
    return ("Up %dd %dh" % (d, h)) if d else ("Up %dh %02dm" % (h, m))


def cpu_graph(p: Painter, hist: list, x, y, w, h) -> None:
    """Each core as a thin rainbow line, total CPU as a filled white-edged area."""
    p.d.rectangle((x, y, x + w, y + h), fill=(14, 16, 22), outline=(52, 58, 70))
    for k in range(1, 4):
        p.d.line((x + 1, y + h * k / 4, x + w - 1, y + h * k / 4), fill=(30, 34, 44))
    for k in range(1, 10):
        p.d.line((x + w * k / 10, y + 1, x + w * k / 10, y + h - 1), fill=(30, 34, 44))
    vals = [(c, cores) for c, cores in hist if c is not None]
    n = len(vals)
    if n < 2:
        return

    def pt(i, v):
        return x + 1 + (w - 2) * i / (n - 1), y + h - 2 - (h - 4) * max(0, min(100, v or 0)) / 100
    ncores = max(len(cr) for _, cr in vals)
    for k in range(ncores):
        p.d.line([pt(i, cr[k] if k < len(cr) else 0) for i, (_, cr) in enumerate(vals)],
                 fill=tuple(int(v * 0.75) for v in RAINBOW[k % len(RAINBOW)]), width=1)
    tot = [pt(i, c) for i, (c, _) in enumerate(vals)]
    p.d.line(tot, fill=(255, 255, 255), width=3)


def server_block(p: Painter, pc: dict, net: list, x, y, w, h) -> None:
    """Under a Linux host's cores: CPU temperature, load averages, network with its graph."""
    temp, load = pc.get("temp"), pc.get("load") or []
    if temp is not None:
        p.text((x, y), "Temperature", 22, TEXT, bold=True)
        p.text((x + w, y), "%.0f °C" % temp, 22, RED if temp >= 85 else AMBER if temp >= 75 else GREEN,
               bold=True, anchor="ra")
    if load:                                          # above the number of cores: work is waiting
        busy = load[0] / max(1, len(pc.get("cores") or []))
        p.text((x, y + 32), "Load 1 / 5 / 15 min", 22, TEXT, bold=True)
        p.text((x + w, y + 32), "  ".join("%.2f" % v for v in load), 22,
               RED if busy >= 2 else AMBER if busy >= 1 else GREEN, bold=True, anchor="ra")
    p.text((x, y + 68), "↓ " + fmt_rate(pc.get("down")), 22, GREEN)
    p.text((x + w, y + 68), "↑ " + fmt_rate(pc.get("up")), 22, AMBER, anchor="ra")
    net_graph(p, net, x, y + 100, w, h - 100)


def pc_page(p: Painter, data, name: str, w: int, h: int) -> None:
    pc = data.pc or {}
    # --- CPU and its cores
    (x, cw), y = grid_in(0), 20                    # one grid column each (panel.grid)
    cpu = pc.get("cpu")
    p.text((x, y), "CPU Usage", 34, TEXT, bold=True)
    p.text((x + cw, y - 2), _n(cpu) + "%", 40, level(cpu), bold=True, anchor="ra")
    sub = " · ".join(v for v in (name, ("Clock: %s MHz" % _n(pc.get("freq"))) if pc.get("freq") else "",
                                 _uptime(pc.get("boot"))) if v)
    p.text((x, y + 46), sub, 20, RAINBOW[0], width=cw)
    cores = pc.get("cores") or []
    per_col = (len(cores) + 1) // 2 or 1
    top = y + 84
    rh = min(44, (h - top - 10) / per_col)
    for i, c in enumerate(cores):
        bw = (cw - 24) // 2                       # two columns of cores, shorter bars
        cx = x + (i // per_col) * (bw + 24)
        cy = top + (i % per_col) * rh
        col = RAINBOW[i % len(RAINBOW)]
        p.text((cx, cy), "Core %d" % (i + 1), 19, col)
        p.text((cx + bw, cy), "%d%%" % round(c or 0), 19, col, anchor="ra")
        p.bar(cx, cy + 25, bw, 8, (c or 0) / 100, col, track=TRACK)
    cy = int(top + per_col * rh) + 10
    if (pc.get("temp") is not None or pc.get("load")) and h - cy > 200:     # a server with few cores: room left
        server_block(p, pc, data.net, x, cy, cw, h - 20 - cy)
    # --- memory and the CPU graph
    x, mw = grid_in(1)
    ram_used, ram_total = pc.get("ram_used"), pc.get("ram_total")
    p.text((x, y), "Memory", 30, TEXT, bold=True)
    for k, head in enumerate(("Used", "Free", "Total")):
        p.text((x + mw - 280 + k * 120, y + 50), head, 20, GREY, bold=True, anchor="ma")
    free = (ram_total - ram_used) if ram_used is not None and ram_total else None
    p.text((x, y + 82), "RAM", 22, RAINBOW[5], bold=True)
    for k, v in enumerate((ram_used, free, ram_total)):
        p.text((x + mw - 280 + k * 120, y + 82), _gb(v), 22, RAINBOW[5], anchor="ma")
    p.bar(x, y + 116, mw, 10, (pc.get("ram") or 0) / 100, level(pc.get("ram")), track=TRACK)
    p.text((x, y + 136), "Swap", 22, RAINBOW[1], bold=True)
    p.text((x + mw, y + 136), "%s%%" % _n(pc.get("swap")), 22, RAINBOW[1], anchor="ra")
    p.bar(x, y + 168, mw, 10, (pc.get("swap") or 0) / 100, RAINBOW[1], track=TRACK)
    p.text((x, y + 196), "CPU history" + ("  ·  %s processes" % _n(pc.get("procs")) if pc.get("procs") else ""),
           19, GREY)
    cpu_graph(p, data.cpu_hist, x, y + 226, mw, h - y - 226 - 20)
    # --- top processes
    x0, x1 = grid(2)
    x = x0 + 8
    p.d.rounded_rectangle((x, 20, x1 - 8, h - 20), 16, fill=(40, 42, 48))
    p.text(((x0 + x1) // 2, 30), "TOP PROCESSES", 26, TEXT, bold=True, anchor="ma")
    ty = 72
    for head, rows, fmt in (("By CPU usage", pc.get("top_cpu") or [], lambda r: "%.1f%%" % (r.get("cpu") or 0)),
                            ("By RAM usage", pc.get("top_ram") or [], lambda r: _mem(r.get("mem_mb")))):
        p.text((x + 22, ty), head, 21, LIME, bold=True)
        ty += 32
        for i, r in enumerate(rows[:5]):
            nm = str(r.get("name", "?")).removesuffix(".exe")
            p.text((x + 22, ty), fmt(r), 20, RAINBOW[(i + 1) % len(RAINBOW)])
            p.text((x + 120, ty), nm, 20, TEXT, width=x1 - 8 - 22 - x - 120)
            ty += 28
        ty += 12
    # --- drives
    x, dw = grid_in(3)
    disks = pc.get("disks") or []
    used = [dk for dk in disks if isinstance(dk.get("total"), (int, float)) and isinstance(dk.get("free"), (int, float))]
    tot = sum(dk["total"] for dk in used)
    p.text((x, y), "Drives", 30, TEXT, bold=True)
    if tot:
        p.text((x + dw, y), "%.0f%%" % (100 * (1 - sum(dk["free"] for dk in used) / tot)), 30, TEXT, bold=True,
               anchor="ra")
    rh = (h - 70 - 10) / max(1, len(disks))
    for i, dk in enumerate(disks):
        dy = 66 + i * rh
        col = RAINBOW[(i + 3) % len(RAINBOW)]
        p.text((x, dy), ("%s %s" % (dk.get("mount", ""), dk.get("label", ""))).strip(), 21, col, bold=True,
               width=dw - 70)
        p.text((x + dw, dy), "%s%%" % _n(dk.get("used")), 21, level(dk.get("used")), bold=True, anchor="ra")
        p.text((x, dy + 28), "Free %s  ·  Total %s" % (_gb(dk.get("free")), _gb(dk.get("total"))), 18, GREY,
               width=dw)
        p.bar(x, dy + 54, dw, 8, (dk.get("used") or 0) / 100, col, track=TRACK)


# ---------------------------------------------------------------- home lab (lcd_notifier's summary)

LAB = {"ok": (GREEN, (16, 26, 20)), "warn": (AMBER, (60, 44, 18)), "down": (RED, (66, 24, 34)),
       "unknown": (DIM, (22, 28, 36))}
SEP = (28, 34, 42)


def ring(p: Painter, cx, cy, r, frac, colour, width=22) -> None:
    """A 270-degree gauge, open at the bottom."""
    if p.meters is not None:
        p.meters.append(("ring", cx, cy, r, frac, colour, width))
    box = (cx - r, cy - r, cx + r, cy + r)
    p.d.arc(box, 135, 405, fill=TRACK, width=width)
    if frac and frac > 0:
        p.d.arc(box, 135, 135 + 270 * min(1.0, frac), fill=colour, width=width)


def animated(fn):
    """The bars and rings fn draws are listed in img.info["meters"] = (fn's name, [...]): when that page
    or tile comes on screen the agent makes them grow and shine once (meters.py)."""
    import functools

    @functools.wraps(fn)
    def wrap(p: Painter, *a, **k):
        p.meters = []
        try:
            return fn(p, *a, **k)
        finally:
            m, p.meters = p.meters, None
            if m:
                p.img.info["meters"] = (fn.__name__, m)
    return wrap


@animated
def homelab_page(p: Painter, lab: dict, now: datetime, w: int, h: int) -> None:
    """Status ring | the systems tiles (2 x 5) | the backups lines: display3's systems + backups pages."""
    systems = lab.get("systems") or []
    bad = [s for s in systems if s.get("level") not in ("ok", "unknown")]
    worst = "down" if any(s.get("level") == "down" for s in bad) else "warn" if bad else "ok"
    accent = LAB[worst][0]
    ok = sum(1 for s in systems if s.get("level") == "ok")
    rc = sum(grid(0)) // 2                         # ring | tiles (2 grid columns) | backups (panel.grid)
    ring(p, rc, 200, 140, ok / len(systems) if systems else 0, accent)
    p.text((rc, 185), f"{ok}/{len(systems)}", 64, TEXT, bold=True, anchor="mm")
    p.text((rc, 240), "systems OK", 24, GREY, anchor="mm")
    probs = lab.get("problems") or []
    if probs:
        p.text((rc, 380), f"{len(probs)} problem" + ("s" if len(probs) > 1 else ""), 28, accent, bold=True,
               anchor="mm")
        p.text((rc, 418), probs[0], 20, GREY, anchor="mm", width=360)
    else:
        p.text((rc, 395), "All systems OK", 28, accent, bold=True, anchor="mm")
    p.d.line((grid_gap(0), 30, grid_gap(0), h - 30), fill=SEP, width=1)
    tx, tww = grid_in(1, 2)
    p.text((tx, 30), "HOME LAB", 20, GREY, bold=True)
    tw, th = (tww - 4 * 14) // 5, 150
    for i, s in enumerate(systems[:10]):
        x, y = tx + (i % 5) * (tw + 14), 70 + (i // 5) * (th + 16)
        lv = s.get("level") if s.get("level") in LAB else "unknown"
        c, tint = LAB[lv]
        p.d.rounded_rectangle((x, y, x + tw, y + th), 16, fill=tint)
        p.d.rounded_rectangle((x, y, x + 8, y + th), 4, fill=c)
        p.text((x + 22, y + 40), s.get("name", ""), 28, TEXT, bold=True, width=tw - 32)
        p.text((x + 22, y + 100), s.get("text", ""), 24, c, bold=lv != "ok", width=tw - 32)
    p.d.line((grid_gap(2), 30, grid_gap(2), h - 30), fill=SEP, width=1)
    bx, bw = grid_in(3)
    p.text((bx, 30), "BACKUPS", 20, GREY, bold=True)
    if lab.get("time"):
        p.text((bx + bw, 30), "at " + datetime.fromtimestamp(lab["time"]).strftime("%H:%M"), 18, DIM, anchor="ra")
    for i, b in enumerate((lab.get("backups") or [])[:6]):
        y = 74 + i * 60
        c = LAB.get(b.get("level"), LAB["unknown"])[0]
        p.d.ellipse((bx, y + 9, bx + 14, y + 23), fill=c)
        p.text((bx + 32, y), b.get("text", ""), 26, TEXT if b.get("level") != "unknown" else GREY,
               bold=b.get("level") != "unknown", width=bw - 32)


# ---------------------------------------------------------------- NAS and backups (lcd_notifier's summary)

POOL_COLOURS = [ACCENT, (186, 104, 200), (255, 167, 38), (77, 208, 225), (240, 98, 146), (156, 204, 101)]


def gb_text(gb) -> str:
    if gb is None:
        return "--"
    return f"{gb / 1000:.1f} TB" if gb >= 1000 else f"{gb:.0f} GB"


def temp_colour(t) -> tuple:
    return DIM if t is None else GREEN if t < 40 else AMBER if t < 50 else RED


def used_colour(pct, warn=80, alarm=90) -> tuple:
    return DIM if pct is None else RED if pct >= alarm else AMBER if pct >= warn else GREEN


def _pool_row(p: Painter, pl: dict, x, y, w, big=True) -> int:
    """Name, % used bar, free / total. Returns the row height."""
    fs = 26 if big else 22
    if not pl.get("ok", True):
        p.text((x, y), pl.get("name", ""), fs, RED, bold=True)
        p.text((x + w, y), pl.get("status", "") or "problem", fs - 2, RED, anchor="ra")
        return 70 if big else 54
    pct = pl.get("pct")
    c = used_colour(pct)
    p.text((x, y), pl.get("name", ""), fs, TEXT, bold=True, width=w // 2)
    p.text((x + w, y), ("--" if pct is None else f"{pct}%") + f"  ·  {gb_text(pl.get('free'))} free", fs - 4, GREY,
           anchor="ra")
    p.bar(x, y + (38 if big else 32), w, 12 if big else 10, (pct or 0) / 100, c)
    return 76 if big else 58


def _share_rows(p: Painter, shares: list, pools: list, x, y, w, n, pitch=46, fs=22) -> None:
    names = sorted({s.get("pool", "") for s in shares})
    for i, sh in enumerate(shares[:n]):
        ry = y + i * pitch
        c = POOL_COLOURS[names.index(sh.get("pool", "")) % len(POOL_COLOURS)]
        p.text((x, ry), sh.get("name", ""), fs, TEXT, width=w * 0.42)
        bx, bw = x + int(w * 0.44), int(w * 0.32)
        p.bar(bx, ry + fs // 2 - 3, bw, 8, (sh.get("pct") or 0) / 100, c)
        p.text((x + w, ry), gb_text(sh.get("used")), fs, c, anchor="ra")


def _jobs_line(lab: dict) -> tuple[str, str, tuple]:
    """'15/15 jobs OK', 'last 13 Dec 21:03', colour."""
    jobs = lab.get("jobs") or []
    bad = [j for j in jobs if j.get("failed")]
    last = max((j["last"] for j in jobs if j.get("last")), default=None)
    when = datetime.fromtimestamp(last).strftime("%d %b %H:%M") if last else "--"
    head = f"{len(bad)} job{'s' if len(bad) > 1 else ''} failed" if bad else f"{len(jobs)}/{len(jobs)} jobs OK"
    return head, f"last run {when}", RED if bad else GREEN


def _count(n) -> str:
    if n is None:
        return "--"
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else f"{n:.0f}"


@animated
def nas_page(p: Painter, lab: dict, w: int, h: int) -> None:
    """Pools | shares (2 columns) | disk temperatures."""
    pools, shares, disks = lab.get("pools") or [], lab.get("shares") or [], lab.get("disks") or []
    (px, pw), (sx, sw), (dx, dw) = grid_in(0), grid_in(1, 2), grid_in(3)   # panel.grid
    p.text((px, 30), "NAS POOLS", 20, GREY, bold=True)
    y = 80
    for pl in pools[:6]:                           # 5 or 6 pools: the compact rows
        y += _pool_row(p, pl, px, y, pw, big=len(pools) <= 4)
    p.d.line((grid_gap(0), 30, grid_gap(0), h - 30), fill=SEP, width=1)
    p.text((sx, 30), "SHARES  used", 20, GREY, bold=True)
    per, cw = 8, (sw - 40) // 2
    for c in range(2):
        _share_rows(p, shares[c * per:(c + 1) * per], pools, sx + c * (cw + 40), 76, cw, per)
    p.d.line((grid_gap(2), 30, grid_gap(2), h - 30), fill=SEP, width=1)
    p.text((dx, 30), "DISKS", 20, GREY, bold=True)
    if disks:
        hot = max(d["temp"] for d in disks)
        p.text((dx + dw, 30), f"max {hot}°C", 20, temp_colour(hot), bold=True, anchor="ra")
    rows = 8
    for i, d in enumerate(disks[:rows * 2]):
        x, y = dx + (i // rows) * 200, 76 + (i % rows) * 46
        p.text((x, y), d.get("name", ""), 22, GREY)
        p.text((x + 140, y), f"{d.get('temp')}°", 22, temp_colour(d.get("temp")), bold=True, anchor="ra")


@animated
def backups_page(p: Painter, lab: dict, w: int, h: int) -> None:
    """Jobs ring | the jobs (3 columns) | backup disks."""
    jobs, disks = lab.get("jobs") or [], lab.get("bkdisks") or []
    head, when, c = _jobs_line(lab)
    ok = sum(1 for j in jobs if not j.get("failed"))
    rc = sum(grid(0)) // 2                         # ring | jobs (2 grid columns) | disks (panel.grid)
    ring(p, rc, 200, 140, ok / len(jobs) if jobs else 0, c)
    p.text((rc, 185), f"{ok}/{len(jobs)}", 64, TEXT, bold=True, anchor="mm")
    p.text((rc, 240), "jobs OK", 24, GREY, anchor="mm")
    p.text((rc, 380), when.replace("last run ", "Last run "), 24, TEXT, bold=True, anchor="mm")
    tot = sum(j.get("gb") or 0 for j in jobs)
    files = sum(j.get("files") or 0 for j in jobs)
    p.text((rc, 418), f"{_count(files)} files  ·  {tot:.1f} GB copied", 20, GREY, anchor="mm")
    p.d.line((grid_gap(0), 30, grid_gap(0), h - 30), fill=SEP, width=1)
    jx, jw = grid_in(1, 2)
    p.text((jx, 30), "BACKUP JOBS  files · copied", 20, GREY, bold=True)
    per, cw = 7, (jw + 24) // 3                    # 3 columns of jobs
    for i, j in enumerate(jobs[:per * 3]):
        x, y = jx + (i // per) * cw, 76 + (i % per) * 52
        jc = RED if j.get("failed") else GREEN
        p.d.ellipse((x, y + 8, x + 14, y + 22), fill=jc)
        p.text((x + 26, y), j.get("name", ""), 24, RED if j.get("failed") else TEXT, bold=True, width=cw - 160)
        p.text((x + cw - 100, y + 2), _count(j.get("files")), 20, GREY, anchor="ra")
        p.text((x + cw - 24, y + 2), f"{j.get('gb') or 0:.1f} G", 20, TEXT, anchor="ra")
    p.d.line((grid_gap(2), 30, grid_gap(2), h - 30), fill=SEP, width=1)
    dx, dw = grid_in(3)
    p.text((dx, 30), "BACKUP DISKS  used · free", 20, GREY, bold=True)
    for i, d in enumerate(disks[:7]):
        y = 74 + i * 52
        u = d.get("used")
        p.text((dx, y), d.get("name", ""), 22, TEXT, bold=True, width=150)
        p.text((dx + dw, y), ("--" if u is None else f"{u}%") + f" · {gb_text(d.get('free'))}", 20, GREY, anchor="ra")
        p.bar(dx, y + 32, dw, 8, (u or 0) / 100, used_colour(u, 85, 95))


def _tile_weather_text(p: Painter, wx: dict, w: int, h: int, size: int) -> None:
    """The music column's weather card text, the icon (size) being on the left."""
    cond = wx.get("cond", "")
    tx = 18 + size + 20
    wide = w >= 600                                 # room for a second column: the details
    tw = w - (300 if wide else 20) - tx
    unit = wx.get("unit", "°C").replace(" ", "")
    p.text((tx, 20), wx.get("place", ""), 22, ACCENT, bold=True, width=tw)
    p.text((tx, 50), _n(wx.get("temp"), "%.1f") + unit, 60, LIME, bold=True, width=tw)
    p.text((tx, 126), COND_NAMES.get(cond, str(cond).replace("-", " ").capitalize()), 24, TEXT, width=tw)
    hi, lo = wx.get("hi"), wx.get("lo")
    if hi is not None:
        p.text((tx, 162), f"Hi {_n(hi)}°  Lo {_n(lo)}°", 22, TEXT, width=tw)
    bits = []
    if wx.get("humidity") is not None:
        bits.append(f"{_n(wx['humidity'])}%")
    if wx.get("wind") is not None:
        bits.append(f"{_n(wx['wind'])} {wx.get('wind_unit', 'km/h')}")
    p.text((tx, 196), "  ·  ".join(bits), 22, TEXT, width=tw)
    if not wide:
        return
    rows = [("Feels like", _n(wx.get("feels")) + "°" if wx.get("feels") is not None else None),
            ("Precip", _n(wx.get("precip")) + "%" if wx.get("precip") is not None else None),
            ("Pressure", f"{_n(wx.get('pressure'))} {wx.get('pressure_unit', 'hPa')}"
             if wx.get("pressure") is not None else None),
            ("Visibility", f"{_n(wx.get('visibility'))} {wx.get('visibility_unit', 'km')}"
             if wx.get("visibility") is not None else None),
            ("Sunrise", wx.get("sunrise")), ("Sunset", wx.get("sunset"))]
    for i, (label, val) in enumerate([r for r in rows if r[1]]):
        p.text((w - 270, 24 + i * 38), label, 22, GREY)
        p.text((w - 24, 24 + i * 38), val, 22, TEXT, bold=True, anchor="ra")


def weather_brief(p: Painter, wx: dict, x, y, w) -> None:
    """The weather in short, beside the music page's clock: icon, temperature, sky, high / low and feels like."""
    cond = wx.get("cond", "")
    pic = weather_icon(cond, 104, bool(wx.get("night")))
    p.img.paste(pic, (x, y + 8), pic)
    tx = x + 124
    temp = _n(wx.get("temp")) + wx.get("unit", "°C").replace(" ", "")
    p.text((tx, y), temp, 52, LIME, bold=True)
    left = tx + int(p.d.textlength(temp, font=p.f.get(52, True))) + 16
    p.text((left, y + 24), wx.get("place", ""), 22, ACCENT, bold=True, width=max(40, x + w - left))
    p.text((tx, y + 66), COND_NAMES.get(cond, str(cond).replace("-", " ").capitalize()), 24, TEXT, width=w - 124)
    bits = [f"Hi {_n(wx['hi'])}°  Lo {_n(wx.get('lo'))}°"] if wx.get("hi") is not None else []
    if wx.get("feels") is not None:
        bits.append(f"Feels {_n(wx['feels'])}°")
    p.text((tx, y + 100), "  ·  ".join(bits), 22, GREY, width=w - 124)


def weather_scene(p: Painter, wx: dict, now: datetime, x, y, w, h, kind: str, outside, animate=True) -> None:
    """The weather on display3's photo for that weather, animated by the agent (see scenes.py):
    kind "idle" = the idle page's weather column, "tile" = the music column's weather card."""
    from . import scenes
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    pf = Painter(fg, p.f)
    if kind == "idle":
        weather_block(pf, wx, now, 20, 4, w - 40, h - 8, icon=False)
        icon = (20, 8, 150)
    else:
        size = min(150, h - 60)
        _tile_weather_text(pf, wx, w, h, size)
        icon = (18, (h - size) // 2, size)
    if outside is None:                            # a background photo: the corners show the page under the card
        outside = p.img.crop((x, y, x + w, y + h))
    spec = scenes.Spec(wx.get("cond", ""), bool(wx.get("night")), x, y, w, h, fg, icon, 18, outside)
    p.img.paste(scenes.frames(spec, only=0)[0], (x, y))
    if animate:
        p.img.info["scene"] = spec


AGENDA = (180, 140, 255)          # accent of the agenda card
AGENDA_CARD = (30, 26, 46)


def agenda_left(lab: dict | None, now: datetime) -> list[dict]:
    """The events of lcd_notifier's summary that are not over yet."""
    t = now.timestamp()
    out = []
    for e in (lab or {}).get("agenda") or []:
        try:
            if max(float(e["end"]), float(e["start"]) + 1) > t:
                out.append(e)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _day_name(start: datetime, now: datetime) -> str:
    n = (start.date() - now.date()).days
    return "Today" if n <= 0 else "Tomorrow" if n == 1 else f"{start:%a} {start.day} {start:%b}"


def agenda_card(p: Painter, events: list, now: datetime, x, y, w, h) -> None:
    """The coming events in a card like the weather's: date (once per day), time, title on up to 2 lines."""
    from .panel import alert_icon, wrap
    p = Painter(p.img, p.f.narrow)                      # Barlow Condensed: more text per line
    p.d.rounded_rectangle((x, y, x + w, y + h), 18, fill=AGENDA_CARD, outline=AGENDA, width=2)
    alert_icon(p, "calendar", "info", x + 34, y + 30, 32, bg=AGENDA_CARD, color="#%02x%02x%02x" % AGENDA)
    p.text((x + 60, y + 18), "AGENDA", 22, AGENDA, bold=True)
    rows = []
    for e in events[:10]:                               # more never fit
        start = datetime.fromtimestamp(float(e["start"]))
        when = "all day" if e.get("all_day") else "now" if start <= now else start.strftime("%H:%M")
        rows.append((_day_name(start, now), when, str(e.get("title") or "")))
    wide = lambda i, bold: max(int(p.d.textlength(r[i], font=p.f.get(20, bold))) for r in rows)
    x0 = x + 18                                         # date, time, title: columns as wide as their texts
    x1 = x0 + wide(0, True) + 14
    x2 = x1 + wide(1, False) + 14
    tw = x + w - 16 - x2
    ry, bottom, last = y + 58, y + h - 10, None
    for day, when, title in rows:
        lines = wrap(p, title, 22, tw, 2)
        rh = 28 * max(1, len(lines)) + 12
        if ry + rh > bottom:
            break
        if day != last:
            if last is not None:
                p.d.line((x0, ry - 5, x + w - 18, ry - 5), fill=(62, 54, 88), width=1)
            p.text((x0, ry + 1), day, 20, AGENDA if day in ("Today", "Tomorrow") else TEXT, bold=True)
            last = day
        p.text((x1, ry + 1), when, 20, GREY)
        for i, ln in enumerate(lines):
            p.text((x2, ry + 28 * i), ln, 22, TEXT, width=tw)
        ry += rh


@animated
def tile_nas(p: Painter, lab: dict, x, y, w, h) -> None:
    pools, disks = lab.get("pools") or [], lab.get("disks") or []
    p.text((x, y), "NAS POOLS", 20, GREY, bold=True)
    ry = y + 36
    for pl in pools[:3]:
        ry += _pool_row(p, pl, x, ry, w, big=False)
    if disks and ry + 30 <= y + h:
        t = [d["temp"] for d in disks]
        hot = max(t)
        p.text((x, ry + 4), f"{len(disks)} disks", 22, GREY)
        p.text((x + w, ry + 4), f"avg {sum(t) / len(t):.0f}°C  ·  max {hot}°C", 22, temp_colour(hot), anchor="ra")


@animated
def tile_shares(p: Painter, lab: dict, x, y, w, h) -> None:
    shares = sorted(lab.get("shares") or [], key=lambda s: -(s.get("used") or 0))
    p.text((x, y), "NAS SHARES  largest", 20, GREY, bold=True)
    _share_rows(p, shares, lab.get("pools") or [], x, y + 38, w, max(1, (h - 38) // 38), pitch=38, fs=21)


@animated
def tile_backups(p: Painter, lab: dict, x, y, w, h) -> None:
    head, when, c = _jobs_line(lab)
    p.text((x, y), "BACKUPS", 20, GREY, bold=True)
    if lab.get("jobs"):
        p.d.ellipse((x, y + 40, x + 14, y + 54), fill=c)
        p.text((x + 24, y + 32), head, 24, c, bold=True)
        p.text((x + w, y + 36), when, 20, GREY, anchor="ra")
    disks = sorted(lab.get("bkdisks") or [], key=lambda d: -(d.get("used") or 0))
    n = max(0, (y + h - (y + 76)) // 30)
    for i, d in enumerate(disks[:n]):
        ry = y + 76 + i * 30
        u = d.get("used")
        p.text((x, ry), d.get("name", ""), 20, TEXT, width=110)
        p.bar(x + 118, ry + 8, w - 118 - 150, 8, (u or 0) / 100, used_colour(u, 85, 95))
        p.text((x + w, ry), ("--" if u is None else f"{u}%") + f" · {gb_text(d.get('free'))}", 20, GREY, anchor="ra")


# ---------------------------------------------------------------- 3D printer

def _hm(sec) -> str:
    if sec is None:
        return "--"
    m = int(sec) // 60
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"


def print_block(p: Painter, pr: dict, now: datetime, x, y, w, h) -> None:
    """The printer while it prints: progress ring, file, time left / elapsed / end, layer and temperatures."""
    paused = pr.get("status") == "paused"
    c = AMBER if paused else ACCENT
    p.text((x + 10, y + 10), "3D PRINT" + (" · PAUSED" if paused else ""), 20, c, bold=True)
    pct = pr.get("progress")
    ring(p, x + 210, y + 220, 150, (pct or 0) / 100, c, 26)
    p.text((x + 210, y + 205), "--" if pct is None else f"{pct:.0f}%", 72, TEXT, bold=True, anchor="mm")
    p.text((x + 210, y + 270), "done", 24, GREY, anchor="mm")
    tx, tw = x + 450, w - 460
    p.text((tx, y + 100), pr.get("file") or "printing", 34, TEXT, bold=True, width=tw)
    left = pr.get("remaining")
    end = datetime.fromtimestamp(now.timestamp() + left).strftime("%H:%M") if left is not None else "--"
    for i, (lab, val, col) in enumerate((("Time left", _hm(left), c), ("Elapsed", _hm(pr.get("elapsed")), TEXT),
                                         ("Finishes", end, TEXT))):
        cx = tx + i * (tw // 3)
        p.text((cx, y + 180), lab, 22, GREY)
        p.text((cx, y + 216), val, 44, col, bold=True, width=tw // 3 - 10)
    p.bar(tx, y + 320, tw - 20, 14, (pct or 0) / 100, c)
    bits = []
    if pr.get("layer"):
        bits.append(f"Layer {pr['layer']}")
    for k, lab in (("nozzle", "nozzle"), ("bed", "bed")):
        if pr.get(k) is not None:
            bits.append(f"{lab} {pr[k]:.0f} °C")
    p.text((tx, y + 352), "  ·  ".join(bits), 22, DIM, width=tw)
