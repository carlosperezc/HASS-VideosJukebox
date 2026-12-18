"""Desktop-gadget style blocks for the info panel: analog clock, weather, month calendar, PC meter.

Shapes are drawn 3x larger and scaled down, so circles and hands come out smooth. Faces and icons
are cached, since the panel is redrawn every few seconds on a Pi 2.
"""
from __future__ import annotations

import calendar
import math
from datetime import datetime, timezone
from functools import lru_cache

from PIL import Image, ImageDraw

from .panel import DIM, GREY, TEXT, TRACK, Painter, fmt_rate, level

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


def analog_clock(img: Image.Image, now: datetime, cx: int, cy: int, size: int) -> None:
    face = _clock_face(size).copy()
    S = size * SS
    d = ImageDraw.Draw(face)
    c = S / 2

    def hand(angle, length, width, color):
        a = math.radians(angle)
        tail = length * 0.16
        d.line([(c - tail * math.sin(a), c + tail * math.cos(a)), (c + length * math.sin(a), c - length * math.cos(a))],
               fill=color, width=int(width))
        d.ellipse((c + length * math.sin(a) - width / 2, c - length * math.cos(a) - width / 2,
                   c + length * math.sin(a) + width / 2, c - length * math.cos(a) + width / 2), fill=color)

    hour = (now.hour % 12 + now.minute / 60) * 30
    minute = now.minute * 6
    shadow = (40, 0, 4)
    hand(hour, S * 0.26, S * 0.05, shadow)
    hand(minute, S * 0.38, S * 0.034, shadow)
    hand(hour, S * 0.26, S * 0.042, (248, 244, 240))
    hand(minute, S * 0.38, S * 0.028, (248, 244, 240))
    d.ellipse((c - S * 0.035, c - S * 0.035, c + S * 0.035, c + S * 0.035), fill=ORANGE)
    small = face.resize((size, size), Image.LANCZOS)
    img.paste(small, (int(cx - size / 2), int(cy - size / 2)), small)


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
    for yy in range(max(0, y0), min(d.im.size[1], y1 + 1)):
        t = (yy - y0) / max(1, y1 - y0)
        gd.line((0, yy, d.im.size[0], yy), fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    return grad, mask


def _sun(d, cx, cy, r):
    for k in range(12):
        a = math.radians(k * 30 + 15)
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


@lru_cache(maxsize=16)
def weather_icon(cond: str, size: int, night: bool = False) -> Image.Image:
    S = size * SS
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cond = cond or ""
    clear = cond in ("sunny", "clear-night", "windy", "windy-variant", "exceptional")
    partly = cond == "partlycloudy"
    if clear or partly:
        if night or cond == "clear-night":
            _moon(img, S * (0.5 if clear else 0.38), S * (0.5 if clear else 0.36), S * (0.34 if clear else 0.26))
        else:
            _sun(d, S * (0.5 if clear else 0.4), S * (0.5 if clear else 0.38), S * (0.28 if clear else 0.22))
    if not clear:
        dark = cond in ("rainy", "pouring", "lightning", "lightning-rainy", "hail", "snowy-rainy")
        top, bot = ((180, 186, 200), (96, 104, 124)) if dark else ((252, 252, 254), (180, 188, 204))
        grad, mask = _cloud(d, S * 0.08, S * (0.72 if cond not in ("cloudy", "fog") else 0.7), S * 0.84, top, bot)
        img.paste(grad, (0, 0), mask)
        if cond in ("rainy", "pouring", "lightning-rainy", "snowy-rainy"):
            n = 5 if cond == "pouring" else 3
            for k in range(n):
                x = S * (0.28 + k * 0.48 / max(1, n - 1))
                d.line([(x, S * 0.78), (x - S * 0.05, S * 0.94)], fill=(90, 170, 255), width=int(S * 0.035))
        if cond in ("snowy", "snowy-rainy", "hail"):
            for k in range(3):
                x = S * (0.32 + k * 0.2) + (S * 0.08 if cond == "snowy-rainy" else 0)
                d.ellipse((x - S * 0.035, S * 0.82, x + S * 0.035, S * 0.89), fill=(240, 248, 255))
        if cond in ("lightning", "lightning-rainy"):
            d.polygon([(S * 0.52, S * 0.6), (S * 0.4, S * 0.82), (S * 0.5, S * 0.82), (S * 0.44, S * 0.98),
                       (S * 0.64, S * 0.74), (S * 0.53, S * 0.74), (S * 0.6, S * 0.6)], fill=(255, 220, 60))
        if cond == "fog":
            for k in range(3):
                y = S * (0.78 + k * 0.07)
                d.line([(S * 0.16 + k * S * 0.05, y), (S * 0.86 - k * S * 0.03, y)], fill=(200, 206, 216),
                       width=int(S * 0.03))
    if cond in ("windy", "windy-variant"):
        for k, (y, l) in enumerate(((0.36, 0.6), (0.5, 0.75), (0.64, 0.5))):
            d.line([(S * 0.14, S * y), (S * (0.14 + l), S * y)], fill=(200, 230, 255), width=int(S * 0.035))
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


def weather_block(p: Painter, wx: dict | None, now: datetime, x, y, w, h) -> None:
    if not wx:
        p.text((x + w / 2, y + h / 2), "No weather", 26, DIM, anchor="mm")
        return
    night = bool(wx.get("night"))
    icon = weather_icon(wx.get("cond", ""), 150, night)
    p.img.paste(icon, (x, y + 4), icon)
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


def calendar_block(p: Painter, now: datetime, x, y, w, h) -> None:
    p.text((x + w / 2, y + 4), now.strftime("%B %Y"), 28, TEXT, bold=True, anchor="ma")
    cols = 7
    cw = w / cols
    letters = "SMTWTFS"
    tints = [(120, 200, 110), (150, 230, 110), (200, 190, 120), (130, 220, 140), (190, 190, 110),
             (255, 120, 60), (150, 220, 160)]
    hy = y + 48
    for i, ch in enumerate(letters):
        bx = x + i * cw
        p.d.rounded_rectangle((bx + 4, hy, bx + cw - 4, hy + 38), 4, fill=(86, 84, 80))
        p.text((bx + cw / 2, hy + 19), ch, 24, tints[i], bold=True, anchor="mm")
    weeks = calendar.Calendar(firstweekday=6).monthdatescalendar(now.year, now.month)
    top = hy + 50
    rh = min(46, (y + h - top) / max(5, len(weeks)))
    for r, week in enumerate(weeks):
        for c, day in enumerate(week):
            cx, cy = x + c * cw + cw / 2, top + r * rh + rh / 2
            if day == now.date():
                p.d.rounded_rectangle((cx - cw / 2 + 6, cy - rh / 2 + 2, cx + cw / 2 - 6, cy + rh / 2 - 2), 4,
                                      fill=ORANGE)
                p.text((cx, cy), str(day.day), 25, (255, 255, 255), bold=True, anchor="mm")
            elif day.month != now.month:
                p.text((cx, cy), str(day.day), 21, (88, 96, 108), anchor="mm")
            else:
                p.text((cx, cy), str(day.day), 25, (190, 214, 255) if c in (0, 6) else TEXT, anchor="mm")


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


def pc_meter(p: Painter, pc: dict | None, hist: list, name: str, x, y, w, h) -> None:
    p.text((x, y), name, 30, TEXT, bold=True)
    if not pc:
        p.text((x, y + 44), "is off", 24, DIM)
        return
    ry = y + 48
    for i, (label, val, extra) in enumerate((
            ("CPU", pc.get("cpu"), ""),
            ("RAM", pc.get("ram"), ("  %.1f / %.0f GB" % (pc["ram_used"], pc["ram_total"]))
             if pc.get("ram_used") is not None and pc.get("ram_total") else ""))):
        col = RAINBOW[i]
        p.text((x, ry), "%s: %s%%%s" % (label, _n(val), extra), 22, col, width=w - 10)
        p.bar(x, ry + 30, w, 8, (val or 0) / 100, level(val), track=TRACK)
        ry += 48
    peak = net_graph(p, hist, x, ry + 40, w, 96)
    p.text((x, ry + 4), "↓ " + fmt_rate(pc.get("down")), 22, DOWN_C)
    p.text((x + w * 0.42, ry + 4), "↑ " + fmt_rate(pc.get("up")), 22, UP_C)
    p.text((x + w, ry + 6), "Peak " + fmt_rate(peak), 18, GREY, anchor="ra")
    dy = ry + 148
    disks = [dk for dk in pc.get("disks") or [] if dk.get("used") is not None]
    rows = max(1, int((y + h - dy) // 27))
    for i, dk in enumerate(disks[:rows]):
        col = RAINBOW[(i + 3) % len(RAINBOW)]
        label = ("%s %s" % (dk.get("mount", ""), dk.get("label", ""))).strip()
        p.text((x, dy + i * 27), label, 20, col, width=w * 0.55)
        free = dk.get("free")
        p.text((x + w, dy + i * 27), ("%s GB free · %s%%" % (_n(free), _n(dk.get("used")))), 20, col, anchor="ra")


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


def pc_page(p: Painter, data, name: str, w: int, h: int) -> None:
    pc = data.pc or {}
    # --- CPU and its cores
    x, y = 30, 20
    cpu = pc.get("cpu")
    p.text((x, y), "CPU Usage", 34, TEXT, bold=True)
    p.text((x + 520, y - 2), _n(cpu) + "%", 40, level(cpu), bold=True, anchor="ra")
    sub = " · ".join(v for v in (name, ("Clock: %s MHz" % _n(pc.get("freq"))) if pc.get("freq") else "",
                                 _uptime(pc.get("boot"))) if v)
    p.text((x, y + 46), sub, 20, RAINBOW[0], width=520)
    cores = pc.get("cores") or []
    per_col = (len(cores) + 1) // 2 or 1
    top = y + 84
    rh = min(44, (h - top - 10) / per_col)
    for i, c in enumerate(cores):
        cx = x + (i // per_col) * 270
        cy = top + (i % per_col) * rh
        col = RAINBOW[i % len(RAINBOW)]
        p.text((cx, cy), "Core %d" % (i + 1), 19, col)
        p.text((cx + 250, cy), "%d%%" % round(c or 0), 19, col, anchor="ra")
        p.bar(cx, cy + 25, 250, 8, (c or 0) / 100, col, track=TRACK)
    # --- memory and the CPU graph
    x = 600
    ram_used, ram_total = pc.get("ram_used"), pc.get("ram_total")
    p.text((x, y), "Memory", 30, TEXT, bold=True)
    for k, head in enumerate(("Used", "Free", "Total")):
        p.text((x + 150 + k * 125, y + 50), head, 20, GREY, bold=True, anchor="ma")
    free = (ram_total - ram_used) if ram_used is not None and ram_total else None
    p.text((x, y + 82), "RAM", 22, RAINBOW[5], bold=True)
    for k, v in enumerate((ram_used, free, ram_total)):
        p.text((x + 150 + k * 125, y + 82), _gb(v), 22, RAINBOW[5], anchor="ma")
    p.bar(x, y + 116, 440, 10, (pc.get("ram") or 0) / 100, level(pc.get("ram")), track=TRACK)
    p.text((x, y + 136), "Swap", 22, RAINBOW[1], bold=True)
    p.text((x + 440, y + 136), "%s%%" % _n(pc.get("swap")), 22, RAINBOW[1], anchor="ra")
    p.bar(x, y + 168, 440, 10, (pc.get("swap") or 0) / 100, RAINBOW[1], track=TRACK)
    p.text((x, y + 196), "CPU history" + ("  ·  %s processes" % _n(pc.get("procs")) if pc.get("procs") else ""),
           19, GREY)
    cpu_graph(p, data.cpu_hist, x, y + 226, 440, h - y - 226 - 20)
    # --- top processes
    x = 1080
    p.d.rounded_rectangle((x, 14, x + 380, h - 14), 18, fill=(40, 42, 48))
    p.text((x + 190, 26), "TOP PROCESSES", 26, TEXT, bold=True, anchor="ma")
    ty = 72
    for head, rows, fmt in (("By CPU usage", pc.get("top_cpu") or [], lambda r: "%.1f%%" % (r.get("cpu") or 0)),
                            ("By RAM usage", pc.get("top_ram") or [], lambda r: _mem(r.get("mem_mb")))):
        p.text((x + 22, ty), head, 21, LIME, bold=True)
        ty += 32
        for i, r in enumerate(rows[:5]):
            nm = str(r.get("name", "?")).removesuffix(".exe")
            p.text((x + 22, ty), fmt(r), 20, RAINBOW[(i + 1) % len(RAINBOW)])
            p.text((x + 120, ty), nm, 20, TEXT, width=240)
            ty += 28
        ty += 12
    # --- drives
    x, dw = 1490, w - 1490 - 28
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
