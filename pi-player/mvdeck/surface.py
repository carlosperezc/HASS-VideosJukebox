"""The real Stream Deck + through python-elgato-streamdeck (pip package `streamdeck`, >= 0.9.5).

The library reads the deck in its own thread; events are handed to the asyncio loop.
Unplugging is survived: the deck is looked for again every few seconds.
"""
from __future__ import annotations

import asyncio
import logging
import threading

from PIL import Image

log = logging.getLogger("mvdeck.surface")


class StreamDeckSurface:
    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop = loop
        self.deck = None
        self.threaded = True      # set_strip may be called from a worker thread (it takes the lock)
        self.ctrl = None          # set by the caller: receives key/dial_turn/dial_push/touch
        self.lock = threading.Lock()
        self.on_connect = None    # called (in the loop) after a deck was opened

    # ---------------------------------------------------------------- connection
    def open(self) -> bool:
        from StreamDeck.DeviceManager import DeviceManager
        for d in DeviceManager().enumerate():
            try:
                d.open()
            except Exception as e:  # noqa: BLE001 (busy, permissions)
                log.warning("cannot open %s: %s", getattr(d, "deck_type", lambda: "?")(), e)
                continue
            if not (d.is_visual() and d.dial_count() and d.is_touch()):
                log.info("skipping %s (not a Stream Deck +)", d.deck_type())
                d.close()
                continue
            d.reset()
            d.set_key_callback(self._key)
            d.set_dial_callback(self._dial)
            d.set_touchscreen_callback(self._touch)
            self.deck = d
            log.info("opened %s (serial %s, firmware %s)", d.deck_type(), d.get_serial_number(),
                     d.get_firmware_version())
            return True
        return False

    def connected(self) -> bool:
        d = self.deck
        try:
            return bool(d and d.connected())
        except Exception:  # noqa: BLE001
            return False

    def close(self):
        d, self.deck = self.deck, None
        if d:
            try:
                d.reset()
                d.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------- events (library thread)
    def _call(self, name, *args):
        if self.ctrl:
            self.loop.call_soon_threadsafe(lambda: getattr(self.ctrl, name)(*args))

    def _key(self, deck, key, state):
        self._call("key", int(key), bool(state))

    def _dial(self, deck, dial, event, value):
        from StreamDeck.Devices.StreamDeck import DialEventType
        if event == DialEventType.TURN:
            self._call("dial_turn", int(dial), int(value))
        elif event == DialEventType.PUSH:
            self._call("dial_push", int(dial), bool(value))

    def _touch(self, deck, event, value):
        from StreamDeck.Devices.StreamDeck import TouchscreenEventType
        kind = {TouchscreenEventType.SHORT: "short", TouchscreenEventType.LONG: "long",
                TouchscreenEventType.DRAG: "drag"}.get(event, "short")
        self._call("touch", kind, int(value.get("x", 0)), int(value.get("y", 0)), value.get("x_out"))

    # ---------------------------------------------------------------- drawing
    def set_key(self, i: int, img: Image.Image):
        from StreamDeck.ImageHelpers import PILHelper
        d = self.deck
        if not d:
            return
        with self.lock:
            try:
                d.set_key_image(i, PILHelper.to_native_key_format(d, img))
            except Exception as e:  # noqa: BLE001 (unplugged)
                log.debug("key %d: %s", i, e)

    def set_strip(self, img: Image.Image):
        from StreamDeck.ImageHelpers import PILHelper
        d = self.deck
        if not d:
            return
        with self.lock:
            try:
                w, h = img.size
                d.set_touchscreen_image(PILHelper.to_native_touchscreen_format(d, img), 0, 0, w, h)
            except Exception as e:  # noqa: BLE001
                log.debug("strip: %s", e)

    def set_brightness(self, pct: int):
        d = self.deck
        if not d:
            return
        with self.lock:
            try:
                d.set_brightness(int(pct))
            except Exception as e:  # noqa: BLE001
                log.debug("brightness: %s", e)
