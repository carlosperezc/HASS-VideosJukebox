"""The Sound page: the equalizer of the videos played on the bar screen (mvpi/eq.py, through its agent).

  keys    six presets (deck.eq.presets), EQ on/off, back to the music page
  dial 1  volume, as on the music page       dials 2, 3, 4  bass, mid, treble
  holding dial 2 opens this page from any other, and goes back to music; holding dial 3 or 4: 0 dB

config.yaml, deck.eq (optional; `eq: false` = no Sound page):
  presets:                    # up to 6; dB, -10 to 10; a band left out is 0
    - {label: Bass, bass: 6}

Key pictures of an icon set: eq_<label> (eq_bass), eq_on / eq_off; without them the text is drawn in its frame.
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

from PIL import Image

from mvpi import eq
from mvpi.panel import Fonts

from . import ui
from .iconset import slug

PRESETS = [
    {"label": "Flat"},
    {"label": "Bass", "bass": 6},
    {"label": "Rock", "bass": 4, "mid": -2, "treble": 3},
    {"label": "Vocal", "bass": -2, "mid": 4, "treble": 1},
    {"label": "Bright", "treble": 5},
    {"label": "Soft", "mid": -1, "treble": -4},
]
KEEP_S = 2            # after a change, the agent's (older) answers are not shown for this long


class EqPage:
    name = "Sound"
    own_dials = True          # dial 4 is treble here, not "turn the pages"; dial 1 is the deck's volume

    def __init__(self, cfg: dict | None, fonts: Fonts, agent: Callable[..., Awaitable]):
        self.fonts, self.agent = fonts, agent
        self.presets = [(str(p.get("label") or "?"), {b: eq.clean(p)[b] for b in eq.BANDS})
                        for p in ((cfg or {}).get("presets") or PRESETS)[:6]]
        self.eq = dict(eq.FLAT)
        self.ok = False                       # the agent answers and has an equalizer
        self.changed_at = 0.0
        self.active: tuple[str, float] | None = None      # the band being turned
        self._sender: asyncio.Task | None = None

    # ---------------------------------------------------------------- the agent
    def update(self, status: dict | None):
        """The agent's /status, read by the deck every second."""
        new = (status or {}).get("eq")
        self.ok = isinstance(new, dict)
        if self.ok and time.time() - self.changed_at > KEEP_S and (self._sender is None or self._sender.done()):
            self.eq = eq.clean(new)

    def _set(self, **new):
        self.eq = eq.clean(new, self.eq)
        self.changed_at = time.time()
        if self._sender is None or self._sender.done():
            self._sender = asyncio.get_running_loop().create_task(self._send())

    async def _send(self):
        """One request at a time, always the latest settings."""
        sent = None
        while self.eq != sent:
            sent = dict(self.eq)
            if await self.agent("POST", "/eq", sent) is None:
                self.ok = False
                self.changed_at = 0.0         # show what the agent really has
                return

    # ---------------------------------------------------------------- the deck's page
    async def refresh(self):
        pass                                  # update() gets it with the video's status

    def playing(self) -> bool:
        return False

    async def press(self, i: int):
        if i == 6 and self.ok:
            self._set(on=not self.eq["on"])
        elif i < len(self.presets) and self.ok:
            self._set(on=True, **self.presets[i][1])

    def dial_turn(self, i: int, steps: int):
        if self.ok and 1 <= i <= 3:
            band = eq.BANDS[i - 1]
            self.active = (band, time.time())
            self._set(on=True, **{band: self.eq[band] + steps})

    def dial_push(self, i: int, pressed: bool):
        return None                           # dials 2-4 are held: the controller calls hold()

    def hold(self, i: int):
        """Dial 3 or 4 held: that band back to 0 dB."""
        if self.ok and i in (2, 3):
            band = eq.BANDS[i - 1]
            self.active = (band, time.time())
            self._set(**{band: 0})

    def touch(self, kind: str, x: int):
        return None

    def preset(self) -> str:
        """The name of the preset these settings are, or "Custom"."""
        cur = {b: self.eq[b] for b in eq.BANDS}
        return next((label for label, p in self.presets if p == cur), "Custom")

    def key_images(self) -> list[Image.Image]:
        f, on = self.fonts, self.eq["on"]
        now = self.preset() if self.ok and on else None
        out = []
        for label, _ in self.presets:
            sel = label == now
            pic = ui.set_key("eq_" + slug(label), sel, dim=not self.ok)
            out.append(pic if pic is not None else
                       ui.key_text(f, label, "selected" if sel else "", on=sel, dim=not self.ok,
                                   tint="blue" if sel else "slate", framed=True))
        while len(out) < 6:
            out.append(ui.key_blank())
        pic = ui.set_key("eq", on, dim=not self.ok)
        out.append(pic if pic is not None else
                   ui.key_text(f, "EQ", "on" if on else "off", on=on, dim=not self.ok,
                               tint="green" if on else "slate", framed=True))
        out.append(ui.key_icon(f, "back", "Back", tint="slate", off_tint=None, framed=True))
        return out

    def strip(self, acts: list, volume: dict, video: bool) -> Image.Image:
        """volume: the music page's strip state, for its volume dial."""
        head = "No answer from the bar screen" if not self.ok else \
            "Sound · " + (self.preset() if self.eq["on"] else "off")
        active = self.active[0] if self.active and time.time() - self.active[1] < 2 else None
        return ui.eq_strip(self.fonts, {
            **volume, "head": head, "note": "" if video or not self.ok else "Videos only: music is not changed",
            "acts": acts, "on": self.eq["on"] and self.ok, "max": eq.MAX_DB,
            "bands": [(b.capitalize(), self.eq[b], b == active) for b in eq.BANDS]})
