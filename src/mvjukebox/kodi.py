"""Kodi JSON-RPC: commands over HTTP, player notifications over the websocket (port 9090)."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from urllib.parse import quote
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import websockets

from mvjukebox.matcher import Video
from mvjukebox.tv import Episode, Show, lang_of

log = logging.getLogger(__name__)

VIDEO_PLAYLIST = 1
VIDEO_PLAYER = 1
OVERLAY_ADDON = "script.mvjukebox.overlay"   # kodi-addon/: draws the MTV-style song caption


class KodiError(Exception):
    pass


class Kodi:
    def __init__(self, host: str, port: int = 8080, ws_port: int = 9090, user: str = "", password: str = ""):
        self.host = host
        self.ws_port = ws_port
        auth = httpx.BasicAuth(user, password) if user else None
        self._http = httpx.AsyncClient(base_url=f"http://{host}:{port}", auth=auth, timeout=30.0)
        self._ids = itertools.count(1)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        body = {"jsonrpc": "2.0", "method": method, "id": next(self._ids)}
        if params is not None:
            body["params"] = params
        try:
            resp = await self._http.post("/jsonrpc", json=body, timeout=timeout or 30.0)
        except httpx.HTTPError as err:
            raise KodiError(f"Kodi at {self.host} is not reachable ({method}): {err!r}") from err
        if resp.status_code == 401:
            raise KodiError("Kodi rejected the login (KODI_USER / KODI_PASS).")
        data = resp.json()
        if "error" in data:
            raise KodiError(f"{method}: {data['error'].get('message')} {data['error'].get('data', '')}")
        return data.get("result")

    async def ping(self) -> bool:
        try:
            return await self.call("JSONRPC.Ping", timeout=5) == "pong"
        except (KodiError, ValueError):
            return False

    # ------------------------------------------------------------------ library

    async def music_videos(self) -> list[Video]:
        res = await self.call(
            "VideoLibrary.GetMusicVideos",
            {"properties": ["title", "artist", "year", "file", "playcount", "lastplayed", "dateadded"]},
            timeout=120,
        )
        out = []
        for mv in (res or {}).get("musicvideos") or []:
            artists = mv.get("artist") or []
            if isinstance(artists, str):
                artists = [artists]
            out.append(Video(
                musicvideoid=mv["musicvideoid"],
                title=mv.get("title") or mv.get("label") or "",
                artists=tuple(artists),
                year=mv.get("year") or 0,
                file=mv.get("file") or "",
                playcount=mv.get("playcount") or 0,
                lastplayed=mv.get("lastplayed") or "",
                dateadded=mv.get("dateadded") or "",
            ))
        return out

    async def tv_shows(self) -> list[Show]:
        res = await self.call("VideoLibrary.GetTVShows", {"properties": ["title", "year", "file"]}, timeout=60)
        return [Show(s["tvshowid"], s.get("title") or s.get("label") or "", s.get("year") or 0,
                     lang_of(s.get("file") or ""))
                for s in (res or {}).get("tvshows") or []]

    async def episodes(self) -> list[Episode]:
        res = await self.call("VideoLibrary.GetEpisodes",
                              {"properties": ["title", "season", "episode", "tvshowid", "playcount", "file"]},
                              timeout=180)
        return [Episode(e["episodeid"], e.get("tvshowid") or 0, e.get("season") or 0, e.get("episode") or 0,
                        e.get("title") or e.get("label") or "", e.get("playcount") or 0, e.get("file") or "")
                for e in (res or {}).get("episodes") or []]

    async def artwork(self, kind: str, item_id: int) -> bytes | None:
        """The picture of an episode, else its show's cover; of a music video, its thumbnail."""
        if kind == "episode":
            method, key, idk = "VideoLibrary.GetEpisodeDetails", "episodedetails", "episodeid"
            order = ("thumb", "thumbnail", "tvshow.poster", "season.poster", "tvshow.thumb", "tvshow.fanart")
        else:
            method, key, idk = "VideoLibrary.GetMusicVideoDetails", "musicvideodetails", "musicvideoid"
            order = ("thumb", "thumbnail", "poster", "fanart")
        res = await self.call(method, {idk: item_id, "properties": ["thumbnail", "art"]}, timeout=15)
        d = (res or {}).get(key) or {}
        art = {**(d.get("art") or {}), "thumbnail": d.get("thumbnail") or ""}
        tried: set[str] = set()
        for name in order:
            path = art.get(name) or ""
            if not path.startswith("image://") or path in tried or "Default" in path:
                continue
            tried.add(path)
            try:
                resp = await self._http.get(f"/image/{quote(path, safe='')}", timeout=20)
            except httpx.HTTPError:
                continue
            if resp.status_code == 200 and resp.content:
                return resp.content
        return None

    async def is_scanning(self) -> bool:
        res = await self.call("XBMC.GetInfoBooleans", {"booleans": ["Library.IsScanningVideo"]}, timeout=10)
        return bool((res or {}).get("Library.IsScanningVideo"))

    async def scan_and_wait(self, directory: str, timeout: float = 1800, poll: float = 5) -> float:
        """Scan one folder into the video library and wait until Kodi has finished. Returns seconds taken."""
        loop = asyncio.get_running_loop()
        start = loop.time()
        while await self.is_scanning():          # someone else's scan: let it finish first
            if loop.time() - start > timeout:
                raise KodiError("Kodi is still busy with another library scan")
            await asyncio.sleep(poll)
        await self.call("VideoLibrary.Scan", {"directory": directory, "showdialogs": False})
        await asyncio.sleep(min(poll, 3))         # give the scan time to register as running
        while await self.is_scanning():
            if loop.time() - start > timeout:
                raise KodiError(f"Library scan of {directory} did not finish in {timeout:.0f}s")
            await asyncio.sleep(poll)
        return loop.time() - start

    # ------------------------------------------------------------------ playlist / player

    async def playlist_clear(self) -> None:
        await self.call("Playlist.Clear", {"playlistid": VIDEO_PLAYLIST})

    async def playlist_add(self, items: list[dict]) -> None:
        if items:
            await self.call("Playlist.Add", {"playlistid": VIDEO_PLAYLIST, "item": items})

    async def playlist_remove(self, position: int) -> None:
        await self.call("Playlist.Remove", {"playlistid": VIDEO_PLAYLIST, "position": position})

    async def playlist_items(self) -> list[dict]:
        res = await self.call("Playlist.GetItems", {"playlistid": VIDEO_PLAYLIST, "properties": ["file"]})
        return (res or {}).get("items") or []

    async def open_playlist(self, position: int = 0) -> None:
        await self.call("Player.Open", {"item": {"playlistid": VIDEO_PLAYLIST, "position": position},
                                        "options": {"shuffled": False, "repeat": "off"}})

    async def active_video_player(self) -> int | None:
        for p in await self.call("Player.GetActivePlayers") or []:
            if p.get("type") == "video":
                return p["playerid"]
        return None

    async def player_props(self, playerid: int = VIDEO_PLAYER) -> dict:
        return await self.call("Player.GetProperties", {
            "playerid": playerid, "properties": ["playlistid", "position", "speed", "time", "totaltime"],
        }) or {}

    async def player_item(self, playerid: int = VIDEO_PLAYER) -> dict:
        res = await self.call("Player.GetItem", {
            "playerid": playerid, "properties": ["title", "artist", "year", "file", "thumbnail", "album"],
        })
        return (res or {}).get("item") or {}

    async def play_pause(self, play: bool | str = "toggle") -> None:
        pid = await self.active_video_player()
        if pid is not None:
            await self.call("Player.PlayPause", {"playerid": pid, "play": play})

    async def stop(self) -> None:
        pid = await self.active_video_player()
        if pid is not None:
            await self.call("Player.Stop", {"playerid": pid})

    async def goto(self, to: str | int) -> None:
        pid = await self.active_video_player()
        if pid is not None:
            await self.call("Player.GoTo", {"playerid": pid, "to": to})

    async def seek_seconds(self, seconds: int) -> None:
        pid = await self.active_video_player()
        if pid is None:
            return
        h, rem = divmod(int(seconds), 3600)
        m, s = divmod(rem, 60)
        await self.call("Player.Seek", {"playerid": pid,
                                        "value": {"time": {"hours": h, "minutes": m, "seconds": s, "milliseconds": 0}}})

    async def notify(self, title: str, message: str, ms: int = 4000) -> None:
        try:
            await self.call("GUI.ShowNotification", {"title": title, "message": message, "displaytime": ms})
        except KodiError:
            pass

    async def show_caption(self, artist: str, title: str, year: int | None, seconds: float = 5,
                           image: tuple[str, int, int] | None = None) -> str:
        """MTV-style caption over the video, from the overlay add-on; a plain Kodi notification when the
        add-on is not installed. image = (url, width, height) of a caption drawn by the jukebox in its
        own font; the add-on falls back to the skin font if it cannot download it.
        Returns "addon" or "notification"."""
        params = {"artist": artist, "title": title, "year": str(year or ""), "seconds": str(seconds)}
        if image:
            params.update(image=image[0], w=str(image[1]), h=str(image[2]))
        try:
            await self.call("Addons.ExecuteAddon", {
                "addonid": OVERLAY_ADDON, "wait": False,
                "params": [f"{k}={quote(v, safe='')}" for k, v in params.items()]}, timeout=10)
            return "addon"
        except KodiError:
            await self.notify(artist, f"{title} ({year})" if year else title, int(seconds * 1000))
            return "notification"

    # ------------------------------------------------------------------ notifications

    async def listen(self, handler: Callable[[str, dict], Awaitable[None]],
                     on_connect: Callable[[bool], Awaitable[None]] | None = None) -> None:
        """Forward websocket notifications to handler(method, data) forever, reconnecting as needed."""
        url = f"ws://{self.host}:{self.ws_port}/jsonrpc"
        delay = 2
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20, max_size=8 * 2**20) as ws:
                    log.info("Connected to Kodi notifications at %s", url)
                    delay = 2
                    if on_connect:
                        await on_connect(True)
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if "method" in msg and "id" not in msg:
                            try:
                                await handler(msg["method"], (msg.get("params") or {}).get("data") or {})
                            except Exception:  # keep listening whatever a handler does
                                log.exception("Error handling Kodi notification %s", msg["method"])
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - any connection problem means retry
                log.info("Kodi notifications unavailable (%s); retrying in %ss", err.__class__.__name__, delay)
            if on_connect:
                await on_connect(False)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)
