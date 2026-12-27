"""The info panel, drawn with Pillow.

Three layouts:
  idle   1920 wide: clock, the PC's CPU/RAM/network, disks and top processes
  video  the area beside the video (1100 wide): what the jukebox plays, up next, a PC strip
  music  1920 wide: what Music Assistant plays on this Pi (cover, title, progress), PC column
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont

BG = (11, 18, 24)
CARD = (27, 37, 47)
TRACK = (40, 52, 64)
ACCENT = (79, 195, 247)
TEXT = (236, 240, 244)
GREY = (140, 150, 160)
DIM = (90, 102, 114)
GREEN = (102, 187, 106)
AMBER = (255, 183, 77)
RED = (255, 92, 122)

# Barlow, as on the LCD screens since 2026-12-15 (X:\LCD_Display: every "roboto*" font name draws Barlow).
# Not packaged in Debian: Barlow-Regular.ttf / Barlow-Bold.ttf (SIL OFL) go in /usr/local/share/fonts/barlow.
# Then Roboto (fonts-roboto-unhinted), then DejaVu.
FONT_DIRS = ["/usr/local/share/fonts/barlow", os.path.join(os.path.dirname(__file__), "..", "fonts"), "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF",
             "/usr/share/fonts/truetype/roboto/unhinted",
             "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF", "C:/Windows/Fonts",
             os.path.expanduser("~/AppData/Local/Microsoft/Windows/Fonts")]
REGULAR = ["Barlow-Regular.ttf", "Roboto-Regular.ttf", "DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"]
BOLD = ["Barlow-Bold.ttf", "Roboto-Bold.ttf", "DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"]
# Barlow Condensed, for lists that need more text per line (the agenda). Same folder; missing: the normal font
NARROW = ["BarlowCondensed-Medium.ttf"]
NARROW_BOLD = ["BarlowCondensed-Bold.ttf"]


def _find(names: list[str], override: str = "") -> str:
    if override and os.path.isfile(override):
        return override
    for d in FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return ""


class Fonts:
    def __init__(self, regular: str = "", bold: str = ""):
        self.regular = _find(REGULAR, regular)
        self.bold = _find(BOLD, bold)
        self._narrow: Fonts | None = None

    @property
    def narrow(self) -> Fonts:
        """The same, in Barlow Condensed."""
        if self._narrow is None:
            self._narrow = Fonts(_find(NARROW) or self.regular, _find(NARROW_BOLD) or self.bold)
        return self._narrow

    @lru_cache(maxsize=64)
    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        path = self.bold if bold else self.regular
        return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)


@dataclass
class PanelData:
    now: datetime = field(default_factory=datetime.now)
    pc: dict | None = None          # see ha.HomeAssistant.pc()
    servers: list = field(default_factory=list)    # the other hosts: {name, pc, net, cpu_hist} (config "servers")
    video: dict | None = None       # the jukebox's meta for the playing item, + position
    music: dict | None = None       # Music Assistant on this Pi: title, artist, album, position, duration, cover
    toast: tuple | None = None     # (title, text[, level[, icon[, colour]]]): the notification on screen now
    notes: list = field(default_factory=list)   # recent notifications, newest first: {title, text, level, icon, at}
    weather: str = ""
    wx: dict | None = None          # weather details for the gadget layout (ha.weather_info)
    net: list = field(default_factory=list)   # recent (down, up) kB/s, oldest first
    cpu_hist: list = field(default_factory=list)   # recent (cpu %, (core %, ...)), oldest first
    page: int = 0                   # idle layout: 0 clock/weather/network/PC, 1 PC details, 2 home lab,
                                    # 3 NAS, 4 backups, SERVER_PAGE + i: servers[i]'s details
    homelab: dict | None = None     # lcd_notifier's summary: systems, problems, backups
    printer: dict | None = None     # the 3D printer while it prints (ha.printer_from_states)
    card: str = "weather"           # idle page 0, the card beside the clock: weather or agenda
    tile: str = "notes"             # music layout, under the clock: notes, weather, agenda, nas, shares or backups
    span: tuple = ()                    # (screen width, video width): video mode's photo spans the whole screen
    title_layer: bool = False           # video and music: the agent slides the title lines in as their own layers
    backgrounds: dict = field(default_factory=dict)   # config "backgrounds": photo per full-width page, dim, blur
    news: dict | None = None            # idle pages: lcd_notifier's headline as a card over the main card now
    news_slide: dict | None = None      # video (bumper + next video's start) / music news tile: the headline
                                        # whose lines slide in (news_lines; the agent's news_loop moves them)


def fmt_time(s: float | None) -> str:
    if s is None or s < 0:
        return "-:--"
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def fmt_rate(kbs: float | None) -> str:
    if kbs is None:
        return "-"
    return f"{kbs / 1024:.1f} MB/s" if kbs >= 1024 else f"{kbs:.0f} kB/s"


def level(pct: float | None) -> tuple[int, int, int]:
    if pct is None:
        return DIM
    return RED if pct >= 90 else AMBER if pct >= 75 else ACCENT


class Painter:
    def __init__(self, img: Image.Image, fonts: Fonts):
        self.img, self.f = img, fonts
        self.d = ImageDraw.Draw(img)
        self.meters: list | None = None          # bars and rings drawn, for the agent to animate (meters.py)

    def text(self, xy, s, size, color=TEXT, bold=False, anchor="la", width: int | None = None):
        font = self.f.get(size, bold)
        s = str(s)
        if s[:2] in ("↓ ", "↑ "):                  # Barlow has no arrows: draw them as shapes
            self._arrow_text(xy, s[0] == "↑", s[2:], font, size, color, anchor)
            return
        if width is not None and self.d.textlength(s, font=font) > width:
            while s and self.d.textlength(s + "…", font=font) > width:
                s = s[:-1]
            s = s.rstrip() + "…"
        self.d.text(xy, s, fill=color, font=font, anchor=anchor)

    def _arrow_text(self, xy, up, rest, font, size, color, anchor):
        x, y = xy
        aw, gap = size * 0.5, size * 0.3
        total = aw + gap + self.d.textlength(rest, font=font)
        left = x if anchor[0] == "l" else x - total / 2 if anchor[0] == "m" else x - total
        tx = left + aw + gap
        self.d.text((tx, y), rest, fill=color, font=font, anchor="l" + anchor[1])
        b = self.d.textbbox((tx, y), "0", font=font, anchor="l" + anchor[1])
        top, bot = b[1], b[3]
        cx, sw = left + aw / 2, max(2, size // 9)
        head = aw * 0.9
        if up:
            self.d.polygon([(cx, top), (cx - aw / 2, top + head), (cx + aw / 2, top + head)], fill=color)
            self.d.rectangle((cx - sw / 2, top + head - 1, cx + sw / 2, bot), fill=color)
        else:
            self.d.polygon([(cx, bot), (cx - aw / 2, bot - head), (cx + aw / 2, bot - head)], fill=color)
            self.d.rectangle((cx - sw / 2, top, cx + sw / 2, bot - head + 1), fill=color)

    def bar(self, x, y, w, h, frac, color=ACCENT, track=TRACK):
        r = h // 2
        if self.meters is not None:
            self.meters.append(("bar", x, y, w, h, frac, color, track))
        self.d.rounded_rectangle((x, y, x + w, y + h), r, fill=track)
        frac = max(0.0, min(1.0, frac or 0))
        if frac > 0:
            self.d.rounded_rectangle((x, y, x + max(h, int(w * frac)), y + h), r, fill=color)

    def card(self, x, y, w, h, r=18):
        self.d.rounded_rectangle((x, y, x + w, y + h), r, fill=CARD)

    def progress(self, x, y, w, pos, dur, size=24):
        self.text((x, y + 8), fmt_time(pos), size, GREY, anchor="lm")
        tw = 110
        self.bar(x + tw, y, w - 2 * tw, 14, (pos / dur) if dur else 0)
        rem = (dur - pos) if dur and pos is not None else None
        self.text((x + w, y + 8), "-" + fmt_time(rem) if rem is not None else "", size, GREY, anchor="rm")


# ---------------------------------------------------------------- parts

def clock(p: Painter, x, y, data: PanelData, big=128, small=30):
    p.text((x, y), data.now.strftime("%H:%M"), big, TEXT, bold=True)
    p.text((x + 4, y + big + 16), data.now.strftime("%A %d %B"), small, GREY)
    if data.weather:
        p.text((x + 4, y + big + 16 + small + 14), data.weather, small, ACCENT)


def pc_offline(p: Painter, x, y, w, h, name="PC"):
    p.card(x, y, w, h)
    p.text((x + w // 2, y + h // 2), f"{name} is off", 34, DIM, anchor="mm")


def cpu_block(p: Painter, pc: dict, x, y, w, h):
    p.card(x, y, w, h)
    p.text((x + 24, y + 20), "CPU", 26, GREY, bold=True)
    cpu = pc.get("cpu")
    p.text((x + w - 24, y + 12), f"{cpu:.0f}%" if cpu is not None else "-", 54, level(cpu), bold=True, anchor="ra")
    cores = pc.get("cores") or []
    if cores:
        top, bottom = y + 84, y + h - 120
        gap = 6
        bw = max(4, (w - 48 - gap * (len(cores) - 1)) // len(cores))
        for i, c in enumerate(cores):
            bx = x + 24 + i * (bw + gap)
            p.d.rounded_rectangle((bx, top, bx + bw, bottom), 4, fill=TRACK)
            hh = int((bottom - top) * max(0, min(100, c)) / 100)
            if hh > 2:
                p.d.rounded_rectangle((bx, bottom - hh, bx + bw, bottom), 4, fill=level(c))
    ram, used, total = pc.get("ram"), pc.get("ram_used"), pc.get("ram_total")
    ry = y + h - 98
    p.text((x + 24, ry), "RAM", 24, GREY, bold=True)
    p.text((x + w - 24, ry), f"{used:.1f} / {total:.0f} GB" if used is not None and total else
           (f"{ram:.0f}%" if ram is not None else "-"), 24, TEXT, anchor="ra")
    p.bar(x + 24, ry + 36, w - 48, 16, (ram or 0) / 100, level(ram))
    p.text((x + 24, y + h - 30), f"↓ {fmt_rate(pc.get('down'))}", 24, GREEN, anchor="lm")
    p.text((x + w - 24, y + h - 30), f"↑ {fmt_rate(pc.get('up'))}", 24, AMBER, anchor="rm")


def disks_block(p: Painter, pc: dict, x, y, w, h):
    p.card(x, y, w, h)
    p.text((x + 24, y + 20), "DISKS", 26, GREY, bold=True)
    disks = pc.get("disks") or []
    row = min(52, (h - 70) // max(1, len(disks))) if disks else 52
    for i, dk in enumerate(disks):
        ry = y + 66 + i * row
        name = f"{dk.get('mount', '')} {dk.get('label', '')}".strip()
        p.text((x + 24, ry), name, 22, TEXT, width=w // 2 - 40)
        free = dk.get("free")
        p.text((x + w - 24, ry), f"{free:.0f} GB free" if free is not None else "-", 22, GREY, anchor="ra")
        used = dk.get("used")
        p.bar(x + 24, ry + 30, w - 48, 10, (used or 0) / 100, level(used))


def procs_block(p: Painter, pc: dict, x, y, w, h, n=5):
    p.card(x, y, w, h)
    p.text((x + 24, y + 20), "TOP PROCESSES", 26, GREY, bold=True)
    rows = (pc.get("top_cpu") or [])[:n]
    row = (h - 70) // max(1, n)
    for i, r in enumerate(rows):
        ry = y + 66 + i * row
        p.text((x + 24, ry), r.get("name", "?").removesuffix(".exe"), 24, TEXT, width=w - 220)
        p.text((x + w - 120, ry), f"{r.get('cpu', 0):.1f}%", 24, level(r.get("cpu")), anchor="ra")
        p.text((x + w - 24, ry), f"{r.get('mem_mb', 0) / 1024:.1f}G" if r.get("mem_mb", 0) >= 1024
               else f"{r.get('mem_mb', 0)}M", 22, GREY, anchor="ra")


def pc_strip(p: Painter, pc: dict | None, x, y, w, h, name="PC"):
    """One line of PC vitals: CPU, RAM, network, the fullest disk."""
    p.card(x, y, w, h, r=14)
    if not pc:
        p.text((x + w // 2, y + h // 2), f"{name} is off", 26, DIM, anchor="mm")
        return
    cy = y + h // 2
    cols = w // 4
    cpu, ram = pc.get("cpu"), pc.get("ram")
    for i, (label, val) in enumerate((("CPU", cpu), ("RAM", ram))):
        cx = x + 20 + i * cols
        p.text((cx, cy - 14), label, 18, GREY, bold=True, anchor="lm")
        p.text((cx + cols - 40, cy - 14), f"{val:.0f}%" if val is not None else "-", 22, level(val),
               bold=True, anchor="rm")
        p.bar(cx, cy + 10, cols - 40, 10, (val or 0) / 100, level(val))
    nx = x + 20 + 2 * cols
    p.text((nx, cy - 14), f"↓ {fmt_rate(pc.get('down'))}", 20, GREEN, anchor="lm")
    p.text((nx, cy + 16), f"↑ {fmt_rate(pc.get('up'))}", 20, AMBER, anchor="lm")
    disks = [dk for dk in pc.get("disks") or [] if dk.get("used") is not None]
    if disks:
        dk = max(disks, key=lambda dd: dd["used"])
        dx = x + 20 + 3 * cols
        p.text((dx, cy - 14), f"{dk.get('mount', '')} {dk.get('label', '')}".strip(), 18, GREY, bold=True,
               anchor="lm", width=cols - 140)
        p.text((x + w - 20, cy - 14), f"{dk.get('free', 0):.0f} GB", 20, TEXT, anchor="rm")
        p.bar(dx, cy + 10, cols - 40, 10, dk["used"] / 100, level(dk["used"]))


# banner colours per alert level (LCD_Display docs/MULTI_DISPLAY.md §2): accent, card
TOAST_LEVELS = {"info": (ACCENT, (22, 44, 60)), "ok": (GREEN, (24, 48, 30)),
                "warn": (AMBER, (60, 44, 18)), "alarm": (RED, (66, 24, 34))}


def toast_colours(level: str, color: str = "") -> tuple:
    """(accent, card) of a banner: its own "#rrggbb" when it has one, else the level's."""
    if color:
        try:
            c = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
            return c, tuple(round(b * 0.8 + v * 0.2) for b, v in zip(BG, c))
        except ValueError:
            pass
    return TOAST_LEVELS.get(level, TOAST_LEVELS["info"])


def wrap(p: Painter, s: str, size: int, width: int, max_lines: int) -> list[str]:
    """Words of s on at most max_lines lines of width px (the last one cut with "…")."""
    font = p.f.get(size, False)
    lines, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and p.d.textlength(t, font=font) > width:
            lines.append(cur)
            cur = word
        else:
            cur = t
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + [" ".join(lines[max_lines - 1:])]
    return lines


# alert icons (LCD_Display docs/MULTI_DISPLAY.md §2) that are weather: HA condition, night
WEATHER_ICONS = {"sun": ("sunny", False), "clear": ("clear-night", True), "moon": ("clear-night", True),
                 "night": ("clear-night", True), "cloud": ("cloudy", False), "cloudy": ("cloudy", False),
                 "partly": ("partlycloudy", False), "partly_night": ("partlycloudy", True),
                 "rain": ("rainy", False), "pouring": ("pouring", False), "snow": ("snowy", False),
                 "sleet": ("snowy-rainy", False), "thunder": ("lightning-rainy", False), "fog": ("fog", False),
                 "wind": ("windy", False)}


REMINDER_ICONS = ("bin", "calendar")   # lcd_notifier's reminders (its README §6.0.5)


def toast_note(data: PanelData) -> dict | None:
    """The notification on screen now as a note dict."""
    if not data.toast:
        return None
    t = tuple(data.toast) + ("info", "")
    return {"title": t[0], "text": t[1], "level": t[2] or "info", "icon": t[3] or "",
            "color": data.toast[4] if len(data.toast) > 4 else "", "at": data.now.timestamp()}


def alert_icon(p: Painter, icon: str, lvl: str, cx: int, cy: int, size: int, bg=None,
               color: str = "") -> None:
    """The alert's icon centred on (cx, cy): a weather picture (animated by the agent, see img.info["anim"])
    or a status symbol in the level colour (or the alert's own `color`)."""
    from . import gadgets as g
    if icon in WEATHER_ICONS:
        cond, night = WEATHER_ICONS[icon]
        pic = g.weather_icon(cond, size, night)
        x, y = cx - size // 2, cy - size // 2
        p.img.paste(pic, (x, y), pic)
        if bg is not None:                           # the agent redraws this square a few times a second
            p.img.info["anim"] = (cond, night, x, y, size, bg)
        return
    c = toast_colours(lvl, color)[0]
    d, r = p.d, size // 2
    lw = max(3, size // 14)
    if icon in ("door", "door_open"):
        fw, fh = size * 0.5, size * 0.82
        x0, y0 = cx - fw / 2, cy - fh / 2
        d.rectangle((x0, y0, x0 + fw, y0 + fh), outline=c, width=lw)
        if icon == "door_open":
            d.polygon([(x0, y0), (x0 + fw * 0.62, y0 + fh * 0.1), (x0 + fw * 0.62, y0 + fh * 0.96), (x0, y0 + fh)], fill=c)
        else:
            d.ellipse((x0 + fw * 0.68, cy - lw, x0 + fw * 0.68 + 2 * lw, cy + lw), fill=c)
        return
    if icon == "bin":                                # wheeled bin: lid, handle, body with ribs, wheel
        hole = bg or BG
        d.rounded_rectangle((cx - r * 0.22, cy - r * 0.98, cx + r * 0.22, cy - r * 0.6), lw, outline=c, width=lw)
        d.rounded_rectangle((cx - r * 0.8, cy - r * 0.78, cx + r * 0.8, cy - r * 0.5), lw, fill=c)
        d.polygon([(cx - r * 0.68, cy - r * 0.38), (cx + r * 0.68, cy - r * 0.38), (cx + r * 0.52, cy + r * 0.9),
                   (cx - r * 0.52, cy + r * 0.9)], fill=c)
        for k in (-0.28, 0, 0.28):
            d.line((cx + r * k * 1.1, cy - r * 0.15, cx + r * k, cy + r * 0.55), fill=hole, width=lw)
        d.ellipse((cx + r * 0.2, cy + r * 0.5, cx + r * 0.7, cy + r), fill=c, outline=hole, width=lw)
        return
    if icon == "calendar":                           # sheet with a header, two rings and day squares
        hole = bg or BG
        d.rounded_rectangle((cx - r * 0.85, cy - r * 0.7, cx + r * 0.85, cy + r * 0.9), lw * 2, outline=c, width=lw)
        d.rectangle((cx - r * 0.8, cy - r * 0.6, cx + r * 0.8, cy - r * 0.2), fill=c)
        for k in (-0.42, 0.42):
            d.line((cx + r * k, cy - r * 0.98, cx + r * k, cy - r * 0.45), fill=hole, width=lw * 3)
            d.line((cx + r * k, cy - r * 0.98, cx + r * k, cy - r * 0.5), fill=c, width=lw)
        for i in range(6):
            x0, y0 = cx + r * (-0.6 + 0.45 * (i % 3)), cy + r * (0.02 + 0.4 * (i // 3))
            d.rectangle((x0, y0, x0 + r * 0.28, y0 + r * 0.25), fill=c)
        return
    if icon in ("shield", "shield_off"):
        pts = [(cx, cy - r * 0.9), (cx + r * 0.75, cy - r * 0.6), (cx + r * 0.65, cy + r * 0.3), (cx, cy + r * 0.9),
               (cx - r * 0.65, cy + r * 0.3), (cx - r * 0.75, cy - r * 0.6)]
        d.polygon(pts, outline=c, width=lw) if icon == "shield_off" else d.polygon(pts, fill=c)
        if icon == "shield_off":
            d.line((cx - r * 0.8, cy + r * 0.8, cx + r * 0.8, cy - r * 0.8), fill=c, width=lw)
        return
    d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=c, width=lw)
    if lvl == "ok" or icon == "ok":
        d.line([(cx - r * 0.45, cy), (cx - r * 0.1, cy + r * 0.35), (cx + r * 0.5, cy - r * 0.35)], fill=c,
               width=lw + 1, joint="curve")
    elif lvl in ("warn", "alarm") or icon in ("warn", "alarm", "bell"):
        d.line((cx, cy - r * 0.5, cx, cy + r * 0.12), fill=c, width=lw + 1)
        d.ellipse((cx - lw, cy + r * 0.35 - lw, cx + lw, cy + r * 0.35 + lw), fill=c)
    else:
        d.ellipse((cx - lw, cy - r * 0.5 - lw, cx + lw, cy - r * 0.5 + lw), fill=c)
        d.line((cx, cy - r * 0.15, cx, cy + r * 0.5), fill=c, width=lw + 1)


def note_card(p: Painter, note: dict, x, y, w, h) -> None:
    """One notification, large: icon, title, wrapped text, time."""
    accent, card = toast_colours(note.get("level"), note.get("color") or "")
    p.d.rounded_rectangle((x, y, x + w, y + h), 18, fill=card, outline=accent, width=2)
    isz = max(40, min(h - 36, 130))
    alert_icon(p, note.get("icon") or "", note.get("level") or "info", x + 18 + isz // 2, y + h // 2, isz, bg=card,
               color=note.get("color") or "")
    tx = x + 18 + isz + 22
    tw = x + w - 22 - tx
    p.text((tx, y + 22), note.get("title") or "", 30, accent, bold=True, width=tw)
    n = max(1, (h - 74) // 34)
    for i, ln in enumerate(wrap(p, note.get("text") or "", 26, tw, n)):
        p.text((tx, y + 66 + 34 * i), ln, 26, TEXT, width=tw)


def recent_notes(p: Painter, notes: list, x, y, w, h) -> None:
    """The latest notifications, newest first: small icon, title, time, text."""
    p.text((x, y), "NOTIFICATIONS", 20, GREY, bold=True)
    rows = max(1, (h - 34) // 62)
    for i, n in enumerate(notes[:rows]):
        ry = y + 36 + i * 62
        alert_icon(p, n.get("icon") or "", n.get("level") or "info", x + 20, ry + 24, 40)
        when = datetime.fromtimestamp(n["at"]).strftime("%H:%M")
        p.text((x + w, ry), when, 20, DIM, anchor="ra")
        p.text((x + 52, ry), n.get("title") or "", 24, TEXT, bold=True, width=w - 52 - 70)
        p.text((x + 52, ry + 30), n.get("text") or "", 20, GREY, width=w - 52)


def toast(p: Painter, data: PanelData, w):
    note = toast_note(data)
    if not note:
        return
    title, msg, level, icon = note["title"], note["text"], note["level"], note["icon"]
    accent, card = toast_colours(level, note["color"])
    ix = 52 + (64 if icon else 0)                  # title after the icon
    tw = min(w // 3, 380)                          # widest title
    tx = ix + min(tw, int(p.d.textlength(title, font=p.f.get(28, True)))) + 36
    lines = wrap(p, msg, 26, w - 20 - 30 - tx, 3) if msg else []
    h = 76 + 36 * max(0, len(lines) - 1)
    p.d.rounded_rectangle((20, 16, w - 20, 16 + h), 16, fill=card, outline=accent, width=2)
    p.d.rounded_rectangle((20, 16, 32, 16 + h), 6, fill=accent)
    if icon:
        alert_icon(p, icon, level, 52 + 26, 16 + h // 2, 56, bg=card, color=note["color"])
    p.text((ix, 16 + h // 2), title, 28, accent, bold=True, anchor="lm", width=tw)
    y0 = 16 + h // 2 - 18 * (len(lines) - 1)
    for i, ln in enumerate(lines):
        p.text((tx, y0 + 36 * i), ln, 26, TEXT, anchor="lm", width=w - 20 - 30 - tx)


# ---------------------------------------------------------------- layouts

IDLE_BG = (6, 8, 12)
PAGE_NAMES = {1: "pc", 2: "homelab", 3: "nas", 4: "backups"}   # idle page number -> its photo's name
SERVER_PAGE = 5                                                # idle page of data.servers[0], the next ones follow


# The full-width pages sit on one grid: GRID_N equal columns, GRID_GAP between them, GRID_M at the edges.
# A card spans 1, 2 or 3 columns, so every page has the same card edges and spacing (the idle news card
# always takes the two middle columns). GRID_PAD: from a card's edge to its content.
GRID_N, GRID_GAP, GRID_M, GRID_PAD, GRID_W = 4, 16, 12, 28, 1920
GRID_COL = (GRID_W - 2 * GRID_M - (GRID_N - 1) * GRID_GAP) // GRID_N      # 462


def grid(i: int, n: int = 1) -> tuple[int, int]:
    """(x0, x1) of a card starting at column i (0..GRID_N-1) and spanning n columns."""
    x0 = GRID_M + i * (GRID_COL + GRID_GAP)
    return x0, x0 + n * GRID_COL + (n - 1) * GRID_GAP


def grid_in(i: int, n: int = 1) -> tuple[int, int]:
    """(x, width) of the content inside that card."""
    x0, x1 = grid(i, n)
    return x0 + GRID_PAD, x1 - x0 - 2 * GRID_PAD


def grid_gap(i: int) -> int:
    """x of the middle of the gap after column i (a page's separator line)."""
    return grid(i)[1] + GRID_GAP // 2


# The music page has its own split: what plays on 60 % of the screen, the clock and the tiles on the rest.
MUSIC_CARD = (GRID_M, GRID_M + GRID_W * 60 // 100)                        # 12..1164
MUSIC_SIDE = (MUSIC_CARD[1] + GRID_GAP, GRID_W - GRID_M)                  # 1180..1908


# Frosted-glass cards behind each section of the full-width pages: (x0, x1) of each, full height less a margin.
GLASS_CARDS = {
    "main": [grid(0), grid(2), grid(3)],         # the weather card (column 1) is its own rounded photo
    "main_print": [grid(0), grid(1, 2), grid(3)],    # while the 3D printer prints
    "music": [MUSIC_CARD, MUSIC_SIDE],           # cover + what plays | clock + the tiles
    "video": [(12, -12)],                        # beside the video: one panel, the PC strip in it
    "pc": [grid(0), grid(1), grid(2), grid(3)],
    "server": [grid(0), grid(1), grid(2), grid(3)],
    "homelab": [grid(0), grid(1, 2), grid(3)],
    "nas": [grid(0), grid(1, 2), grid(3)],
    "backups": [grid(0), grid(1, 2), grid(3)],
}


def glass(img: Image.Image, cards: list, strength: float, radius: int = 22, margin: int = 12) -> Image.Image:
    """Frosted glass panels over the photo: inside each card the photo is blurred much more and lifted
    towards white, with a light sheen at the top and a thin light border. strength 0..1 (0: no cards)."""
    from PIL import ImageFilter
    k = max(0.0, min(1.0, strength))
    if k <= 0 or not cards:
        return img
    w, h = img.size
    frost = img.filter(ImageFilter.GaussianBlur(16))
    frost = Image.blend(frost, Image.new("RGB", (w, h), (255, 255, 255)), 0.10 * k)
    sheen = Image.new("L", (1, h))                       # lighter at the top of the glass
    sheen.putdata([int(255 * 0.07 * k * max(0.0, 1 - y / (h * 0.45))) for y in range(h)])
    frost = Image.composite(Image.new("RGB", (w, h), (255, 255, 255)), frost, sheen.resize((w, h)))
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    boxes = [(x0, margin, x1 if x1 > 0 else w + x1, h - margin) for x0, x1 in cards]
    for b in boxes:
        md.rounded_rectangle(b, radius, fill=255)
    out = Image.composite(frost, img, mask)
    line = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ld = ImageDraw.Draw(line)
    for b in boxes:
        ld.rounded_rectangle(b, radius, outline=(255, 255, 255, int(70 * k)), width=1)
    out = out.convert("RGBA")
    out.alpha_composite(line)
    return out.convert("RGB")


@lru_cache(maxsize=6)
def _background(path: str, mtime: float, size: tuple, dim: float, blur: float, base: tuple,
                shade: float = 0.0, page: str = "") -> Image.Image:
    """The photo scaled to cover `size`, centre-cropped, softened, darkened towards `base`, then the
    page's frosted glass cards (shade). mtime is in the key: replacing the file shows the new one at the next redraw."""
    from PIL import ImageFilter
    w, h = size
    im = Image.open(path).convert("RGB")
    k = max(w / im.width, h / im.height)
    im = im.resize((max(w, round(im.width * k)), max(h, round(im.height * k))), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    im = im.crop((x, y, x + w, y + h))
    if blur > 0:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    im = Image.blend(Image.new("RGB", size, base), im, max(0.0, min(1.0, dim)))
    return glass(im, GLASS_CARDS.get(page, []), shade)


@lru_cache(maxsize=2)
def _video_halves(path: str, mtime: float, full: tuple, vw: int, dim: float, blur: float, base: tuple,
                  shade: float) -> tuple:
    """Video mode: one photo across the screen, cut at the video's edge. (left: behind the video, for its
    bezel; right: the panel's canvas with its glass card)."""
    bg = _background(path, mtime, full, dim, blur, base)
    w, h = full
    return bg.crop((0, 0, vw, h)), glass(bg.crop((vw, 0, w, h)), GLASS_CARDS["video"], shade)


def _video_photo(data: PanelData, h: int, base: tuple):
    """Both halves of the video-mode photo, or None (no photo configured, or it cannot be read)."""
    cfg = data.backgrounds or {}
    path = cfg.get("video", "") or ""
    if not (path and data.span):
        return None
    try:
        return _video_halves(path, os.path.getmtime(path), (data.span[0], h), data.span[1],
                             float(cfg.get("dim", 0.6)), float(cfg.get("blur", 2)), base,
                             float(cfg.get("glass", 1)))
    except (OSError, ValueError):
        return None


def video_bezel(data: PanelData, size: tuple, margin: int = 12, radius: int = 22) -> Image.Image:
    """A frame over the video's edges so the picture looks set in a rounded glass card like the panel:
    the photo behind it (else the plain colour) outside a rounded opening, a soft shadow just inside
    the opening and the cards' thin light border. RGBA, transparent inside."""
    w, h = size
    halves = _video_photo(data, h, BG)
    frame = (halves[0] if halves else Image.new("RGB", size, BG)).convert("RGBA")
    box = (margin, margin, w - 1 - margin, h - 1 - margin)
    hole = Image.new("L", size, 255)
    ImageDraw.Draw(hole).rounded_rectangle(box, radius, fill=0)
    frame.putalpha(hole)
    from PIL import ImageChops, ImageFilter
    shadow = Image.new("L", size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(box, radius, outline=150, width=6)
    shadow = ImageChops.multiply(shadow.filter(ImageFilter.GaussianBlur(4)), ImageChops.invert(hole))
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    out.putalpha(shadow)
    out.alpha_composite(frame)
    line = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(line).rounded_rectangle(box, radius, outline=(255, 255, 255, 70), width=1)
    out.alpha_composite(line)
    return out


def page_background(data: PanelData, size: tuple, name: str, cards: str = "", base=IDLE_BG) -> Image.Image:
    """A full-width page's canvas: the photo `name` from the config with the glass cards `cards` (default:
    name's), else the plain colour; img.info["photo"] says which. A missing or unreadable file falls back to
    the plain colour (and is tried again at the next redraw)."""
    cfg = data.backgrounds or {}
    path = cfg.get(name, "") or ""
    if name == "video" and data.span and size[0] == data.span[0] - data.span[1]:
        halves = _video_photo(data, size[1], base)
        if halves:
            img = halves[1].copy()
            img.info["photo"] = True
            return img
    if path:
        try:
            dim, blur = float(cfg.get("dim", 0.6)), float(cfg.get("blur", 2))
            shade = float(cfg.get("glass", 1))
            img = _background(path, os.path.getmtime(path), tuple(size), dim, blur, base, shade,
                              cards or name).copy()
            img.info["photo"] = True
            return img
        except (OSError, ValueError):
            pass
    return Image.new("RGB", size, base)


def render_idle(data: PanelData, fonts: Fonts, size=(1920, 462), pc_name="PC") -> Image.Image:
    """Desktop-gadget style: analog clock and date | weather | network | PC; or the PC details page."""
    from . import gadgets as g
    w, h = size
    if SERVER_PAGE <= data.page < SERVER_PAGE + len(data.servers) and data.servers[data.page - SERVER_PAGE]["pc"]:
        s = data.servers[data.page - SERVER_PAGE]      # the PC details page, with this host's readings
        bg = data.backgrounds or {}
        p = Painter(page_background(data, size, "server" if bg.get("server") else "pc", "server"), fonts)
        g.pc_page(p, replace(data, pc=s["pc"], net=s["net"], cpu_hist=s["cpu_hist"]), s["name"], w, h)
        toast(p, data, w)
        return p.img
    shown = (1 if data.page == 1 and data.pc else data.page if data.page in (2, 3, 4) and data.homelab else 0)
    if shown:
        img = page_background(data, size, PAGE_NAMES[shown])
    else:
        img = page_background(data, size, "main", "main_print" if data.printer else "main")
    p = Painter(img, fonts)
    if data.page == 1 and data.pc:
        g.pc_page(p, data, pc_name, w, h)
        toast(p, data, w)
        return img
    if data.page == 2 and data.homelab:
        g.homelab_page(p, data.homelab, data.now, w, h)
        toast(p, data, w)
        if toast_note(data):
            img.info.pop("meters", None)
        return img
    if data.page in (3, 4) and data.homelab:
        (g.nas_page if data.page == 3 else g.backups_page)(p, data.homelab, w, h)
        toast(p, data, w)
        if toast_note(data):                       # the banner is on top: the bars keep still
            img.info.pop("meters", None)
        return img
    cs = min(300, h - 190)
    cx = sum(grid(0)) // 2
    g.analog_clock(img, data.now, cx, 22 + cs // 2, cs)
    g.big_date(p, data.now, cx, 22 + cs + 14)
    sep = (34, 40, 50)
    if data.printer:                               # printing: the print takes weather + network
        for sx in (grid_gap(0), grid_gap(2)):
            p.d.line((sx, 30, sx, h - 30), fill=sep, width=1)
        px, pw = grid_in(1, 2)
        g.print_block(p, data.printer, data.now, px, 20, pw, h - 40)
    else:
        for sx in (grid_gap(0), grid_gap(1), grid_gap(2)):
            p.d.line((sx, 30, sx, h - 30), fill=sep, width=1)
        wx0, wx1 = grid(1)
        events = g.agenda_left(data.homelab, data.now) if data.card == "agenda" else []
        if events:
            g.agenda_card(p, events, data.now, wx0, 14, wx1 - wx0, h - 28)
        elif data.wx:                              # on its photo, animated (scenes.py)
            g.weather_scene(p, data.wx, data.now, wx0, 14, wx1 - wx0, h - 28, "idle",
                            None if img.info.get("photo") else (6, 8, 12),
                            animate=not toast_note(data))
        else:
            g.weather_block(p, data.wx, data.now, wx0 + 20, 18, wx1 - wx0 - 40, h - 36)
        nx, nw = grid_in(2)
        g.net_meter(p, data.pc, data.net, nx - 8, 20, nw + 16, h - 40)
    sx, sw = grid_in(3)
    g.pc_summary(p, data.pc, pc_name, sx - 8, 20, sw + 16, h - 40)
    toast(p, data, w)
    if toast_note(data):                           # the banner is on top: the clock keeps still
        img.info.pop("clock", None)
    return img


def render_video(data: PanelData, fonts: Fonts, size=(1100, 462), pc_name="PC") -> Image.Image:
    w, h = size
    img = page_background(data, size, "video", base=BG)
    p = Painter(img, fonts)
    v = data.video or {}
    x = 36
    kind = {"bumper": "TV BREAK", "episode": "TV"}.get(v.get("kind", ""), "NOW PLAYING")
    head = f"{kind} · {v['mix']}" if v.get("mix") else kind
    if data.news_slide:                            # a bumper and the next video's first seconds: the news
        head = "TV BREAK · NEWS" if v.get("kind") == "bumper" else f"{kind} · NEWS"
    p.text((x, 28), head, 22, ACCENT, bold=True, width=w - 240)
    p.text((w - 36, 28), data.now.strftime("%H:%M"), 34, TEXT, bold=True, anchor="ra")
    up = v.get("up_next") or []
    note = toast_note(data)
    if data.news_slide:                            # its lines slide where the title lines go (agent news_loop)
        if not data.title_layer:
            draw_title_lines(p, news_lines(data.news_slide, "video", size, fonts))
        if up:
            p.text((x, 310), "UP NEXT", 20, GREY, bold=True)
            p.text((x + 114, 308), up[0], 24, GREY, width=w - 72 - 114)
        if note:
            note_card(p, note, 20, h - 130, w - 40, 114)
        else:
            pc_strip(p, data.pc, 20, h - 92, w - 40, 76, pc_name)
        return img
    if not data.title_layer:
        draw_title_lines(p, title_lines("video", v, size))
    p.progress(x, 192, w - 72, v.get("position"), v.get("duration"))
    if up:
        p.text((x, 236), "UP NEXT", 20, GREY, bold=True)
        for i, line in enumerate(up[:2 if note else 3]):
            p.text((x, 266 + i * 30), line, 24, GREY, width=w - 72)
    if note:                                       # the notification takes the PC strip's place
        note_card(p, note, 20, h - 130, w - 40, 114)
    else:
        pc_strip(p, data.pc, 20, h - 92, w - 40, 76, pc_name)
    return img


def fit_size(fonts: Fonts | None, text: str, size: int, least: int, bold: bool, width: int) -> int:
    """The largest font size from `size` down to `least` at which text fits in width (else least: it is cut)."""
    while fonts and size > least and fonts.get(size, bold).getlength(text) > width:
        size -= 2
    return size


def title_lines(mode: str, v: dict, size: tuple, fonts: Fonts | None = None) -> list[tuple]:
    """The now-playing lines the agent slides in, in order: (text, font size, colour, bold, x, y, width),
    in the panel's coordinates. Music: with fonts, a long line gets smaller before it is cut. The panel draws the same lines when they are not sliding."""
    w, h = size
    if mode == "video":
        title = v.get("title") or ""
        if v.get("year"):
            title = f"{title}  ({v['year']})"
        return [(v.get("artist") or "", 44, TEXT, True, 36, 70, w - 72), (title, 36, ACCENT, False, 36, 128, w - 72)]
    x, tw = music_text_box(size)
    out = []
    for text, fs, least, color, bold, y in ((v.get("title") or "", 56, 38, TEXT, True, 96),
                                            (v.get("artist") or "", 40, 30, ACCENT, False, 172),
                                            (v.get("album") or "", 30, 24, GREY, False, 228)):
        fit = fit_size(fonts, text, fs, least, bold, tw)
        out.append((text, fit, color, bold, x, y + (fs - fit) // 2, tw))
    return out


def music_text_box(size: tuple) -> tuple[int, int]:
    """x and width of the music page's text column (between the cover and the clock column)."""
    w, h = size
    side = h - 60
    x = 30 + side + 44
    return x, min(w, GRID_W) - MUSIC_COL - 22 - GRID_GAP - GRID_PAD - x   # to GRID_PAD inside the card


def draw_title_lines(p: Painter, lines: list[tuple]) -> None:
    for text, size, color, bold, x, y, width in lines:
        if isinstance(text, Image.Image):          # a picture line (news: logo, section, date)
            p.img.paste(text, (x, y), text)
            continue
        p.text((x, y), text, size, color, bold=bold, width=width)


def title_line_image(line: tuple, fonts: Fonts) -> tuple[Image.Image, int]:
    """One title line on a transparent picture, and how far above the line's y the picture starts.
    Tall enough for accents above and descenders below. A picture line is used as it is."""
    text, size, color, bold, x, y, width = line
    if isinstance(text, Image.Image):
        return text, 0
    pad = size // 4
    img = Image.new("RGBA", (width, size + 2 * pad), (0, 0, 0, 0))
    Painter(img, fonts).text((0, pad), text, size, color, bold=bold, width=width)
    return img, pad


def rounded_cover(cover: Image.Image, side: int, radius: int = 22) -> Image.Image:
    """The album cover with rounded corners, set in like the video: a soft shadow just inside the edge
    and the cards' thin light border. RGBA, transparent outside the corners."""
    from PIL import ImageChops, ImageFilter
    size = (side, side)
    art = cover.convert("RGB").resize(size, Image.LANCZOS).convert("RGBA")
    box = (0, 0, side - 1, side - 1)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius, fill=255)
    shadow = Image.new("L", size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(box, radius, outline=150, width=6)
    shadow = ImageChops.multiply(shadow.filter(ImageFilter.GaussianBlur(4)), mask)
    art.alpha_composite(Image.merge("RGBA", (*Image.new("RGB", size, (0, 0, 0)).split(), shadow)))
    ImageDraw.Draw(art).rounded_rectangle(box, radius, outline=(255, 255, 255, 70), width=1)
    art.putalpha(ImageChops.multiply(art.getchannel("A"), mask))
    return art


def render_music(data: PanelData, fonts: Fonts, size=(1920, 462), pc_name="PC") -> Image.Image:
    w, h = size
    img = page_background(data, size, "music", base=BG)
    p = Painter(img, fonts)
    m = data.music or {}
    side = h - 60
    cover = m.get("cover")
    if isinstance(cover, Image.Image):
        art = rounded_cover(cover, side)
        img.paste(art, (30, 30), art)
    else:
        p.card(30, 30, side, side)
        p.text((30 + side // 2, 30 + side // 2), "♪", 160, DIM, anchor="mm")
    x, tw = music_text_box(size)
    col = MUSIC_COL                              # right column: clock + PC
    p.text((x, 50), f"MUSIC · {m['player']}" if m.get("player") else "MUSIC", 22, ACCENT, bold=True,
           width=tw - (110 if m.get("state") == "paused" else 0))
    if not data.title_layer:
        draw_title_lines(p, title_lines("music", m, size, fonts))
    if m.get("state") == "paused":
        p.text((x + tw, 50), "PAUSED", 22, AMBER, bold=True, anchor="ra")
    p.progress(x, 292, tw, m.get("position"), m.get("duration"))
    up = m.get("up_next") or []
    if up:                                         # the next tracks in Music Assistant's queue
        p.text((x, 334), "UP NEXT", 20, GREY, bold=True)
        for i, line in enumerate(up[:3]):
            p.text((x, 362 + i * 30), line, 24, GREY, width=tw)
    rx = w - col
    p.text((rx, 30), data.now.strftime("%H:%M"), 84, TEXT, bold=True)
    p.text((rx + 4, 130), data.now.strftime("%a %d %b"), 26, GREY)
    pc = data.pc
    note = toast_note(data)
    from . import gadgets as g
    if data.wx and (note or data.tile != "weather"):   # beside the clock, unless the tile below shows it
        g.weather_brief(p, data.wx, rx + 250, 30, w - 40 - (rx + 250))
    lab = data.homelab or {}
    if note:                                       # under the clock: the notification now,
        note_card(p, note, rx - 16, 180, col - 24, h - 200)
    elif data.tile == "news" and data.news_slide:  # a headline (its lines slide: agent news_loop)
        news_tile(p, data.news_slide, size, fonts, lines=not data.title_layer)
    elif data.tile == "weather" and data.wx:       # else the tiles in turn (agent.music_tile)
        g.weather_scene(p, data.wx, data.now, rx - 16, 180, col - 8, h - 200, "tile",
                        None if img.info.get("photo") else BG)
    elif data.tile == "agenda" and g.agenda_left(lab, data.now):
        g.agenda_card(p, g.agenda_left(lab, data.now), data.now, rx - 16, 180, col - 8, h - 200)
    elif data.tile == "nas" and lab.get("pools"):
        g.tile_nas(p, lab, rx, 186, col - 40, h - 206)
    elif data.tile == "shares" and lab.get("shares"):
        g.tile_shares(p, lab, rx, 186, col - 40, h - 206)
    elif data.tile == "backups" and (lab.get("jobs") or lab.get("bkdisks")):
        g.tile_backups(p, lab, rx, 186, col - 40, h - 206)
    elif data.notes and sum(1 for n in data.notes if n.get("icon") not in WEATHER_ICONS) >= 2:
        recent_notes(p, data.notes, rx, 186, col - 40, h - 200)   # several real ones: the whole column
    elif data.notes:                               # the latest ones over a compact PC block
        recent_notes(p, data.notes, rx, 186, col - 40, 158)
        pc_compact(p, pc, rx, 352, col - 40, pc_name)
    elif pc:
        for i, (label, val) in enumerate((("CPU", pc.get("cpu")), ("RAM", pc.get("ram")))):
            ry = 190 + i * 64
            p.text((rx, ry), label, 22, GREY, bold=True)
            p.text((w - 40, ry), f"{val:.0f}%" if val is not None else "-", 24, level(val), bold=True, anchor="ra")
            p.bar(rx, ry + 34, col - 40, 12, (val or 0) / 100, level(val))
        p.text((rx, 330), f"↓ {fmt_rate(pc.get('down'))}", 22, GREEN)
        p.text((w - 40, 330), f"↑ {fmt_rate(pc.get('up'))}", 22, AMBER, anchor="ra")
        disks = [dk for dk in pc.get("disks") or [] if dk.get("used") is not None]
        if disks:
            dk = max(disks, key=lambda dd: dd["used"])
            p.text((rx, 380), f"{dk.get('mount', '')} {dk.get('label', '')}".strip(), 22, GREY, width=col - 200)
            p.text((w - 40, 380), f"{dk.get('free', 0):.0f} GB free", 22, TEXT, anchor="ra")
    else:
        p.text((rx, 200), f"{pc_name} is off", 26, DIM)
    return img


def pc_compact(p: Painter, pc: dict | None, x, y, w, name="PC") -> None:
    """CPU and RAM bars side by side, then network and the fullest disk: under the notifications."""
    if not pc:
        p.text((x, y + 20), f"{name} is off", 24, DIM)
        return
    half = (w - 30) // 2
    for i, (label, val) in enumerate((("CPU", pc.get("cpu")), ("RAM", pc.get("ram")))):
        bx = x + i * (half + 30)
        p.text((bx, y), label, 20, GREY, bold=True)
        p.text((bx + half, y), f"{val:.0f}%" if val is not None else "-", 22, level(val), bold=True, anchor="ra")
        p.bar(bx, y + 30, half, 10, (val or 0) / 100, level(val))
    p.text((x, y + 56), f"↓ {fmt_rate(pc.get('down'))}", 20, GREEN)
    p.text((x + half + 30, y + 56), f"↑ {fmt_rate(pc.get('up'))}", 20, AMBER)
    disks = [dk for dk in pc.get("disks") or [] if dk.get("used") is not None]
    if disks:
        dk = max(disks, key=lambda dd: dd["used"])
        p.text((x + w, y + 56), f"{dk.get('mount', '')} {dk.get('free', 0):.0f} GB", 20, TEXT, anchor="ra")


def render(mode: str, data: PanelData, fonts: Fonts, size: tuple[int, int], pc_name="PC") -> Image.Image:
    img = {"video": render_video, "music": render_music}.get(mode, render_idle)(data, fonts, size, pc_name)
    if data.news and mode == "idle":                 # in the page's middle card, the side cards stay
        x0, x1 = news_idle_box(data, size)
        news_card(Painter(img, fonts), data.news, data.now, x0, 12, x1, size[1] - 12)
        info = img.info                              # the agent's own layers under the card go
        info.pop("meters", None)
        if info.get("anim") and x0 - info["anim"][4] < info["anim"][2] < x1:
            info.pop("anim")
        if info.get("clock") and x0 - info["clock"][2] < info["clock"][0] < x1:
            info.pop("clock")
        if info.get("scene") is not None and x0 - info["scene"].w < info["scene"].x < x1:
            info.pop("scene")
    return img


# ---------------- lcd_notifier's news (its news.py): one headline in a card ----------------
NEWS_X1 = {"idle": grid(0, 3)[1], "music": MUSIC_CARD[1]}   # left of the clock column (GLASS_CARDS)
def news_idle_box(data, size: tuple) -> tuple:
    """(x0, x1) of the idle news card: the two middle columns of the grid, on every page."""
    x0, x1 = grid(1, 2)
    return x0, min(x1, size[0] - GRID_M)


MUSIC_COL = GRID_W - MUSIC_SIDE[0] - 22    # render_music's right column (clock + tile), from the right edge (718)


def news_tile_box(size: tuple) -> tuple:
    """Music page: the news tile under the clock (x0, y0, x1, y1), the agenda card's place."""
    w, h = size
    rx = w - MUSIC_COL
    return rx - 16, 180, w - 24, h - 20


def news_head_image(news: dict, fonts: Fonts, width: int, logo_h: int, small: bool) -> Image.Image:
    """The first sliding line: the logo, then the section and the date beside it (transparent)."""
    key, logo = news_logo(news)
    img = Image.new("RGBA", (width, logo_h + 4), (0, 0, 0, 0))
    p = Painter(img, fonts)
    tx = 0
    if logo is not None:
        k = min(logo_h / logo.height, (150 if small else 200) / logo.width)
        lg = logo.resize((max(1, round(logo.width * k)), max(1, round(logo.height * k))), Image.LANCZOS)
        img.paste(lg, (0, (logo_h - lg.height) // 2), lg)
        tx = lg.width + (14 if small else 18)
    else:
        p.text((0, 4), news.get("source") or "", 24 if small else 30, TEXT, bold=True)
        tx = int(p.d.textlength(news.get("source") or "", font=fonts.get(24 if small else 30, True))) + 16
    fs = 17 if small else 20
    if news.get("kicker"):
        p.text((tx, 0), str(news["kicker"]).upper(), fs, ACCENT, bold=True, width=width - tx)
    if news.get("published"):
        d = datetime.fromtimestamp(float(news["published"]))
        p.text((tx, fs + 5), f"{d:%a} {d.day} {d:%b} · {d:%H:%M}", fs, GREY, width=width - tx)
    return img


def news_lines(news: dict, where: str, size: tuple, fonts: Fonts) -> list[tuple]:
    """The headline as sliding lines, title_lines' format: the logo line (a picture), the title, the
    description. where "video": the video panel's title place (size = the panel); "music": the tile
    under the clock (size = the whole page)."""
    p = Painter(Image.new("RGB", (8, 8)), fonts)
    if where == "video":
        w, h = size
        x, y, tw = 36, 64, w - 72
        logo_h, small, tsz, tlh, tmax, dsz, dlh, dmax = 48, False, 40, 48, 2, 26, 32, 2
    else:
        x0, y0, x1, y1 = news_tile_box(size)
        x, y, tw = x0 + 22, y0 + 18, x1 - x0 - 44
        logo_h, small, tsz, tlh, tmax, dsz, dlh, dmax = 38, True, 30, 36, 3, 22, 28, 4
    out = [(news_head_image(news, fonts, tw, logo_h, small), 0, TEXT, False, x, y, tw)]
    y += logo_h + (16 if small else 18)
    for line in _wrap_font(p, str(news.get("title") or ""), fonts.get(tsz, True), tw, tmax):
        out.append((line, tsz, TEXT, True, x, y, tw))
        y += tlh
    y += 8
    dmax = min(dmax, 6 - len(out))                 # the agent has 6 layers for them (NEWS_LINES)
    for line in _wrap_font(p, str(news.get("desc") or ""), fonts.get(dsz, False), tw, dmax):
        out.append((line, dsz, (176, 186, 196), False, x, y, tw))
        y += dlh
    return out


def news_tile(p: Painter, news: dict, size: tuple, fonts: Fonts, lines: bool) -> None:
    """Music page: the tile's card (the logo big and blurred) and, without title layers, its lines."""
    x0, y0, x1, y1 = news_tile_box(size)
    w, h = x1 - x0, y1 - y0
    card = Image.new("RGBA", (w, h), NEWS_CARD + (255,))
    key, logo = news_logo(news)
    if logo is not None:
        card.alpha_composite(_news_glow(key, logo, w, h))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 18, fill=255)
    p.img.paste(card.convert(p.img.mode), (x0, y0), mask)
    p.d.rounded_rectangle((x0, y0, x1, y1), 18, outline=(70, 80, 92), width=1)
    count, pos = int(news.get("count") or 0), int(news.get("pos") or 0)
    for i in range(count if count > 1 else 0):
        cx = x0 + 27 + i * 14
        p.d.ellipse((cx - 4, y1 - 22, cx + 4, y1 - 14), fill=TEXT if i == pos - 1 else DIM)
    if lines:
        draw_title_lines(p, news_lines(news, "music", p.img.size, fonts))
NEWS_CARD = (16, 22, 30)
_news_cache: dict = {}   # (feed, logo digest[, w, h]) -> decoded logo / its blurred card background


def news_logo(news: dict) -> tuple:
    """(cache key, the headline's logo RGBA) from its PNG in base64, decoded once; (None, None) without one."""
    b64 = news.get("logo") or ""
    if not b64:
        return None, None
    import base64
    import hashlib
    key = (news.get("feed"), hashlib.sha1(b64.encode()).hexdigest())
    if key not in _news_cache:
        import io
        if len(_news_cache) > 16:
            _news_cache.clear()
        try:
            _news_cache[key] = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGBA")
        except Exception:  # noqa: BLE001 - a bad picture: no logo
            _news_cache[key] = None
    return key, _news_cache[key]


def _news_glow(key: tuple, logo: Image.Image, w: int, h: int) -> Image.Image:
    """The logo big, blurred and faint: the card's background (RGBA, w x h), made once per size."""
    gk = key + (w, h)
    if gk in _news_cache:
        return _news_cache[gk]
    from PIL import ImageFilter
    k = min(w * 0.75 / logo.width, h * 1.1 / logo.height)
    big = logo.resize((max(1, round(logo.width * k)), max(1, round(logo.height * k))), Image.LANCZOS)
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    layer.paste(big, (w - big.width + w // 12, (h - big.height) // 2), big)
    layer = layer.filter(ImageFilter.GaussianBlur(18))
    layer.putalpha(layer.getchannel("A").point(lambda a: a * 24 // 100))
    _news_cache[gk] = layer
    return layer


def _wrap_font(p: Painter, s: str, font, width: int, max_lines: int) -> list[str]:
    """Words of s on at most max_lines lines of width px with this font; the last cut with "…"."""
    lines, cur = [], ""
    for word in s.split():
        t = f"{cur} {word}".strip()
        if cur and p.d.textlength(t, font=font) > width:
            lines.append(cur)
            cur = word
            if len(lines) == max_lines:
                last = lines[-1]
                while " " in last and p.d.textlength(last + "…", font=font) > width:
                    last = last.rsplit(" ", 1)[0]
                lines[-1] = last + "…"
                return lines
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def news_card(p: Painter, news: dict, now: datetime, x0: int, y0: int, x1: int, y1: int,
              clock: bool = False) -> None:
    """A card: logo, section, date and time, the title (bold, up to 3 lines), the description, the
    item's place in its feed; the logo big and blurred behind it all. clock: the time top right (video
    mode, whose panel it replaces; the other pages keep their own clock)."""
    _I = Image
    w, h = x1 - x0, y1 - y0
    card = _I.new("RGBA", (w, h), NEWS_CARD + (255,))
    key, logo = news_logo(news)
    if logo is not None:
        card.alpha_composite(_news_glow(key, logo, w, h))
    mask = _I.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 22, fill=255)
    p.img.paste(card.convert(p.img.mode), (x0, y0), mask)
    p.d.rounded_rectangle((x0, y0, x1, y1), 22, outline=(70, 80, 92), width=1)
    x = x0 + 30
    lx = x
    if logo is not None:                             # 64 px high, at most 260 wide
        k = min(64 / logo.height, 260 / logo.width)
        small = logo.resize((max(1, round(logo.width * k)), max(1, round(logo.height * k))), _I.LANCZOS)
        p.img.paste(small, (x, y0 + 24 + (64 - small.height) // 2), small)
        lx = x + small.width + 22
    else:
        p.text((x, y0 + 34), news.get("source") or "", 30, TEXT, bold=True)
        lx = x + int(p.d.textlength(news.get("source") or "", font=p.f.get(30, True))) + 22
    if news.get("kicker"):
        p.text((lx, y0 + 28), str(news["kicker"]).upper(), 22, ACCENT, bold=True, width=x1 - lx - (150 if clock else 30))
    if news.get("published"):
        d = datetime.fromtimestamp(float(news["published"]))
        p.text((lx, y0 + 56), f"{d:%a} {d.day} {d:%b} · {d:%H:%M}", 24, GREY)
    if clock:
        p.text((x1 - 30, y0 + 24), now.strftime("%H:%M"), 40, TEXT, bold=True, anchor="ra")
    tw = x1 - 30 - x
    tf = p.f.get(44, True)
    ty = y0 + 116
    for i, line in enumerate(_wrap_font(p, str(news.get("title") or ""), tf, tw, 3)):
        p.d.text((x, ty), line, font=tf, fill=TEXT)
        ty += 50
    df = p.f.get(28, False)
    dy = ty + 14
    room = max(0, (y1 - 40 - dy) // 34)
    for line in _wrap_font(p, str(news.get("desc") or ""), df, tw, room) if room else []:
        p.d.text((x, dy), line, font=df, fill=(176, 186, 196))
        dy += 34
    count, pos = int(news.get("count") or 0), int(news.get("pos") or 0)
    if count > 1:
        for i in range(count):
            cx = x + 5 + i * 16
            p.d.ellipse((cx - 5, y1 - 31, cx + 5, y1 - 21), fill=TEXT if i == pos - 1 else DIM)
        p.text((x1 - 30, y1 - 26), f"{news.get('source') or ''}  {pos}/{count}".strip(), 18, DIM, bold=True,
               anchor="rm")


def bgra(img: Image.Image) -> bytes:
    """Raw premultiplied BGRA, the overlay format mpv takes."""
    img = img.convert("RGBA")
    r, g, b, a = img.split()
    if a.getextrema() != (255, 255):
        from PIL import ImageChops
        r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (b, g, r, a)).tobytes()
