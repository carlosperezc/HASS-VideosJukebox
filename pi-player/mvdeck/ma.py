"""Music Assistant over its HTTP RPC API (POST /api, Bearer token), async.

Same commands as lcd-music (X:\\LCD_Notifier\\notifier\\music.py), plus volume_set, mute and seek.
"""
from __future__ import annotations

import json
import time
from urllib.parse import quote

import aiohttp


IMAGE_SIZES = (80, 160, 256, 512, 1024)    # the only sizes /imageproxy accepts


class MaError(Exception):
    pass


class MusicAssistant:
    def __init__(self, url: str, token: str, session: aiohttp.ClientSession, timeout: float = 8):
        self.base = url.rstrip("/")
        self.token = token
        self.session = session
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._playlists: list[dict] = []
        self._playlists_at = 0.0

    async def __call__(self, command: str, **args):
        try:
            async with self.session.post(self.base + "/api", json={"command": command, "args": args},
                                         headers={"Authorization": "Bearer " + self.token},
                                         timeout=self.timeout) as r:
                if r.status != 200:
                    raise MaError("%s: HTTP %s %s" % (command, r.status, (await r.text())[:200]))
                text = await r.text()
        except (aiohttp.ClientError, TimeoutError, OSError) as e:
            raise MaError("%s: %s" % (command, e or type(e).__name__)) from None
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return text

    # ---- reading ----
    async def players(self, only: list[str] | None = None) -> list[dict]:
        only = [o.lower() for o in only or []]
        out = []
        for p in await self("players/all") or []:
            if not p.get("available", True) or p.get("enabled") is False:
                continue
            name = p.get("display_name") or p.get("name") or p.get("player_id")
            if only and name.lower() not in only and str(p.get("player_id")).lower() not in only:
                continue
            p["_name"] = name
            out.append(p)
        out.sort(key=lambda p: p["_name"].lower())
        return out

    async def queue(self, pid: str) -> dict:
        try:
            return await self("player_queues/get_active_queue", player_id=pid) or {}
        except MaError:
            return await self("player_queues/get", queue_id=pid) or {}

    async def queue_items(self, qid: str, offset: int, limit: int) -> list[dict]:
        return await self("player_queues/items", queue_id=qid, limit=limit, offset=max(0, offset)) or []

    async def playlists(self, editable: bool = False) -> list[dict]:
        if time.time() - self._playlists_at > 300 or not self._playlists:
            items, off = [], 0
            while True:
                part = await self("music/playlists/library_items", limit=200, offset=off, order_by="sort_name") or []
                items += part
                if len(part) < 200:
                    break
                off += 200
            self._playlists, self._playlists_at = items, time.time()
        return [p for p in self._playlists if p.get("is_editable")] if editable else list(self._playlists)

    # ---- images ----
    def image_url(self, item: dict | None, size: int = 240) -> str | None:
        """URL of an item's cover (queue item or media item), through MA's image proxy."""
        if not item:
            return None
        img = item.get("image")
        if not img:
            mi = item.get("media_item") or {}
            img = mi.get("image")
            if not img:
                for cand in ((mi.get("metadata") or {}).get("images") or []) + \
                            (((mi.get("album") or {}).get("metadata") or {}).get("images") or []):
                    if cand.get("type") in (None, "thumb"):
                        img = cand
                        break
        if not isinstance(img, dict) or not img.get("path"):
            return None
        path = img["path"]
        if img.get("remotely_accessible") and path.startswith("http"):
            return path
        size = min(IMAGE_SIZES, key=lambda s: (s < size, abs(s - size)))  # MA refuses other sizes
        if img.get("proxy_id"):                                            # MA 2.10+
            return "%s/imageproxy/%s?size=%d" % (self.base, quote(img["proxy_id"], safe=""), size)
        return "%s/imageproxy?path=%s&provider=%s&size=%d" % (
            self.base, quote(quote(path, safe=""), safe=""), quote(img.get("provider") or "builtin"), size)

    async def fetch(self, url: str) -> bytes | None:
        try:
            async with self.session.get(url, timeout=self.timeout) as r:
                return await r.read() if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, OSError):
            return None


def elapsed(q: dict) -> float:
    el = q.get("elapsed_time") or 0
    if q.get("state") == "playing" and q.get("elapsed_time_last_updated"):
        el += max(0, time.time() - float(q["elapsed_time_last_updated"]))
    return el
