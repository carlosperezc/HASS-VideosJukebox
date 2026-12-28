"""The Stream Deck + as a Music Assistant remote, one speaker at a time.

Music page
  keys    [cover: play/pause] [prev] [play/pause] [next]
          [speaker: pick]     [shuffle] [repeat] [like]
  dial 1  volume (push: bar <-> PC volume, when there is a PC page; hold: mute)
  dial 2  seek (push: next page; hold: Sound page)
  dial 3  scroll the queue (push: jump to it)
  dial 4  scroll the playlists (push: play it, hold: add the current track to it)
  strip   now playing + progress | queue | playlists; tap zones 1-2 = play/pause, 3/4 = like pushing dial 3/4

Speakers page (from the speaker key)
  keys 0-5 the speakers, 6 more (if any), 7 back. Picking one moves the music there if it was playing.

Sound page (eqpage.py): the videos' equalizer; dial 1 volume, dials 2-4 bass, mid, treble.
Hold dial 2 to open it from any page, and to go back to music. The strip's last line says what each push does.
PC page (deck.pc in the config, see pcpage.py): Home Assistant keys and the PC's media and volume.
Home Assistant pages (deck.pages): 8 keys each, for lights, switches, scenes, scripts...
Pages go music -> PC -> deck.pages in order. Next page: push dial 2 (on every page), or swipe the strip
left (right: previous). On the Home Assistant pages dial 4 turns through the pages too.

Hardware-free: the surface (real deck or a fake in tests) gets PIL images; events come in through
key() / dial_turn() / dial_push() / touch().
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Protocol

from PIL import Image

from mvpi.panel import Fonts

from . import ui
from .eqpage import EqPage
from .ma import MaError, MusicAssistant, elapsed, outside_source

log = logging.getLogger("mvdeck")

HOLD_S = 0.8          # dial 4 held this long = add to playlist; dial 1 = mute; dial 2 = Sound page
PC_VOL_S = 30         # dial 1 goes back to the bar's volume after this long untouched on the PC's
BROWSE_S = 8          # a scrolled queue/playlist cursor goes back after this
OVER_S = 2            # volume/seek overlay stays this long after the last turn


class Surface(Protocol):
    def set_key(self, i: int, img: Image.Image) -> None: ...
    def set_strip(self, img: Image.Image) -> None: ...
    def set_brightness(self, pct: int) -> None: ...


@dataclass
class Config:
    ma_url: str = "http://music-assistant.local:8095"
    players: list[str] = field(default_factory=list)   # names or ids offered (empty = all available)
    default_player: str = ""                           # before one is picked (e.g. "Bar screen")
    brightness: int = 70
    dim_brightness: int = 10
    dim_after_s: int = 300                             # idle and nothing playing
    poll_s: float = 1.0
    state_file: str = "/var/lib/mvdeck/state.json"
    volume_step: int = 2
    seek_step: int = 5
    ha_url: str = ""                                   # from home_assistant.url (the PC page)
    ha_verify_ssl: bool = True
    pc: dict = field(default_factory=dict)             # the PC page; empty = no PC page
    pages: list[dict] = field(default_factory=list)    # Home Assistant pages: {name, keys: [...]}, after PC
    agent_url: str = "http://127.0.0.1:8090"           # the bar screen's agent: what video the jukebox plays here
    eq: dict | bool = field(default_factory=dict)      # the Sound page: {presets: [...]}; false = no Sound page
    icons: str = "forge"                               # icon set: a folder of mvdeck/icons, or a path; "" = drawn


class Controller:
    def __init__(self, cfg: Config, ma: MusicAssistant, surface: Surface, fonts: Fonts, pc=None,
                 ha_pages: list | None = None, ha=None, sound: bool = False):
        self.cfg, self.ma, self.surface, self.fonts = cfg, ma, surface, fonts
        self.ha = ha                       # mvpi.ha.HomeAssistant: the jukebox's buttons
        self.video: dict | None = None     # the music video playing on this Pi (agent /status), or None
        self.frame: bytes | None = None
        self.frame_n = 0
        self._http = None
        self.pc = pc                       # pcpage.PcPage or None
        self.eq = EqPage(cfg.eq if isinstance(cfg.eq, dict) else {}, fonts, self._agent) if sound else None
        self.ha_pages = ([self.eq] if self.eq else []) + ([pc] if pc else []) + list(ha_pages or [])   # after music
        self.pc_read_at = 0.0
        self.page = "music"
        self.spk_page = 0
        self.player: str | None = None
        self.players: list[dict] = []
        self.q: dict = {}
        self.pl: dict = {}                 # the selected player's entry from players/all
        self.error: str | None = None
        self.msg: tuple[str, float] | None = None
        self.touched = time.time()
        self.fav: dict[str, tuple[bool, float]] = {}
        # dial state
        self.vol_target: int | None = None
        self.vol_at = 0.0
        self.seek_target: float | None = None
        self.seek_at = 0.0
        self.qcur: int | None = None
        self.qcur_at = 0.0
        self.qcur_item: dict | None = None
        self.next_item: dict | None = None
        self.lcur: int | None = None
        self.lcur_at = 0.0
        self.lists: list[dict] = []
        self.push4_at: float | None = None
        self.push1_at: float | None = None
        self._holds: dict[int, asyncio.TimerHandle] = {}    # dials down whose hold has not happened yet
        self.vol_pc = False                # dial 1 turns the PC's volume (pushed over from the bar's)
        self.vol_pc_at = 0.0
        # drawing
        self.sent: dict = {}
        self._strip_key = None
        self._vol_sender: asyncio.Task | None = None    # sends the bar video's volume as the dial turns
        self._strip_job: asyncio.Task | None = None     # draws the strip in a thread while a dial turns
        self._strip_again = False
        self.cover_url: str | None = None
        self.cover: bytes | None = None
        self.brightness: int | None = None
        self._wake = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()
        self._load()

    # ---------------------------------------------------------------- state file
    def _load(self):
        try:
            with open(self.cfg.state_file) as f:
                self.player = json.load(f).get("player")
        except (OSError, ValueError, AttributeError):
            pass

    def _save(self):
        try:
            with open(self.cfg.state_file, "w") as f:
                json.dump({"player": self.player}, f)
        except OSError as e:
            log.warning("cannot save %s: %s", self.cfg.state_file, e)

    # ---------------------------------------------------------------- reading
    def _pick(self) -> dict | None:
        for want in (self.player, self.cfg.default_player):
            if want:
                p = next((p for p in self.players if want in (p.get("player_id"), p["_name"])), None)
                if p:
                    return p
        return self.players[0] if self.players else None

    @property
    def pid(self) -> str | None:
        return self.pl.get("player_id") if self.pl else None

    @property
    def qid(self) -> str | None:
        return self.q.get("queue_id") or self.pid

    def hp(self):
        """The Home Assistant page shown now, or None (music / speakers)."""
        for pg in self.ha_pages:
            if pg.name == self.page:
                return pg
        return None

    # ---------------------------------------------------------------- the bar screen's video
    async def _agent(self, method: str, path: str, body: dict | None = None):
        """JSON (or bytes for /frame) from the bar screen's agent; None when it does not answer."""
        import aiohttp
        if self._http is None:
            self._http = aiohttp.ClientSession()
        try:
            async with self._http.request(method, self.cfg.agent_url.rstrip("/") + path, json=body,
                                          timeout=aiohttp.ClientTimeout(total=3)) as r:
                if r.status != 200:
                    return None
                return await r.read() if path == "/frame" else await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def read_video(self):
        st = await self._agent("GET", "/status") if self.cfg.agent_url else None
        if self.eq:
            self.eq.update(st)
        v = (st or {}).get("video")
        if not v or st.get("state") not in ("playing", "paused"):
            self.video, self.frame, self.frame_n = None, None, 0
            return
        self.video = {**v, "paused": st["state"] == "paused", "volume": st.get("volume"),
                      "muted": bool(st.get("muted"))}
        n = int(st.get("frame") or 0)
        if n and n != self.frame_n:
            self.frame = await self._agent("GET", "/frame")
            self.frame_n = n if self.frame else 0
        elif not n:
            self.frame = None

    def vmode(self) -> bool:
        """The music page follows the video while the jukebox plays one on this Pi (and so does the
        volume dial on the Sound page)."""
        return bool(self.video) and (self.page == "music" or self._on_sound())

    def _on_sound(self) -> bool:
        return self.eq is not None and self.page == self.eq.name

    async def _video_pause(self):
        await self._agent("POST", "/pause", {"pause": not self.video.get("paused")})

    async def _jukebox(self, action: str):
        if not self.ha:
            raise MaError("jukebox: needs Home Assistant (home_assistant.url)")
        if not await self.ha.call("button", "press", {"entity_id": "button.jukebox_" + action}):
            self.say("Jukebox did not answer")

    def _send_video_volume(self):
        """The bar's player is on this Pi and answers in a few ms: send the volume at once while the
        dial turns, always the latest value (one request at a time), so what you hear follows the knob."""
        if self._vol_sender is None or self._vol_sender.done():
            self._vol_sender = asyncio.get_running_loop().create_task(self._video_volume_sender())

    async def _video_volume_sender(self):
        sent = None
        while self.vol_target is not None and self.vol_target != sent:
            sent = self.vol_target
            r = await self._agent("POST", "/volume", {"volume": sent})
            if r and self.video is not None:
                self.video["volume"] = r.get("volume", sent)

    def video_strip_state(self) -> dict:
        v = self.video or {}
        now = time.time()
        title = v.get("title") or ""
        artist = v.get("artist") or ""
        if v.get("year"):
            artist = "%s · %s" % (artist, v["year"]) if artist else str(v["year"])
        vol = self.vol_target if self.vol_target is not None else v.get("volume")
        s = {"speaker": "Jukebox" + (" · %s" % v["mix"] if v.get("mix") else ""), "title": title, "artist": artist,
             "pos": v.get("position") or 0, "dur": v.get("duration") or 0, "volume": vol, "muted": v.get("muted"), "acts": self.acts()}
        if self.vol_target is not None:
            if now - self.vol_at < OVER_S:
                s["over1"] = {"label": "Volume", "value": "%d%%" % self.vol_target, "frac": self.vol_target / 100}
            elif v.get("volume") == self.vol_target or now - self.vol_at > 5:
                self.vol_target = None
        up = v.get("up_next") or []
        nxt = str(up[0]) if up else ""
        a, _, t = nxt.partition(" – ")
        s["queue"] = {"label": "Up next" + ("  (%d)" % len(up) if len(up) > 1 else ""),
                      "title": (t or a) if nxt else "—", "sub": a if t else ""}
        s["lists"] = {"label": "Music video", "title": v.get("mix") or "Jukebox",
                      "sub": "paused" if v.get("paused") else "playing"}
        return self._pc_volume(s, now)

    async def refresh(self):
        await self.read_video()
        hp = self.hp()
        todo = [hp] if hp else []
        if self.pc and self.pc is not hp and (time.time() - self.pc_read_at > 15 or self.vol_pc):
            todo.append(self.pc)           # the PC's now playing keeps the deck awake
        if self.pc in todo:
            self.pc_read_at = time.time()
        for pg in todo:
            try:
                await pg.refresh()
            except Exception:  # noqa: BLE001
                log.exception("Home Assistant refresh failed")
        try:
            self.players = await self.ma.players(self.cfg.players)
            self.pl = self._pick() or {}
            self.q = await self.ma.queue(self.pid) if self.pid else {}
            if not self.q:                       # AirPlay and the like play without a queue
                self.q = outside_source(self.pl) or {}
            ci = self.q.get("current_index")
            if ci is not None and int(self.q.get("items") or 0) > ci + 1:
                items = await self.ma.queue_items(self.qid, ci + 1, 1)
                self.next_item = items[0] if items else None
            else:
                self.next_item = None
            self.error = None
        except MaError as e:
            if self.error != str(e):
                log.warning("%s", e)
            self.error = str(e)
        url = self.q.get("cover") or self.ma.image_url(self.q.get("current_item"), 240)
        if url != self.cover_url:
            self.cover_url = url
            self.cover = await self.ma.fetch(url) if url else None

    # ---------------------------------------------------------------- events (asyncio thread)
    def _run(self, coro):
        t = asyncio.ensure_future(self._guard(coro))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def _guard(self, coro):
        try:
            await coro
        except MaError as e:
            log.warning("%s", e)
            self.say(str(e).split(":", 1)[-1].strip()[:60] or "Music Assistant error")
        await self.refresh()
        self.draw()

    def say(self, text: str, secs: float = 3):
        self.msg = (text, time.time() + secs)

    def _touch(self):
        self.touched = time.time()

    def key(self, i: int, pressed: bool):
        if not pressed:
            return
        self._touch()
        hp = self.hp()
        if self._on_sound() and i == 7:
            self.page = "music"
        elif hp:
            self._run(hp.press(i))
        elif self.vmode():
            act = {2: self._video_pause, 1: lambda: self._jukebox("previous"),
                   3: lambda: self._jukebox("next"), 7: lambda: self._jukebox("stop")}.get(i)
            if i == 4:
                self.page, self.spk_page = "speakers", 0
            elif act:
                self._run(act())
        elif self.page == "speakers":
            self._speaker_key(i)
        else:
            act = {0: self._like, 1: self._prev, 2: self._play_pause, 3: self._next,
                   5: self._shuffle, 6: self._repeat, 7: self._stop}.get(i)
            if i == 4:
                self.page, self.spk_page = "speakers", 0
            elif act:
                self._run(act())
        self.draw()

    def dial_turn(self, i: int, steps: int):
        self._touch()
        now = time.time()
        hp = self.hp()
        if hp and not (self._on_sound() and i == 0):          # dial 1 on the Sound page: volume, below
            if i == 3 and not self._on_sound():
                self.flip(1 if steps > 0 else -1)
            else:
                c = hp.dial_turn(i, steps)
                if c:
                    self._run(c)
            self.draw_soon()
            return
        if i == 0 and self.vol_pc and self.pc:
            self.vol_pc_at = now
            self._run(self.pc.volume(steps))
            self.draw_soon()
            return
        if self.vmode():
            if i == 0:
                base = self.vol_target if self.vol_target is not None else int(self.video.get("volume") or 100)
                self.vol_target = max(0, min(100, base + steps * self.cfg.volume_step))
                self.vol_at = now
                self._send_video_volume()
            else:
                self.say("A music video is playing: keys and volume only")
            self.draw_soon()
            return
        if i == 0:
            base = self.vol_target if self.vol_target is not None else int(self.pl.get("volume_level") or 0)
            self.vol_target = max(0, min(100, base + steps * self.cfg.volume_step))
            self.vol_at = now
            self._run(self._apply_volume(self.vol_target))
        elif i == 1 and self.outside and not self.outside["seek"]:
            self.say(self._not_here())
        elif i == 1:
            dur = self._dur()
            base = self.seek_target if self.seek_target is not None else elapsed(self.q)
            self.seek_target = max(0.0, min(float(dur or 1e9) - 1, base + steps * self.cfg.seek_step))
            self.seek_at = now
            self._run(self._apply_seek())
        elif i == 2:
            n = int(self.q.get("items") or 0)
            if n:
                base = self.qcur if self.qcur is not None else int(self.q.get("current_index") or 0)
                self.qcur = max(0, min(n - 1, base + steps))
                self.qcur_at = now
                self._run(self._load_qcur(self.qcur))
        elif i == 3:
            self._run(self._scroll_lists(steps))
        self.draw_soon()

    def dial_push(self, i: int, pressed: bool):
        self._touch()
        if i == 1:                         # dial 2, everywhere: next page; held: the Sound page and back
            if not self.eq:
                if pressed:
                    self.flip(1)
            elif pressed:
                self._hold(i, self._toggle_sound)
            elif self._released(i):
                self.flip(1)
            return
        if self._on_sound() and i in (2, 3):
            if pressed:
                self._hold(i, lambda: self.eq.hold(i))
            else:
                self._released(i)
            return
        self._released(i)                  # pressed on the Sound page, let go on another one
        hp = self.hp()
        if hp and not (self._on_sound() and i == 0):
            c = hp.dial_push(i, pressed)
            if c:
                self._run(c)
            return
        if i == 0:                         # mute if held; else swap bar / PC volume (or mute, no PC page)
            if pressed:
                self.push1_at = time.time()
                return
            held = self.push1_at is not None and time.time() - self.push1_at >= HOLD_S
            self.push1_at = None
            if held or not self.pc:
                if self.vol_pc:
                    self._run(self.pc.mute())
                elif self.vmode():
                    self._run(self._video_mute())
                else:
                    self._run(self._mute())
            else:
                self._swap_volume()
            self.draw()
            return
        if self.vmode():
            return
        if i == 3:                         # play on release, add if held
            if pressed:
                self.push4_at = time.time()
                return
            held = self.push4_at is not None and time.time() - self.push4_at >= HOLD_S
            self.push4_at = None
            self._run(self._add_to_list() if held else self._play_list())
            return
        if not pressed:
            return
        if i == 2:
            self._run(self._jump())

    def _hold(self, i: int, action):
        """Do `action` once dial i has been down for HOLD_S, without waiting for its release."""
        def fire():
            self._holds.pop(i, None)
            self._touch()
            action()
            self.draw()
        self._released(i)
        self._holds[i] = asyncio.get_running_loop().call_later(HOLD_S, fire)

    def _released(self, i: int) -> bool:
        """Dial i let go: True if that was before its hold happened (a short push)."""
        t = self._holds.pop(i, None)
        if t:
            t.cancel()
        return t is not None

    def _toggle_sound(self):
        self.page = "music" if self._on_sound() else self.eq.name

    async def _video_mute(self):
        r = await self._agent("POST", "/mute", {"mute": not self.video.get("muted")})
        if r is None:
            self.say("The bar screen did not answer")

    def acts(self) -> list[list[tuple[str, str]]]:
        """What pushing and holding each dial does now, for the strip's last line (ui.actions)."""
        pages = [("Push", "page")] if len(self.pages()) > 1 or self._on_sound() else []
        if self.eq:
            pages.append(("Hold", "music" if self._on_sound() else "sound"))
        hp = self.hp()
        if hp and not self._on_sound():
            return [[("Push", "mute")] if hp is self.pc and self.pc.pc_online() else [], pages, [], [("Turn", "pages")]]
        vol = [("Push", "bar vol" if self.vol_pc else "PC vol"), ("Hold", "mute")] if self.pc else [("Push", "mute")]
        if self._on_sound():
            reset = [("Hold", "0 dB")] if self.eq.ok else []
            return [vol, pages, reset, reset]
        if self.vmode():
            return [vol, pages, [], []]
        return [vol, pages, [("Push", "play it")], [("Push", "play"), ("Hold", "add song")]]

    def _swap_volume(self):
        if not self.vol_pc and not self.pc.pc_online():
            self.say("The PC is off", 1.5)
            return
        self.vol_pc = not self.vol_pc
        self.vol_pc_at = time.time()
        self.say("Dial 1: PC volume" if self.vol_pc else "Dial 1: bar volume", 1.2)

    def _pc_volume(self, s: dict, now: float) -> dict:
        """The strip's volume knob showing the PC's volume while dial 1 is on it."""
        if self.vol_pc and now - self.vol_pc_at > PC_VOL_S:
            self.vol_pc = False
        if not self.vol_pc or not self.pc:
            return s
        pc = self.pc
        try:
            vol = int(float(pc._state(pc.e_vol)))
        except (TypeError, ValueError):
            vol = None
        recent = pc.vol_target is not None and now - pc.vol_at < 5
        s.pop("over1", None)
        s.update(vol_label="PC volume", volume=pc.vol_target if recent else vol,
                 muted=pc._state(pc.e_mute) == "on")
        if recent and now - pc.vol_at < OVER_S:
            s["over1"] = {"label": "PC volume", "value": "%d%%" % pc.vol_target, "frac": pc.vol_target / 100}
        return s

    def pages(self) -> list[str]:
        """The pages dial 2 goes through; the Sound page is opened by holding it instead."""
        return ["music"] + [pg.name for pg in self.ha_pages if pg is not self.eq]

    def flip(self, direction: int):
        """Next/previous page (the speakers page counts as music)."""
        pages = self.pages()
        cur = pages.index(self.page) if self.page in pages else 0
        self.page = pages[(cur + direction) % len(pages)]
        if self.hp():
            self._run(asyncio.sleep(0))        # refresh now (it reads the page shown)
        self.draw()

    def touch(self, kind: str, x: int, y: int = 0, x_out: int | None = None):
        """kind: short / long / drag. A drag of 100 px or more flips the page (left: next)."""
        self._touch()
        if kind == "drag":
            if x_out is not None and abs(int(x_out) - int(x)) >= 100:
                self.flip(1 if int(x_out) < int(x) else -1)
            return
        hp = self.hp()
        if hp:
            c = hp.touch(kind, x)
            if c:
                self._run(c)
            return
        zone = min(3, max(0, int(x) // ui.ZONE))
        if self.page != "music":
            return
        if zone <= 1:
            self._run(self._play_pause())
        elif zone == 2:
            self._run(self._jump())
        else:
            self._run(self._add_to_list() if kind == "long" else self._play_list())

    # ---------------------------------------------------------------- actions
    def _need(self):
        if not self.pid:
            raise MaError("no speaker available")

    @property
    def outside(self) -> dict | None:
        """The source playing from outside Music Assistant's queues (ma.outside_source), or None."""
        return self.q.get("outside")

    def _not_here(self) -> str:
        return "%s: use the device that is playing" % self.outside["name"]

    async def _transport(self, queue_cmd: str, player_cmd: str, can: str | None):
        """A queue command; for an outside source the player's own, if the source allows it. The queue's
        would start this speaker's old queue over it."""
        self._need()
        if not self.outside:
            await self.ma("player_queues/" + queue_cmd, queue_id=self.qid)
        elif can and not self.outside[can]:
            self.say(self._not_here())
        else:
            await self.ma("players/cmd/" + player_cmd, player_id=self.pid)

    async def _play_pause(self):
        await self._transport("play_pause", "play_pause", "play_pause")

    async def _stop(self):
        await self._transport("stop", "stop", None)

    async def _next(self):
        await self._transport("next", "next", "next_previous")

    async def _prev(self):
        await self._transport("previous", "previous", "next_previous")

    async def _shuffle(self):
        self._need()
        if self.outside:
            self.say(self._not_here())
            return
        await self.ma("player_queues/shuffle", queue_id=self.qid, shuffle_enabled=not self.q.get("shuffle_enabled"))

    async def _repeat(self):
        self._need()
        if self.outside:
            self.say(self._not_here())
            return
        nxt = {"off": "all", "all": "one"}.get(self.q.get("repeat_mode") or "off", "off")
        await self.ma("player_queues/repeat", queue_id=self.qid, repeat_mode=nxt)

    def _media(self) -> dict:
        return (self.q.get("current_item") or {}).get("media_item") or {}

    def _is_fav(self, mi: dict) -> bool:
        f = self.fav.get(mi.get("uri"))
        if f and f[1] > time.time():
            return f[0]
        return bool(mi.get("favorite"))

    async def _like(self):
        mi = self._media()
        uri = mi.get("uri")
        if self.outside:
            self.say("%s: not in the library" % self.outside["name"])
            return
        if not uri:
            raise MaError("nothing playing")
        fav = self._is_fav(mi)
        if fav:
            lib_id = uri.rsplit("/", 1)[-1] if uri.startswith("library://") else mi.get("item_id")
            await self.ma("music/favorites/remove_item", media_type=mi.get("media_type") or "track",
                          library_item_id=lib_id)
        else:
            await self.ma("music/favorites/add_item", item=uri)
        self.fav[uri] = (not fav, time.time() + 15)
        self.say("Removed from favourites" if fav else "Added to favourites")

    async def _mute(self):
        self._need()
        await self.ma("players/cmd/volume_mute", player_id=self.pid, muted=not self.pl.get("volume_muted"))

    async def _apply_volume(self, target: int):
        await asyncio.sleep(0.25)                 # turning fast: only the last value is sent
        if target != self.vol_target or not self.pid:
            return
        await self.ma("players/cmd/volume_set", player_id=self.pid, volume_level=target)

    async def _apply_seek(self):
        at = self.seek_at
        await asyncio.sleep(0.7)
        if at != self.seek_at or self.seek_target is None or not self.pid:
            return
        target, self.seek_target = int(self.seek_target), None
        if self.outside:
            await self.ma("players/cmd/seek", player_id=self.pid, position=target)
        else:
            await self.ma("player_queues/seek", queue_id=self.qid, position=target)

    async def _load_qcur(self, idx: int):
        await asyncio.sleep(0.15)
        if idx != self.qcur:
            return
        items = await self.ma.queue_items(self.qid, idx, 1)
        if idx == self.qcur:
            self.qcur_item = items[0] if items else None

    async def _jump(self):
        self._need()
        if self.qcur is None or self.qcur == self.q.get("current_index"):
            return
        idx, self.qcur, self.qcur_item = self.qcur, None, None
        await self.ma("player_queues/play_index", queue_id=self.qid, index=idx)

    async def _scroll_lists(self, steps: int):
        self.lists = await self.ma.playlists()
        if not self.lists:
            return
        base = self.lcur if self.lcur is not None else -1 if steps > 0 else 0
        self.lcur = (base + steps) % len(self.lists)
        self.lcur_at = time.time()

    def _cur_list(self) -> dict | None:
        if self.lcur is None or not self.lists or time.time() - self.lcur_at > BROWSE_S:
            return None
        return self.lists[self.lcur % len(self.lists)]

    async def _play_list(self):
        self._need()
        pl = self._cur_list()
        if not pl:
            return
        await self.ma("player_queues/play_media", queue_id=self.pid, media=pl["uri"], option="replace")
        self.lcur = None
        self.say("Playing %s" % pl.get("name"))

    async def _add_to_list(self):
        pl = self._cur_list()
        if not pl:
            self.say("Turn dial 4 to pick a playlist")
            return
        if not pl.get("is_editable"):
            raise MaError("%s can't be changed" % pl.get("name"))
        uri = self._media().get("uri")
        if self.outside:
            self.say("%s: not in the library" % self.outside["name"])
            return
        if not uri:
            raise MaError("nothing playing")
        await self.ma("music/playlists/add_playlist_tracks", db_playlist_id=pl["item_id"], uris=[uri])
        self.say("Added to %s" % pl.get("name"))

    # ---------------------------------------------------------------- speakers page
    def _spk_slice(self) -> tuple[list[dict], bool]:
        per = 6
        more = len(self.players) > 7
        if not more:
            return self.players[:7], False
        start = (self.spk_page * per) % max(1, len(self.players))
        return self.players[start:start + per], True

    def _speaker_key(self, i: int):
        shown, more = self._spk_slice()
        if i == 7:
            self.page = "music"
        elif more and i == 6:
            self.spk_page = (self.spk_page + 1) % ((len(self.players) + 5) // 6)
        elif i < len(shown):
            self._run(self._choose(shown[i]))
            self.page = "music"

    async def _choose(self, p: dict):
        new = p["player_id"]
        if self.pid and new != self.pid and self.q.get("state") == "playing" and not self.outside:
            await self.ma("player_queues/transfer", source_queue_id=self.qid, target_queue_id=new, auto_play=True)
            log.info("queue moved %s -> %s", self.pid, new)
        self.player = new
        self._save()
        self.say("Speaker: %s" % p["_name"], 2)

    # ---------------------------------------------------------------- drawing
    def _dur(self) -> float:
        cur = self.q.get("current_item") or {}
        return float(cur.get("duration") or (cur.get("media_item") or {}).get("duration") or 0)

    def _artist(self, item: dict | None) -> str:
        mi = (item or {}).get("media_item") or {}
        arts = mi.get("artists") or []
        names = [a.get("name") for a in arts if isinstance(a, dict) and a.get("name")]
        return ", ".join(names) or str(mi.get("artist_str") or "")

    def _title(self, item: dict | None) -> str:
        mi = (item or {}).get("media_item") or {}
        return str(mi.get("name") or (item or {}).get("name") or "")

    def strip_state(self) -> dict:
        now = time.time()
        if self.msg and self.msg[1] > now:
            return {"msg": self.msg[0]}
        self.msg = None
        if self.error:
            return {"msg": "Music Assistant: " + self.error.split(":", 1)[-1].strip()}
        cur = self.q.get("current_item")
        s = {"speaker": self.pl.get("_name"), "state": self.q.get("state"),
             "title": self._title(cur) if cur else "", "artist": self._artist(cur),
             "pos": min(elapsed(self.q), self._dur() or 1e9), "dur": self._dur(),
             "volume": self.vol_target if self.vol_target is not None else self.pl.get("volume_level"),
             "muted": self.pl.get("volume_muted"), "acts": self.acts()}
        if self.vol_target is not None:
            if now - self.vol_at < OVER_S:
                s["over1"] = {"label": "Volume", "value": "%d%%" % self.vol_target, "frac": self.vol_target / 100}
            elif int(self.pl.get("volume_level") or -1) == self.vol_target or now - self.vol_at > 5:
                self.vol_target = None
        if self.seek_target is not None:
            dur = s["dur"]
            s["over2"] = {"label": "Seek", "value": ui.fmt_time(self.seek_target),
                          "frac": (self.seek_target / dur) if dur else 0}
        n = int(self.q.get("items") or 0)
        ci = self.q.get("current_index")
        if self.qcur is not None and now - self.qcur_at < BROWSE_S and self.qcur != ci:
            it = self.qcur_item
            s["queue"] = {"label": "Queue  %d/%d" % (self.qcur + 1, n), "active": True,
                          "title": self._title(it) if it else "…", "sub": self._artist(it)}
        else:
            self.qcur, self.qcur_item = None, None
            nx = self.next_item
            s["queue"] = {"label": ("Up next  %d/%d" % (ci + 2, n)) if nx and ci is not None else "Queue",
                          "title": self._title(nx) if nx else ("End of queue" if n else "Empty"),
                          "sub": self._artist(nx)}
            if self.outside:
                s["queue"] = {"label": "Playing from", "title": self.outside["name"], "sub": ""}
        pl = self._cur_list()
        if pl:
            s["lists"] = {"label": "Playlist  %d/%d" % (self.lcur % len(self.lists) + 1, len(self.lists)),
                          "active": True, "title": pl.get("name", ""), "sub": ""}
        else:
            s["lists"] = {"label": "Playlists", "title": "Turn to browse", "sub": ""}
        return self._pc_volume(s, now)

    def keys(self) -> list[Image.Image]:
        f = self.fonts
        hp = self.hp()
        if hp:
            return hp.key_images()
        if self.page == "speakers":
            shown, more = self._spk_slice()
            out = []
            for p in shown:
                on = p.get("player_id") == self.pid
                state = {"playing": "playing", "paused": "paused"}.get(p.get("state") or "", "")
                out.append(ui.key_text(f, p["_name"], "selected" if on else state, on=on,
                                       tint="blue" if on else "slate", framed=True))
            while len(out) < (6 if more else 7):
                out.append(ui.key_blank())
            if more:
                out.append(ui.key_text(f, "More", "%d/%d" % (self.spk_page + 1, (len(self.players) + 5) // 6),
                                       tint="indigo", framed=True))
            out.append(ui.key_icon(f, "back", "Back", tint="slate", off_tint=None, framed=True))
            return out
        if self.vmode():
            v = self.video
            return [
                ui.key_cover(f, self.frame, not v.get("paused")),
                ui.key_icon(f, "prev", tint="purple", off_tint=None),
                ui.key_icon(f, "play" if v.get("paused") else "pause", tint="pink", off_tint=None),
                ui.key_icon(f, "next", tint="purple", off_tint=None),
                ui.key_text(f, "Jukebox", "video", tint="blue"),
                ui.key_text(f, v.get("mix") or "Music videos", "mix", tint="violet"),
                ui.key_blank(),
                ui.key_icon(f, "stop", "Stop", tint="red", off_tint=None),
            ]
        playing = self.q.get("state") == "playing"
        rep = self.q.get("repeat_mode") or "off"
        fav = self._is_fav(self._media())
        return [
            ui.key_cover(f, self.cover, playing or not self.q.get("current_item"),
                         fav if self.q.get("current_item") and not self.outside else None),
            ui.key_icon(f, "prev", tint="purple", off_tint=None),
            ui.key_icon(f, "pause" if playing else "play", tint="pink", off_tint=None),
            ui.key_icon(f, "next", tint="purple", off_tint=None),
            ui.key_text(f, self.pl.get("_name") or "No speaker", "speaker", dim=not self.pl, tint="blue",
                       framed=True),
            ui.key_icon(f, "shuffle", "Shuffle", on=bool(self.q.get("shuffle_enabled")), tint="violet"),
            ui.key_icon(f, "repeat1" if rep == "one" else "repeat", {"off": "Repeat", "all": "All", "one": "One"}
                        .get(rep, "Repeat"), on=rep != "off", tint="teal"),
            ui.key_icon(f, "stop", "Stop", tint="red", off_tint=None),
        ]

    @staticmethod
    def _sig(img: Image.Image) -> str:
        return hashlib.md5(img.tobytes()).hexdigest()

    def draw_soon(self, delay: float = 1 / 15):
        """Redraw once shortly: a dial sends many ticks a second and each full redraw takes a while on a
        Pi 2, so turning drew every tick in turn and the shown value fell behind the knob."""
        if not getattr(self, "_draw_pending", False):
            self._draw_pending = True
            asyncio.get_running_loop().call_later(delay, self._draw_now)

    def _draw_now(self):
        self._draw_pending = False
        self.draw()

    def _strip_later(self):
        """The strip takes ~0.2 s to draw on a Pi 2: it is drawn in a thread, so the dials are read
        meanwhile; one drawing at a time, then once more if something changed during it."""
        self._strip_again = True
        if self._strip_job is None or self._strip_job.done():
            self._strip_job = asyncio.get_running_loop().create_task(self._strip_in_thread())

    async def _strip_in_thread(self):
        while self._strip_again:
            self._strip_again = False
            st = self.strip_state()
            if self.vmode() and "msg" not in st:
                st = self.video_strip_state()
            cover = self.frame if self.vmode() else self.cover
            k = (repr(sorted(st.items())), hash(cover))
            if k == self._strip_key:
                continue
            self._strip_key = k
            self.sent.pop("strip", None)
            surface, fonts = self.surface, self.fonts
            try:
                img = await asyncio.to_thread(ui.strip, fonts, dict(st, cover=cover))
                if self.hp():                        # the page changed meanwhile: its own strip stays
                    self._strip_key = None
                    return
                await asyncio.to_thread(surface.set_strip, img)
            except Exception:  # noqa: BLE001
                log.exception("strip")
                self._strip_key = None

    def draw(self):
        for i, img in enumerate(self.keys()):
            sig = self._sig(img)
            if self.sent.get(i) != sig:
                self.surface.set_key(i, img)
                self.sent[i] = sig
        hp = self.hp()
        if hp:
            self._strip_key = None
            pages = self.pages()
            if self._on_sound():
                st = self.strip_state()
                if self.vmode() and not (self.msg and "msg" in st):
                    st = self.video_strip_state()
                if "msg" in st and not self.msg:       # Music Assistant is away: the equalizer still works
                    st = {}
                img = hp.strip(self.acts(), st, bool(self.video))
            else:
                img = hp.strip("Page %d/%d" % (pages.index(self.page) + 1, len(pages)), self.acts())
        elif getattr(self.surface, "threaded", False):
            img = None
            self._strip_later()
        else:
            st = self.strip_state()
            if self.vmode() and "msg" not in st:
                st = self.video_strip_state()
            cover = self.frame if self.vmode() else self.cover
            k = (repr(sorted(st.items())), hash(cover))
            img = None if k == self._strip_key else ui.strip(self.fonts, dict(st, cover=cover))
            self._strip_key = k                 # unchanged (nothing playing): not drawn again
        if img is not None:
            sig = self._sig(img)
            if self.sent.get("strip") != sig:
                self.surface.set_strip(img)
                self.sent["strip"] = sig
        pc_playing = any(pg.playing() for pg in self.ha_pages)
        idle = time.time() - self.touched > self.cfg.dim_after_s and self.q.get("state") != "playing" \
            and not pc_playing and not (self.video and not self.video.get("paused"))
        want = self.cfg.dim_brightness if idle else self.cfg.brightness
        if want != self.brightness:
            self.surface.set_brightness(want)
            self.brightness = want

    async def run(self):
        while True:
            try:
                await self.refresh()
                self.draw()
            except Exception:  # noqa: BLE001 (a bad reply must not stop the deck)
                log.exception("refresh failed")
            await asyncio.sleep(self.cfg.poll_s)
