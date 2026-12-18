"""MV Jukebox Pi player agent.

Runs on the Raspberry Pi with the bar screen. mpv owns the screen; the jukebox (on another host)
sends it streams to play over a small HTTP API and follows its events over a websocket (see
mvjukebox/pi.py for the protocol). The rest of the screen shows an info panel drawn from Home
Assistant: the PC's vitals, and what Music Assistant plays on this Pi (squeezelite).
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import io
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import aiohttp
import yaml
from aiohttp import web
from PIL import Image, ImageDraw, ImageFilter

from mvpi import ha as hamod
from mvpi.mpv import Mpv, MpvError
from mvpi.panel import Fonts, PanelData, bgra, render

log = logging.getLogger("mvpi")

PANEL, CAPTION = 0, 1          # mpv overlay ids


def margin_side(rotate: int) -> str:
    """Which side of the real screen the landscape layout's right edge ends up on."""
    return {90: "bottom", 180: "left", 270: "top"}.get(rotate % 360, "right")


def rotate_box(img: Image.Image, x: int, y: int, W: int, H: int, rotate: int) -> tuple[Image.Image, int, int]:
    """A picture placed at (x, y) on the W x H landscape layout, turned `rotate` degrees clockwise:
    the picture and its place on the real screen."""
    r = rotate % 360
    w, h = img.size
    if r == 90:
        return img.transpose(Image.Transpose.ROTATE_270), H - (y + h), x
    if r == 180:
        return img.transpose(Image.Transpose.ROTATE_180), W - (x + w), H - (y + h)
    if r == 270:
        return img.transpose(Image.Transpose.ROTATE_90), y, W - (x + w)
    return img, x, y


@dataclass
class Config:
    name: str = "Bar screen"
    port: int = 8090
    jukebox_url: str = "http://jukebox.local:8199"
    width: int = 1920
    height: int = 462
    video_width: int = 820          # left part of the screen used by videos (16:9 at full height)
    video_stretch: bool = False     # fill the whole video area, ignoring the video's proportions
    rotate: int = 0                 # 90/180/270: turn everything clockwise (a portrait panel mounted sideways)
    mpv_args: list[str] = field(default_factory=lambda: [
        "mpv", "--vo=gpu", "--gpu-context=drm", "--hwdec=v4l2m2m-copy,auto-safe", "--fullscreen",
        "--no-osc", "--osd-level=0", "--no-input-default-bindings", "--input-vo-keyboard=no",
        "--audio-device=alsa/default", "--cache=yes", "--demuxer-max-bytes=32MiB",
        "--demuxer-max-back-bytes=8MiB",
        "--keep-open=no", "--msg-level=all=warn"])
    mpv_socket: str = "/run/mvpi/mpv.sock"
    mpv_max_mb: int = 400           # restart mpv above this much memory (the Pi 2 has 920 MB and freezes when it swaps)
    shm_dir: str = "/run/mvpi"       # not /dev/shm: logind empties that when the user's last SSH session ends
    ha_url: str = "http://homeassistant.local:8123"
    ha_poll_s: float = 5
    ha_verify_ssl: bool = True      # false: HTTPS without checking the certificate (incomplete chain)
    music_player: str = ""          # media_player.<this Pi's Music Assistant player>
    weather: str = ""               # weather.<entity>, optional
    pc_name: str = "HACKINTOSH"
    idle_page_s: int = 20           # with nothing playing, alternate the clock/weather page and the PC page (0: no PC page)
    pc_prefix: str = "sensor.hackintosh_"
    pc_disks: list[str] = field(default_factory=lambda: ["c", "d", "f", "i", "j"])
    font: str = ""
    font_bold: str = ""

    @classmethod
    def load(cls, path: str | None) -> "Config":
        raw: dict = {}
        if path and Path(path).is_file():
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        flat = dict(raw)
        for section, prefix in (("screen", ""), ("home_assistant", "ha_"), ("pc", "pc_")):
            for k, v in (raw.get(section) or {}).items():
                key = {"music_player": "music_player", "weather": "weather"}.get(k, prefix + k)
                flat[key] = v
        return cls(**{k: v for k, v in flat.items() if k in cls.__dataclass_fields__})


class Agent:
    def __init__(self, cfg: Config, token: str = "", mpv: Mpv | None = None):
        self.cfg = cfg
        self.token = token
        self.mpv = mpv or Mpv(cfg.mpv_args, cfg.mpv_socket, self.on_mpv, cfg.mpv_max_mb)
        self.mpv.on_event = self.on_mpv
        self.fonts = Fonts(cfg.font, cfg.font_bold)
        self._disk_ids: dict[str, str] = {}
        self.frame: bytes | None = None          # a frame of the playing video (GET /frame)
        self.frame_n = 0
        self._bg: set[asyncio.Task] = set()
        self.net: collections.deque = collections.deque(maxlen=120)   # 10 min at 5 s
        self.wx: dict | None = None
        self.cpu_hist: collections.deque = collections.deque(maxlen=120)
        self._fc: dict = {}
        self._fc_at = -1e9
        self._disk_ids_at = -1e9
        self.clients: set[web.WebSocketResponse] = set()
        self.current: dict | None = None     # {"id", "meta", "entry"} of the stream on screen
        self.paused = False
        self.toast: tuple[str, str] | None = None
        self.toast_until = 0.0
        self.pc: dict | None = None
        self.music: dict | None = None
        self.weather = ""
        self.mode = "idle"
        self._idle_at: float | None = None   # go back to the idle panel at this time
        self._buf = 0
        self._shown: tuple | None = None
        self._caption_task: asyncio.Task | None = None
        self.session: aiohttp.ClientSession | None = None
        self.ha: hamod.HomeAssistant | None = None

    # ------------------------------------------------------------------ events to the jukebox

    async def send(self, event: str, **extra) -> None:
        msg = {"event": event, "id": self.current["id"] if self.current else None, **extra}
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except (ConnectionError, RuntimeError):
                self.clients.discard(ws)

    # ------------------------------------------------------------------ commands from the jukebox

    async def play(self, body: dict) -> None:
        if not body.get("seek"):
            await self.pause_music()
        await self.mpv.set("pause", False)
        res = await self.mpv.command("loadfile", body["url"], "replace", timeout=10)
        entry = res.get("playlist_entry_id") if isinstance(res, dict) else None
        self.current = {"id": body.get("id"), "meta": body.get("meta") or {}, "entry": entry}
        self.paused = False
        self._idle_at = None
        await self.set_mode("video")
        self._grab_frame_later(self.current)
        log.info("Playing %s – %s%s", self.current["meta"].get("artist"), self.current["meta"].get("title"),
                 " (from %ss)" % int(self.current["meta"].get("start") or 0) if body.get("seek") else "")

    def _grab_frame_later(self, cur: dict, after: float = 8) -> None:
        """A frame of the video, a few seconds in, for the Stream Deck's cover key (GET /frame)."""
        async def grab():
            await asyncio.sleep(after)
            if self.current is not cur:
                return
            path = os.path.join(self.cfg.shm_dir, "frame.jpg")
            try:
                await self.mpv.command("screenshot-to-file", path, "video", timeout=10)
                with open(path, "rb") as f:
                    self.frame = f.read()
                self.frame_n += 1
            except (MpvError, OSError) as err:
                log.info("No video frame: %s", err)
        t = asyncio.ensure_future(grab())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def pause(self, pause: bool) -> None:
        if self.current:
            await self.mpv.set("pause", bool(pause))

    async def stop(self) -> None:
        self.current = None
        with contextlib.suppress(MpvError):
            await self.mpv.command("stop")
        await self.set_mode(self.rest_mode())

    async def position(self) -> float:
        if not self.current:
            return 0.0
        pos = await self.mpv.get("time-pos", 0.0)
        return float(pos or 0.0)

    def notify(self, title: str, message: str, ms: int) -> None:
        self.toast = (title, message)
        self.toast_until = time.monotonic() + max(1.0, ms / 1000)

    # ------------------------------------------------------------------ mpv events

    async def on_mpv(self, msg: dict) -> None:
        ev = msg.get("event")
        cur = self.current
        if ev == "playback-restart" and cur:
            await self.send("started", position=await self.position())
        elif ev == "end-file" and cur:
            entry = msg.get("playlist_entry_id")
            if entry is not None and cur.get("entry") is not None and entry != cur["entry"]:
                return                              # the stream that was replaced
            reason = msg.get("reason")
            if reason in ("eof", "error"):
                await self.send("eof" if reason == "eof" else "error", reason=msg.get("file_error") or reason)
                self.current = None
                self._idle_at = time.monotonic() + 4  # the next video normally follows at once
        elif ev == "property-change" and msg.get("name") == "pause" and cur:
            paused = bool(msg.get("data"))
            if paused != self.paused:
                self.paused = paused
                await self.send("paused" if paused else "resumed", position=await self.position())
        elif ev == "mpv-started":
            self._shown = None                      # overlays are gone with the old mpv
            await self.set_mode(self.mode, force=True)
        elif ev == "mpv-stopped" and cur:
            await self.send("error", reason="mpv stopped")
            self.current = None
            self._idle_at = time.monotonic()        # back to the clock/music layout, no video follows

    # ------------------------------------------------------------------ screen

    def rest_mode(self) -> str:
        return "music" if self.music else "idle"

    async def set_mode(self, mode: str, force: bool = False) -> None:
        if mode == self.mode and not force:
            return
        self.mode = mode
        right = (self.cfg.width - self.cfg.video_width) / self.cfg.width if mode == "video" else 0.0
        with contextlib.suppress(MpvError):
            await self.mpv.set("video-rotate", self.cfg.rotate % 360)
            # Stretch by giving the video the area's shape: keepaspect=no ignores video-rotate and
            # draws a cut-off picture on the rotated screen.
            await self.mpv.set("video-aspect-override",
                               "%.4f" % (self.cfg.video_width / self.cfg.height) if self.cfg.video_stretch else "-1")
            for side in ("left", "right", "top", "bottom"):   # the screen's right edge, after rotation
                await self.mpv.set("video-margin-ratio-" + side, round(right, 4) if side == margin_side(self.cfg.rotate) else 0.0)
        self._shown = None
        await self.draw_panel()

    def panel_box(self) -> tuple[int, int, int]:
        """x, width, height of the panel for the current mode."""
        if self.mode == "video":
            return self.cfg.video_width, self.cfg.width - self.cfg.video_width, self.cfg.height
        return 0, self.cfg.width, self.cfg.height

    async def panel_data(self) -> PanelData:
        video = None
        if self.current:
            m = self.current["meta"]
            video = {**m, "position": float(m.get("start") or 0) + await self.position()}
        toast = self.toast if time.monotonic() < self.toast_until else None
        return PanelData(now=datetime.now(), pc=self.pc, video=video, music=self.music, toast=toast,
                         weather=self.weather, wx=self.wx, net=list(self.net),
                         cpu_hist=list(self.cpu_hist), page=self.idle_page())

    def idle_page(self) -> int:
        """0: clock, weather, calendar. 1: the PC page, every other idle_page_s seconds while the PC is on."""
        if not self.pc or self.cfg.idle_page_s <= 0:
            return 0
        return int(time.monotonic() // self.cfg.idle_page_s) % 2

    async def draw_panel(self) -> None:
        if not self.mpv.ready.is_set():
            return
        x, w, h = self.panel_box()
        data = await self.panel_data()
        key = (self.mode, x, w, data.now.strftime("%H:%M"), repr(data.pc), repr(data.video and {
            k: v for k, v in data.video.items() if k != "position"}),
            int((data.video or {}).get("position") or 0), repr(data.music and {
                k: (int(v) if k == "position" and v else v) for k, v in data.music.items() if k != "cover"}),
            data.toast, data.weather, repr(data.wx), self.mode == "idle" and (tuple(data.net[-2:]), data.page))
        if key == self._shown:
            return
        img = await asyncio.to_thread(render, self.mode, data, self.fonts, (w, h), self.cfg.pc_name)
        await self.show_overlay(PANEL, img, x, 0)
        self._shown = key

    async def show_overlay(self, oid: int, img: Image.Image, x: int, y: int) -> None:
        """Hand mpv a picture to draw over the video (raw BGRA in shared memory). x, y: in the
        landscape layout; turned for the real screen when `rotate` is set."""
        img, x, y = rotate_box(img, x, y, self.cfg.width, self.cfg.height, self.cfg.rotate)
        self._buf ^= 1                               # double buffer: mpv may still read the other one
        path = os.path.join(self.cfg.shm_dir, f"mvpi-{oid}-{self._buf}.bgra")
        raw = await asyncio.to_thread(bgra, img)
        Path(path).write_bytes(raw)
        with contextlib.suppress(MpvError):
            await self.mpv.command("overlay-add", oid, x, y, path, 0, "bgra", img.width, img.height, img.width * 4)

    async def caption(self, body: dict) -> None:
        """MTV-style caption over the lower left of the video, for a few seconds."""
        img = None
        if body.get("image") and self.session:
            try:
                async with self.session.get(body["image"], timeout=aiohttp.ClientTimeout(total=5)) as r:
                    if r.status == 200:
                        img = Image.open(io.BytesIO(await r.read())).convert("RGBA")
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                img = None
        if img is None:
            img = self.text_caption(str(body.get("artist") or ""), str(body.get("title") or ""),
                                    str(body.get("year") or ""))
        vw, h = self.cfg.video_width, self.cfg.height
        scale = min(1.0, vw * 0.9 / img.width, h * 0.4 / img.height)
        if scale < 1:
            img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)
        if self._caption_task:
            self._caption_task.cancel()
        await self.show_overlay(CAPTION, img, 16, h - img.height - 16)
        self._caption_task = asyncio.create_task(self._remove_caption(float(body.get("seconds") or 5)))

    async def _remove_caption(self, after: float) -> None:
        await asyncio.sleep(after)
        with contextlib.suppress(MpvError):
            await self.mpv.command("overlay-remove", CAPTION)

    def text_caption(self, artist: str, title: str, year: str) -> Image.Image:
        lines = [(artist, 30, True), (f"“{title}”", 30, False)] + ([(year, 26, False)] if year else [])
        w = 40 + int(max(self.fonts.get(s, b).getlength(t) for t, s, b in lines))
        h = 24 + sum(s + 8 for _, s, _ in lines)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        y = 12
        for t, s, b in lines:
            ImageDraw.Draw(shadow).text((23, y + 3), t, font=self.fonts.get(s, b), fill=(0, 0, 0, 220))
            ImageDraw.Draw(img).text((20, y), t, font=self.fonts.get(s, b), fill=(255, 255, 255, 255))
            y += s + 8
        return Image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(2)), img)

    # ------------------------------------------------------------------ Home Assistant

    async def pause_music(self) -> None:
        """A video is starting: pause Music Assistant on this Pi (they share the USB audio)."""
        if self.ha and self.cfg.music_player and self.music and self.music.get("state") == "playing":
            log.info("Pausing %s for the video", self.cfg.music_player)
            await self.ha.call("media_player", "media_pause", {"entity_id": self.cfg.music_player})
            self.music = {**self.music, "state": "paused"}

    async def poll_ha(self) -> None:
        if not self.ha:
            return
        disks = self.cfg.pc_disks
        if disks and len(self._disk_ids) < len(disks) and time.monotonic() - self._disk_ids_at > 600:
            self._disk_ids_at = time.monotonic()        # find the disks' real entity names (10 min apart)
            self._disk_ids = hamod.pc_disk_ids(await self.ha.entity_ids(), self.cfg.pc_prefix, disks)
        ids = hamod.pc_entities(self.cfg.pc_prefix, disks, self._disk_ids)
        ids += [e for e in (self.cfg.music_player, self.cfg.weather) if e] + ["sun.sun"]
        st = await self.ha.states(ids)
        self.pc = hamod.pc_from_states(st, self.cfg.pc_prefix, disks, self._disk_ids)
        self.net.append((self.pc.get("down"), self.pc.get("up")) if self.pc else (None, None))
        self.cpu_hist.append((self.pc.get("cpu"), tuple(self.pc.get("cores") or ())) if self.pc else (None, ()))
        self.weather = hamod.weather_text(st.get(self.cfg.weather)) if self.cfg.weather else ""
        if self.cfg.weather and time.monotonic() - self._fc_at > 1800:
            self._fc_at = time.monotonic()           # today's high / low / rain chance, every 30 min
            self._fc = await self.ha.forecast(self.cfg.weather)
        self.wx = hamod.weather_info(st.get(self.cfg.weather), st.get("sun.sun"), self._fc) \
            if self.cfg.weather else None
        was_playing = bool(self.music and self.music.get("state") == "playing")
        music = hamod.music_from_state(st.get(self.cfg.music_player)) if self.cfg.music_player else None
        if music:
            music["cover"] = await self.ha.image(music.pop("picture", ""))
        self.music = music
        if music and music["state"] == "playing" and not was_playing and self.current and not self.paused:
            log.info("Music started on this Pi: pausing the video")
            await self.pause(True)          # the jukebox hears "paused" and shows it in HA
        if not self.current and self.mode != "video":
            await self.set_mode(self.rest_mode())

    async def ha_loop(self) -> None:
        while True:
            try:
                await self.poll_ha()
            except Exception:  # noqa: BLE001
                log.exception("Home Assistant poll failed")
            await asyncio.sleep(self.cfg.ha_poll_s)

    async def panel_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                if self._idle_at and time.monotonic() >= self._idle_at and not self.current:
                    self._idle_at = None
                    await self.set_mode(self.rest_mode())
                await self.draw_panel()
            except Exception:  # noqa: BLE001
                log.exception("Drawing the panel failed")

    async def register_loop(self) -> None:
        """Announce this player to the jukebox every minute (like the Kodi add-on)."""
        while True:
            try:
                async with self.session.post(f"{self.cfg.jukebox_url.rstrip('/')}/register", json={
                        "name": self.cfg.name, "type": "pi", "port": self.cfg.port, "custom_name": True},
                        timeout=aiohttp.ClientTimeout(total=10)) as r:
                    if r.status != 200:
                        log.warning("Jukebox refused the registration: HTTP %s", r.status)
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                log.info("Jukebox not reachable at %s (%s)", self.cfg.jukebox_url, err.__class__.__name__)
            await asyncio.sleep(60)

    async def leave(self) -> None:
        with contextlib.suppress(Exception):
            async with self.session.post(f"{self.cfg.jukebox_url.rstrip('/')}/register",
                                         json={"leaving": True}, timeout=aiohttp.ClientTimeout(total=3)):
                pass

    # ------------------------------------------------------------------ HTTP API

    def app(self) -> web.Application:
        app = web.Application()
        app.add_routes([
            web.post("/play", self.h_play), web.post("/pause", self.h_pause), web.post("/stop", self.h_stop),
            web.post("/notify", self.h_notify), web.post("/caption", self.h_caption),
            web.get("/status", self.h_status), web.get("/events", self.h_events),
            web.get("/frame", self.h_frame), web.post("/volume", self.h_volume)])
        return app

    async def h_play(self, req: web.Request) -> web.Response:
        body = await req.json()
        if not body.get("url"):
            raise web.HTTPBadRequest(text="url missing")
        try:
            await self.play(body)
        except MpvError as err:
            raise web.HTTPServiceUnavailable(text=f"mpv: {err}") from err
        return web.json_response({"ok": True})

    async def h_pause(self, req: web.Request) -> web.Response:
        await self.pause(bool((await req.json()).get("pause", True)))
        return web.json_response({"ok": True})

    async def h_stop(self, req: web.Request) -> web.Response:
        await self.stop()
        return web.json_response({"ok": True})

    async def h_notify(self, req: web.Request) -> web.Response:
        b = await req.json()
        self.notify(str(b.get("title") or ""), str(b.get("message") or ""), int(b.get("ms") or 4000))
        return web.json_response({"ok": True})

    async def h_caption(self, req: web.Request) -> web.Response:
        await self.caption(await req.json())
        return web.json_response({"ok": True})

    async def h_status(self, req: web.Request) -> web.Response:
        state = "idle" if not self.current else "paused" if self.paused else "playing"
        video = None
        if self.current:
            m = self.current["meta"]
            video = {k: m.get(k) for k in ("artist", "title", "year", "mix", "kind", "duration", "up_next")}
            video["position"] = float(m.get("start") or 0) + await self.position()
        vol = None
        with contextlib.suppress(MpvError):
            vol = await self.mpv.get("volume", None)
        return web.json_response({"name": self.cfg.name, "state": state,
                                  "id": self.current["id"] if self.current else None,
                                  "position": await self.position(), "mode": self.mode,
                                  "music": bool(self.music), "video": video,
                                  "volume": round(vol) if isinstance(vol, (int, float)) else None,
                                  "frame": self.frame_n if self.current and self.frame else 0})

    async def h_frame(self, req: web.Request) -> web.Response:
        if not (self.current and self.frame):
            raise web.HTTPNotFound()
        return web.Response(body=self.frame, content_type="image/jpeg")

    async def h_volume(self, req: web.Request) -> web.Response:
        """{"volume": 0-100}: the video's own volume (mpv), for the Stream Deck's volume dial."""
        vol = max(0, min(100, int((await req.json()).get("volume", 100))))
        await self.mpv.set("volume", vol)
        return web.json_response({"ok": True, "volume": vol})

    async def h_events(self, req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(req)
        self.clients.add(ws)
        log.info("Jukebox connected from %s", req.remote)
        try:
            async for _ in ws:                       # nothing is expected from the jukebox
                pass
        finally:
            self.clients.discard(ws)
        return ws

    # ------------------------------------------------------------------ run

    async def run(self) -> None:
        self.session = aiohttp.ClientSession()
        if self.token:
            self.ha = hamod.HomeAssistant(self.cfg.ha_url, self.token, self.session, self.cfg.ha_verify_ssl)
        else:
            log.warning("HA_TOKEN is not set: no PC stats or music on the panel")
        runner = web.AppRunner(self.app())
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", self.cfg.port).start()
        log.info("%s listening on port %s", self.cfg.name, self.cfg.port)
        tasks = [asyncio.create_task(c) for c in (self.mpv.run(), self.ha_loop(), self.panel_loop(),
                                                  self.register_loop())]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await self.leave()
            await runner.cleanup()
            await self.session.close()
