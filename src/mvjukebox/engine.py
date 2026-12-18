"""Playback engine: mixes of Music Assistant playlists, shuffled, played as Kodi music videos,
with optional TV-station bumpers between videos; and TV episodes, either a random "TV channel" made
of chosen shows or one show in order from a chosen episode.

Kodi's video playlist is used as a sliding window: a few items already played (so Previous works),
the current one, and a few upcoming ones (so Next works and Kodi moves on by itself). The engine
tops the window up each time Kodi starts an item, so the mix never ends: when every video in it
has played, it is shuffled again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from mvjukebox.config import Settings
from mvjukebox.kodi import VIDEO_PLAYLIST, Kodi, KodiError
from mvjukebox.ma import MAError, MusicAssistant, Playlist, Track
from mvjukebox.matcher import Matcher, MatchResult, Video, artist_variants, title_variants, track_key
from mvjukebox.players import Player, Players
from mvjukebox.scraper import ScraperRunner
from mvjukebox.search import LibrarySearch
from mvjukebox.tv import Channel, Episode, Show, TvLibrary

log = logging.getLogger(__name__)


@dataclass
class Entry:
    kind: str           # "video" | "bumper" | "episode"
    video_id: int = 0   # musicvideoid, or episodeid for an episode
    file: str = ""

    def kodi_item(self) -> dict:
        if self.kind == "video":
            return {"musicvideoid": self.video_id}
        if self.kind == "episode":
            return {"episodeid": self.video_id}
        return {"file": self.file}


@dataclass
class PlaylistStats:
    name: str
    total: int = 0
    matched: int = 0
    missing: list[str] = field(default_factory=list)


@dataclass
class MixInfo:
    name: str
    playlists: list[str]
    video_ids: list[int]
    tracks: int
    source: str = "ma"         # ma = Music Assistant playlists, kodi = Kodi metadata rule
    description: str = ""


class Engine:
    def __init__(self, settings: Settings, kodi: Kodi, ma: MusicAssistant,
                 publish: Callable[[], Awaitable[None]], library_kodi: Kodi | None = None,
                 make_kodi: Callable[[Player], Kodi] | None = None):
        self.s = settings
        self.kodi = kodi
        self.make_kodi = make_kodi          # builds the client for another player; None = no switching
        self._listen_task: asyncio.Task | None = None
        self.library_kodi = library_kodi
        self.ma = ma
        self._publish_cb = publish
        self.lock = asyncio.Lock()

        self.videos: dict[int, Video] = {}
        self.playlist_stats: dict[str, PlaylistStats] = {}
        self.mixes: dict[str, MixInfo] = {}
        self.bumper_files: list[str] = []
        self.last_refresh: float = 0
        self.scanning = False
        self.last_scan: float = 0
        self.last_scan_added: int | None = None

        state = self._load_state()
        self.selected_mix: str | None = state.get("mix")
        self.bumpers_on: bool = bool(state.get("bumpers", settings.bumpers.enabled_default))
        self.song_info_on: bool = bool(state.get("song_info", settings.song_info.enabled_default))
        # Kodis to play on: the configured one, plus any that registered through the add-on
        self.players = Players(Player(settings.kodi_host, settings.kodi_name, settings.kodi_port,
                                      settings.kodi_ws_port),
                               settings.data_dir / "players.json" if make_kodi else None)
        self.player_host: str = settings.kodi_host
        self._wanted_player: str | None = state.get("player")

        # TV: "music" plays the selected mix, "channel" random episodes of tv_channel's shows,
        # "episodes" one show in order from a chosen episode
        self.mode = "music"
        self.tv = TvLibrary()
        self.tv_channel: list[int] = [int(i) for i in state.get("tv_channel") or []]
        self._channel: Channel | None = None
        self.tv_query = ""
        self.tv_show: int | None = state.get("tv_show")    # show being browsed
        self.tv_season: int | None = None
        self._caption_task: asyncio.Task | None = None
        self.captions = None                # CaptionServer: captions drawn in a font file of our own
        self._refresh_soon: asyncio.Task | None = None
        self.artwork: bytes | None = None   # picture of what is playing (episode, else show cover)
        self.artwork_version = 0
        self.ma_covers: dict[int, str] = {}  # musicvideoid -> Music Assistant cover id, from the playlists
        self._art_task: asyncio.Task | None = None

        self.kodi_connected = False         # playback Kodi reachable (drives HA availability)
        self.active = False                 # True while Kodi is playing our playlist
        self.state = "idle"                 # playing | paused | idle | unavailable
        self.now_playing: dict = {}
        self.queue: deque[int] = deque()
        self.recent: deque[int] = deque(maxlen=max(1, settings.no_repeat_last))
        self.recent_bumpers: deque[str] = deque(maxlen=5)
        self.window: list[Entry] = []
        self.position = -1                  # index of the playing item in self.window
        self.search_query = ""
        self.search_results: list[int] = []
        self._search: LibrarySearch | None = None
        ssh_dir = settings.data_dir / "ssh"
        self.scraper = ScraperRunner(settings.scraper_ssh, ssh_dir / "scraper_ed25519", ssh_dir / "known_hosts",
                                     settings.data_dir / "scraper.log")
        self.since_bumper = 0
        self.bumper_gap = self._new_gap()
        self.playing_mix: str | None = None

        self._clip_task: asyncio.Task | None = None
        self._clip_end: float | None = None
        self._clip_remaining: float | None = None
        self._stop_check: asyncio.Task | None = None

    # ------------------------------------------------------------------ persistence

    @property
    def _state_file(self) -> Path:
        return self.s.data_dir / "state.json"

    def _load_state(self) -> dict:
        try:
            return json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        try:
            self.s.data_dir.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({
                "mix": self.selected_mix, "bumpers": self.bumpers_on, "song_info": self.song_info_on,
                "tv_channel": self.tv_channel, "tv_show": self.tv_show,
                "player": self.player_host}), encoding="utf-8")
        except OSError as err:
            log.warning("Cannot save state: %s", err)

    async def publish(self) -> None:
        try:
            await self._publish_cb()
        except Exception:  # noqa: BLE001 - never let MQTT trouble break playback
            log.exception("Publishing state failed")

    # ------------------------------------------------------------------ library refresh

    async def refresh(self) -> None:
        """Reload Kodi's music videos and Music Assistant's playlists, and rebuild every mix."""
        log.info("Refreshing library...")
        videos = await self._load_videos()
        await self._load_tv()
        matcher = Matcher(videos, self.s.match.artist_threshold, self.s.match.title_threshold,
                          self.s.data_dir / "overrides.yaml")
        playlists = await self.ma.playlists()
        by_name: dict[str, Playlist] = {}
        for p in playlists:
            by_name.setdefault(p.name.lower(), p)

        wanted = {n.lower() for names in self.s.mixes.values() for n in names}
        if self.s.expose_all_playlists:
            wanted |= {p.name.lower() for p in playlists if not self.s.is_excluded(p.name)}

        matched_ids: dict[str, list[int]] = {}
        stats: dict[str, PlaylistStats] = {}
        self.ma_covers = {}
        for lname in sorted(wanted):
            p = by_name.get(lname)
            if p is None:
                log.warning("Playlist '%s' (used in a mix) is not in Music Assistant", lname)
                continue
            tracks = await self.ma.playlist_tracks(p)
            ids, st = self._match_playlist(p.name, tracks, matcher)
            matched_ids[lname] = ids
            stats[p.name] = st
            log.info("Playlist %-28s %4d/%-4d tracks have a video", p.name, st.matched, st.total)

        mixes: dict[str, MixInfo] = {}
        for mix_name, names in self.s.mixes.items():
            mixes[mix_name] = self._build_mix(mix_name, names, matched_ids, stats, by_name)
        if self.s.expose_all_playlists:
            for p in sorted(playlists, key=lambda p: p.name.lower()):
                if not self.s.is_excluded(p.name) and p.name not in mixes:
                    mixes[p.name] = self._build_mix(p.name, [p.name], matched_ids, stats, by_name)
        for name, rule in self.s.kodi_mixes.items():
            if name in mixes:
                log.warning("Kodi mix %r has the same name as a playlist mix; skipped", name)
                continue
            ids = rule.select(videos)
            mixes[name] = MixInfo(name=name, playlists=[], video_ids=ids, tracks=0,
                                  source="kodi", description=rule.describe())
            log.info("Kodi mix %-31s %5d videos", name, len(ids))
        mixes = {k: v for k, v in mixes.items() if v.video_ids}

        self.videos = {v.musicvideoid: v for v in videos}
        self._search = None                 # rebuilt on the next search
        self.playlist_stats = stats
        self.mixes = mixes
        self.bumper_files = self._scan_bumpers()
        self.last_refresh = time.time()
        if self.selected_mix not in self.mixes:
            self.selected_mix = next(iter(self.mixes), None)
        self._write_missing_report()
        log.info("Library ready: %d videos, %d mixes, %d bumper files", len(videos), len(mixes),
                 len(self.bumper_files))

    @property
    def _library_cache(self) -> Path:
        return self.s.data_dir / "library.json"

    async def _load_videos(self) -> list[Video]:
        """Music videos from the library Kodi, else the playback Kodi, else the copy saved last time."""
        sources = [k for k in (self.library_kodi, self.kodi) if k is not None]
        for k in sources:
            try:
                videos = await k.music_videos()
            except (KodiError, ValueError) as err:
                log.info("Library not available from Kodi %s (%s)", k.host, err)
                continue
            if videos:
                self._save_library(videos)
                return videos
        try:
            data = json.loads(self._library_cache.read_text(encoding="utf-8"))
            videos = [Video(d["id"], d["title"], tuple(d["artists"]), d.get("year") or 0, d.get("file") or "",
                            d.get("playcount") or 0, d.get("lastplayed") or "", d.get("dateadded") or "")
                      for d in data]
            log.warning("No Kodi reachable: using the saved library (%d videos)", len(videos))
            return videos
        except (OSError, ValueError, KeyError) as err:
            raise KodiError("No Kodi reachable and no saved library") from err

    @property
    def _tv_cache(self) -> Path:
        return self.s.data_dir / "tv.json"

    async def _load_tv(self) -> None:
        """TV shows and episodes, from the same Kodi as the music videos; never fails the refresh."""
        for k in [k for k in (self.library_kodi, self.kodi) if k is not None]:
            try:
                shows, episodes = await k.tv_shows(), await k.episodes()
            except (KodiError, ValueError) as err:
                log.info("TV library not available from Kodi %s (%s)", k.host, err)
                continue
            if shows:
                self._set_tv(TvLibrary(shows, episodes, self.s.tv.main_language))
                try:
                    tmp = self._tv_cache.with_suffix(".tmp")
                    tmp.write_text(json.dumps({
                        "shows": [[s.tvshowid, s.title, s.year, s.lang] for s in shows],
                        "episodes": [[e.episodeid, e.tvshowid, e.season, e.episode, e.title, e.playcount, e.file]
                                     for e in episodes]}), encoding="utf-8")
                    tmp.replace(self._tv_cache)
                except OSError as err:
                    log.warning("Cannot save the TV library copy: %s", err)
                return
        if not len(self.tv):
            try:
                data = json.loads(self._tv_cache.read_text(encoding="utf-8"))
                self._set_tv(TvLibrary([Show(*s) for s in data["shows"]], [Episode(*e) for e in data["episodes"]],
                                       self.s.tv.main_language))
                log.warning("Using the saved TV library (%d shows)", len(self.tv))
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("No TV library available")

    def _set_tv(self, lib: TvLibrary) -> None:
        self.tv = lib
        if self._channel:
            self._channel.lib = lib
        if self.tv_show not in lib.shows:
            self.tv_show, self.tv_season = None, None
        log.info("TV library: %d shows, %d episodes", len(lib.shows), len(lib.episodes))

    def _save_library(self, videos: list[Video]) -> None:
        try:
            self.s.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self._library_cache.with_suffix(".tmp")
            tmp.write_text(json.dumps([{"id": v.musicvideoid, "title": v.title, "artists": list(v.artists),
                                        "year": v.year, "file": v.file, "playcount": v.playcount,
                                        "lastplayed": v.lastplayed, "dateadded": v.dateadded}
                                       for v in videos]), encoding="utf-8")
            tmp.replace(self._library_cache)
        except OSError as err:
            log.warning("Cannot save the library copy: %s", err)

    def _match_playlist(self, name: str, tracks: list[Track], matcher: Matcher) -> tuple[list[int], PlaylistStats]:
        st = PlaylistStats(name=name, total=len(tracks))
        ids: list[int] = []
        seen: set[int] = set()
        for t in tracks:
            r: MatchResult = matcher.match(t)
            if r.video:
                st.matched += 1
                if t.image:
                    self.ma_covers.setdefault(r.video.musicvideoid, t.image)
                if r.video.musicvideoid not in seen:
                    seen.add(r.video.musicvideoid)
                    ids.append(r.video.musicvideoid)
                if r.method == "fuzzy":
                    log.debug("fuzzy %.0f: %s  ->  %s", r.score, track_key(t), r.video.label)
            elif r.method != "skipped":
                st.missing.append(track_key(t))
        return ids, st

    @staticmethod
    def _build_mix(name: str, playlist_names: list[str], matched_ids: dict[str, list[int]],
                   stats: dict[str, PlaylistStats], by_name: dict[str, Playlist]) -> MixInfo:
        ids: list[int] = []
        seen: set[int] = set()
        tracks = 0
        for pn in playlist_names:
            for vid in matched_ids.get(pn.lower(), []):
                if vid not in seen:
                    seen.add(vid)
                    ids.append(vid)
            p = by_name.get(pn.lower())
            if p and p.name in stats:
                tracks += stats[p.name].total
        return MixInfo(name=name, playlists=playlist_names, video_ids=ids, tracks=tracks)

    def _write_missing_report(self) -> None:
        folder = self.s.data_dir / "missing"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for st in self.playlist_stats.values():
                safe = re.sub(r"[^\w\- ]+", "_", st.name).strip() or "playlist"
                (folder / f"{safe}.txt").write_text("\n".join(st.missing) + "\n", encoding="utf-8")
        except OSError as err:
            log.warning("Cannot write missing-video reports: %s", err)

    def _scan_bumpers(self) -> list[str]:
        b = self.s.bumpers
        root = Path(b.local_dir)
        if not root.is_dir():
            log.warning("Bumper folder %s is not mounted; bumpers disabled", root)
            return []
        files = []
        for f in sorted(root.rglob("*")):
            if f.is_file() and f.suffix.lower() in b.extensions and not f.name.startswith("."):
                rel = PurePosixPath(*f.relative_to(root).parts)
                files.append(b.kodi_dir + str(rel))
        return files

    # ------------------------------------------------------------------ queue

    def _new_gap(self) -> int:
        b = self.s.bumpers
        return random.randint(max(1, b.every_min), max(b.every_min, b.every_max, 1))

    def _refill_queue(self) -> None:
        if self.mode == "channel":
            if self._channel:
                self.queue.extend(self._channel.take(max(1, self.s.tv.channel_block)))
            return
        if self.mode != "music":
            return                      # "episodes": the queue was filled once, and ends
        mix = self.mixes.get(self.playing_mix or "")
        if not mix:
            return
        ids = list(mix.video_ids)
        random.shuffle(ids)
        recent = set(self.recent)
        if len(ids) > len(recent):  # push the most recently played to the back
            ids = [i for i in ids if i not in recent] + [i for i in ids if i in recent]
        self.queue.extend(ids)

    def _next_entry(self) -> Entry | None:
        if self.mode != "music":
            if not self.queue:
                self._refill_queue()
            return Entry(kind="episode", video_id=self.queue.popleft()) if self.queue else None
        if (self.bumpers_on and self.bumper_files and self.since_bumper >= self.bumper_gap):
            choices = [f for f in self.bumper_files if f not in self.recent_bumpers] or self.bumper_files
            f = random.choice(choices)
            self.recent_bumpers.append(f)
            self.since_bumper = 0
            self.bumper_gap = self._new_gap()
            return Entry(kind="bumper", file=f)
        if not self.queue:
            self._refill_queue()
        if not self.queue:
            return None
        vid = self.queue.popleft()
        self.recent.append(vid)
        self.since_bumper += 1
        return Entry(kind="video", video_id=vid)

    # ------------------------------------------------------------------ commands

    async def start(self, mix: str | None = None, first: int | None = None) -> None:
        async with self.lock:
            if not self.kodi_connected:
                log.warning("Cannot play: Kodi at %s is not reachable", self.kodi.host)
                return
            name = mix or self.selected_mix
            if not name or name not in self.mixes:
                log.warning("Cannot play: no mix selected or mix '%s' has no videos", name)
                await self.kodi.notify("MV Jukebox", f"No videos for mix '{name}'")
                return
            self.mode = "music"
            self.playing_mix = name
            self.queue.clear()
            self._refill_queue()
            if first is not None:
                if first in self.queue:
                    self.queue.remove(first)
                self.queue.appendleft(first)
            await self._open_window()
            log.info("Started mix '%s' (%d videos)", name, len(self.mixes[name].video_ids))

    async def _open_window(self) -> None:
        """Replace Kodi's video playlist with the first items of the queue and start playing (lock held)."""
        self._cancel_clip()
        self.since_bumper = 0
        self.bumper_gap = self._new_gap()
        self.window = [e for e in (self._next_entry() for _ in range(self.s.lookahead + 1)) if e]
        self.position = -1
        if await self.kodi.active_video_player() is not None:
            await self.kodi.stop()
        await self.kodi.playlist_clear()
        self.window = await self._add(self.window)
        for _ in range(3):                  # items Kodi refused: fill the window up again
            if len(self.window) > self.s.lookahead or not self.window:
                break
            self.window += await self._add([e for e in (self._next_entry() for _ in range(2)) if e])
        if not self.window:
            raise KodiError("Kodi accepted none of the items")
        self.active = True
        await self.kodi.open_playlist(0)

    async def start_channel(self, show_ids: list[int] | None = None) -> None:
        """Random episodes of the TV channel's shows (or of show_ids), forever."""
        async with self.lock:
            if not self.kodi_connected:
                log.warning("Cannot play: Kodi at %s is not reachable", self.kodi.host)
                return
            ids = [s for s in (show_ids if show_ids is not None else self.tv_channel) if s in self.tv.shows]
            if not ids:
                log.warning("Cannot start the TV channel: no shows in it")
                await self.kodi.notify("MV Jukebox", "Add shows to the TV channel first")
                return
            self.mode = "channel"
            self.playing_mix = None
            self._channel = Channel(self.tv, ids)
            self.queue.clear()
            self._refill_queue()
            await self._open_window()
            log.info("Started the TV channel: %s", ", ".join(self.tv.shows[s].label for s in ids))

    async def play_episode(self, episodeid: int) -> None:
        """This episode, then the next ones of its show in order."""
        async with self.lock:
            if not self.kodi_connected:
                log.warning("Cannot play: Kodi at %s is not reachable", self.kodi.host)
                return
            ids = self.tv.from_episode(episodeid)
            if not ids:
                return
            self.mode = "episodes"
            self.playing_mix = None
            self._channel = None
            self.queue.clear()
            self.queue.extend(ids)
            await self._open_window()
            ep = self.tv.episodes[episodeid]
            log.info("Playing %s %s and the %d episodes after it", self.tv.shows[ep.tvshowid].label, ep.code,
                     len(ids) - 1)

    # ------------------------------------------------------------------ players

    @property
    def player(self) -> Player:
        return self.players.get(self.player_host) or Player(self.player_host, self.player_host)

    def start_listening(self) -> None:
        """Follow the playback Kodi's notifications (reconnecting forever)."""
        self._listen_task = asyncio.create_task(self.kodi.listen(self.handle, self.on_kodi_connection),
                                                name="kodi")

    async def stop_listening(self) -> None:
        if self._listen_task:
            self._listen_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._listen_task
            self._listen_task = None

    async def resume_player(self) -> None:
        """At start-up: go back to the player used last, if it is still known."""
        if self._wanted_player and self._wanted_player != self.player_host and self.players.get(self._wanted_player):
            await self.select_player(self._wanted_player)

    async def select_player(self, host: str) -> None:
        """Move playback to another Kodi. What was playing starts again there (new shuffle)."""
        p = self.players.get(host)
        if p is None or self.make_kodi is None or host == self.player_host:
            return
        was_playing = self.active
        log.info("Switching playback from %s to %s (%s)", self.player.name, p.name, host)
        old = self.kodi
        await self.stop_listening()          # so the old Kodi's "stopped" is not taken for the user's
        if was_playing:
            with contextlib.suppress(KodiError):
                await old.stop()
        self._cancel_clip()
        if self._stop_check:
            self._stop_check.cancel()
            self._stop_check = None
        self.kodi_connected, self.active, self.state, self.now_playing = False, False, "unavailable", {}
        self.kodi = self.make_kodi(p)
        self.player_host = host
        self._save_state()
        with contextlib.suppress(Exception):
            await old.aclose()
        self.start_listening()
        await self.publish()
        if was_playing:
            for _ in range(30):              # give the new Kodi up to 15 s to answer
                if self.kodi_connected:
                    break
                await asyncio.sleep(0.5)
            if self.kodi_connected:
                await self.restart()
            else:
                log.warning("%s did not answer; press Play once it is up", p.name)

    async def on_register(self, host: str, info: dict) -> dict:
        """A Kodi with the add-on announces itself (POST /register)."""
        if info.get("leaving"):
            changed = self.players.leave(host, keep=self.player_host)
        else:
            def num(key: str, default: int) -> int:
                try:
                    return int(info.get(key) or default)
                except (TypeError, ValueError):
                    return default
            changed = self.players.register(host, str(info.get("name") or host), num("port", 8080),
                                            num("ws_port", 9090), str(info.get("problem") or ""),
                                            custom_name=bool(info.get("custom_name", True)),
                                            kind=str(info.get("type") or "kodi"))
        if changed:
            await self.publish()
        return {"ok": True, "selected": host == self.player_host, "player": self.players.get(host).name
                if self.players.get(host) else None}

    async def players_loop(self, every: float = 60) -> None:
        while True:
            await asyncio.sleep(every)
            if self.players.expire(keep=self.player_host):
                await self.publish()

    async def restart(self) -> None:
        """Start again what was playing last: the mix with a new shuffle, or the TV channel."""
        if self.mode == "channel":
            await self.start_channel(self._channel.show_ids if self._channel else None)
        else:
            await self.start()

    async def play(self) -> None:
        if self.active and self.state == "paused":
            await self.kodi.play_pause(True)
        elif self.active and self.state == "playing":
            return
        else:
            await self.restart()

    async def pause(self) -> None:
        if self.state == "paused":
            await self.kodi.play_pause(True)
        else:
            await self.kodi.play_pause(False)

    async def stop(self) -> None:
        self._cancel_clip()
        self.active = False
        await self.kodi.stop()

    async def next(self) -> None:
        if self.active:
            self._cancel_clip()
            await self.kodi.goto("next")
        else:
            await self.start()

    async def previous(self) -> None:
        if self.active:
            self._cancel_clip()
            await self.kodi.goto("previous")

    async def select_mix(self, name: str) -> None:
        if name not in self.mixes:
            log.warning("Unknown mix '%s'", name)
            return
        self.selected_mix = name
        self._save_state()
        await self.publish()
        if self.active:
            await self.start(name)

    async def set_bumpers(self, on: bool) -> None:
        self.bumpers_on = on
        self._save_state()
        await self.publish()
        if not self.active:
            return
        async with self.lock:
            # Replace the upcoming part of the window so the change applies from the next item.
            props = await self.kodi.player_props()
            pos = int(props.get("position", -1))
            if pos < 0:
                return
            await self._drop_upcoming(pos)
            self.since_bumper = 0
            self.bumper_gap = self._new_gap()
            await self._top_up(pos)

    async def _drop_upcoming(self, pos: int) -> None:
        """Take the items after pos out of Kodi's playlist; their videos go back to the front of the queue."""
        upcoming = self.window[pos + 1:]
        for i in range(len(self.window) - 1, pos, -1):
            await self.kodi.playlist_remove(i)
        self.window = self.window[: pos + 1]
        for e in reversed(upcoming):
            if e.kind != "bumper":
                self.queue.appendleft(e.video_id)
                if e.video_id in self.recent:
                    self.recent.remove(e.video_id)

    async def search(self, query: str) -> None:
        query = (query or "").strip()
        if self._search is None:
            self._search = LibrarySearch(self.videos)
        self.search_query = query
        self.search_results = [v.musicvideoid for v in self._search(query)] if query else []
        log.info("Search %r: %d results", query, len(self.search_results))
        await self.publish()

    async def play_video(self, video_id: int) -> None:
        """Play one video now: within the current mix if playing, else start the selected mix with it."""
        if video_id not in self.videos:
            return
        if self.active and self.mode == "music":
            await self.jump(video_id)
        else:
            await self.start(first=video_id)

    def upcoming(self, n: int = 25) -> list[int]:
        """The next n videos, in play order: those already queued in Kodi, then the shuffled queue."""
        if not self.active or self.position < 0:
            return []
        ids = [e.video_id for e in self.window[self.position + 1:] if e.kind != "bumper"]
        for vid in self.queue:
            if len(ids) >= n:
                break
            ids.append(vid)
        return ids[:n]

    async def jump(self, video_id: int) -> None:
        """Play this video now; the shuffle carries on after it."""
        if not self.active:
            log.warning("Cannot jump: the jukebox is not playing")
            return
        async with self.lock:
            props = await self.kodi.player_props()
            pos = int(props.get("position", -1))
            if pos < 0:
                return
            self._cancel_clip()
            for i in range(pos + 1, len(self.window)):
                e = self.window[i]
                if e.kind != "bumper" and e.video_id == video_id:
                    await self.kodi.goto(i)        # already in Kodi's playlist
                    return
            await self._drop_upcoming(pos)
            if video_id in self.queue:
                self.queue.remove(video_id)
            self.queue.appendleft(video_id)
            self.since_bumper = 0                  # no bumper before the chosen video
            await self._top_up(pos)
            await self.kodi.goto(pos + 1)

    async def _top_up(self, pos: int) -> None:
        new = []
        while len(self.window) + len(new) - 1 - pos < self.s.lookahead:
            e = self._next_entry()
            if not e:
                break
            new.append(e)
        if new:
            self.window.extend(await self._add(new))
            if len(self.window) - 1 - pos < self.s.lookahead and len(new) < 10:
                await self._top_up(pos)     # some were refused: try the next ones

    async def _add(self, entries: list[Entry]) -> list[Entry]:
        """Add to Kodi's playlist; returns the entries Kodi took. When the library changed under us
        (a video re-filed gets a new id), Kodi refuses the whole batch: add one by one, skip the
        unknown ones, and re-read the library soon."""
        if not entries:
            return []
        try:
            await self.kodi.playlist_add([e.kodi_item() for e in entries])
            return entries
        except KodiError as err:
            if len(entries) == 1:
                bad = [entries[0]]
                ok: list[Entry] = []
            else:
                log.info("Kodi refused %d items at once (%s); adding them one by one", len(entries), err)
                ok, bad = [], []
                for e in entries:
                    try:
                        await self.kodi.playlist_add([e.kodi_item()])
                        ok.append(e)
                    except KodiError:
                        bad.append(e)
        for e in bad:
            log.warning("Kodi does not know %s %s (library changed?); skipped", e.kind, e.video_id or e.file)
            if e.kind == "video":
                self.videos.pop(e.video_id, None)
                for mix in self.mixes.values():
                    if e.video_id in mix.video_ids:
                        mix.video_ids.remove(e.video_id)
        if bad and not self._refresh_soon:
            self._refresh_soon = asyncio.create_task(self._refresh_later())
        return ok

    async def _refresh_later(self, delay: float = 120) -> None:
        """Re-read the library a little later (a scan may still be filing videos)."""
        try:
            await asyncio.sleep(delay)
            await self.safe_refresh()
        finally:
            self._refresh_soon = None

    # ------------------------------------------------------------------ Kodi notifications

    async def on_kodi_connection(self, connected: bool) -> None:
        if not connected:
            if not self.kodi_connected and self.state == "unavailable":
                return  # still down: nothing new to report
            if self.kodi_connected:
                log.warning("Kodi at %s went away; jukebox unavailable until it is back", self.kodi.host)
            self.kodi_connected = False
            self._cancel_clip()
            if self._stop_check:
                self._stop_check.cancel()
                self._stop_check = None
            self.state = "unavailable"
            self.active = False
            self.now_playing = {}
        else:
            self.kodi_connected = True
            await self._sync_from_kodi()
            if not self.mixes:  # started without a library: try again now that Kodi is here
                asyncio.create_task(self.safe_refresh())
        await self.publish()

    async def _sync_from_kodi(self) -> None:
        """Work out after a (re)connect whether Kodi is still playing our playlist."""
        try:
            pid = await self.kodi.active_video_player()
            if pid is None:
                self.state, self.active = "idle", False
                return
            props = await self.kodi.player_props(pid)
            ours = props.get("playlistid") == VIDEO_PLAYLIST and bool(self.window) and \
                len(await self.kodi.playlist_items()) == len(self.window)
            self.active = ours
            self.state = ("paused" if props.get("speed") == 0 else "playing") if ours else "idle"
        except KodiError:
            self.state, self.active = "unavailable", False

    async def handle(self, method: str, data: dict) -> None:
        if method == "Player.OnPlay":
            await self._on_play()
        elif method == "Player.OnAVStart":
            await self._on_av_start()
        elif method == "Player.OnPause":
            if self.active:
                self.state = "paused"
                self._pause_clip()
                await self.publish()
        elif method == "Player.OnResume":
            if self.active:
                self.state = "playing"
                self._resume_clip()
                await self.publish()
        elif method == "Player.OnStop":
            self._cancel_clip()
            if self._stop_check:
                self._stop_check.cancel()
            self._stop_check = asyncio.create_task(self._check_stopped())
        elif method == "VideoLibrary.OnScanFinished":
            asyncio.create_task(self.safe_refresh())
        elif method == "System.OnQuit":
            await self.on_kodi_connection(False)

    async def _check_stopped(self) -> None:
        """Kodi sends OnStop between playlist items too; only call it stopped if nothing follows."""
        await asyncio.sleep(3)
        try:
            pid = await self.kodi.active_video_player()
        except KodiError:
            pid = None
        if pid is None:
            self.active = False
            self.state = "idle"
            self.now_playing = {}
            await self.publish()

    async def _on_play(self) -> None:
        if self._stop_check:
            self._stop_check.cancel()
            self._stop_check = None
        if not self.active:
            return
        async with self.lock:
            props = await self.kodi.player_props()
            if props.get("playlistid") != VIDEO_PLAYLIST:
                log.info("Kodi is playing something else; jukebox is idle")
                self.active = False
                self.state = "idle"
                await self.publish()
                return
            pos = int(props.get("position", 0))
            if pos >= len(self.window):
                log.info("Kodi playlist was changed outside the jukebox; jukebox is idle")
                self.active = False
                self.state = "idle"
                await self.publish()
                return
            await self._top_up(pos)
            while pos > self.s.history:
                await self.kodi.playlist_remove(0)
                self.window.pop(0)
                pos -= 1
            self.position = pos
            entry = self.window[pos]
        self.state = "playing"
        self.now_playing = self._describe(entry)
        await self.publish()
        if entry.kind != "bumper":
            if self._art_task:
                self._art_task.cancel()
            self._art_task = asyncio.create_task(self._fetch_artwork(entry))

    async def _fetch_artwork(self, entry: Entry) -> None:
        """Picture for Home Assistant, from the library Kodi (always on, same library)."""
        k = self.library_kodi or self.kodi
        try:
            data = await k.artwork(entry.kind, entry.video_id)
        except (KodiError, ValueError) as err:
            log.info("No artwork for %s %s: %s", entry.kind, entry.video_id, err)
            data = None
        if not data and entry.kind == "video":       # none in Kodi: the song's cover in Music Assistant
            data = await self._ma_cover(entry.video_id)
        if not data:                                # none in Kodi: a title card, not the last item's picture
            from . import titlecard
            np = self._describe(entry)
            data = await asyncio.to_thread(titlecard.render, np.get("artist") or "", np.get("title") or "",
                                           np.get("year"), entry.kind)
        if data and data != self.artwork:
            self.artwork = data
            self.artwork_version += 1
            await self.publish()

    async def _ma_cover(self, video_id: int) -> bytes | None:
        """Cover of the song in Music Assistant: from the playlist it was matched in, else found
        by title in the library with the same artist (videos of Kodi-only mixes)."""
        if self.ma is None:
            return None
        image = self.ma_covers.get(video_id)
        v = self.videos.get(video_id)
        try:
            if not image and v and v.title:
                titles = set(title_variants(v.title))
                artists = artist_variants(v.artists)
                for t in await self.ma.search_tracks(v.title):
                    if t.image and titles & set(title_variants(t.title)) and artists & artist_variants(t.artists):
                        image = t.image
                        break
                self.ma_covers[video_id] = image   # "" too: do not search again
            return await self.ma.image(image) if image else None
        except MAError as err:
            log.info("No Music Assistant cover for video %s: %s", video_id, err)
            return None

    async def _on_av_start(self) -> None:
        if not self.active:
            return
        props = await self.kodi.player_props()
        pos = int(props.get("position", -1))
        if not (0 <= pos < len(self.window)):
            return
        if self.window[pos].kind == "video":
            self._schedule_caption(self.window[pos])
            return
        if self.window[pos].kind != "bumper":
            return
        total = self._seconds(props.get("totaltime"))
        for _ in range(10):
            if total > 0:
                break
            await asyncio.sleep(0.5)
            total = self._seconds((await self.kodi.player_props()).get("totaltime"))
        b = self.s.bumpers
        if total <= b.max_full_seconds:
            return  # short file: play it whole
        clip = random.randint(b.clip_min_seconds, max(b.clip_min_seconds, b.clip_max_seconds))
        start = random.randint(0, max(0, total - clip - 2))
        if start > 0:
            await self.kodi.seek_seconds(start)
        log.info("Bumper %s: %ss slice from %ss of %ss", self.window[pos].file.rsplit("/", 1)[-1],
                 clip, start, total)
        self._start_clip_timer(clip)

    @staticmethod
    def _seconds(t: dict | None) -> int:
        if not t:
            return 0
        return int(t.get("hours", 0)) * 3600 + int(t.get("minutes", 0)) * 60 + int(t.get("seconds", 0))

    def _schedule_caption(self, entry: Entry) -> None:
        if self._caption_task:
            self._caption_task.cancel()
        self._caption_task = asyncio.create_task(self._caption(entry)) if self.song_info_on else None

    async def _caption(self, entry: Entry) -> None:
        """Artist, title and year over the video for a few seconds, MTV style."""
        si = self.s.song_info
        try:
            await asyncio.sleep(max(0.0, si.delay_seconds))
            v = self.videos.get(entry.video_id)
            playing = self.window[self.position] if 0 <= self.position < len(self.window) else None
            if not (v and self.active and self.song_info_on and playing is entry and self.state == "playing"):
                return
            artist, year = ", ".join(v.artists), v.year or None
            image = self.captions.make(artist, v.title, str(year or "")) if self.captions else None
            how = await self.kodi.show_caption(artist, v.title, year, si.show_seconds, image)
            log.debug("Song info by %s: %s", how, v.label)
        except asyncio.CancelledError:
            pass
        except KodiError as err:
            log.info("Could not show the song info: %s", err)

    async def set_song_info(self, on: bool) -> None:
        self.song_info_on = on
        self._save_state()
        if not on and self._caption_task:
            self._caption_task.cancel()
        await self.publish()

    # ------------------------------------------------------------------ TV browsing and channel

    def tv_shows_listed(self) -> list[Show]:
        """The shows offered in Home Assistant: those matching the TV search, or all of them."""
        return self.tv.search(self.tv_query, self.s.tv.max_options)

    async def tv_search(self, query: str) -> None:
        self.tv_query = (query or "").strip()
        listed = self.tv_shows_listed()
        if len(listed) == 1:                       # one hit: open it straight away
            self.tv_show, self.tv_season = listed[0].tvshowid, None
            self._save_state()
        log.info("TV search %r: %d shows", self.tv_query, len(listed))
        await self.publish()

    async def tv_select_show(self, tvshowid: int) -> None:
        if tvshowid in self.tv.shows:
            self.tv_show = tvshowid
            seasons = self.tv.seasons(tvshowid)
            self.tv_season = seasons[0][0] if len(seasons) == 1 else None
            self._save_state()
        await self.publish()

    async def tv_select_season(self, season: int) -> None:
        self.tv_season = season
        await self.publish()

    async def set_in_channel(self, on: bool, tvshowid: int | None = None) -> None:
        sid = self.tv_show if tvshowid is None else tvshowid
        if sid is None:
            return
        if on and sid not in self.tv_channel and sid in self.tv.shows:
            self.tv_channel.append(sid)
        elif not on and sid in self.tv_channel:
            self.tv_channel.remove(sid)
        self._save_state()
        if self._channel and self.mode == "channel":
            # the channel on air follows the list from its next refill (upcoming episodes stay)
            self._channel.show_ids = [s for s in self.tv_channel if s in self.tv.shows] or self._channel.show_ids
        await self.publish()

    async def clear_channel(self) -> None:
        self.tv_channel = []
        self._save_state()
        await self.publish()

    async def shuffle_show(self) -> None:
        """The browsed show on its own, random episodes."""
        if self.tv_show is not None:
            await self.start_channel([self.tv_show])

    def resolve(self, item: dict) -> tuple[str, dict] | None:
        """A Kodi playlist item -> (Kodi path of its file, what it is), for players that are not Kodi
        (the Pi screen players play the file themselves). None for an item not in the library."""
        if "musicvideoid" in item:
            v = self.videos.get(item["musicvideoid"])
            if not v or not v.file:
                return None
            return v.file, {"kind": "video", "artist": ", ".join(v.artists), "title": v.title,
                            "year": v.year or None, "mix": self.playing_mix}
        if "episodeid" in item:
            ep = self.tv.episodes.get(item["episodeid"])
            if not ep or not ep.file:
                return None
            show = self.tv.shows.get(ep.tvshowid)
            return ep.file, {"kind": "episode", "artist": show.title if show else "",
                             "title": f"{ep.code} · {ep.title}", "year": (show.year or None) if show else None}
        f = item.get("file") or ""
        if not f:
            return None
        return f, {"kind": "bumper", "artist": "TV break", "title": f.rsplit("/", 1)[-1].rsplit(".", 1)[0],
                   "year": None, "mix": self.playing_mix}

    def item_info(self, entry_id: int) -> dict | None:
        """Artist/title/year of a queued item, for the Up next list (episodes: show/code + title)."""
        if self.mode == "music":
            v = self.videos.get(entry_id)
            return {"artist": ", ".join(v.artists), "title": v.title, "year": v.year} if v else None
        ep = self.tv.episodes.get(entry_id)
        if not ep:
            return None
        show = self.tv.shows.get(ep.tvshowid)
        return {"artist": show.title if show else "", "title": f"{ep.code} · {ep.title}", "year": None}

    def _describe(self, entry: Entry) -> dict:
        if entry.kind == "episode":
            ep = self.tv.episodes.get(entry.video_id)
            if not ep:
                return {"kind": "episode", "episodeid": entry.video_id, "mix": None}
            show = self.tv.shows.get(ep.tvshowid)
            return {"title": ep.title, "artist": show.title if show else "", "show": show.title if show else "",
                    "season": ep.season, "episode": ep.episode, "code": ep.code,
                    "year": (show.year or None) if show else None, "kind": "episode",
                    "episodeid": ep.episodeid, "mix": None,
                    "tv_mode": "channel" if self.mode == "channel" else "show"}
        if entry.kind == "bumper":
            name = entry.file.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            return {"title": name, "artist": "TV break", "year": None, "kind": "bumper",
                    "mix": self.playing_mix}
        v = self.videos.get(entry.video_id)
        if not v:
            return {"kind": "video", "mix": self.playing_mix, "musicvideoid": entry.video_id}
        return {"title": v.title, "artist": ", ".join(v.artists), "year": v.year or None,
                "kind": "video", "musicvideoid": v.musicvideoid, "mix": self.playing_mix}

    # ------------------------------------------------------------------ bumper slice timer

    def _start_clip_timer(self, seconds: float) -> None:
        self._cancel_clip()
        self._clip_end = time.monotonic() + seconds
        self._clip_remaining = None
        self._clip_task = asyncio.create_task(self._clip_timer(seconds))

    async def _clip_timer(self, seconds: float) -> None:
        try:
            await asyncio.sleep(seconds)
            self._clip_task = None
            if self.active:
                await self.kodi.goto("next")
        except asyncio.CancelledError:
            pass
        except KodiError as err:
            log.warning("Could not skip to the next video after a bumper: %s", err)

    def _cancel_clip(self) -> None:
        if self._clip_task:
            self._clip_task.cancel()
        self._clip_task = None
        self._clip_end = None
        self._clip_remaining = None

    def _pause_clip(self) -> None:
        if self._clip_task and self._clip_end is not None:
            remaining = max(1.0, self._clip_end - time.monotonic())
            self._clip_task.cancel()
            self._clip_task = None
            self._clip_remaining = remaining

    def _resume_clip(self) -> None:
        if self._clip_remaining is not None:
            self._start_clip_timer(self._clip_remaining)

    # ------------------------------------------------------------------ background

    async def scan_and_refresh(self) -> None:
        """Ask Kodi to scan the music videos folder for new videos, then reload the library and mixes.
        Uses the library Kodi (headless, always on) when configured, else the playback Kodi."""
        if self.scanning:
            log.info("A scan is already running")
            return
        k = self.library_kodi or self.kodi
        before = len(self.videos)
        self.scanning = True
        await self.publish()
        try:
            log.info("Scanning %s on Kodi %s...", self.s.scan_directory, k.host)
            took = await k.scan_and_wait(self.s.scan_directory)
            self.last_scan = time.time()
            log.info("Scan finished in %.0fs", took)
        except KodiError as err:
            log.warning("Library scan failed: %s", err)
        finally:
            self.scanning = False
        await self.safe_refresh()
        if self.last_scan and self.videos:
            self.last_scan_added = len(self.videos) - before
            if self.last_scan_added:
                log.info("Scan added %+d music videos", self.last_scan_added)
        await self.publish()

    async def run_scraper(self) -> None:
        """Run the video scraper, then scan Kodi so the videos it filed reach the mixes."""
        task = asyncio.create_task(self.scraper.run())
        await asyncio.sleep(0)
        await self.publish()                    # show "running" right away
        ran = await task
        await self.publish()
        if ran:
            await self.scan_and_refresh()

    async def safe_refresh(self) -> None:
        try:
            await self.refresh()
        except Exception as err:  # noqa: BLE001
            log.error("Library refresh failed: %s", err)
        await self.publish()

    async def refresh_loop(self) -> None:
        """Refresh every refresh_hours; while no library is loaded yet, retry every minute."""
        while True:
            if not self.mixes:
                await asyncio.sleep(60)
                await self.safe_refresh()
                continue
            await asyncio.sleep(max(0.25, self.s.refresh_hours) * 3600)
            if self.s.scan_before_refresh:
                await self.scan_and_refresh()
            else:
                await self.safe_refresh()
