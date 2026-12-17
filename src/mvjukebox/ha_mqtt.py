"""Home Assistant device over MQTT discovery: mix select, bumper and song info switches, transport
buttons, sensors, and the TV page (show / season / episode selects, TV channel)."""

from __future__ import annotations

import asyncio
import json
import time
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import aiomqtt

from mvjukebox.tv import unique_labels

if TYPE_CHECKING:
    from mvjukebox.config import Settings
    from mvjukebox.engine import Engine

log = logging.getLogger(__name__)


def _iso(ts: float) -> str | None:
    """Unix time as an ISO 8601 string, for Home Assistant attributes."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds") if ts else None

VERSION = "0.1.0"
NODE = "mv_jukebox"

UP_NEXT = 25
UP_NEXT_PLACEHOLDER = "Pick a video to play next…"
SEARCH_PLACEHOLDER = "Pick a result to play it…"
TV_SHOW_PLACEHOLDER = "Pick a show…"
TV_SEASON_PLACEHOLDER = "Pick a season…"
TV_EPISODE_PLACEHOLDER = "Pick an episode to play it…"
TV_REMOVE_PLACEHOLDER = "Pick a show to take it out…"

BUTTONS = {
    "play": ("Play", "mdi:play"),
    "pause": ("Pause", "mdi:pause"),
    "stop": ("Stop", "mdi:stop"),
    "next": ("Next", "mdi:skip-next"),
    "previous": ("Previous", "mdi:skip-previous"),
    "reshuffle": ("Reshuffle", "mdi:shuffle-variant"),
    "refresh": ("Refresh library", "mdi:refresh"),
    "scan": ("Scan for new videos", "mdi:folder-search-outline"),
    "scraper": ("Run video scraper", "mdi:download-box-outline"),
    "tv_channel": ("Play TV channel", "mdi:television-play"),
    "tv_shuffle_show": ("Shuffle this show", "mdi:shuffle"),
    "tv_clear": ("Clear TV channel", "mdi:playlist-remove"),
}
# Usable without the playback Kodi: they work on the library (headless Kodi, NAS, scraper host)
LIBRARY_ENTITIES = {"refresh", "scan", "scraper", "scraper_status", "search", "coverage", "song_info",
                    "tv_search", "tv_show", "tv_season", "tv_in_channel", "tv_remove", "tv_clear",
                    "tv_channel_shows", "player"}


class DynSelect:
    """A select whose options change at run time (they live in its discovery config)."""

    def __init__(self, key: str, name: str, icon: str, placeholder: str):
        self.key, self.name, self.icon, self.placeholder = key, name, icon, placeholder
        self.map: dict[str, int] = {}          # option label -> id
        self.published: list[str] | None = None

    def set(self, pairs: list[tuple[str, int]]) -> list[str]:
        self.map = unique_labels(pairs)
        return self.options

    @property
    def options(self) -> list[str]:
        return [self.placeholder, *self.map] if self.placeholder else list(self.map)

    def label_of(self, key: int | None) -> str:
        return next((label for label, k in self.map.items() if k == key), self.placeholder)


class HAMqtt:
    def __init__(self, settings: Settings, engine: Engine):
        self.s = settings
        self.engine = engine
        self.p = settings.mqtt_prefix
        self.client: aiomqtt.Client | None = None
        self._published_options: list[str] | None = None
        self.sel = {d.key: d for d in (
            DynSelect("up_next", "Up next", "mdi:playlist-play", UP_NEXT_PLACEHOLDER),
            DynSelect("search_results", "Search results", "mdi:text-search", SEARCH_PLACEHOLDER),
            DynSelect("tv_show", "TV show", "mdi:television-box", TV_SHOW_PLACEHOLDER),
            DynSelect("tv_season", "Season", "mdi:folder-play-outline", TV_SEASON_PLACEHOLDER),
            DynSelect("tv_episode", "Episode", "mdi:play-box-outline", TV_EPISODE_PLACEHOLDER),
            DynSelect("tv_remove", "Remove from TV channel", "mdi:playlist-minus", TV_REMOVE_PLACEHOLDER),
            DynSelect("player", "Player", "mdi:television-speaker", ""),
        )}
        self._tasks: set[asyncio.Task] = set()
        self._art_published = -1

    # ------------------------------------------------------------------ topics

    def t(self, name: str) -> str:
        return f"{self.p}/{name}"

    @property
    def device(self) -> dict:
        return {
            "identifiers": [NODE],
            "name": self.s.device_name,
            "manufacturer": "DIY",
            "model": "MV Jukebox (Kodi + Music Assistant)",
            "sw_version": VERSION,
        }

    def _base(self, component: str, key: str, name: str, icon: str | None = None) -> dict:
        # Library entities (scan, scraper, search...) only need the jukebox itself; playback ones also need
        # the playback Kodi. "service" = the jukebox is connected (MQTT last will), "status" = Kodi reachable.
        needs_kodi = key not in LIBRARY_ENTITIES
        cfg = {
            "name": name,
            "unique_id": f"{NODE}_{key}",
            "default_entity_id": f"{component}.jukebox_{key}",  # not mv_jukebox_*: the Portainer integration uses that
            "device": self.device,
            "availability": [{"topic": self.t("service")}] + ([{"topic": self.t("status")}] if needs_kodi else []),
            "availability_mode": "all",
        }
        if icon:
            cfg["icon"] = icon
        return cfg

    def _compute_selects(self) -> None:
        """Rebuild the options of every dynamic select from the engine."""
        e = self.engine
        pairs = []
        for i, vid in enumerate(e.upcoming(UP_NEXT), 1):
            info = e.item_info(vid)
            if info:
                pairs.append((f"{i}. {info['artist']} – {info['title']}", vid))
        self.sel["up_next"].set(pairs)
        pairs = []
        for i, vid in enumerate(e.search_results, 1):
            v = e.videos.get(vid)
            if v:
                year = f" ({v.year})" if v.year else ""
                pairs.append((f"{i}. {', '.join(v.artists)} – {v.title}{year}", vid))
        self.sel["search_results"].set(pairs)
        tv = e.tv
        listed = e.tv_shows_listed()
        if e.tv_show in tv.shows and all(sh.tvshowid != e.tv_show for sh in listed):
            listed = [tv.shows[e.tv_show], *listed]     # keep the show being browsed selectable
        self.sel["tv_show"].set([(sh.label, sh.tvshowid) for sh in listed])
        seasons = tv.seasons(e.tv_show) if e.tv_show is not None else []
        self.sel["tv_season"].set([
            (f"{'Specials' if n == 0 else f'Season {n}'} · {c} episode{'s' if c != 1 else ''}", n) for n, c in seasons])
        eps = tv.season_episodes(e.tv_show, e.tv_season) if e.tv_show is not None and e.tv_season is not None else []
        self.sel["tv_episode"].set([(f"{ep.code} · {ep.title}{' ✓' if ep.playcount else ''}", ep.episodeid)
                                    for ep in eps])
        self.sel["tv_remove"].set([(tv.shows[sid].label, sid) for sid in e.tv_channel if sid in tv.shows])
        self.sel["player"].set(e.players.pairs())

    def _select_discovery(self, d: DynSelect) -> tuple[str, dict]:
        return (f"{self.s.discovery_prefix}/select/{NODE}/{d.key}/config", {
            **self._base("select", d.key, d.name, d.icon),
            "command_topic": self.t(f"{d.key}/set"),
            "state_topic": self.t(d.key),
            "json_attributes_topic": self.t(f"{d.key}/attributes"),
            "options": d.options,
        })

    def discovery(self) -> list[tuple[str, dict]]:
        d = self.s.discovery_prefix
        options = list(self.engine.mixes) or ["(no mixes)"]
        out: list[tuple[str, dict]] = []
        out.append((f"{d}/select/{NODE}/mix/config", {
            **self._base("select", "mix", "Mix", "mdi:playlist-music"),
            "command_topic": self.t("mix/set"),
            "state_topic": self.t("mix"),
            "options": options,
        }))
        for key, name, icon in (("bumpers", "TV bumpers", "mdi:television-classic"),
                                ("song_info", "Song info", "mdi:card-text-outline"),
                                ("tv_in_channel", "In TV channel", "mdi:television-play")):
            out.append((f"{d}/switch/{NODE}/{key}/config", {
                **self._base("switch", key, name, icon),
                "command_topic": self.t(f"{key}/set"),
                "state_topic": self.t(key),
            }))
        for key, (name, icon) in BUTTONS.items():
            out.append((f"{d}/button/{NODE}/{key}/config", {
                **self._base("button", key, name, icon),
                "command_topic": self.t("cmd"),
                "payload_press": key,
                **({"entity_category": "config"} if key in ("refresh", "scan") else {}),
            }))
        out.append((f"{d}/sensor/{NODE}/state/config", {
            **self._base("sensor", "state", "State", "mdi:play-circle-outline"),
            "state_topic": self.t("state"),
            "device_class": "enum",
            "options": ["playing", "paused", "idle", "unavailable"],
        }))
        self._compute_selects()
        out += [self._select_discovery(sel) for sel in self.sel.values()]
        out.append((f"{d}/sensor/{NODE}/scraper_status/config", {
            **self._base("sensor", "scraper_status", "Video scraper", "mdi:download-box-outline"),
            "state_topic": self.t("scraper"),
            "json_attributes_topic": self.t("scraper/attributes"),
            "device_class": "enum",
            "options": ["idle", "running", "ok", "failed", "busy", "not configured"],
        }))
        out.append((f"{d}/text/{NODE}/search/config", {
            **self._base("text", "search", "Search videos", "mdi:magnify"),
            "command_topic": self.t("search/set"),
            "state_topic": self.t("search"),
            "min": 0, "max": 100,
        }))
        out.append((f"{d}/text/{NODE}/tv_search/config", {
            **self._base("text", "tv_search", "Find a show", "mdi:magnify"),
            "command_topic": self.t("tv_search/set"),
            "state_topic": self.t("tv_search"),
            "min": 0, "max": 100,
        }))
        out.append((f"{d}/image/{NODE}/artwork/config", {
            **self._base("image", "artwork", "Artwork", "mdi:image"),
            "image_topic": self.t("artwork"),
            "content_type": "image/jpeg",
        }))
        out.append((f"{d}/sensor/{NODE}/tv_channel_shows/config", {
            **self._base("sensor", "tv_channel_shows", "TV channel shows", "mdi:television-play"),
            "state_topic": self.t("tv_channel_shows"),
            "json_attributes_topic": self.t("tv_channel_shows/attributes"),
            "unit_of_measurement": "shows",
        }))
        out.append((f"{d}/sensor/{NODE}/now_playing/config", {
            **self._base("sensor", "now_playing", "Now playing", "mdi:music-box"),
            "state_topic": self.t("now_playing"),
            "json_attributes_topic": self.t("now_playing/attributes"),
        }))
        out.append((f"{d}/sensor/{NODE}/coverage/config", {
            **self._base("sensor", "coverage", "Mix coverage", "mdi:percent"),
            "state_topic": self.t("coverage"),
            "unit_of_measurement": "%",
            "state_class": "measurement",
            "json_attributes_topic": self.t("coverage/attributes"),
            "entity_category": "diagnostic",
        }))
        return out

    # ------------------------------------------------------------------ publishing

    async def _pub(self, topic: str, payload: str | dict | bytes, retain: bool = True) -> None:
        if self.client is None:
            return
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False)
        await self.client.publish(topic, payload, qos=1, retain=retain)

    async def publish_discovery(self) -> None:
        for topic, cfg in self.discovery():
            await self._pub(topic, cfg)
        self._published_options = list(self.engine.mixes)
        for sel in self.sel.values():
            sel.published = sel.options

    @property
    def availability(self) -> str:
        """Playback entities are only usable while the playback Kodi is reachable."""
        return "online" if self.engine.kodi_connected else "offline"

    async def publish_state(self) -> None:
        if self.client is None:
            return
        e = self.engine
        if self._published_options != list(e.mixes):
            await self.publish_discovery()
        await self._pub(self.t("status"), self.availability)
        self._compute_selects()
        for sel in self.sel.values():
            if sel.options != sel.published:     # options live in the discovery config
                await self._pub(*self._select_discovery(sel))
                sel.published = sel.options
        await self._pub(self.t("search"), e.search_query)
        await self._pub(self.t("search_results"), SEARCH_PLACEHOLDER)
        await self._pub(self.t("search_results/attributes"), {"query": e.search_query, "results": [
            {"n": i, "id": vid, "artist": ", ".join(e.videos[vid].artists), "title": e.videos[vid].title,
             "year": e.videos[vid].year}
            for i, vid in enumerate(self.sel["search_results"].map.values(), 1)]})
        await self._pub(self.t("up_next"), UP_NEXT_PLACEHOLDER)
        await self._pub(self.t("player"), self.sel["player"].label_of(e.player_host))
        await self._pub(self.t("player/attributes"), {
            "host": e.player_host, "connected": e.kodi_connected,
            "players": [{"name": p.name, "host": p.host, "registered": not p.static,
                         "last_seen": _iso(p.last_seen) if p.last_seen else None, "problem": p.problem or None, "type": p.kind}
                        for p in e.players.by_host.values()]})
        await self._publish_tv()
        sc = e.scraper
        await self._pub(self.t("scraper"), sc.status if sc.configured or sc.status != "idle" else "not configured")
        await self._pub(self.t("scraper/attributes"), {
            "started": _iso(sc.started), "finished": _iso(sc.finished), "exit_code": sc.exit_code,
            "duration_s": round((sc.finished or time.time()) - sc.started) if sc.started else None,
            "last_lines": list(sc.tail), "log": "/data/scraper.log"})
        await self._pub(self.t("up_next/attributes"), {"queue": [
            {"n": i, "id": vid, **(e.item_info(vid) or {})}
            for i, vid in enumerate(self.sel["up_next"].map.values(), 1)]})
        await self._pub(self.t("state"), e.state)
        await self._pub(self.t("mix"), e.selected_mix or "(no mixes)")
        await self._pub(self.t("bumpers"), "ON" if e.bumpers_on else "OFF")
        await self._pub(self.t("song_info"), "ON" if e.song_info_on else "OFF")
        if e.artwork and e.artwork_version != self._art_published:
            await self._pub(self.t("artwork"), e.artwork)
            self._art_published = e.artwork_version

        np = e.now_playing if e.state in ("playing", "paused") else {}
        if np.get("kind") == "episode" and np.get("title"):
            text = f"{np.get('show', '')} – {np.get('code', '')} · {np['title']}"
        elif np.get("title"):
            text = f"{np.get('artist', '')} – {np['title']}"
            if np.get("year"):
                text += f" ({np['year']})"
        else:
            text = "—"
        await self._pub(self.t("now_playing"), text[:250])
        await self._pub(self.t("now_playing/attributes"), {**np, "playing_mix": e.playing_mix, "mode": e.mode,
                                                                  "player": e.player.name})

        mix = e.mixes.get(e.selected_mix or "")
        attrs: dict = {"mixes": len(e.mixes), "videos_in_kodi": len(e.videos),
                       "bumper_files": len(e.bumper_files), "scanning": e.scanning,
                       "last_scan": _iso(e.last_scan), "last_scan_added": e.last_scan_added,
                       "last_refresh": _iso(e.last_refresh)}
        pct = 0.0
        if mix and mix.source == "kodi":
            pct = 100.0  # every item of a Kodi mix is a video
            attrs.update({"mix": mix.name, "source": "kodi", "description": mix.description,
                          "playlists": [], "videos": len(mix.video_ids), "tracks": 0,
                          "tracks_with_video": 0, "missing_count": 0, "missing_sample": []})
        elif mix:
            matched = total = 0
            missing: list[str] = []
            for pn in mix.playlists:
                st = next((v for k, v in e.playlist_stats.items() if k.lower() == pn.lower()), None)
                if st:
                    matched += st.matched
                    total += st.total
                    missing += st.missing
            pct = round(100 * matched / total, 1) if total else 0.0
            attrs.update({
                "mix": mix.name, "source": "ma", "description": "", "playlists": mix.playlists,
                "videos": len(mix.video_ids),
                "tracks": total, "tracks_with_video": matched,
                "missing_count": len(missing), "missing_sample": missing[:40],
            })
        await self._pub(self.t("coverage"), str(pct))
        await self._pub(self.t("coverage/attributes"), attrs)

    async def _publish_tv(self) -> None:
        e, tv = self.engine, self.engine.tv
        await self._pub(self.t("tv_search"), e.tv_query)
        listed = e.tv_shows_listed()
        await self._pub(self.t("tv_show"), self.sel["tv_show"].label_of(e.tv_show))
        await self._pub(self.t("tv_show/attributes"), {"query": e.tv_query, "listed": len(listed),
                                                       "shows_in_kodi": len(tv.shows)})
        await self._pub(self.t("tv_season"), self.sel["tv_season"].label_of(e.tv_season))
        show = tv.shows.get(e.tv_show) if e.tv_show is not None else None
        await self._pub(self.t("tv_season/attributes"), {
            "show": show.title if show else None, "year": (show.year or None) if show else None,
            "episodes": len(show.episodes) if show else 0,
            "watched": sum(1 for i in show.episodes if tv.episodes[i].playcount) if show else 0,
            "in_channel": bool(show and show.tvshowid in e.tv_channel)})
        await self._pub(self.t("tv_episode"), TV_EPISODE_PLACEHOLDER)
        eps = tv.season_episodes(e.tv_show, e.tv_season) if show and e.tv_season is not None else []
        await self._pub(self.t("tv_episode/attributes"), {"episodes": [
            {"id": ep.episodeid, "code": ep.code, "title": ep.title, "watched": bool(ep.playcount)}
            for ep in eps[:60]], "count": len(eps)})
        await self._pub(self.t("tv_remove"), TV_REMOVE_PLACEHOLDER)
        await self._pub(self.t("tv_remove/attributes"), {})
        await self._pub(self.t("tv_in_channel"), "ON" if show and show.tvshowid in e.tv_channel else "OFF")
        channel = [tv.shows[sid] for sid in e.tv_channel if sid in tv.shows]
        await self._pub(self.t("tv_channel_shows"), str(len(channel)))
        await self._pub(self.t("tv_channel_shows/attributes"), {
            "shows": [{"id": sh.tvshowid, "title": sh.label, "episodes": len(sh.episodes)} for sh in channel],
            "episodes": sum(len(sh.episodes) for sh in channel),
            "on_air": e.active and e.mode == "channel"})

    # ------------------------------------------------------------------ commands

    def _run(self, coro: Awaitable) -> None:
        async def wrapper():
            try:
                await coro
            except Exception as err:  # noqa: BLE001
                log.error("Command failed: %s", err)
            await self.engine.publish()
        task = asyncio.create_task(wrapper())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _dispatch(self, topic: str, payload: str) -> None:
        e = self.engine
        if topic == f"{self.s.discovery_prefix}/status":
            if payload == "online":
                log.info("Home Assistant came online; republishing discovery")
                self._run(self.publish_discovery())
            return
        if topic == self.t("cmd"):
            actions: dict[str, Callable[[], Awaitable]] = {
                "play": e.play, "pause": e.pause, "stop": e.stop, "next": e.next,
                "previous": e.previous, "reshuffle": e.restart, "refresh": e.safe_refresh,
                "scan": e.scan_and_refresh, "scraper": e.run_scraper,
                "tv_channel": e.start_channel, "tv_shuffle_show": e.shuffle_show, "tv_clear": e.clear_channel,
            }
            if payload in actions:
                log.info("Command: %s", payload)
                self._run(actions[payload]())
        elif topic == self.t("mix/set"):
            log.info("Select mix: %s", payload)
            self._run(e.select_mix(payload))
        elif topic == self.t("up_next/set"):
            vid = self.sel["up_next"].map.get(payload)
            if vid is not None:
                log.info("Jump to: %s", payload)
                self._run(e.jump(vid))
        elif topic == self.t("search/set"):
            self._run(e.search(payload))
        elif topic == self.t("search_results/set"):
            vid = self.sel["search_results"].map.get(payload)
            if vid is not None:
                log.info("Play search result: %s", payload)
                self._run(e.play_video(vid))
        elif topic == self.t("bumpers/set"):
            log.info("Bumpers: %s", payload)
            self._run(e.set_bumpers(payload.upper() == "ON"))
        elif topic == self.t("song_info/set"):
            log.info("Song info: %s", payload)
            self._run(e.set_song_info(payload.upper() == "ON"))
        elif topic == self.t("tv_search/set"):
            self._run(e.tv_search(payload))
        elif topic == self.t("tv_show/set"):
            sid = self.sel["tv_show"].map.get(payload)
            if sid is not None:
                self._run(e.tv_select_show(sid))
        elif topic == self.t("tv_season/set"):
            season = self.sel["tv_season"].map.get(payload)
            if season is not None:
                self._run(e.tv_select_season(season))
        elif topic == self.t("tv_episode/set"):
            eid = self.sel["tv_episode"].map.get(payload)
            if eid is not None:
                log.info("Play episode: %s", payload)
                self._run(e.play_episode(eid))
        elif topic == self.t("tv_remove/set"):
            sid = self.sel["tv_remove"].map.get(payload)
            if sid is not None:
                self._run(e.set_in_channel(False, sid))
        elif topic == self.t("player/set"):
            host = self.sel["player"].map.get(payload)
            if host is not None:
                log.info("Player: %s", payload)
                self._run(e.select_player(host))
        elif topic == self.t("tv_in_channel/set"):
            self._run(e.set_in_channel(payload.upper() == "ON"))

    async def run(self) -> None:
        delay = 2
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=self.s.mqtt_host, port=self.s.mqtt_port,
                    username=self.s.mqtt_user or None, password=self.s.mqtt_pass or None,
                    identifier="mv-jukebox", keepalive=30,
                    will=aiomqtt.Will(self.t("service"), "offline", qos=1, retain=True),
                ) as client:
                    self.client = client
                    delay = 2
                    log.info("Connected to MQTT %s:%s", self.s.mqtt_host, self.s.mqtt_port)
                    await self._pub(self.t("service"), "online")
                    self._art_published = -1     # a new connection: send the picture again
                    await self.publish_discovery()
                    await self.publish_state()  # includes the Kodi availability
                    for name in ("cmd", "mix/set", "bumpers/set", "song_info/set", "search/set", "tv_search/set",
                                 "tv_in_channel/set", *(f"{key}/set" for key in self.sel)):
                        await client.subscribe(self.t(name))
                    await client.subscribe(f"{self.s.discovery_prefix}/status")
                    async for msg in client.messages:
                        payload = msg.payload.decode("utf-8", "replace").strip() if msg.payload else ""
                        self._dispatch(str(msg.topic), payload)
            except asyncio.CancelledError:
                if self.client:
                    try:
                        await self._pub(self.t("status"), "offline")
                        await self._pub(self.t("service"), "offline")
                    except Exception:  # noqa: BLE001
                        pass
                raise
            except aiomqtt.MqttError as err:
                log.warning("MQTT connection lost (%s); retrying in %ss", err, delay)
            finally:
                self.client = None
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
