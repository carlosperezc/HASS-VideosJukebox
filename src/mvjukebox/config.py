"""Settings: connection details from environment variables, mixes and tuning from config.yaml."""

from __future__ import annotations

import fnmatch
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from mvjukebox.smart import KodiRule, parse_rules

log = logging.getLogger(__name__)

DEFAULT_EXCLUDE = [
    "Infinite Mix*",
    "Random *",
    "500 Random*",
    "Recently *",
    "All favorited tracks",
    "play",
]


def _env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default if default is not None else "").strip().strip('"')
    if required and not value:
        raise SystemExit(f"{name} is not set.")
    return value


@dataclass
class BumperSettings:
    enabled_default: bool = False
    local_dir: str = "/bumpers"
    kodi_dir: str = "smb://nas/MusicVideos/MTV Bumpers/"
    every_min: int = 2          # play a bumper after this many videos...
    every_max: int = 4          # ...up to this many (random in between)
    max_full_seconds: int = 90  # files up to this long play whole
    clip_min_seconds: int = 20  # longer files: play a random slice this long
    clip_max_seconds: int = 45
    extensions: tuple[str, ...] = (".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm", ".mpg", ".ts")


@dataclass
class SongInfoSettings:
    enabled_default: bool = True
    delay_seconds: float = 2    # after the video starts
    show_seconds: float = 5     # how long the caption stays
    font: str = ""              # OTF/TTF for the caption; empty = the first font file in /data/fonts
    public_url: str = ""        # how Kodi reaches the jukebox's caption server (env CAPTION_URL)
    port: int = 8199            # caption server port in the container (env CAPTION_PORT)
    blur: float = 0.8           # softens the caption text (0 = sharp)


@dataclass
class TvSettings:
    channel_block: int = 50     # episodes drawn at a time for the TV channel queue
    max_options: int = 500      # shows listed at once in Home Assistant (narrow with "Find a show")
    main_language: str = "EN"   # shows in other language folders (TVShowsES...) are tagged [ES]


@dataclass
class PiSettings:
    """Pi screen players (pi-player/): the jukebox converts each video live with ffmpeg and streams it."""
    # Kodi path prefix -> the same folder inside this container (the videos must be mounted read-only).
    # The bumpers folder (bumpers.kodi_dir -> bumpers.local_dir) is added automatically.
    path_map: dict[str, str] = field(default_factory=dict)
    stream_url: str = ""        # how the Pi reaches the jukebox; empty = song_info.public_url (CAPTION_URL)
    width: int = 854            # the video is scaled to fit in width x height
    height: int = 480
    # Every video comes out exactly width x height, so the Pi's hardware decoder keeps its buffers (each
    # new picture size leaked ~50 MB in mpv): pad = black bars around it | stretch = fills it (for a
    # screen with video_stretch on) | keep = its own proportions, sizes vary (the old way)
    fit: str = "pad"
    # Black bars burned into the picture (a 4:3 video inside a 16:9 frame, a film letterboxed): each file
    # is measured once in the background (/data/bars.json) and, from its next play, cut off. keep = left
    # as they are | stretch = the picture without bars fills width x height | zoom = it covers width x
    # height in its own proportions (the edges that overflow are cut)
    black_bars: str = "keep"
    video_bitrate: str = "2500k"
    max_fps: float = 0          # videos above this frame rate are sent at it (0 = as they are)
    audio_bitrate: str = "192k"
    encoder: str = "auto"       # auto (VAAPI if it works, else x264) | vaapi | x264
    vaapi_device: str = "/dev/dri/renderD128"
    # Audio: every video brought to the same loudness (EBU R128, LUFS; 0 = as recorded). Each file is
    # measured once in the background (kept in /data/loudness.json) and then corrected evenly; until
    # then a live leveller evens it out as it plays.
    loudness: float = -16.0
    true_peak: float = -1.5     # dBTP ceiling
    audio_filter: str = ""      # extra ffmpeg audio filters before it, e.g. "bass=g=3,treble=g=1" (tone)
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"


@dataclass
class MatchSettings:
    artist_threshold: int = 85
    title_threshold: int = 88


@dataclass
class Settings:
    ma_url: str
    ma_token: str
    kodi_host: str
    kodi_name: str
    kodi_port: int
    kodi_ws_port: int
    kodi_user: str
    kodi_pass: str
    kodi_library_host: str          # Kodi to read the library from (same DB); empty = the playback Kodi
    kodi_library_port: int
    mqtt_host: str
    mqtt_port: int
    mqtt_user: str
    mqtt_pass: str
    mqtt_prefix: str
    discovery_prefix: str
    device_name: str
    data_dir: Path
    mixes: dict[str, list[str]] = field(default_factory=dict)
    expose_all_playlists: bool = True
    kodi_mixes: dict[str, KodiRule] = field(default_factory=dict)  # mixes from Kodi metadata
    exclude_playlists: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDE))
    refresh_hours: float = 6.0
    scan_directory: str = "smb://nas/MusicVideos/Kodi/"  # Kodi path of the music videos source
    scan_before_refresh: bool = True   # scheduled refreshes first scan that folder for new videos
    scraper_ssh: str = ""              # user@host that runs the video scraper (forced-command key)
    lookahead: int = 3
    history: int = 10
    no_repeat_last: int = 25
    bumpers: BumperSettings = field(default_factory=BumperSettings)
    match: MatchSettings = field(default_factory=MatchSettings)
    song_info: SongInfoSettings = field(default_factory=SongInfoSettings)
    tv: TvSettings = field(default_factory=TvSettings)
    pi: PiSettings = field(default_factory=PiSettings)

    def is_excluded(self, playlist_name: str) -> bool:
        return any(fnmatch.fnmatchcase(playlist_name.lower(), p.lower()) for p in self.exclude_playlists)


def load_settings() -> Settings:
    data_dir = Path(_env("DATA_DIR", "/data"))
    cfg_path = Path(_env("CONFIG_FILE", str(data_dir / "config.yaml")))
    cfg: dict = {}
    if cfg_path.is_file():
        cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        log.info("Loaded %s", cfg_path)
    else:
        log.warning("No config file at %s; using defaults (every playlist is a mix).", cfg_path)

    b = cfg.get("bumpers") or {}
    bumpers = BumperSettings(
        **{k: v for k, v in b.items() if k in BumperSettings.__dataclass_fields__ and k != "extensions"}
    )
    if os.environ.get("BUMPERS_KODI_DIR"):
        bumpers.kodi_dir = _env("BUMPERS_KODI_DIR")
    if os.environ.get("BUMPERS_LOCAL_DIR"):
        bumpers.local_dir = _env("BUMPERS_LOCAL_DIR")
    if not bumpers.kodi_dir.endswith("/"):
        bumpers.kodi_dir += "/"

    m = cfg.get("matching") or {}
    match = MatchSettings(**{k: v for k, v in m.items() if k in MatchSettings.__dataclass_fields__})

    si = cfg.get("song_info") or {}
    song_info = SongInfoSettings(**{k: v for k, v in si.items() if k in SongInfoSettings.__dataclass_fields__})
    if os.environ.get("CAPTION_URL"):
        song_info.public_url = _env("CAPTION_URL")
    if os.environ.get("CAPTION_PORT"):
        song_info.port = int(_env("CAPTION_PORT"))
    if not song_info.font:
        fonts = sorted(p for p in (data_dir / "fonts").glob("*") if p.suffix.lower() in (".otf", ".ttf"))
        song_info.font = str(fonts[0]) if fonts else ""
    tvc = cfg.get("tv") or {}
    tv = TvSettings(**{k: v for k, v in tvc.items() if k in TvSettings.__dataclass_fields__})

    mixes = {str(k): [str(p) for p in (v or [])] for k, v in (cfg.get("mixes") or {}).items()}

    pc = cfg.get("pi") or {}
    pi = PiSettings(**{k: v for k, v in pc.items() if k in PiSettings.__dataclass_fields__})
    pi.path_map = {str(k): str(v) for k, v in (pi.path_map or {}).items()}
    pi.path_map.setdefault(bumpers.kodi_dir, bumpers.local_dir.rstrip("/") + "/")
    if os.environ.get("STREAM_URL"):
        pi.stream_url = _env("STREAM_URL")
    pi.stream_url = (pi.stream_url or song_info.public_url).rstrip("/")

    return Settings(
        ma_url=_env("MA_URL", required=True).rstrip("/"),
        ma_token=_env("MA_TOKEN", required=True),
        kodi_host=_env("KODI_HOST", required=True),
        kodi_name=_env("KODI_NAME", "Kodi"),
        kodi_port=int(_env("KODI_PORT", "8080")),
        kodi_ws_port=int(_env("KODI_WS_PORT", "9090")),
        kodi_user=_env("KODI_USER"),
        kodi_pass=_env("KODI_PASS"),
        kodi_library_host=_env("KODI_LIBRARY_HOST"),
        kodi_library_port=int(_env("KODI_LIBRARY_PORT", "8080")),
        mqtt_host=_env("MQTT_HOST", required=True),
        mqtt_port=int(_env("MQTT_PORT", "1883")),
        mqtt_user=_env("MQTT_USER"),
        mqtt_pass=_env("MQTT_PASS"),
        mqtt_prefix=_env("MQTT_PREFIX", "mvjukebox"),
        discovery_prefix=_env("HA_DISCOVERY_PREFIX", "homeassistant"),
        device_name=_env("DEVICE_NAME", "Music Video Jukebox"),
        data_dir=data_dir,
        mixes=mixes,
        expose_all_playlists=bool(cfg.get("expose_all_playlists", True)),
        # no kodi_mixes key: the default set; "kodi_mixes: {}" or empty: none
        kodi_mixes=parse_rules((cfg.get("kodi_mixes") or {}) if "kodi_mixes" in cfg else None),
        exclude_playlists=list(cfg.get("exclude_playlists", DEFAULT_EXCLUDE)),
        refresh_hours=float(cfg.get("refresh_hours", 6)),
        scan_directory=str(cfg.get("scan_directory", "smb://nas/MusicVideos/Kodi/")),
        scan_before_refresh=bool(cfg.get("scan_before_refresh", True)),
        scraper_ssh=_env("SCRAPER_SSH"),
        lookahead=int(cfg.get("lookahead", 3)),
        history=int(cfg.get("history", 10)),
        no_repeat_last=int(cfg.get("no_repeat_last", 25)),
        bumpers=bumpers,
        match=match,
        song_info=song_info,
        tv=tv,
        pi=pi,
    )
