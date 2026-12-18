"""The info panel, drawn with Pillow.

Three layouts:
  idle   1920 wide: clock, the PC's CPU/RAM/network, disks and top processes
  video  the area beside the video (1100 wide): what the jukebox plays, up next, a PC strip
  music  1920 wide: what Music Assistant plays on this Pi (cover, title, progress), PC column
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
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

    @lru_cache(maxsize=64)
    def get(self, size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        path = self.bold if bold else self.regular
        return ImageFont.truetype(path, size) if path else ImageFont.load_default(size)


@dataclass
class PanelData:
    now: datetime = field(default_factory=datetime.now)
    pc: dict | None = None          # see ha.HomeAssistant.pc()
    video: dict | None = None       # the jukebox's meta for the playing item, + position
    music: dict | None = None       # Music Assistant on this Pi: title, artist, album, position, duration, cover
    toast: tuple[str, str] | None = None
    weather: str = ""
    wx: dict | None = None          # weather details for the gadget layout (ha.weather_info)
    net: list = field(default_factory=list)   # recent (down, up) kB/s, oldest first
    cpu_hist: list = field(default_factory=list)   # recent (cpu %, (core %, ...)), oldest first
    page: int = 0                   # idle layout: 0 clock/weather/calendar, 1 PC details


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


def toast(p: Painter, data: PanelData, w):
    if not data.toast:
        return
    title, msg = data.toast
    p.d.rounded_rectangle((20, 16, w - 20, 92), 16, fill=(60, 30, 40))
    p.text((44, 54), title, 26, RED, bold=True, anchor="lm", width=w // 3)
    p.text((44 + min(w // 3, 360) + 20, 54), msg, 26, TEXT, anchor="lm", width=w - 120 - min(w // 3, 360))


# ---------------------------------------------------------------- layouts

def render_idle(data: PanelData, fonts: Fonts, size=(1920, 462), pc_name="PC") -> Image.Image:
    """Desktop-gadget style: analog clock and date | weather | network | PC; or the PC details page."""
    from . import gadgets as g
    w, h = size
    img = Image.new("RGB", size, (6, 8, 12))
    p = Painter(img, fonts)
    if data.page == 1 and data.pc:
        g.pc_page(p, data, pc_name, w, h)
        toast(p, data, w)
        return img
    cs = min(300, h - 190)
    g.analog_clock(img, data.now, 200, 22 + cs // 2, cs)
    g.big_date(p, data.now, 200, 22 + cs + 14)
    sep = (34, 40, 50)
    for sx in (400, 925, 1395):
        p.d.line((sx, 30, sx, h - 30), fill=sep, width=1)
    g.weather_block(p, data.wx, data.now, 430, 18, 465, h - 36)
    g.net_meter(p, data.pc, data.net, 950, 20, 420, h - 40)
    g.pc_summary(p, data.pc, pc_name, 1420, 20, w - 1450, h - 40)
    toast(p, data, w)
    return img


def render_video(data: PanelData, fonts: Fonts, size=(1100, 462), pc_name="PC") -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, BG)
    p = Painter(img, fonts)
    v = data.video or {}
    x = 36
    kind = {"bumper": "TV BREAK", "episode": "TV"}.get(v.get("kind", ""), "NOW PLAYING")
    head = f"{kind} · {v['mix']}" if v.get("mix") else kind
    p.text((x, 28), head, 22, ACCENT, bold=True, width=w - 240)
    p.text((w - 36, 28), data.now.strftime("%H:%M"), 34, TEXT, bold=True, anchor="ra")
    p.text((x, 70), v.get("artist") or "", 44, TEXT, bold=True, width=w - 72)
    title = v.get("title") or ""
    if v.get("year"):
        title = f"{title}  ({v['year']})"
    p.text((x, 128), title, 36, ACCENT, width=w - 72)
    p.progress(x, 192, w - 72, v.get("position"), v.get("duration"))
    up = v.get("up_next") or []
    if up:
        p.text((x, 236), "UP NEXT", 20, GREY, bold=True)
        for i, line in enumerate(up[:3]):
            p.text((x, 266 + i * 30), line, 24, GREY, width=w - 72)
    pc_strip(p, data.pc, 20, h - 92, w - 40, 76, pc_name)
    toast(p, data, w)
    return img


def render_music(data: PanelData, fonts: Fonts, size=(1920, 462), pc_name="PC") -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, BG)
    p = Painter(img, fonts)
    m = data.music or {}
    side = h - 60
    cover = m.get("cover")
    if isinstance(cover, Image.Image):
        img.paste(cover.convert("RGB").resize((side, side)), (30, 30))
    else:
        p.card(30, 30, side, side)
        p.text((30 + side // 2, 30 + side // 2), "♪", 160, DIM, anchor="mm")
    x = 30 + side + 44
    col = 470                                    # right column: clock + PC
    tw = w - x - col - 40
    p.text((x, 50), f"MUSIC · {m['player']}" if m.get("player") else "MUSIC", 22, ACCENT, bold=True,
           width=tw)
    p.text((x, 96), m.get("title") or "", 56, TEXT, bold=True, width=tw)
    p.text((x, 172), m.get("artist") or "", 40, ACCENT, width=tw)
    p.text((x, 228), m.get("album") or "", 30, GREY, width=tw)
    if m.get("state") == "paused":
        p.text((x, 282), "Paused", 26, AMBER, bold=True)
    p.progress(x, 340, tw, m.get("position"), m.get("duration"))
    rx = w - col
    p.text((rx, 30), data.now.strftime("%H:%M"), 84, TEXT, bold=True)
    p.text((rx + 4, 130), data.now.strftime("%a %d %b"), 26, GREY)
    pc = data.pc
    if pc:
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
    toast(p, data, w)
    return img


def render(mode: str, data: PanelData, fonts: Fonts, size: tuple[int, int], pc_name="PC") -> Image.Image:
    return {"video": render_video, "music": render_music}.get(mode, render_idle)(data, fonts, size, pc_name)


def bgra(img: Image.Image) -> bytes:
    """Raw premultiplied BGRA, the overlay format mpv takes."""
    img = img.convert("RGBA")
    r, g, b, a = img.split()
    if a.getextrema() != (255, 255):
        from PIL import ImageChops
        r, g, b = (ImageChops.multiply(c, a) for c in (r, g, b))
    return Image.merge("RGBA", (b, g, r, a)).tobytes()
