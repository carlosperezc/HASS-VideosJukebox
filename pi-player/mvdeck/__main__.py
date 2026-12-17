"""python -m mvdeck [config.yaml]  — the Stream Deck + as a Music Assistant remote.

Config: the `deck:` section of /etc/mvpi/config.yaml (see config.example.yaml).
Token: MA_TOKEN in the environment (/etc/mvpi/mvpi.env, read by mvdeck.service).
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sys

import aiohttp
import yaml

from mvpi.panel import Fonts

from .controller import Config, Controller
from .ma import MusicAssistant

log = logging.getLogger("mvdeck")


def load_config(path: str) -> Config:
    try:
        with open(path, encoding="utf-8") as f:
            data = (yaml.safe_load(f) or {}).get("deck") or {}
    except OSError:
        data = {}
    names = {f.name for f in dataclasses.fields(Config)}
    unknown = set(data) - names
    if unknown:
        log.warning("unknown deck settings ignored: %s", ", ".join(sorted(unknown)))
    return Config(**{k: v for k, v in data.items() if k in names})


async def amain(path: str):
    from .surface import StreamDeckSurface
    cfg = load_config(path)
    token = os.environ.get("MA_TOKEN", "").strip()
    if not token:
        log.error("MA_TOKEN is empty: put a Music Assistant token in /etc/mvpi/mvpi.env")
    os.makedirs(os.path.dirname(cfg.state_file) or ".", exist_ok=True)
    loop = asyncio.get_running_loop()
    surface = StreamDeckSurface(loop)
    async with aiohttp.ClientSession() as session:
        ctrl = Controller(cfg, MusicAssistant(cfg.ma_url, token, session), surface, Fonts())
        surface.ctrl = ctrl
        poller = asyncio.create_task(ctrl.run())
        try:
            while True:                              # find the deck, and find it again after unplugging
                if not surface.connected():
                    surface.close()
                    if surface.open():
                        ctrl.sent.clear()
                        ctrl.brightness = None
                        ctrl.draw()
                    else:
                        log.debug("no Stream Deck + found")
                await asyncio.sleep(3)
        finally:
            poller.cancel()
            surface.close()


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(amain(sys.argv[1] if len(sys.argv) > 1 else "/etc/mvpi/config.yaml"))


if __name__ == "__main__":
    main()
