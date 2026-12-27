"""Draw the Stream Deck + screens as a PNG (keys, touch strip, dials), with made-up data.

python pi-player/tools/deck_preview.py [out.png] [icon set: forge (default) | none]
"""
import asyncio
import io
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from mvdeck import ui                              # noqa: E402
from mvdeck.controller import Config, Controller   # noqa: E402
from mvdeck.iconset import IconSet                 # noqa: E402
from mvpi.panel import Fonts, TEXT, GREY           # noqa: E402
from test_deck import FakeMA, FakeSurface          # noqa: E402


def fake_cover():
    """A made-up album cover: a neon sunset over a city skyline."""
    img = Image.new("RGB", (480, 480))
    d = ImageDraw.Draw(img)
    for y in range(480):
        t = y / 479
        d.line((0, y, 480, y), fill=(int(40 + 215 * t), int(20 + 90 * t * t), int(110 + 60 * (1 - t))))
    d.ellipse((150, 170, 330, 350), fill=(255, 190, 80))
    for k, y in enumerate(range(250, 350, 14)):
        d.rectangle((140, y, 340, y + 5 + k), fill=(int(40 + 215 * y / 479), int(20 + 90 * (y / 479) ** 2), 140))
    import random
    rnd = random.Random(4)
    x = 0
    while x < 480:
        w, h = rnd.randint(24, 60), rnd.randint(60, 200)
        d.rectangle((x, 480 - h, x + w, 480), fill=(18, 12, 40))
        for wy in range(480 - h + 8, 470, 14):
            for wx in range(x + 5, x + w - 5, 10):
                if rnd.random() < 0.35:
                    d.rectangle((wx, wy, wx + 3, wy + 5), fill=(255, 220, 120))
        x += w + 2
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


MUSIC_DIALS = ["volume / mute", "seek / next page", "queue / jump", "playlists / add"]
PC_DIALS = ["PC volume / mute", "– / next page", "–", "pages"]


def device(surf: FakeSurface, fonts: Fonts, caption: str, dials=MUSIC_DIALS) -> Image.Image:
    W, H = 900, 640
    img = Image.new("RGB", (W, H), (24, 24, 26))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((10, 40, W - 10, H - 10), 30, fill=(40, 40, 44))
    d.text((20, 10), caption, fill=TEXT, font=fonts.get(20, True))
    for i in range(8):
        x, y = 50 + (i % 4) * 205, 60 + (i // 4) * 145
        if i in surf.keys:
            img.paste(surf.keys[i], (x, y))
    img.paste(surf.strip, (50, 360))
    for k in range(4):
        cx = 150 + k * 200
        d.ellipse((cx - 50, 490, cx + 50, 590), fill=(70, 70, 76), outline=(110, 110, 118), width=4)
        d.text((cx, 610), dials[k],
               fill=GREY, font=fonts.get(15), anchor="mm")
    return img


async def shots():
    fonts = Fonts()
    out = []
    ma = FakeMA()
    ma.queues["salon"]["current_item"]["media_item"]["name"] = "Midnight City"
    ma.queues["salon"]["current_item"]["media_item"]["artists"] = [{"name": "M83"}]
    ma.queues["salon"]["current_item"]["duration"] = 243
    ma.queues["salon"]["elapsed_time"] = 97
    ma.queues["salon"]["shuffle_enabled"] = True
    ma.players_ += [{"player_id": "p%d" % i, "display_name": n, "available": True, "state": "idle"}
                    for i, n in enumerate(["Chambre principale", "Room", "Samsung M7", "télévision"])]

    def ctl():
        surf = FakeSurface()
        c = Controller(Config(default_player="Salon", state_file="nul" if sys.platform == "win32" else "/dev/null"),
                       ma, surf, fonts)
        return c, surf

    c, surf = ctl()
    await c.refresh()
    c.cover = fake_cover()
    c.draw()
    out.append(device(surf, fonts, "Music: playing"))

    c, surf = ctl()
    await c.refresh()
    c.cover = fake_cover()
    c.vol_target, c.vol_at = 34, time.time()
    c.qcur, c.qcur_at, c.qcur_item = 3, time.time(), {"media_item": {"name": "Wait", "artists": [{"name": "M83"}]}}
    c.lists, c.lcur, c.lcur_at = ma.lists, 0, time.time()
    c.draw()
    out.append(device(surf, fonts, "Turning dials: volume, queue, playlists"))

    c, surf = ctl()
    await c.refresh()
    c.page = "speakers"
    c.draw()
    out.append(device(surf, fonts, "Speakers (from the speaker key)"))

    import yaml
    from test_deck import FakeHA
    from mvdeck.pcpage import PcPage
    keys = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))["deck"]["pc"]["keys"]
    for on, caption in ((True, "PC page (push dial 2): PC on"), (False, "PC page: PC off, its keys greyed out")):
        ha = FakeHA(on)
        ha.st.update({"switch.0x000d6ffffefc326b": {"state": "on"}, "light.wled_cadre": {"state": "unavailable"},
                      "light.wled_bureau_2": {"state": "off"}})
        for k in keys:
            if k["entity"].startswith("button.hackintosh"):
                ha.st[k["entity"]] = {"state": "unknown" if on else "unavailable"}
        if on:
            a = ha.st["sensor.hackintosh_media_title"]["attributes"]
            a.update(title="Everything In Its Right Place", artist="Radiohead", album="Kid A", position=74,
                     duration=251, position_at=time.time())
        surf = FakeSurface()
        page = PcPage({"keys": keys, "media": "hackintosh"}, ha, None, fonts)
        c = Controller(Config(state_file="nul" if sys.platform == "win32" else "/dev/null"), ma, surf, fonts, page)
        await c.refresh()
        page.art = fake_cover() if on else None
        c.page = "PC"
        c.draw()
        out.append(device(surf, fonts, caption, PC_DIALS))

    from test_deck import VIDEO, sound_env               # the Sound page
    with tempfile.TemporaryDirectory() as tmp:
        _, surf, c, _ = sound_env(Path(tmp), VIDEO)
        await c.refresh()
        c.page = "Sound"
        await c.eq.press(2)
        await c.eq._sender
        c.dial_turn(3, 0)
        c.draw()
        out.append(device(surf, fonts, "Sound page: the videos' equalizer",
                          ["volume", "bass", "mid", "treble"]))

    from mvdeck.pcpage import HaPage                     # a Home Assistant page (deck.pages)
    ha = FakeHA(True)
    ha.st.update({"light.salon": {"state": "on"}, "light.cuisine": {"state": "off"}, "light.chambre": {"state": "on"},
                  "switch.cafe": {"state": "off"}, "switch.tv": {"state": "on"}, "scene.film": {"state": "x"},
                  "script.bonne_nuit": {"state": "off"}, "light.garage": {"state": "unavailable"}})
    lights = HaPage({"name": "Maison", "keys": [
        {"label": "Salon", "entity": "light.salon"}, {"label": "Cuisine", "entity": "light.cuisine"},
        {"label": "Chambre", "entity": "light.chambre"}, {"label": "Garage", "entity": "light.garage"},
        {"label": "Café", "entity": "switch.cafe"}, {"label": "TV", "entity": "switch.tv"},
        {"label": "Film", "entity": "scene.film"}, {"label": "Bonne nuit", "entity": "script.bonne_nuit"}]},
        ha, None, fonts)
    surf = FakeSurface()
    c = Controller(Config(state_file="nul" if sys.platform == "win32" else "/dev/null"), ma, surf, fonts, None, [lights])
    c.page = "Maison"
    await c.refresh()
    c.draw()
    out.append(device(surf, fonts, "Home Assistant page (deck.pages)", ["–", "– / next page", "–", "pages"]))

    W = out[0].width
    sheet = Image.new("RGB", (W, sum(i.height for i in out)), (24, 24, 26))
    y = 0
    for i in out:
        sheet.paste(i, (0, y))
        y += i.height
    return sheet


if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else str(ROOT.parent / "docs" / "images" / "deck-preview.png")
    ui.use_icons(IconSet.load(sys.argv[2] if len(sys.argv) > 2 else "forge"))
    asyncio.run(shots()).save(dest)
    print(dest)
