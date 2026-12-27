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
import json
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

from mvpi import eq as eqlib
from mvpi import ha as hamod
from mvpi.lcdbus import LcdBus
from mvpi.mpv import Mpv, MpvError
from mvpi import panel as panelmod
from mvpi.panel import REMINDER_ICONS, SERVER_PAGE, WEATHER_ICONS, Fonts, PanelData, bgra, render

log = logging.getLogger("mvpi")

PANEL, CAPTION, ICON = 0, 1, 2   # mpv overlay ids (higher ids are drawn on top)
TITLE = (11, 12, 13)              # now playing lines (panel.title_lines), sliding in and out (overlay ids)
NEWS_LINES = (14, 15, 16, 17, 18, 19)   # a headline's lines (panel.news_lines), sliding the same way
TITLE_FPS, TITLE_IN_S, TITLE_OUT_S = 30, 1.6, 1.6
TITLE_LAG_S = 0.5                 # each line follows the one above by this much, in and out
TITLE_GONE_S = {"video": 1.0, "music": 0.0}   # all gone this long before the video / song ends
MUSIC_POLL_S = 1.0                # the music player is read this often: a new track's text slides in at once
CLOCK = 4                        # overlay id of the analog clock while its second hand moves
CLOCK_FPS = 5
SCENE_BG = 3                     # overlay id of the weather scene's sliding photo (scenes.py) ...
SCENE = 5                        # ... and of its animated weather, text and icon, drawn over it
METER = 6                        # overlay id of the storage bars and rings coming in (meters.py)
BEZEL = (7, 8, 9, 10)            # overlay ids of the rounded frame over the video's edges: top, bottom, left, right
BEZEL_MARGIN, BEZEL_RADIUS = 12, 22   # same as the panel's glass cards
SLIDE_FPS = 16                   # how often the photo moves on (it only costs mpv a new read offset)
ANIM_FPS = 6                     # the weather icon of a notification


def strip_view(bw: int, w: int, h: int, ox: int, rotate: int) -> tuple[int, int]:
    """Byte offset and stride for mpv to show the w x h window starting at ox on a bw x h strip that was
    turned `rotate` degrees clockwise (as rotate_box does) and written as BGRA."""
    r = rotate % 360
    if r == 90:
        return ox * h * 4, h * 4
    if r == 270:
        return (bw - ox - w) * h * 4, h * 4
    if r == 180:
        return (bw - ox - w) * 4, bw * 4
    return ox * 4, bw * 4


def title_offset(width: int, now: float, t_in: float, t_out: float | None) -> int:
    """How far (px) the sliding title is still behind the card's left edge: width = hidden, 0 = in place.
    In from t_in, out from t_out, each with an ease-in-out."""
    def ease(t):
        t = max(0.0, min(1.0, t))
        return t * t * (3 - 2 * t)
    shown = ease((now - t_in) / TITLE_IN_S)
    if t_out is not None:
        shown = min(shown, 1 - ease((now - t_out) / TITLE_OUT_S))
    return round(width * (1 - shown))


def upright_jpeg(data: bytes, rotate: int, video_w: int | None, video_h: int | None) -> bytes:
    """mpv's "video" screenshot comes turned by video-rotate (the sideways screen); the Stream Deck and
    Home Assistant want the picture upright. Turned back when its shape does not match the video's."""
    if not rotate % 360 or not video_w or not video_h:
        return data
    img = Image.open(io.BytesIO(data))
    if (img.width > img.height) == (video_w > video_h) and rotate % 180:
        return data
    out = io.BytesIO()
    img.rotate(rotate % 360, expand=True).convert("RGB").save(out, "JPEG", quality=85)   # counter-clockwise
    return out.getvalue()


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
    video_bezel: bool = True        # the video in a rounded frame cut from the background, like the panel's cards
    title_slide: bool = True        # video and music pages: the title lines slide in at the start, out before the end
    video_caption: bool = True      # the jukebox's caption over the video (off: the panel already shows it)
    rotate: int = 0                 # 90/180/270: turn everything clockwise (a portrait panel mounted sideways)
    mpv_args: list[str] = field(default_factory=lambda: [
        "mpv", "--vo=gpu", "--gpu-context=drm", "--hwdec=v4l2m2m-copy,auto-safe", "--fullscreen",
        "--no-osc", "--osd-level=0", "--no-input-default-bindings", "--input-vo-keyboard=no",
        "--audio-device=alsa/default", "--cache=yes", "--demuxer-max-bytes=32MiB",
        "--demuxer-max-back-bytes=8MiB",
        "--keep-open=no", "--msg-level=all=warn"])
    mpv_socket: str = "/run/mvpi/mpv.sock"
    mpv_max_mb: int = 400           # restart mpv above this much memory (the Pi 2 has 920 MB and freezes when it swaps)
    mpv_quiet_mb: int = 300         # above this, restart it at a quiet moment: between two videos, when the song
                                    # changes on the music page, or at once on the clock page (0: never)
    start_volume: int = 50          # the video volume (mpv, 0-100) when none was kept yet
    volume_file: str = "~/.local/state/mvpi/volume"   # the last volume set, kept across mpv and Pi restarts
                                    # ("": always start at start_volume)
    eq_file: str = "~/.local/state/mvpi/eq.json"      # the equalizer (mvpi/eq.py), kept the same way ("": flat at start)
    shm_dir: str = "/run/mvpi"       # not /dev/shm: logind empties that when the user's last SSH session ends
    ha_url: str = "http://homeassistant.local:8123"
    ha_poll_s: float = 5
    ha_verify_ssl: bool = True      # false: HTTPS without checking the certificate (incomplete chain)
    music_player: str = ""          # media_player.<this Pi's Music Assistant player>
    ma_url: str = ""                # Music Assistant (deck.ma_url): the queue's next track on the music page
    follow_ha_name: bool = True     # take the name of music_player's device in Home Assistant for the jukebox
                                    # list and the Music Assistant speaker (`name` is the fallback)
    weather: str = ""               # weather.<entity>, optional
    pc_name: str = "HACKINTOSH"
    tile_s: int = 15                # music layout: each tile under the clock (notes, weather, NAS, backups) this long
    idle_page_s: int = 20           # with nothing playing, alternate the clock/weather page and the PC page (0: no PC page)
    pc_prefix: str = "sensor.hackintosh_"
    pc_disks: list[str] = field(default_factory=lambda: ["c", "d", "f", "i", "j"])
    # More hosts with PC Monitor: an idle page like the PC's for each, [{name, prefix, disks}]
    servers: list[dict] = field(default_factory=list)
    font: str = ""
    font_bold: str = ""
    # lcd_notifier alerts (mvpi/lcdbus.py): this screen joins the LCD displays on MQTT. Empty host: off.
    # MQTT_USER / MQTT_PASS come from mvpi.env.
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_id: str = "bar"                 # lcd_notifier's device name (alerts.devices: [..., bar])
    mqtt_name: str = "bar"
    mqtt_announce: str = "lcd/devices"
    mqtt_topic: str = ""                 # default lcd/<id>
    mqtt_group: str = "lcd/global"       # the displays' group topic: its alerts show here too
    mqtt_summary: str = "lcd/summary"    # lcd_notifier's summary.topic: the "Home lab" idle page ("": none)
    # lcd_notifier's news (retained list on <prefix>list, its news.bar_topic; "": none). Video: each bumper
    # slides the next headline in where the title lines go, kept news_carry_s into the next video. Music: the
    # tile under the clock alternates news and agenda. Idle: a card over the main card every news_idle_every s.
    mqtt_news: str = "lcd/news/"
    news_carry_s: float = 10
    news_idle_every: float = 120
    news_idle_s: float = 20
    # The video as a Home Assistant media player (mvpi/hamedia.py, needs HACS mqtt_media_player). "": off
    ha_media: str = "Bar screen video"
    ha_discovery: str = "homeassistant"
    jukebox_mqtt_prefix: str = "mvjukebox"   # next/previous go to the jukebox's <prefix>/cmd
    # 3D printer (ankerctl sensors in HA): while it prints, its progress replaces weather + network
    printer_prefix: str = "sensor.ankermake_m5_"   # "": none
    printer_printing: list[str] = field(default_factory=lambda: ["printing", "paused"])
    # Background photos for the full-width idle pages: {pc, homelab, nas, backups: path, dim, blur}.
    # Replace a file (or change a path and restart) to change it; a missing file means the plain colour.
    backgrounds: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | None) -> "Config":
        raw: dict = {}
        if path and Path(path).is_file():
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        flat = dict(raw)
        for section, prefix in (("screen", ""), ("home_assistant", "ha_"), ("pc", "pc_"), ("mqtt", "mqtt_"), ("printer", "printer_")):
            for k, v in (raw.get(section) or {}).items():
                key = {"music_player": "music_player", "weather": "weather"}.get(k, prefix + k)
                flat[key] = v
        if (raw.get("deck") or {}).get("ma_url") and "ma_url" not in flat:
            flat["ma_url"] = raw["deck"]["ma_url"]
        return cls(**{k: v for k, v in flat.items() if k in cls.__dataclass_fields__})


class Agent:
    def __init__(self, cfg: Config, token: str = "", mpv: Mpv | None = None, mqtt_login: tuple[str, str] = ("", "")):
        self.cfg = cfg
        self.token = token
        self.mqtt_login = mqtt_login
        self.bus: LcdBus | None = None
        self.media = None                      # hamedia.MediaPlayer when ha_media is set
        self._media_force = True
        self._announce_lock = asyncio.Lock()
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
        self.eq = eqlib.load(self._eq_path())
        self._eq_made: dict | None = None    # the settings mpv's filter was made with (None: no filter yet)
        self.current: dict | None = None     # {"id", "meta", "entry"} of the stream on screen
        self.paused = False
        self.toast: tuple[str, ...] | None = None   # title, text, level, icon[, colour]
        self.notes: collections.deque = collections.deque(maxlen=12)   # recent notifications, newest last
        self.toast_until = 0.0
        self.pc: dict | None = None
        # the other hosts (cfg.servers), each like self.pc / net / cpu_hist
        self.servers = [{"name": s.get("name") or s["prefix"], "prefix": s["prefix"],
                         "disks": [str(d) for d in s.get("disks") or []], "ids": {}, "pc": None,
                         "net": collections.deque(maxlen=120), "cpu_hist": collections.deque(maxlen=120)}
                        for s in cfg.servers or [] if s.get("prefix")]
        self.homelab: dict | None = None     # lcd_notifier's summary (+ "_at": when it came)
        self.news_list: list = []            # lcd_notifier's headlines, in their turn (set_news)
        self.news_idx = -1                   # the last one taken (next_news)
        self.news: dict | None = None        # idle: the headline card on screen ...
        self.news_until = 0.0                # ... until then (monotonic)
        self.news_next_at = 0.0              # idle: when the next card comes
        self._nv: dict = {}                  # video: {"bumper": id of the bumper, "item", "until"} (video_news)
        self._nm: dict = {}                  # music: {"turn", "item", "until"} (music_news)
        self.printer: dict | None = None     # ha.printer_from_states while printing
        self.music: dict | None = None
        self._ma = None                    # Music Assistant (mvdeck.ma), for the music page's up next
        self._ma_pid: str | None = None
        self._up_key, self._up_next, self._up_at = None, [], 0.0
        self._restarting = False
        self.name = cfg.name               # the name it goes by: Home Assistant's, when follow_ha_name
        self._register_now = asyncio.Event()
        self.weather = ""
        self.mode = "idle"
        self._idle_at: float | None = None   # go back to the idle panel at this time
        self._bufs: dict[int, int] = {}
        self._anim: tuple | None = None        # cond, night, x, y, size, bg of the animated icon on screen
        self._anim_shown = False
        self._anim_keep = False                # the icon belongs to a tile, not a notification: keep animating
        self._scene = None                     # scenes.Spec of the weather scene on screen
        self._clock = None                     # (x, y, size) of the analog clock on screen
        self._clock_shown = False
        self._scene_frames: dict = {}            # key -> [(raw bgra, x, y, w, h), ...] ready for mpv (idle + music)
        self._scene_shown = False
        self._meters: dict | None = None       # the bars and rings being brought in (meters.py)
        self._meter_name: str | None = None    # which page or tile they belong to: a new one animates
        self._meter_shown = False
        # Held while the panel changes which layers it wants and while a loop (clock, weather, bars, icon)
        # draws its layer: a loop that had a frame under way could otherwise put back a layer the panel
        # had just removed (the weather text then stayed over the next page).
        self._layers = asyncio.Lock()
        self.panel_img: tuple[Image.Image, int] | None = None   # the last panel drawn, and its x (GET /panel)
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
        if not self.mpv.ready.is_set():             # mpv restarting between two videos: wait for it
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.mpv.ready.wait(), 15)
        if not body.get("seek"):
            await self.pause_music()
        await self.mpv.set("pause", False)
        await self._eq_filter()                     # the new file starts with the current equalizer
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
                    data = f.read()
                vw, vh = await self.mpv.get("video-params/w", None), await self.mpv.get("video-params/h", None)
                self.frame = await asyncio.to_thread(upright_jpeg, data, self.cfg.rotate, vw, vh)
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

    def notify(self, title: str, message: str, ms: int, level: str = "info", icon: str = "",
               color: str = "") -> None:
        self.toast = (title, message, level, icon) + ((color,) if color else ())
        self.toast_until = time.monotonic() + max(1.0, ms / 1000)
        if icon in REMINDER_ICONS:                   # they come back by themselves: not in the recent list
            return
        note = {"title": title, "text": message, "level": level, "icon": icon, "at": time.time()}
        if icon in WEATHER_ICONS:                    # the weather comes every few minutes: keep only the latest
            for n in [n for n in self.notes if n["icon"] in WEATHER_ICONS]:
                self.notes.remove(n)
        self.notes.append(note)

    # ------------------------------------------------------------------ mpv events

    async def _send_started(self) -> None:
        try:
            await self.send("started", position=await self.position())
        except Exception:  # noqa: BLE001
            log.exception("Could not report the start of playback")

    async def on_mpv(self, msg: dict) -> None:
        ev = msg.get("event")
        cur = self.current
        if ev == "playback-restart" and cur:
            # not awaited here: this runs inside mpv's reader, which must stay free to deliver the
            # answer to the position request (awaiting it here waited 5 s for a timeout every time)
            self._started_task = asyncio.create_task(self._send_started())
            if self.eq != self._eq_made:            # a seek put back the gains the filter was made with
                self._eq_task = asyncio.create_task(self._eq_again())
        elif ev == "end-file" and cur:
            entry = msg.get("playlist_entry_id")
            if entry is not None and cur.get("entry") is not None and entry != cur["entry"]:
                return                              # the stream that was replaced
            reason = msg.get("reason")
            if reason in ("eof", "error"):
                await self.send("eof" if reason == "eof" else "error", reason=msg.get("file_error") or reason)
                self.current = None
                self._idle_at = time.monotonic() + 4  # the next video normally follows at once
                self.quiet_restart("between two videos")
        elif ev == "property-change" and msg.get("name") == "pause" and cur:
            paused = bool(msg.get("data"))
            if paused != self.paused:
                self.paused = paused
                await self.send("paused" if paused else "resumed", position=await self.position())
        elif ev == "mpv-started":
            self._shown = None                      # overlays are gone with the old mpv
            with contextlib.suppress(MpvError):     # a new mpv starts at 100: back to the last volume
                await self.mpv.set("volume", self.saved_volume())
            self._eq_made = None
            await self._eq_filter()
            await self.set_mode(self.mode, force=True)
        elif ev == "mpv-stopped" and cur and not msg.get("planned"):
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
        await self.show_bezel(mode == "video" and self.cfg.video_bezel)

    async def show_bezel(self, on: bool) -> None:
        """The rounded frame over the video's edges, as four strips (top, bottom, left, right): mpv then
        blends only the edges, not a layer the size of the video. Drawn once per switch to video."""
        if not on:
            if getattr(self, "_bezel", False):
                for oid in BEZEL:
                    with contextlib.suppress(MpvError):
                        await self.mpv.command("overlay-remove", oid)
                self._bezel = False
            return
        try:
            vw, h = self.cfg.video_width, self.cfg.height
            img = await asyncio.to_thread(panelmod.video_bezel, await self.panel_data(), (vw, h),
                                          BEZEL_MARGIN, BEZEL_RADIUS)
            t = BEZEL_MARGIN + BEZEL_RADIUS
            boxes = [(0, 0, vw, t), (0, h - t, vw, h), (0, t, t, h - t), (vw - t, t, vw, h - t)]
            for oid, b in zip(BEZEL, boxes):
                await self.show_overlay(oid, img.crop(b), b[0], b[1])
            self._bezel = True
        except Exception:  # noqa: BLE001
            log.exception("video bezel")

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
        return PanelData(now=datetime.now(), pc=self.pc, servers=[
                             {"name": s["name"], "pc": s["pc"], "net": list(s["net"]),
                              "cpu_hist": list(s["cpu_hist"])} for s in self.servers], video=video, music=self.music, toast=toast,
                         weather=self.weather, wx=self.wx, net=list(self.net),
                         cpu_hist=list(self.cpu_hist), page=self.idle_page(), card=self.main_card(), homelab=self.fresh_homelab(), tile=self.music_tile(),
                         printer=self.printer, backgrounds=self.cfg.backgrounds or {},
                         span=(self.cfg.width, self.cfg.video_width), title_layer=self.cfg.title_slide,
                         notes=[n for n in self.notes if time.time() - n["at"] < 3600][::-1],
                         news=None if toast else self.news_now(),
                         news_slide=self.video_news() if self.mode == "video" else self.music_news())

    def fresh_homelab(self) -> dict | None:
        """lcd_notifier's summary, unless it stopped coming (it is re-sent at least every 5 min)."""
        if self.homelab and time.monotonic() - self.homelab["_at"] < 900:
            return self.homelab
        return None

    def set_homelab(self, body: dict) -> None:
        self.homelab = {**body, "_at": time.monotonic()}

    def set_news(self, topic: str, payload: bytes) -> None:
        """lcd_notifier's headlines (news.py, retained on <mqtt_news>list): {"items": [...] in their turn,
        "logos": {feed: PNG in base64}}. Each item gets its feed's logo; the turn goes on where it was."""
        if not topic.endswith("/list"):
            return
        try:
            body = json.loads(payload or b"null")
        except ValueError:
            log.warning("bad news list")
            return
        if not isinstance(body, dict):
            return
        logos = body.get("logos") or {}
        items = [dict(it, logo=logos.get(it.get("feed"), "")) for it in body.get("items") or []
                 if isinstance(it, dict) and it.get("title")]
        self.news_list = items
        if items:
            self.news_idx %= len(items)
        log.info("news: %d headlines", len(items))

    def next_news(self) -> dict | None:
        if not self.news_list:
            return None
        self.news_idx = (self.news_idx + 1) % len(self.news_list)
        return self.news_list[self.news_idx]

    def news_now(self) -> dict | None:
        """Idle pages: a headline card every news_idle_every s, news_idle_s s long."""
        if self.mode != "idle" or not self.news_list or self.cfg.news_idle_every <= 0:
            return None
        now = time.monotonic()
        if now >= self.news_next_at:
            self.news = self.next_news()
            self.news_until = now + self.cfg.news_idle_s
            self.news_next_at = now + self.cfg.news_idle_every
        return self.news if now < self.news_until else None

    def video_news(self) -> dict | None:
        """Video: the headline of the bumper playing, and of the news_carry_s first seconds after it."""
        if self.mode != "video" or not self.news_list:
            self._nv = {}
            return None
        m = (self.current or {}).get("meta") or {}
        now = time.monotonic()
        if self.current and m.get("kind") == "bumper":
            if self._nv.get("bumper") != id(self.current):     # a new bumper: the next headline
                self._nv = {"bumper": id(self.current), "item": self.next_news(), "until": None}
            return self._nv["item"]
        if self._nv.get("item") is None:
            return None
        if self._nv["until"] is None:                          # the bumper is over: the carry starts
            self._nv["until"] = now + self.cfg.news_carry_s
        if now < self._nv["until"]:
            return self._nv["item"]
        self._nv = {}
        return None

    def music_news(self) -> dict | None:
        """Music: the headline of the news tile while it is on (one per turn of the tile)."""
        if self.mode != "music" or self.music_tile() != "news":
            return None
        turn = int(time.monotonic() // self.cfg.tile_s)
        if self._nm.get("turn") != turn:
            self._nm = {"turn": turn, "item": self.next_news(), "until": (turn + 1) * self.cfg.tile_s}
        return self._nm["item"]

    def _news_source(self) -> tuple | None:
        """The headline whose lines slide now (news_loop): title_loop's (mode, key, meta, x, left)."""
        if not self.mpv.ready.is_set() or (self.toast and time.monotonic() < self.toast_until
                                             and self.mode == "music"):
            return None
        if self.mode == "video":
            item = self.video_news()
            if item is not None:
                return "video", ("news", id(item), self._nv.get("bumper")), {"_news": item}, \
                    self.cfg.video_width, None
        elif self.mode == "music":
            item = self.music_news()
            if item is not None:
                return "music", ("news", id(item), self._nm["turn"]), {"_news": item}, 0, None
        return None

    async def _news_left(self, mode: str) -> float | None:
        """Seconds before a sliding headline must be gone."""
        now = time.monotonic()
        if mode == "music":
            return self._nm.get("until", now) - now
        if self._nv.get("until") is not None:
            return self._nv["until"] - now
        m = (self.current or {}).get("meta") or {}           # still in the bumper: its end + the carry
        left = await self._seconds_left("video", m) if m else None
        return None if left is None else left + self.cfg.news_carry_s

    def idle_page(self) -> int:
        """Idle layouts in turn, idle_page_s seconds each: 0 clock / weather (or the 3D print) / network / PC,
        1 the PC page while the PC is on, SERVER_PAGE + i the server i's while its sensors come,
        2 the home lab (lcd_notifier's summary) while it comes."""
        lab = self.fresh_homelab() or {}
        pages = [0] + ([1] if self.pc else []) + [
            SERVER_PAGE + i for i, s in enumerate(self.servers) if s["pc"]] + (
            [2] if lab else []) + ([3] if lab.get("pools") else []) + (
            [4] if lab.get("jobs") or lab.get("bkdisks") else [])
        if self.cfg.idle_page_s <= 0:
            return 0
        return pages[int(time.monotonic() // self.cfg.idle_page_s) % len(pages)]

    def main_card(self) -> str:
        """The card beside the clock on idle page 0: the weather, then the agenda for the second half of the
        page's turn (idle_page_s: 0, the page never turns: every tile_s)."""
        from mvpi import gadgets
        if not gadgets.agenda_left(self.fresh_homelab(), datetime.now()):
            return "weather"
        turn = self.cfg.idle_page_s / 2 if self.cfg.idle_page_s > 0 else self.cfg.tile_s
        if turn <= 0:
            return "weather"
        return "agenda" if int(time.monotonic() // turn) % 2 else "weather"

    def music_tile(self) -> str:
        """What the music layout shows under the clock, in turn, tile_s seconds each."""
        from mvpi import gadgets
        lab = self.fresh_homelab() or {}
        playing = (["news"] if self.news_list else []) + (
            ["agenda"] if gadgets.agenda_left(lab, datetime.now()) else [])
        if playing and self.cfg.tile_s > 0:     # music playing: only the news and the agenda, in turn
            return playing[int(time.monotonic() // self.cfg.tile_s) % len(playing)]
        tiles = ["notes"] + (["weather"] if self.wx else []) + (
            ["agenda"] if gadgets.agenda_left(lab, datetime.now()) else []) + (["nas"] if lab.get("pools") else []) + (
            ["shares"] if lab.get("shares") else []) + (["backups"] if lab.get("jobs") or lab.get("bkdisks") else [])
        if self.cfg.tile_s <= 0:
            return "notes"
        return tiles[int(time.monotonic() // self.cfg.tile_s) % len(tiles)]

    async def draw_panel(self) -> None:
        if not self.mpv.ready.is_set():
            return
        x, w, h = self.panel_box()
        data = await self.panel_data()
        key = (self.mode, x, w, data.now.strftime("%H:%M"), repr(data.pc), repr(data.video and {
            k: v for k, v in data.video.items() if k != "position"}),
            int((data.video or {}).get("position") or 0), repr(data.music and {
                k: (int(v) if k == "position" and v else v) for k, v in data.music.items() if k not in ("cover", "_at")}),
            data.toast, id(data.news) if data.news else None, id(data.news_slide) if data.news_slide else None,
            data.weather, repr(data.wx),
            self.mode == "idle" and (tuple(data.net[-2:]), data.page, data.card),
            self.mode == "idle" and data.page >= SERVER_PAGE and repr(data.servers[data.page - SERVER_PAGE]["pc"]),
            repr(data.printer), self.mode == "music" and data.tile, repr([(n["title"], n["at"]) for n in data.notes]), repr(data.homelab and {k: v for k, v in data.homelab.items() if k not in ("_at", "time")}))
        if key == self._shown:
            return
        img = await asyncio.to_thread(render, self.mode, data, self.fonts, (w, h), self.cfg.pc_name)
        first = await self._meters_for(img, x)
        async with self._layers:
            await self.show_overlay(PANEL, img, x, 0)
            if first is not None:                  # straight over it, so the full bars do not flash first
                await self.show_overlay(METER, first, *self._meters["at"])
                self._meter_shown = True
            elif self._meters is None and self._meter_shown:
                self._meter_shown = False
                with contextlib.suppress(MpvError):
                    await self.mpv.command("overlay-remove", METER)
            self._shown = key
            self.panel_img = (img, x)
            a = img.info.get("anim")
            self._anim = (a[0], a[1], a[2] + x, a[3], a[4], a[5]) if a else None
            self._anim_keep = bool(a and img.info.get("anim_keep"))
            if not a and self._anim_shown:
                await self.hide_icon()
            self._clock = (img.info["clock"][0] + x,) + tuple(img.info["clock"][1:]) if "clock" in img.info else None
            if self._clock is None and self._clock_shown:
                self._clock_shown = False
                with contextlib.suppress(MpvError):
                    await self.mpv.command("overlay-remove", CLOCK)
            sc = img.info.get("scene")
            if sc is not None:
                sc.x += x
                sc.key = sc.key + (x,)
            self._scene = sc
            if sc is None and self._scene_shown:
                self._scene_shown = False
                for oid in (SCENE, SCENE_BG):
                    with contextlib.suppress(MpvError):
                        await self.mpv.command("overlay-remove", oid)

    async def _meters_for(self, img: Image.Image, x: int):
        """Note the panel's bars and rings (gadgets.animated). A page or tile not on screen just before
        starts its animation: its first frame is returned, to show at once."""
        from mvpi import meters
        m = img.info.get("meters")
        if not m:
            self._meter_name, self._meters = None, None
            return None
        name, lst = m
        bx = meters.box(lst, img.size)
        base = img.crop(bx)
        fresh = name != self._meter_name
        self._meter_name = name
        t0 = time.monotonic() if fresh else (self._meters or {}).get("t0")
        if t0 is None:                         # already brought in: it just stays as the panel draws it
            self._meters = None
            return None
        self._meters = {"lst": lst, "base": base, "origin": bx[:2], "at": (bx[0] + x, bx[1]), "t0": t0}
        if not fresh:
            return None
        return await asyncio.to_thread(meters.frame, base, lst, bx[:2], 0.0)

    async def meter_loop(self) -> None:
        """The storage bars and rings growing, then shining once; then their overlay goes."""
        from mvpi import meters
        while True:
            await asyncio.sleep(1 / meters.FPS)
            m = self._meters
            if not m or not self.mpv.ready.is_set():
                continue
            try:
                t = time.monotonic() - m["t0"]
                if t >= meters.DONE_S:
                    if self._meters is m:
                        self._meters = None
                    self._meter_shown = False
                    with contextlib.suppress(MpvError):
                        await self.mpv.command("overlay-remove", METER)
                    continue
                fr = await asyncio.to_thread(meters.frame, m["base"], m["lst"], m["origin"], t)
                async with self._layers:
                    if self._meters is m:      # still the same page
                        await self.show_overlay(METER, fr, *m["at"])
                        self._meter_shown = True
            except Exception:  # noqa: BLE001
                log.exception("meters")
                self._meters = None

    # ------------------------------------------------------------------ Home Assistant media player

    def _media_connected(self) -> None:
        if self.media and self.bus:
            self.bus.publish(self.media.config_topic, json.dumps(self.media.discovery()), retain=True, qos=1)
            self._media_force = True

    async def _media_snapshot(self) -> dict:
        snap: dict = {"state": "idle"}
        cur = self.current
        if cur:
            m = cur["meta"]
            snap.update(state="paused" if self.paused else "playing", title=m.get("title"),
                        artist=m.get("artist"), album=m.get("mix") or (str(m["year"]) if m.get("year") else ""),
                        duration=m.get("duration"), position=float(m.get("start") or 0) + await self.position(),
                        frame=self.frame, frame_n=self.frame_n)
        with contextlib.suppress(MpvError):
            snap["volume"] = await self.mpv.get("volume", None)
            snap["muted"] = await self.mpv.get("mute", None)
        return snap

    async def media_loop(self) -> None:
        """What plays, sent to Home Assistant when it changes (hamedia.py)."""
        while True:
            await asyncio.sleep(1)
            if not (self.media and self.bus and self.bus.connected() and self.mpv.ready.is_set()):
                continue
            try:
                force, self._media_force = self._media_force, False
                for topic, payload in self.media.updates(await self._media_snapshot(), time.monotonic(), force):
                    self.bus.publish(topic, payload, retain=True)
            except Exception:  # noqa: BLE001
                log.exception("media player state")

    def _media_cmd(self, topic: str, payload: bytes) -> None:
        from mvpi.hamedia import parse_command
        cmd = parse_command(self.media.cmd_prefix(), topic, payload) if self.media else None
        if cmd:
            t = asyncio.ensure_future(self._media_do(*cmd))
            self._bg.add(t)
            t.add_done_callback(self._bg.discard)

    async def _media_do(self, cmd: str, val) -> None:
        log.info("Home Assistant: %s %s", cmd, "" if val is None else val)
        try:
            if cmd in ("play", "pause", "playpause"):
                await self.pause({"play": False, "pause": True}.get(cmd, not self.paused))
            elif cmd in ("next", "previous") and self.bus:
                self.bus.publish(self.cfg.jukebox_mqtt_prefix.rstrip("/") + "/cmd", cmd, retain=False, qos=1)
            elif cmd == "volume":
                await self.set_volume(round(val * 100))
            elif cmd == "mute":
                await self.mpv.set("mute", bool(val))
            elif cmd == "playmedia":
                await self.announce(val)
            self._media_force = cmd in ("volume", "mute")      # show the new value at once
        except MpvError as err:
            log.warning("Home Assistant %s: %s", cmd, err)

    def saved_volume(self) -> int:
        """The last volume set (volume_file), else start_volume."""
        path = os.path.expanduser(self.cfg.volume_file) if self.cfg.volume_file else ""
        try:
            if path:
                return max(0, min(100, int(Path(path).read_text().strip())))
        except (OSError, ValueError):
            pass
        return max(0, min(100, int(self.cfg.start_volume)))

    async def set_volume(self, vol: int) -> None:
        """Set the video volume and keep it for the next mpv (Stream Deck dial, Home Assistant)."""
        vol = max(0, min(100, int(vol)))
        await self.mpv.set("volume", vol)
        if not self.cfg.volume_file:
            return
        path = Path(os.path.expanduser(self.cfg.volume_file))
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(f"{vol}\n")
            tmp.replace(path)
        except OSError as err:
            log.warning("Cannot keep the volume in %s: %s", path, err)

    # ------------------------------------------------------------------ equalizer (mvpi/eq.py)

    def _eq_path(self) -> Path | None:
        return Path(os.path.expanduser(self.cfg.eq_file)) if self.cfg.eq_file else None

    async def _eq_filter(self) -> None:
        """Make mpv's filter with the current settings, unless it was. Without it videos play unchanged."""
        if self.eq == self._eq_made:
            return
        want = dict(self.eq)
        try:
            await self.mpv.command("af", "add", eqlib.graph(want))
            self._eq_made = want
        except (MpvError, asyncio.TimeoutError) as err:
            log.warning("No equalizer: mpv refused the filter (%s)", err)

    async def _eq_live(self) -> None:
        """Change the filter while it plays, without a gap."""
        for cmd in eqlib.commands(self.eq):
            await self.mpv.command(*cmd)

    async def _eq_again(self) -> None:
        try:
            await self._eq_live()
        except (MpvError, asyncio.TimeoutError) as err:
            log.warning("Equalizer not set again after a seek: %s", err)

    async def set_eq(self, new: dict) -> None:
        """Set the videos' equalizer and keep it (Stream Deck, Sound page)."""
        self.eq = eqlib.clean(new, self.eq)
        if self.current and self._eq_made:
            try:
                await self._eq_live()
            except MpvError as err:                 # still loading: set when it starts (playback-restart)
                log.debug("Equalizer not changed live: %s", err)
        else:
            await self._eq_filter()                 # nothing plays: there is no running filter to change
            if not self._eq_made:
                raise MpvError("no equalizer")
        try:
            eqlib.save(self._eq_path(), self.eq)
        except OSError as err:
            log.warning("Cannot keep the equalizer in %s: %s", self.cfg.eq_file, err)

    def _audio_device(self) -> str:
        for a in self.cfg.mpv_args:
            if a.startswith("--audio-device="):
                return a
        return "--audio-device=alsa/default"

    async def announce(self, url: str) -> None:
        """A sound or a TTS message from Home Assistant, over whatever plays: a second mpv, audio only;
        a video playing is turned down meanwhile. One at a time."""
        async with self._announce_lock:
            duck = None
            if self.current and not self.paused:
                with contextlib.suppress(MpvError):
                    duck = await self.mpv.get("volume", None)
                    if isinstance(duck, (int, float)):
                        await self.mpv.set("volume", round(duck * 0.3))
            try:
                proc = await asyncio.create_subprocess_exec(
                    "mpv", "--no-video", "--no-config", "--really-quiet", self._audio_device(), url,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                try:
                    await asyncio.wait_for(proc.wait(), 120)
                except asyncio.TimeoutError:
                    proc.kill()
                if proc.returncode:
                    log.warning("announcement %s: mpv exit %s", url, proc.returncode)
            finally:
                if isinstance(duck, (int, float)):
                    with contextlib.suppress(MpvError):
                        await self.mpv.set("volume", round(duck))

    async def hide_icon(self) -> None:
        self._anim_shown = False
        with contextlib.suppress(MpvError):
            await self.mpv.command("overlay-remove", ICON)

    async def anim_loop(self) -> None:
        """The weather icon of the notification on screen, redrawn ANIM_FPS times a second as its own
        small overlay over the panel (redrawing the whole panel that often is too much for a Pi 2)."""
        from mvpi import gadgets
        while True:
            await asyncio.sleep(1 / ANIM_FPS)
            a = self._anim
            if not a or not self.mpv.ready.is_set() or (time.monotonic() >= self.toast_until and not self._anim_keep):
                continue
            try:
                cond, night, x, y, size, bg = a
                frame = int(time.monotonic() * ANIM_FPS) % gadgets.ANIM_FRAMES
                pic = gadgets.weather_icon(cond, size, night, frame)
                tile = Image.new("RGB", (size, size), bg)
                tile.paste(pic, (0, 0), pic)
                async with self._layers:
                    if self._anim is a:                # still the same notification
                        await self.show_overlay(ICON, tile, x, y)
                        self._anim_shown = True
            except Exception:  # noqa: BLE001
                log.exception("icon animation")
                self._anim = None

    def _scene_prepare(self, spec) -> tuple:
        """The scene turned for the screen and as BGRA, so each tick only writes bytes: its transparent
        frames, and the wide photo that slides under them (its width, and its bytes)."""
        from mvpi import scenes
        out = []
        for fr in scenes.frames(spec, layer=True):
            im, x, y = rotate_box(fr, spec.x, spec.y, self.cfg.width, self.cfg.height, self.cfg.rotate)
            out.append((bgra(im), x, y, im.width, im.height))
        st = scenes.strip(spec)
        turned, _, _ = rotate_box(st, 0, 0, self.cfg.width, self.cfg.height, self.cfg.rotate)
        return spec.key, {"frames": out, "bw": st.width, "strip": bgra(turned)}

    async def scene_loop(self) -> None:
        """The weather scene as two overlays over the panel: the photo sliding SLIDE_FPS times a second
        underneath, and the weather on top, scenes.FPS frames a second."""
        from mvpi import scenes
        prep: asyncio.Task | None = None
        strip_key, strip_path, last_ox, last_fr = None, "", None, None
        while True:
            await asyncio.sleep(1 / SLIDE_FPS)
            sc = self._scene
            if sc is None or not self.mpv.ready.is_set():
                continue
            if sc.key not in self._scene_frames:
                if prep is None:
                    prep = asyncio.create_task(asyncio.to_thread(self._scene_prepare, sc))
                if not prep.done():
                    continue
                try:
                    key, out = prep.result()
                    while len(self._scene_frames) >= 2:          # keep the latest two
                        self._scene_frames.pop(next(iter(self._scene_frames)))
                    self._scene_frames[key] = out
                except Exception:  # noqa: BLE001
                    log.exception("weather scene")
                    self._scene = None
                prep = None
                continue
            try:
                async with self._layers:
                    if self._scene is not sc:          # the page changed meanwhile
                        continue
                    sd = self._scene_frames[sc.key]
                    now = time.monotonic()
                    frames = sd["frames"]
                    _, x, y, w, h = frames[0]
                    if strip_key != sc.key or not self._scene_shown:
                        if strip_key != sc.key:
                            buf = self._bufs[SCENE_BG] = self._bufs.get(SCENE_BG, 0) ^ 1
                            strip_path = os.path.join(self.cfg.shm_dir, f"mvpi-{SCENE_BG}-{buf}.bgra")
                            Path(strip_path).write_bytes(sd["strip"])
                        strip_key, last_ox, last_fr = sc.key, None, None
                    ox = scenes.slide_x(sd["bw"] - sc.w, now)
                    if ox != last_ox:
                        off, stride = strip_view(sd["bw"], sc.w, sc.h, ox, self.cfg.rotate)
                        await self.mpv.command("overlay-add", SCENE_BG, x, y, strip_path, off, "bgra", w, h, stride)
                        last_ox = ox
                    i = int(now * scenes.FPS) % len(frames)
                    if i != last_fr:
                        raw = frames[i][0]
                        buf = self._bufs[SCENE] = self._bufs.get(SCENE, 0) ^ 1
                        path = os.path.join(self.cfg.shm_dir, f"mvpi-{SCENE}-{buf}.bgra")
                        Path(path).write_bytes(raw)
                        await self.mpv.command("overlay-add", SCENE, x, y, path, 0, "bgra", w, h, w * 4)
                        last_fr = i
                    self._scene_shown = True
            except MpvError:
                pass
            except Exception:  # noqa: BLE001
                log.exception("weather scene")
                self._scene = None

    async def clock_loop(self) -> None:
        """The analog clock's red second hand: the clock redrawn CLOCK_FPS times a second as its own overlay."""
        from mvpi import gadgets
        while True:
            await asyncio.sleep(1 / CLOCK_FPS)
            ck = self._clock
            if ck is None or not self.mpv.ready.is_set():
                continue
            try:
                x, y, size, *see = ck
                now = datetime.now()
                img = await asyncio.to_thread(gadgets.station_clock, now, size, gadgets.second_angle(now),
                                              None if see and see[0] else (6, 8, 12))
                async with self._layers:
                    if self._clock != ck:              # the page changed meanwhile
                        continue
                    await self.show_overlay(CLOCK, img, x, y)
                    self._clock_shown = True
            except Exception:  # noqa: BLE001
                log.exception("clock")
                self._clock = None

    def _now_playing(self) -> tuple | None:
        """(mode, key, meta, panel x, seconds left or None) of what the title lines show now."""
        if self.mode == "video" and self.video_news() is not None:
            return None                                  # the headline's lines are where the titles go
        if self.mode == "video" and self.current:
            m = self.current["meta"]
            return "video", (id(self.current), m.get("artist"), m.get("title"), m.get("year")), m, \
                self.cfg.video_width, None
        if self.mode == "music" and self.music:
            m = self.music
            return "music", (m.get("title"), m.get("artist"), m.get("album")), m, 0, None
        return None

    async def _seconds_left(self, mode: str, m: dict) -> float | None:
        dur = float(m.get("duration") or 0)
        if dur <= 0:
            return None
        if mode == "video":
            pos = float(m.get("start") or 0) + await self.position()
        else:
            pos = float(m.get("position") or 0)
            if m.get("state") == "playing":
                pos += time.monotonic() - float(m.get("_at") or time.monotonic())
        return dur - pos if pos > 0 else None

    async def title_loop(self, source=None, ids: tuple = TITLE) -> None:
        """The now-playing lines (video: artist, title; music: title, artist, album) as their own layers:
        drawn once per video or song, then only moved, sliding in one after the other from the left edge
        of their column at the start and back out in the same order before the end. With source=
        self._news_source and ids=NEWS_LINES: a headline's lines (panel.news_lines), the same way."""
        source = source or self._now_playing
        key, lines = None, []        # lines: [oid, path, (x, y, w, h), rows, lag, shown, width]
        t_in, t_out, checked = 0.0, None, 0.0

        async def hide_all():
            for ln in lines:
                if ln[5] is not None and ln[5] < ln[6]:
                    with contextlib.suppress(MpvError):
                        await self.mpv.command("overlay-remove", ln[0])
                ln[5] = None

        while True:
            t = time.monotonic()
            span_in = TITLE_IN_S + TITLE_LAG_S * max(0, len(lines) - 1)
            span_out = TITLE_OUT_S + TITLE_LAG_S * max(0, len(lines) - 1)
            moving = bool(lines) and (t - t_in < span_in if t_out is None else t - t_out < span_out)
            await asyncio.sleep(1 / TITLE_FPS if moving else 0.2)
            try:
                now = time.monotonic()
                np = source() if self.cfg.title_slide and self.mpv.ready.is_set() else None
                if np is None:
                    await hide_all()
                    key, lines = None, []
                    continue
                mode, k, m, px, _ = np
                k = (mode,) + k
                if k != key:                         # a new video or song: draw the lines once
                    await hide_all()
                    key, lines, t_out = k, [], None
                    pw = self.cfg.width - px if mode == "video" else self.cfg.width
                    if m.get("_news"):
                        specs = await asyncio.to_thread(panelmod.news_lines, m["_news"], mode,
                                                        (pw, self.cfg.height), self.fonts)
                    else:
                        specs = panelmod.title_lines(mode, m, (pw, self.cfg.height), self.fonts)
                    for n, (oid, spec) in enumerate(zip(ids, specs)):
                        img, pad = await asyncio.to_thread(panelmod.title_line_image, spec, self.fonts)
                        bw, rows = img.size
                        strip = Image.new("RGBA", (2 * bw, rows), (0, 0, 0, 0))   # [text | empty]: the
                        strip.paste(img, (0, 0))                                   # window slides over it
                        turned, _, _ = rotate_box(strip, 0, 0, self.cfg.width, self.cfg.height, self.cfg.rotate)
                        buf = self._bufs[oid] = self._bufs.get(oid, 0) ^ 1
                        path = os.path.join(self.cfg.shm_dir, f"mvpi-{oid}-{buf}.bgra")
                        raw = await asyncio.to_thread(bgra, turned)
                        Path(path).write_bytes(raw)
                        win, bx, by = rotate_box(Image.new("L", (bw, rows)), px + spec[4], spec[5] - pad,
                                                 self.cfg.width, self.cfg.height, self.cfg.rotate)
                        lines.append([oid, path, (bx, by, win.width, win.height), rows, n * TITLE_LAG_S, None, bw])
                    t_in, checked = now, 0.0
                    span_out = TITLE_OUT_S + TITLE_LAG_S * max(0, len(lines) - 1)
                if now - checked > 0.5:              # when it ends (follows pauses and seeks)
                    checked = now
                    left = await (self._news_left(mode) if m.get("_news") else self._seconds_left(mode, m))
                    lead = span_out + (0 if m.get("_news") else TITLE_GONE_S[mode])
                    if t_out is None and left is not None and left <= lead:
                        t_out = now
                    elif t_out is not None and left is not None and left > lead + 2:
                        t_out, t_in = None, now      # seeked back: in again
                for ln in lines:
                    oid, path, (bx, by, ww, wh), rows, lag, shown, bw = ln
                    off_x = title_offset(bw, now, t_in + lag, None if t_out is None else t_out + lag)
                    if off_x == shown:
                        continue
                    if off_x >= bw:                  # all behind the edge
                        if shown is not None and shown < bw:
                            with contextlib.suppress(MpvError):
                                await self.mpv.command("overlay-remove", oid)
                        ln[5] = off_x
                        continue
                    off, stride = strip_view(2 * bw, bw, rows, off_x, self.cfg.rotate)
                    async with self._layers:
                        if self.mode != mode:
                            break
                        with contextlib.suppress(MpvError):
                            await self.mpv.command("overlay-add", oid, bx, by, path, off, "bgra", ww, wh, stride)
                    ln[5] = off_x
            except Exception:  # noqa: BLE001
                log.exception("title")
                key, lines = None, []
                await asyncio.sleep(2)

    async def show_overlay(self, oid: int, img: Image.Image, x: int, y: int) -> None:
        """Hand mpv a picture to draw over the video (raw BGRA in shared memory). x, y: in the
        landscape layout; turned for the real screen when `rotate` is set."""
        img, x, y = rotate_box(img, x, y, self.cfg.width, self.cfg.height, self.cfg.rotate)
        buf = self._bufs[oid] = self._bufs.get(oid, 0) ^ 1   # double buffer: mpv may still read the other one
        path = os.path.join(self.cfg.shm_dir, f"mvpi-{oid}-{buf}.bgra")
        raw = await asyncio.to_thread(bgra, img)
        Path(path).write_bytes(raw)
        with contextlib.suppress(MpvError):
            await self.mpv.command("overlay-add", oid, x, y, path, 0, "bgra", img.width, img.height, img.width * 4)

    async def caption(self, body: dict) -> None:
        """MTV-style caption over the lower left of the video, for a few seconds."""
        if not self.cfg.video_caption:
            return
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
        inset = 16 + (BEZEL_MARGIN if self.cfg.video_bezel else 0)   # inside the bezel's opening
        await self.show_overlay(CAPTION, img, inset, h - img.height - inset)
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
        missing = len(self._disk_ids) < len(disks) or any(len(s["ids"]) < len(s["disks"]) for s in self.servers)
        if missing and time.monotonic() - self._disk_ids_at > 600:
            self._disk_ids_at = time.monotonic()        # find the disks' real entity names (10 min apart)
            all_ids = await self.ha.entity_ids()
            self._disk_ids = hamod.pc_disk_ids(all_ids, self.cfg.pc_prefix, disks)
            for s in self.servers:
                s["ids"] = hamod.pc_disk_ids(all_ids, s["prefix"], s["disks"])
        ids = hamod.pc_entities(self.cfg.pc_prefix, disks, self._disk_ids)
        for s in self.servers:
            ids += hamod.pc_entities(s["prefix"], s["disks"], s["ids"]) + hamod.server_entities(s["prefix"])
        ids += [e for e in (self.cfg.weather,) if e] + ["sun.sun"]     # the music player: music_loop
        pp = self.cfg.printer_prefix
        if pp:
            ids.append(pp + "print_status")              # the other printer sensors only while it prints
        st = await self.ha.states(ids)
        self.printer = None
        if pp and hamod.printer_from_states(st, pp, self.cfg.printer_printing) is not None:
            st.update(await self.ha.states([e for e in hamod.printer_entities(pp) if e not in st]))
            self.printer = hamod.printer_from_states(st, pp, self.cfg.printer_printing)
        self.pc = hamod.pc_from_states(st, self.cfg.pc_prefix, disks, self._disk_ids)
        self.net.append((self.pc.get("down"), self.pc.get("up")) if self.pc else (None, None))
        self.cpu_hist.append((self.pc.get("cpu"), tuple(self.pc.get("cores") or ())) if self.pc else (None, ()))
        for s in self.servers:
            pc = s["pc"] = hamod.pc_from_states(st, s["prefix"], s["disks"], s["ids"])
            s["net"].append((pc.get("down"), pc.get("up")) if pc else (None, None))
            s["cpu_hist"].append((pc.get("cpu"), tuple(pc.get("cores") or ())) if pc else (None, ()))
        self.weather = hamod.weather_text(st.get(self.cfg.weather)) if self.cfg.weather else ""
        if self.cfg.weather and time.monotonic() - self._fc_at > 1800:
            self._fc_at = time.monotonic()           # today's high / low / rain chance, every 30 min
            self._fc = await self.ha.forecast(self.cfg.weather)
        self.wx = hamod.weather_info(st.get(self.cfg.weather), st.get("sun.sun"), self._fc) \
            if self.cfg.weather else None
        if not self.current and self.mode != "video":
            await self.set_mode(self.rest_mode())

    async def update_music(self, st: dict | None) -> None:
        """This Pi's Music Assistant player, read every second (music_loop): a new track shows at once."""
        was_playing = bool(self.music and self.music.get("state") == "playing")
        music = hamod.music_from_state(st)
        if music:
            music["cover"] = await self.ha.image(music.pop("picture", ""))   # cached per picture
            music["_at"] = time.monotonic()           # when position was true (the title slides use it)
            old = self.music or {}
            same = all(old.get(k) == music.get(k) for k in ("title", "artist", "album"))
            if same and time.monotonic() - self._up_at < 5:
                music["up_next"] = old.get("up_next") or []
            else:                                     # a new track, or 5 s on: the queue again
                self._up_at = time.monotonic()
                music["up_next"] = await self.music_up_next(music.get("player") or "", music.get("queue") or "")
        new_track = bool(music and self.music and any(
            (self.music or {}).get(k) != music.get(k) for k in ("title", "artist", "album")))
        self.music = music
        if new_track and not self.current:
            self.quiet_restart("the song changed")
        if music and music["state"] == "playing" and not was_playing and self.current and not self.paused:
            log.info("Music started on this Pi: pausing the video")
            await self.pause(True)          # the jukebox hears "paused" and shows it in HA
        if not self.current and self.mode != "video":
            await self.set_mode(self.rest_mode())

    def quiet_restart(self, why: str) -> None:
        """Restart mpv now if it has grown past mpv_quiet_mb and no video is playing (see mpv_quiet_mb)."""
        if not self.cfg.mpv_quiet_mb or self.current or self._restarting:
            return
        mb = getattr(self.mpv, "rss", lambda: 0)()
        if mb <= self.cfg.mpv_quiet_mb:
            return
        log.info("mpv uses %d MB: restarting it now (%s)", mb, why)
        self._restarting = True
        self.mpv.ready.clear()          # a play arriving now waits for the new mpv (play() waits on ready)

        async def go():
            try:
                await self.mpv.restart()
            finally:
                self._restarting = False
        t = asyncio.ensure_future(go())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    async def quiet_loop(self) -> None:
        """On the clock page nothing is lost by a restart: check every 30 s."""
        while True:
            await asyncio.sleep(30)
            if self.mode == "idle" and not self.current and not self.music:
                self.quiet_restart("clock page")

    async def music_loop(self) -> None:
        while True:
            await asyncio.sleep(MUSIC_POLL_S)
            if not (self.ha and self.cfg.music_player):
                continue
            try:
                await self.update_music(await self.ha.state(self.cfg.music_player))
            except Exception:  # noqa: BLE001
                log.exception("Music player poll failed")
                await asyncio.sleep(5)

    async def music_up_next(self, player: str, queue_id: str = "") -> list[str]:
        """The next tracks in this Pi's Music Assistant queue, as "Artist – Title" (like the jukebox's).
        queue_id: from Home Assistant (active_queue); else the player is found by its name in MA, which
        can differ from HA's (HA adds the area: "Den Bar Screen")."""
        token = os.environ.get("MA_TOKEN", "").strip()
        if not (self.cfg.ma_url and token and (player or queue_id) and self.session):
            return []
        from mvdeck.ma import MaError, MusicAssistant
        try:
            if self._ma is None:
                self._ma = MusicAssistant(self.cfg.ma_url, token, self.session, timeout=5)
            if queue_id:
                self._ma_pid = queue_id
            if not self._ma_pid:
                found = await self._ma.players([player])
                self._ma_pid = found[0]["player_id"] if found else None
            if not self._ma_pid:
                return []
            q = await self._ma.queue(self._ma_pid)
            ci = q.get("current_index")
            if ci is None or int(q.get("items") or 0) <= ci + 1:
                return []
            key = (q.get("queue_id"), ci, q.get("items"))
            if key != self._up_key:
                items = await self._ma.queue_items(q.get("queue_id") or self._ma_pid, ci + 1, 3)
                out = []
                for it in items:
                    mi = it.get("media_item") or {}
                    artist = ", ".join(a.get("name") for a in mi.get("artists") or []
                                       if isinstance(a, dict) and a.get("name"))
                    title = str(mi.get("name") or it.get("name") or "")
                    out.append(f"{artist} – {title}" if artist else title)
                self._up_key, self._up_next = key, out
            return self._up_next
        except MaError as err:
            log.debug("Music Assistant queue: %s", err)
            self._ma_pid = None
            return []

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

    async def name_loop(self) -> None:
        """Follow the name given in Home Assistant to this Pi's Music Assistant speaker (music_player):
        the jukebox lists the Pi under it, and the speaker gets it in Music Assistant (its own name,
        squeezelite's, stays the default there). Checked every minute."""
        await asyncio.sleep(10)
        while True:
            try:
                if self.cfg.follow_ha_name and self.ha and self.cfg.music_player:
                    st = await self.ha.state(self.cfg.music_player)
                    a = (st or {}).get("attributes") or {}
                    name = str(a.get("friendly_name") or "").strip()[:40]
                    if name and name != self.name:
                        log.info("Name from Home Assistant: %s (was %s)", name, self.name)
                        self.name = name
                        self._register_now.set()
                    if name and a.get("active_queue"):
                        await self.ma_name(str(a["active_queue"]), name)
            except Exception:  # noqa: BLE001
                log.exception("Following Home Assistant's name")
            await asyncio.sleep(60)

    async def ma_name(self, player_id: str, name: str) -> None:
        """Give the speaker this name in Music Assistant, if it has another."""
        token = os.environ.get("MA_TOKEN", "").strip()
        if not (self.cfg.ma_url and token and self.session):
            return
        from mvdeck.ma import MaError, MusicAssistant
        if self._ma is None:
            self._ma = MusicAssistant(self.cfg.ma_url, token, self.session, timeout=5)
        try:
            c = await self._ma("config/players/get", player_id=player_id) or {}
            if (c.get("name") or c.get("default_name")) == name:
                return
            await self._ma("config/players/save", player_id=player_id, values={"name": name})
            log.info("Music Assistant speaker %s renamed %s", player_id, name)
        except MaError as err:
            log.warning("Renaming the Music Assistant speaker: %s", err)

    async def register_loop(self) -> None:
        """Announce this player to the jukebox every minute (like the Kodi add-on), and at once when its
        name changes."""
        while True:
            try:
                async with self.session.post(f"{self.cfg.jukebox_url.rstrip('/')}/register", json={
                        "name": self.name, "type": "pi", "port": self.cfg.port, "custom_name": True},
                        timeout=aiohttp.ClientTimeout(total=10)) as r:
                    if r.status != 200:
                        log.warning("Jukebox refused the registration: HTTP %s", r.status)
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                log.info("Jukebox not reachable at %s (%s)", self.cfg.jukebox_url, err.__class__.__name__)
            self._register_now.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._register_now.wait(), 60)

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
            web.get("/frame", self.h_frame), web.post("/volume", self.h_volume), web.post("/eq", self.h_eq),
            web.post("/mute", self.h_mute),
            web.get("/panel", self.h_panel)])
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

    async def h_panel(self, req: web.Request) -> web.Response:
        """The screen as the agent last drew it (landscape PNG): the panel, and in video mode the latest
        captured frame in the video area. For screenshots: the screen itself cannot be read back on a Pi."""
        if not self.panel_img:
            raise web.HTTPNotFound(text="nothing drawn yet")
        img, x = self.panel_img

        def compose() -> bytes:
            full = Image.new("RGB", (self.cfg.width, self.cfg.height), (0, 0, 0))
            if x and self.frame:
                with contextlib.suppress(OSError):
                    fr = Image.open(io.BytesIO(self.frame)).convert("RGB")
                    full.paste(fr.resize((x, self.cfg.height)), (0, 0))
            full.paste(img.convert("RGB"), (x, 0))
            out = io.BytesIO()
            full.save(out, "PNG")
            return out.getvalue()
        return web.Response(body=await asyncio.to_thread(compose), content_type="image/png")

    async def h_notify(self, req: web.Request) -> web.Response:
        b = await req.json()
        self.notify(str(b.get("title") or ""), str(b.get("message") or ""), int(b.get("ms") or 4000),
                    str(b.get("level") or "info"), str(b.get("icon") or ""))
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
        vol = muted = None
        with contextlib.suppress(MpvError):
            vol = await self.mpv.get("volume", None)
            muted = await self.mpv.get("mute", None)
        return web.json_response({"name": self.name, "state": state,
                                  "id": self.current["id"] if self.current else None,
                                  "position": await self.position(), "mode": self.mode,
                                  "music": bool(self.music), "video": video,
                                  "volume": round(vol) if isinstance(vol, (int, float)) else None,
                                  "muted": bool(muted), "eq": self.eq,
                                  "frame": self.frame_n if self.current and self.frame else 0})

    async def h_frame(self, req: web.Request) -> web.Response:
        if not (self.current and self.frame):
            raise web.HTTPNotFound()
        return web.Response(body=self.frame, content_type="image/jpeg")

    async def h_volume(self, req: web.Request) -> web.Response:
        """{"volume": 0-100}: the video's own volume (mpv), for the Stream Deck's volume dial."""
        vol = max(0, min(100, int((await req.json()).get("volume", 100))))
        await self.set_volume(vol)
        return web.json_response({"ok": True, "volume": vol})

    async def h_mute(self, req: web.Request) -> web.Response:
        """{"mute": bool}: the video's sound off or on, for the Stream Deck."""
        mute = bool((await req.json()).get("mute", True))
        await self.mpv.set("mute", mute)
        self._media_force = True                    # Home Assistant shows it at once
        return web.json_response({"ok": True, "muted": mute})

    async def h_eq(self, req: web.Request) -> web.Response:
        """{"on": bool, "bass" / "mid" / "treble": -10..10 dB}: the videos' equalizer; what is left out stays."""
        try:
            await self.set_eq(await req.json())
        except (MpvError, asyncio.TimeoutError) as err:
            raise web.HTTPServiceUnavailable(text=f"mpv: {err}") from err
        return web.json_response({"ok": True, "eq": self.eq})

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
        if self.cfg.mqtt_host:
            loop = asyncio.get_running_loop()
            c = self.cfg
            self.bus = LcdBus(c.mqtt_host, c.mqtt_port, *self.mqtt_login, c.mqtt_id, c.mqtt_name, c.mqtt_announce,
                              c.mqtt_topic, (c.width, c.height),
                              lambda a: loop.call_soon_threadsafe(self.notify, a.title, a.text, int(a.seconds * 1000),
                                                                  a.level, a.icon, a.color),
                              c.mqtt_summary, lambda b: loop.call_soon_threadsafe(self.set_homelab, b), c.mqtt_group)
            if c.mqtt_news:
                self.bus.listen(c.mqtt_news, lambda t, p: loop.call_soon_threadsafe(self.set_news, t, p))
            if c.ha_media:
                from mvpi.hamedia import MediaPlayer
                self.media = MediaPlayer(c.mqtt_id, c.ha_media, self.bus.topic + "/status", c.ha_discovery)
                self.bus.listen(self.media.cmd_prefix(),
                                lambda t, p: loop.call_soon_threadsafe(self._media_cmd, t, p))
                self.bus.on_connected.append(lambda: loop.call_soon_threadsafe(self._media_connected))
            try:
                self.bus.start()
            except Exception as err:                 # paho missing, bad host...: the rest keeps working
                log.warning("MQTT off: %s", err)
                self.bus = None
        tasks = [asyncio.create_task(c) for c in (self.mpv.run(), self.ha_loop(), self.panel_loop(),
                                                  self.register_loop(), self.anim_loop(),
                                                  self.scene_loop(), self.clock_loop(), self.meter_loop(),
                                                  self.media_loop(), self.title_loop(),
                                                  self.title_loop(self._news_source, NEWS_LINES), self.music_loop(),
                                                  self.name_loop(), self.quiet_loop())]
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await self.leave()
            if self.bus:
                await asyncio.to_thread(self.bus.stop)
            await runner.cleanup()
            await self.session.close()
