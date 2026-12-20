"""Pi screen player: the engine drives it exactly like a Kodi.

`PiClient` has the methods of `Kodi` that the engine uses (the `PlaybackClient` interface below).
It keeps the video playlist here, in the jukebox, and hands the Pi's agent (pi-player/) one stream
at a time: the file of the playing item, converted live by the `Transcoder`. It turns what the
agent reports into the same notifications Kodi sends (Player.OnPlay, OnAVStart, OnPause, OnResume,
OnStop), so mixes, bumpers, Previous/Next, captions and the TV channel work unchanged.

Agent API (HTTP on the port it registered with, default 8090):
    POST /play     {"id", "url", "meta", "seek"}   play a stream (seek: same item, new start)
    POST /pause    {"pause": true|false}
    POST /stop
    POST /notify   {"title", "message", "ms"}
    POST /caption  {"artist", "title", "year", "seconds", "image"}
    GET  /status   {"state": "playing|paused|idle", "id", "position"}
    GET  /events   websocket: {"event": "started|paused|resumed|eof|error", "id", ...}
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol

import httpx
import websockets

from mvjukebox.kodi import VIDEO_PLAYER, VIDEO_PLAYLIST, KodiError
from mvjukebox.transcode import Transcoder, map_path

log = logging.getLogger(__name__)

Handler = Callable[[str, dict], Awaitable[None]]


class PlaybackClient(Protocol):
    """What the engine needs from a player (implemented by `Kodi` and `PiClient`)."""
    host: str

    async def aclose(self) -> None: ...
    async def playlist_clear(self) -> None: ...
    async def playlist_add(self, items: list[dict]) -> None: ...
    async def playlist_remove(self, position: int) -> None: ...
    async def playlist_items(self) -> list[dict]: ...
    async def open_playlist(self, position: int = 0) -> None: ...
    async def active_video_player(self) -> int | None: ...
    async def player_props(self, playerid: int = VIDEO_PLAYER) -> dict: ...
    async def play_pause(self, play: bool | str = "toggle") -> None: ...
    async def stop(self) -> None: ...
    async def goto(self, to: str | int) -> None: ...
    async def seek_seconds(self, seconds: int) -> None: ...
    async def notify(self, title: str, message: str, ms: int = 4000) -> None: ...
    async def show_caption(self, artist: str, title: str, year: int | None, seconds: float = 5,
                           image: tuple[str, int, int] | None = None) -> str: ...
    async def listen(self, handler: Handler, on_connect: Callable[[bool], Awaitable[None]] | None = None) -> None: ...
    # library (a Pi has none: these raise KodiError, and the engine uses the library Kodi)
    async def music_videos(self) -> list: ...
    async def tv_shows(self) -> list: ...
    async def episodes(self) -> list: ...
    async def artwork(self, kind: str, item_id: int) -> bytes | None: ...
    async def is_scanning(self) -> bool: ...
    async def scan_and_wait(self, directory: str, timeout: float = 1800, poll: float = 5) -> float: ...


def _hms(seconds: float) -> dict:
    s = max(0, int(seconds))
    return {"hours": s // 3600, "minutes": s % 3600 // 60, "seconds": s % 60, "milliseconds": 0}


class PiClient:
    def __init__(self, host: str, port: int, resolve: Callable[[dict], tuple[str, dict] | None],
                 transcoder: Transcoder, path_map: dict[str, str], up_next: int = 3):
        self.host = host
        self.port = port
        self.resolve = resolve              # Kodi item -> (Kodi path, description), see Engine.resolve
        self.tc = transcoder
        self.path_map = path_map
        self.up_next = up_next
        self._http = httpx.AsyncClient(base_url=f"http://{host}:{port}", timeout=10.0)
        self.items: list[dict] = []
        self.pos = -1                       # playing index in self.items
        self.loaded = False                 # an item is on screen (playing or paused)
        self.paused = False
        self.offset = 0.0                   # seconds into the file where the current stream starts
        self.duration = 0.0
        self.load_id = 0                    # bumps with every /play; the agent echoes it
        self._av_pending = False            # OnAVStart still to send for this item
        self._position = 0.0                # last position the agent reported (seconds into the stream)
        self._handler: Handler | None = None
        self._durations: dict[str, float] = {}
        self._tasks: set[asyncio.Task] = set()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ agent calls

    async def _post(self, path: str, body: dict | None = None, timeout: float = 10) -> dict:
        try:
            r = await self._http.post(path, json=body or {}, timeout=timeout)
        except httpx.HTTPError as err:
            raise KodiError(f"Pi player at {self.host} is not reachable ({path}): {err!r}") from err
        if r.status_code >= 400:
            raise KodiError(f"Pi player {path}: HTTP {r.status_code} {r.text[:200]}")
        try:
            return r.json()
        except ValueError:
            return {}

    async def ping(self) -> bool:
        try:
            return (await self._http.get("/status", timeout=5)).status_code == 200
        except httpx.HTTPError:
            return False

    # ------------------------------------------------------------------ library: not on a Pi

    def _no_library(self) -> KodiError:
        return KodiError(f"{self.host} is a Pi player: it has no library")

    async def music_videos(self) -> list:
        raise self._no_library()

    async def tv_shows(self) -> list:
        raise self._no_library()

    async def episodes(self) -> list:
        raise self._no_library()

    async def artwork(self, kind: str, item_id: int) -> bytes | None:
        raise self._no_library()

    async def is_scanning(self) -> bool:
        raise self._no_library()

    async def scan_and_wait(self, directory: str, timeout: float = 1800, poll: float = 5) -> float:
        raise self._no_library()

    # ------------------------------------------------------------------ playlist

    def _local(self, item: dict) -> tuple[str, dict] | None:
        """(path in this container, description) of a playlist item, or None if it cannot play here."""
        r = self.resolve(item)
        if not r:
            return None
        local = map_path(r[0], self.path_map)
        return (local, r[1]) if local else None

    async def playlist_clear(self) -> None:
        self.items, self.pos = [], -1

    async def playlist_add(self, items: list[dict]) -> None:
        """Like Kodi: refuse the whole batch if one item is unknown (or its file is not mounted)."""
        bad = [it for it in items if self._local(it) is None]
        if bad:
            r = self.resolve(bad[0])
            raise KodiError(f"Cannot play {bad[0]} here: " +
                            (f"{r[0]} is not under any pi.path_map prefix" if r else "not in the library"))
        self.items.extend(items)

    async def playlist_remove(self, position: int) -> None:
        if 0 <= position < len(self.items):
            del self.items[position]
            if position < self.pos:
                self.pos -= 1

    async def playlist_items(self) -> list[dict]:
        return [dict(it) for it in self.items]

    # ------------------------------------------------------------------ player

    async def open_playlist(self, position: int = 0) -> None:
        await self._play_index(position)

    async def _duration(self, path: str) -> float:
        if path not in self._durations:
            self._durations[path] = await self.tc.duration(path)
            if len(self._durations) > 500:
                self._durations.pop(next(iter(self._durations)))
        return self._durations[path]

    async def _play_index(self, index: int, start: float = 0.0, seek: bool = False) -> None:
        if not 0 <= index < len(self.items):
            raise KodiError(f"No playlist item {index}")
        local = self._local(self.items[index])
        if local is None:
            raise KodiError(f"Playlist item {index} cannot be played here")
        path, meta = local
        duration = await self._duration(path)
        token = self.tc.new(path, start)
        self.load_id += 1
        up_next = []
        coming = [path]                          # measured first if it was not: used from its next play on
        for it in self.items[index + 1:index + 1 + self.up_next]:
            r = self.resolve(it)
            if r:
                d = r[1]
                up_next.append(f"{d['artist']} – {d['title']}" if d.get("artist") else d["title"])
            nxt = self._local(it)
            if nxt:
                coming.insert(0, nxt[0])        # the next ones first: they play before this one again
        self.tc.prepare(coming)
        await self._post("/play", {"id": self.load_id, "url": self.tc.url(token), "seek": seek,
                                   "meta": {**meta, "duration": duration, "start": start,
                                            "file": Path(path).name, "up_next": up_next}})
        self.pos, self.loaded, self.paused = index, True, False
        self.offset, self.duration, self._position = start, duration, 0.0
        if not seek:
            self._av_pending = True
            self._emit("Player.OnPlay")

    async def active_video_player(self) -> int | None:
        return VIDEO_PLAYER if self.loaded else None

    async def player_props(self, playerid: int = VIDEO_PLAYER) -> dict:
        if self.loaded:
            try:
                st = (await self._http.get("/status", timeout=3)).json()
                if st.get("id") == self.load_id:
                    self._position = float(st.get("position") or 0)
            except (httpx.HTTPError, ValueError):
                pass
        return {"playlistid": VIDEO_PLAYLIST, "position": self.pos if self.loaded else -1,
                "speed": 0 if self.paused else 1, "time": _hms(self.offset + self._position),
                "totaltime": _hms(self.duration)}

    async def player_item(self, playerid: int = VIDEO_PLAYER) -> dict:
        if not self.loaded:
            return {}
        r = self.resolve(self.items[self.pos])
        return {"file": r[0], **r[1]} if r else {}

    async def play_pause(self, play: bool | str = "toggle") -> None:
        if not self.loaded:
            return
        pause = (not self.paused) if play == "toggle" else (not play)
        if pause != self.paused:
            await self._post("/pause", {"pause": pause})

    async def stop(self) -> None:
        if not self.loaded:
            return
        self.loaded, self._av_pending = False, False
        try:
            await self._post("/stop")
        finally:
            self._emit("Player.OnStop")

    async def goto(self, to: str | int) -> None:
        if to == "next":
            index = self.pos + 1
        elif to == "previous":
            index = max(0, self.pos - 1)
        else:
            index = int(to)
        if index >= len(self.items):
            await self.stop()
            return
        await self._play_index(index)

    async def seek_seconds(self, seconds: int) -> None:
        """A new stream of the same item from `seconds` (the conversion starts there)."""
        if self.loaded:
            await self._play_index(self.pos, start=float(seconds), seek=True)

    async def notify(self, title: str, message: str, ms: int = 4000) -> None:
        try:
            await self._post("/notify", {"title": title, "message": message, "ms": ms}, timeout=5)
        except KodiError:
            pass

    async def show_caption(self, artist: str, title: str, year: int | None, seconds: float = 5,
                           image: tuple[str, int, int] | None = None) -> str:
        await self._post("/caption", {"artist": artist, "title": title, "year": year, "seconds": seconds,
                                      "image": image[0] if image else None}, timeout=5)
        return "pi"

    # ------------------------------------------------------------------ events

    def _emit(self, method: str, data: dict | None = None) -> None:
        """Hand a Kodi-style notification to the engine, outside the caller (as Kodi's arrive)."""
        if self._handler is None:
            return
        handler = self._handler

        async def run() -> None:
            try:
                await handler(method, data or {})
            except Exception:  # noqa: BLE001 - same as a Kodi notification handler
                log.exception("Error handling %s from the Pi player", method)

        t = asyncio.create_task(run())
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _advance(self) -> None:
        """The item ended (or failed): next one, like Kodi moving down its playlist."""
        for index in range(self.pos + 1, len(self.items)):
            try:
                await self._play_index(index)
                return
            except KodiError as err:
                log.warning("Skipping playlist item %d on the Pi: %s", index, err)
        self.loaded, self._av_pending = False, False
        self._emit("Player.OnStop")

    async def _on_agent(self, msg: dict) -> None:
        ev, mid = msg.get("event"), msg.get("id")
        if mid != self.load_id or not self.loaded:
            return                          # about an older stream
        if "position" in msg:
            self._position = float(msg.get("position") or 0)
        if ev == "started":
            if self._av_pending:
                self._av_pending = False
                self._emit("Player.OnAVStart")
        elif ev == "paused" and not self.paused:
            self.paused = True
            self._emit("Player.OnPause")
        elif ev == "resumed" and self.paused:
            self.paused = False
            self._emit("Player.OnResume")
        elif ev in ("eof", "error"):
            if ev == "error":
                log.warning("Pi player could not play item %d: %s", self.pos, msg.get("reason"))
            await self._advance()

    async def listen(self, handler: Handler, on_connect: Callable[[bool], Awaitable[None]] | None = None) -> None:
        """Follow the agent's events forever, reconnecting as needed (like Kodi.listen)."""
        self._handler = handler
        url = f"ws://{self.host}:{self.port}/events"
        delay = 2
        while True:
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    log.info("Connected to the Pi player at %s", url)
                    delay = 2
                    if on_connect:
                        await on_connect(True)
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(msg, dict):
                            try:
                                await self._on_agent(msg)
                            except KodiError as err:
                                log.warning("Pi player: %s", err)
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - any connection problem means retry
                log.info("Pi player unavailable (%s); retrying in %ss", err.__class__.__name__, delay)
            self.loaded, self.paused, self._av_pending = False, False, False
            if on_connect:
                await on_connect(False)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)

    async def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> Any:
        raise KodiError(f"{self.host} is a Pi player: no Kodi JSON-RPC ({method})")
