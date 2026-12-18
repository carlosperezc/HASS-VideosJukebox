"""Draw the info panel's layouts with sample data, as the bar screen would show them.

    python pi-player/tools/preview.py [output folder]

Writes idle.png, video.png (video area shown as a grey box) and music.png at 1920x462.
"""

import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mvpi.panel import Fonts, PanelData, render  # noqa: E402

PC = {
    "cpu": 23.4, "cores": [15, 6, 51, 5, 39, 10, 21, 16, 11, 6, 12, 3, 10, 8, 92, 14],
    "ram": 33.4, "ram_used": 21.3, "ram_total": 63.9, "down": 1530.2, "up": 48.0,
    "disks": [{"mount": "C:", "label": "WINDOWS", "used": 69.0, "free": 288.5},
              {"mount": "D:", "label": "WINDATA", "used": 75.5, "free": 233.2},
              {"mount": "F:", "label": "ALMACEN", "used": 73.9, "free": 1459.2},
              {"mount": "I:", "label": "COMMONDATA", "used": 76.3, "free": 221.2},
              {"mount": "J:", "label": "CATALINA", "used": 91.7, "free": 77.0}],
    "top_cpu": [{"name": "Rainmeter.exe", "cpu": 4.1, "mem_mb": 140},
                {"name": "python.exe", "cpu": 3.7, "mem_mb": 33},
                {"name": "msedgewebview2.exe", "cpu": 1.5, "mem_mb": 120},
                {"name": "Dropbox.exe", "cpu": 0.9, "mem_mb": 512},
                {"name": "vmmemWSL", "cpu": 0.2, "mem_mb": 1574}],
}
VIDEO = {"kind": "video", "artist": "a-ha", "title": "Take On Me", "year": 1985, "mix": "80s",
         "position": 83, "duration": 227,
         "up_next": ["Tears for Fears – Everybody Wants to Rule the World", "Madonna – Like a Prayer",
                     "Talk Talk – It's My Life"]}


def cover() -> Image.Image:
    img = Image.new("RGB", (400, 400), (31, 71, 102))
    d = ImageDraw.Draw(img)
    for i in range(0, 400, 40):
        d.ellipse((i // 2, i // 2, 400 - i // 2, 400 - i // 2), outline=(79, 195, 247), width=3)
    return img


MUSIC = {"player": "Bar screen", "title": "Bohemian Rhapsody", "artist": "Queen",
         "album": "A Night at the Opera (2011 Remaster)", "position": 201, "duration": 354,
         "state": "playing", "cover": cover()}


WX = {"cond": "partlycloudy", "place": "Laval", "temp": -1, "unit": "°C", "feels": -3.9, "humidity": 78,
      "pressure": 1019, "pressure_unit": "hPa", "wind": 8.1, "wind_unit": "km/h", "bearing": 112,
      "visibility": 10, "visibility_unit": "km", "clouds": 75, "hi": 1, "lo": -6, "precip": 20,
      "sunrise": "07:27", "sunset": "16:15", "night": False}


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    fonts = Fonts()
    now = datetime(2026, 12, 17, 20, 41)
    import math
    net = [(800 + 700 * math.sin(i / 9) + (2400 if i == 100 else 0), 40 + 30 * math.cos(i / 5)) for i in range(120)]
    render("idle", PanelData(now=now, pc=PC, weather="-4 °C, cloudy", wx=WX, net=net), fonts, (1920, 480),
           "HACKINTOSH").save(out / "idle.png")
    import random
    rnd = random.Random(2)
    hist = []
    for i in range(120):
        cores = tuple(max(0, min(100, 10 + 25 * math.sin(i / 7 + k) + rnd.random() * 20)) for k in range(16))
        hist.append((sum(cores) / 16, cores))
    pc2 = dict(PC, freq=3600, swap=1.4, procs=456, boot="2026-12-17T11:57:01+00:00",
               top_ram=[{"name": "vmmemWSL", "mem_mb": 1565}, {"name": "explorer.exe", "mem_mb": 597},
                        {"name": "MsMpEng.exe", "mem_mb": 540}, {"name": "Dropbox.exe", "mem_mb": 538},
                        {"name": "claude.exe", "mem_mb": 493}],
               disks=[dict(d, total=round(d["free"] / (1 - d["used"] / 100), 1)) for d in PC["disks"]])
    render("idle", PanelData(now=now, pc=pc2, cpu_hist=hist, page=1), fonts, (1920, 480),
           "HACKINTOSH").save(out / "idle-pc.png")
    screen = Image.new("RGB", (1920, 462), (0, 0, 0))
    vid = Image.new("RGB", (820, 462), (60, 60, 60))
    ImageDraw.Draw(vid).text((410, 231), "music video (820x462)", fill=(200, 200, 200), anchor="mm",
                             font=fonts.get(30))
    screen.paste(vid, (0, 0))
    screen.paste(render("video", PanelData(now=now, pc=PC, video=VIDEO), fonts, (1100, 462), "HACKINTOSH"),
                 (820, 0))
    screen.save(out / "video.png")
    render("music", PanelData(now=now, pc=PC, music=MUSIC), fonts, (1920, 462), "HACKINTOSH").save(out / "music.png")
    render("idle", PanelData(now=now, pc=None, toast=("MV Jukebox", "No videos for mix 'Rock'")), fonts,
           (1920, 462), "HACKINTOSH").save(out / "idle-pc-off.png")
    print("Wrote", ", ".join(str(p) for p in sorted(out.glob("*.png"))))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "preview"))
