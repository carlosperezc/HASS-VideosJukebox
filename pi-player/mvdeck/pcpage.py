"""Home Assistant pages for the deck.

HaPage: 8 keys driving Home Assistant entities (deck.pages in the config, one entry per page):
  pages:
    - name: Lights
      keys:
        - {label: Salon, entity: light.salon}
        - {label: Scene, entity: scene.movie}

PcPage (deck.pc): the same keys, plus the PC's now playing and volume on the strip and dial 1.

The "PC" page: Home Assistant buttons (lights, switches, the PC's app launchers) and the PC's
now playing and volume from PC Monitor (X:\\PC_Monitor\\pccontrol.py).

An entity that is unavailable (the PC is off, a light unplugged) greys its key out and ignores presses.

config.yaml, deck.pc:
  keys:                       # up to 8, left to right, top row first
    - {label: Claude, entity: button.hackintosh_launch_claude}            # button: press
    - {label: Écrans, entity: switch.0x000d6ffffefc326b}                  # switch/light/...: toggle
    - {label: Bureau, entity: light.wled_bureau_2,
       then: [{http: "http://wled.local/json/state", json: {ps: 5}}]}  # extra steps after the press
    - {label: X, entity: script.y, service: script.turn_on}               # any service, entity as target
  media: hackintosh           # PC Monitor's node: sensor.<node>_media_title, image.<node>_media_art, ...
  volume_step: 2

Dials: 1 the PC's volume (push: mute); 2 (push) is the deck's next page (hold: Sound). The strip: the PC's now playing; tap above dial 1 = previous,
2-3 = play/pause, 4 = next.
"""
from __future__ import annotations

import asyncio
import io
import logging
import time

import aiohttp
from PIL import Image, ImageDraw

from mvpi.panel import ACCENT, AMBER, BG, CARD, DIM, GREY, TEXT, Fonts, Painter, fmt_time

from . import ui

log = logging.getLogger("mvdeck.pc")

OFF_STATES = ("unavailable", "unknown", None)

# Home Assistant domain -> (icon, tile colour when on, when off). A key's `color:` / `icon:` override them.
DOMAIN_LOOK = {
    "light": ("bulb", "yellow", "slate"),
    "switch": ("power", "green", "slate"),
    "input_boolean": ("power", "green", "slate"),
    "fan": ("power", "teal", "slate"),
    "button": ("dot", "blue", "blue"),
    "input_button": ("dot", "blue", "blue"),
    "scene": ("star", "purple", "purple"),
    "script": ("bolt", "purple", "purple"),
    "cover": ("dot", "teal", "slate"),
}


# Domains whose keys are on or off: an icon set's _on / _off pictures.
TOGGLES = ("light", "switch", "input_boolean", "fan", "cover", "media_player", "climate")


class HaPage:
    """A page of up to 8 keys driving Home Assistant entities."""

    def __init__(self, cfg: dict, ha, session: aiohttp.ClientSession | None, fonts: Fonts, name: str = ""):
        self.cfg = cfg or {}
        self.name = str(self.cfg.get("name") or name or "Home")
        self.ha, self.session, self.fonts = ha, session, fonts
        self.keys_cfg = list(self.cfg.get("keys") or [])[:8]
        self.states: dict[str, dict | None] = {}
        self.msg: tuple[str, float] | None = None
        self.on_change = lambda: None

    def entities(self) -> list[str]:
        return [k["entity"] for k in self.keys_cfg if k.get("entity")]

    async def refresh(self):
        if self.ha:
            self.states = await self.ha.states(self.entities())

    def playing(self) -> bool:
        return False

    def dial_turn(self, i: int, steps: int):
        return None

    def dial_push(self, i: int, pressed: bool):
        return None

    def touch(self, kind: str, x: int):
        return None

    def strip(self, page_hint: str = "", acts: list | None = None) -> Image.Image:
        img = ui.strip_bg()
        p = Painter(img, self.fonts)
        if self.msg and self.msg[1] > time.time():
            p.text((400, 50), self.msg[0], 28, TEXT, bold=True, anchor="mm", width=760)
            return img
        p.text((400, 28), self.name, 28, TEXT, bold=True, anchor="mm", width=760)
        p.text((400, 60), page_hint, 15, ui.FAINT, anchor="mm", width=760)
        ui.actions(p, acts)
        return img

    def _sub(self, ent: str, ok: bool, state: str | None) -> str:
        if not ok:
            return "unavailable"
        if ent.split(".")[0] in ("script", "scene", "button", "input_button"):
            return ""                              # actions, not on/off things
        return "on" if state == "on" else "off" if state == "off" else ""


    def available(self, entity: str | None) -> bool:
        if not entity:
            return True
        st = self.states.get(entity)
        return bool(st) and st.get("state") not in ("unavailable", None)

    # ---------------------------------------------------------------- actions
    async def press(self, i: int):
        if i >= len(self.keys_cfg):
            return
        k = self.keys_cfg[i]
        ent = k.get("entity")
        if ent and not self.available(ent):
            self.say("%s is unavailable" % k.get("label", ent))
            return
        if k.get("service"):
            domain, svc = k["service"].split(".", 1)
            data = dict(k.get("data") or {})
        elif ent:
            dom = ent.split(".", 1)[0]
            domain, svc, data = {"button": ("button", "press"), "input_button": ("input_button", "press"),
                                 "script": ("script", "turn_on"), "scene": ("scene", "turn_on")}.get(
                dom, ("homeassistant", "toggle")) + ({},)
        else:
            domain = svc = None
            data = {}
        if domain:
            if ent:
                data.setdefault("entity_id", ent)
            if not await self.ha.call(domain, svc, data):
                self.say("%s failed" % k.get("label", ""))
                return
        for step in k.get("then") or []:
            await self._step(step)

    async def _step(self, step: dict):
        if step.get("http"):
            try:
                async with self.session.post(step["http"], json=step.get("json"),
                                             timeout=aiohttp.ClientTimeout(total=5)) as r:
                    if r.status >= 300:
                        log.warning("%s: HTTP %s", step["http"], r.status)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("%s: %s", step["http"], e)
        elif step.get("service"):
            domain, svc = step["service"].split(".", 1)
            await self.ha.call(domain, svc, dict(step.get("data") or {}))

    def say(self, text: str, secs: float = 3):
        self.msg = (text, time.time() + secs)

    def _state(self, ent: str) -> str | None:
        st = self.states.get(ent)
        return st.get("state") if st else None

    def key_images(self) -> list[Image.Image]:
        out = []
        for k in self.keys_cfg:
            ent = k.get("entity")
            ok = self.available(ent)
            state = self._state(ent) if ent else None
            on = state == "on"
            sub = k.get("sub") or ("" if not ent else self._sub(ent, ok, state))
            if k.get("image"):
                out.append(key_label(self.fonts, k.get("label", ""), sub, on=on, dim=not ok, icon=k.get("image")))
                continue
            pic = self._set_picture(k, ent, state, ok)
            if pic is not None:
                out.append(pic)
                continue
            glyph, tint_on, tint_off = DOMAIN_LOOK.get((ent or "").split(".")[0], ("dot", "blue", "blue"))
            tint = k.get("color") or (tint_on if on or tint_on == tint_off else tint_off)
            out.append(ui.key_ha(self.fonts, k.get("label", ""), sub, k.get("icon") or glyph, tint, dim=not ok))
        while len(out) < 8:
            out.append(ui.key_blank())
        return out

    @staticmethod
    def _set_picture(k: dict, ent: str | None, state: str | None, ok: bool) -> Image.Image | None:
        """The icon set's picture for this key: its `icon:`, else its label ("Écrans" -> switch_ecrans_on/_off).
        Switches (lights, switches...) take their on or off picture. None: drawn as before."""
        if not ui.ICONS:
            return None
        names = [k["icon"]] if k.get("icon") else [k.get("label", "")]
        toggle = (ent or "").split(".")[0] in TOGGLES
        for n in names:
            if n and ui.ICONS.has(n):
                return ui.set_key(n, (state == "on") if toggle else None, dim=not ok)
        return None


class PcPage(HaPage):
    def __init__(self, cfg: dict, ha, session: aiohttp.ClientSession | None, fonts: Fonts):
        super().__init__(cfg, ha, session, fonts, name="PC")
        node = self.cfg.get("media", "hackintosh")
        self.e_title = f"sensor.{node}_media_title"
        self.e_art = f"image.{node}_media_art"
        self.e_vol = f"number.{node}_volume"
        self.e_mute = f"switch.{node}_mute"
        self.e_btn = {a: f"button.{node}_media_{a}" for a in ("play_pause", "next", "previous")}
        self.step = int(self.cfg.get("volume_step", 2))
        self.art: bytes | None = None
        self.art_key: str | None = None
        self.vol_target: int | None = None
        self.vol_at = 0.0

    # ---------------------------------------------------------------- reading
    def entities(self) -> list[str]:
        return super().entities() + [self.e_title, self.e_art, self.e_vol, self.e_mute]

    def playing(self) -> bool:
        return ((self.states.get(self.e_title) or {}).get("attributes") or {}).get("state") == "playing"

    async def refresh(self):
        if not self.ha:
            return
        self.states = await self.ha.states(self.entities())
        art = self.states.get(self.e_art)
        key = None
        pic = ((art or {}).get("attributes") or {}).get("entity_picture")
        if art and art.get("state") not in OFF_STATES and pic:
            key = pic + "#" + str(art.get("state"))       # the URL stays the same when the cover changes
        if key != self.art_key:
            self.art_key = key
            self.art = await self._fetch(key.split("#")[0]) if key else None

    async def _fetch(self, path: str) -> bytes | None:
        url = path if path.startswith("http") else self.ha.url + path
        try:
            async with self.session.get(url, headers=self.ha.headers, ssl=self.ha.ssl,
                                        timeout=aiohttp.ClientTimeout(total=10)) as r:
                return await r.read() if r.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    def _sub(self, ent: str, ok: bool, state: str | None) -> str:
        if not ok and ent.split(".")[1].startswith(self.cfg.get("media", "hackintosh")):
            return "PC off"
        return super()._sub(ent, ok, state)

    def pc_online(self) -> bool:
        return self.available(self.e_title)

    async def media(self, action: str):
        ent = self.e_btn[action]
        if not self.pc_online():
            self.say("The PC is off")
            return
        await self.ha.call("button", "press", {"entity_id": ent})

    async def volume(self, steps: int):
        if not self.available(self.e_vol):
            self.say("The PC is off")
            return
        base = self.vol_target if self.vol_target is not None else int(float(self._state(self.e_vol) or 0))
        self.vol_target = max(0, min(100, base + steps * self.step))
        self.vol_at = time.time()
        target = self.vol_target
        await asyncio.sleep(0.25)
        if target == self.vol_target:
            await self.ha.call("number", "set_value", {"entity_id": self.e_vol, "value": target})

    async def mute(self):
        if not self.available(self.e_mute):
            self.say("The PC is off")
            return
        await self.ha.call("switch", "toggle", {"entity_id": self.e_mute})

    # ---------------------------------------------------------------- events from the controller
    def dial_turn(self, i: int, steps: int):
        if i == 0:
            return self.volume(steps)
        return None

    def dial_push(self, i: int, pressed: bool):
        if pressed and i == 0:
            return self.mute()
        return None

    def touch(self, kind: str, x: int):
        zone = min(3, max(0, int(x) // ui.ZONE))
        return self.media({0: "previous", 3: "next"}.get(zone, "play_pause"))

    # ---------------------------------------------------------------- drawing
    def strip(self, page_hint: str = "", acts: list | None = None) -> Image.Image:
        f = self.fonts
        img = ui.cover_bg(self.art if self.pc_online() else None)
        p = Painter(img, f)
        now = time.time()
        if self.msg and self.msg[1] > now:
            p.text((400, 50), self.msg[0], 28, TEXT, bold=True, anchor="mm", width=760)
            return img
        if not self.pc_online():
            p.text((400, 28), "PC is off", 26, TEXT, bold=True, anchor="mm")
            p.text((400, 60), page_hint, 15, ui.FAINT, anchor="mm")
            ui.actions(p, acts)
            return img
        st = self.states.get(self.e_title) or {}
        a = st.get("attributes") or {}
        # cover
        if self.art:
            try:
                art = Image.open(io.BytesIO(self.art)).convert("RGB")
                art.thumbnail((72, 72))
                img.paste(art, (4, 4))
            except OSError:
                pass
        x = 88
        playing = a.get("state") == "playing"
        if a.get("title"):
            p.text((x, 16), a.get("title"), 21, TEXT, bold=True, anchor="lm", width=460)
            p.text((x, 39), " — ".join(v for v in (a.get("artist"), a.get("album")) if v), 16, ui.SOFT,
                   anchor="lm", width=460)
            dur = float(a.get("duration") or 0)
            pos = float(a.get("position") or 0)
            if playing and a.get("position_at"):
                pos = min(dur or pos, pos + max(0, now - float(a["position_at"])))
            p.text((x, 63), fmt_time(pos), 15, ui.SOFT, anchor="lm")
            ui.sbar(p, x + 50, 58, 300, 10, pos / dur if dur else 0, on=playing)
            p.text((x + 410, 63), "-" + fmt_time(max(0, dur - pos)) if dur else "", 15, ui.SOFT, anchor="rm")
        else:
            p.text((x, 26), "Nothing playing on the PC", 22, ui.SOFT, bold=True, anchor="lm")
            p.text((x, 56), page_hint, 15, ui.FAINT, anchor="lm")
        # volume (right)
        vol = self.vol_target if self.vol_target is not None and now - self.vol_at < 3 else None
        if vol is None:
            self.vol_target = None
            try:
                vol = int(float(self._state(self.e_vol)))
            except (TypeError, ValueError):
                vol = None
        muted = self._state(self.e_mute) == "on"
        p.d.line((600, 8, 600, 75), fill=ui.SEP, width=1)
        p.text((612, 18), "PC volume" + ("  (muted)" if muted else ""), 15, (255, 214, 120) if muted else ui.SOFT, anchor="lm")
        p.text((788, 18), "%s%%" % vol if vol is not None else "–", 20, TEXT, bold=True, anchor="rm")
        ui.sbar(p, 612, 36, 176, 12, (vol or 0) / 100, on=not muted)
        p.text((612, 64), "tap: prev · play · next", 13, ui.FAINT, anchor="lm")
        ui.actions(p, acts)
        return img


def key_label(fonts: Fonts, label: str, sub: str, on: bool, dim: bool, icon: str | None = None) -> Image.Image:
    """A text key; `on` lights it amber (a light or switch that is on); `dim` greys it out."""
    if icon:
        try:
            img = ui.tile("grey" if dim else "slate")
            pic = Image.open(icon).convert("RGBA")
            pic.thumbnail((ui.KEY - 30, ui.KEY - 40))
            img.paste(pic, ((ui.KEY - pic.width) // 2, 10), pic)
            p = Painter(img, fonts)
            p.text((ui.KEY / 2, ui.KEY - 16), label, 15, DIM if dim else (AMBER if on else GREY), anchor="mm",
                   width=ui.KEY - 10)
            if dim:
                img = Image.blend(img, Image.new("RGB", img.size, BG), 0.6)
            return img
        except OSError:
            pass
    img = ui.key_text(fonts, label, sub, on=False, dim=dim).copy()      # (the cached key is shared)
    if on and not dim:
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((4, 4, ui.KEY - 5, ui.KEY - 5), 16, outline=AMBER, width=4)
        Painter(img, fonts).text((ui.KEY / 2, ui.KEY - 22), sub, 15, AMBER, anchor="mm")
    return img
