"""python -m mvdeck [config.yaml]  — the Stream Deck + as a Music Assistant remote.

Config: the `deck:` section of /etc/mvpi/config.yaml (see config.example.yaml).
Tokens: MA_TOKEN (music) and HA_TOKEN (PC page) in the environment (/etc/mvpi/mvpi.env, read by mvdeck.service).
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

from . import ui
from .controller import Config, Controller
from .iconset import IconSet
from .ma import MusicAssistant

log = logging.getLogger("mvdeck")


def load_config(path: str) -> Config:
    try:
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
    except OSError:
        raw = {}
    data = dict(raw.get("deck") or {})
    ha = raw.get("home_assistant") or {}
    data.setdefault("ha_url", ha.get("url", ""))
    data.setdefault("ha_verify_ssl", ha.get("verify_ssl", True))
    names = {f.name for f in dataclasses.fields(Config)}
    unknown = set(data) - names
    if unknown:
        log.warning("unknown deck settings ignored: %s", ", ".join(sorted(unknown)))
    return Config(**{k: v for k, v in data.items() if k in names})


async def amain(path: str):
    from .surface import StreamDeckSurface
    cfg = load_config(path)
    ui.use_icons(IconSet.load(cfg.icons))
    token = os.environ.get("MA_TOKEN", "").strip()
    if not token:
        log.error("MA_TOKEN is empty: put a Music Assistant token in /etc/mvpi/mvpi.env")
    os.makedirs(os.path.dirname(cfg.state_file) or ".", exist_ok=True)
    loop = asyncio.get_running_loop()
    surface = StreamDeckSurface(loop)
    async with aiohttp.ClientSession() as session:
        fonts = Fonts()
        pc, pages, ha = None, [], None
        if cfg.ha_url:
            from mvpi.ha import HomeAssistant
            from .pcpage import HaPage, PcPage
            ha_token = os.environ.get("HA_TOKEN", "").strip()
            if not ha_token:
                log.error("HA_TOKEN is empty: the PC and Home Assistant pages need it (/etc/mvpi/mvpi.env)")
            ha = HomeAssistant(cfg.ha_url, ha_token, session, cfg.ha_verify_ssl)
            pc = PcPage(cfg.pc, ha, session, fonts) if cfg.pc else None
            names = {"music", "speakers", "Sound"} | ({pc.name} if pc else set())
            for n, pg in enumerate(cfg.pages, 1):
                page = HaPage(pg, ha, session, fonts, name="Page %d" % n)
                while page.name in names:          # page names must differ: they identify the page
                    page.name += " "
                names.add(page.name)
                pages.append(page)
        ctrl = Controller(cfg, MusicAssistant(cfg.ma_url, token, session), surface, fonts, pc, pages, ha,
                          sound=cfg.eq is not False and bool(cfg.agent_url))
        surface.ctrl = ctrl
        poller = asyncio.create_task(ctrl.run())
        try:
            while True:                              # find the deck, and find it again after unplugging
                if not surface.connected():
                    surface.close()
                    if surface.open():
                        ctrl.sent.clear()
                        ctrl._strip_key = None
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
