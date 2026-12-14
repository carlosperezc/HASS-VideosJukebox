"""Matches Music Assistant tracks (artist + title) to Kodi music videos.

Both sides are normalized first (case, accents, curly quotes, "(Remastered)", "feat. X",
"&" vs "and", a leading "The"), then compared exactly and, failing that, with rapidfuzz.
overrides.yaml can force or block a match:

    force:
      "Wham - Last Christmas": 64012          # "<artist> - <title>": musicvideoid
    skip:
      - "Queen - Mustapha"
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml
from rapidfuzz import fuzz, process
from unidecode import unidecode

from mvjukebox.ma import Track

log = logging.getLogger(__name__)

_BRACKETS = re.compile(r"\s*[\(\[\{][^\)\]\}]*[\)\]\}]")
_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring|with)\s+.*$")
_DASH_SUFFIX = re.compile(
    r"\s+-\s+.*\b(remaster|remastered|live|edit|version|mix|remix|mono|stereo|single|explicit|"
    r"official|video|hd|4k|acoustic|demo|bonus|deluxe|anniversary)\b.*$"
)
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")
_SPACES = re.compile(r"\s+")
_ARTIST_SPLIT = re.compile(r"\s*(?:,|;|/| x | vs\.? | and | & | feat\.? | ft\.? | featuring | with )\s*")


def _base(text: str) -> str:
    s = (text or "").replace("’", "'").replace("`", "'").replace("$", "s")  # Ke$ha -> kesha
    s = unidecode(s).lower()
    return s.strip()


def _clean(s: str) -> str:
    s = s.replace("&", " and ").replace("'", "")
    s = _NON_ALNUM.sub(" ", s)
    return _SPACES.sub(" ", s).strip()


def norm_title(title: str) -> str:
    s = _base(title)
    s = _BRACKETS.sub("", s)
    s = _DASH_SUFFIX.sub("", s)
    s = _FEAT.sub("", s)
    s = _clean(s)
    if s.startswith("the ") and len(s) > 4:
        s = s[4:]
    return s


def title_variants(title: str) -> list[str]:
    """The normalized title, plus each part of a combined title like "Bangkok / One Night In Bangkok"."""
    out = [norm_title(title)]
    if "/" in title:
        out += [norm_title(part) for part in title.split("/")]
    return [t for i, t in enumerate(out) if t and t not in out[:i]]


def norm_artist(artist: str) -> str:
    s = _base(artist)
    s = _BRACKETS.sub("", s)
    s = _clean(s)
    if s.startswith("the "):
        s = s[4:]
    return s


def artist_variants(artists: tuple[str, ...] | list[str]) -> set[str]:
    """All normalized names a track or video may be credited to: each artist, the parts of
    combined credits like "A & B", and the whole credit."""
    out: set[str] = set()
    for a in artists:
        if not a:
            continue
        out.add(norm_artist(a))
        for part in _ARTIST_SPLIT.split(_base(a)):
            if part:
                out.add(norm_artist(part))
    out.discard("")
    return out


@dataclass(frozen=True)
class Video:
    musicvideoid: int
    title: str
    artists: tuple[str, ...]
    year: int
    file: str
    playcount: int = 0
    lastplayed: str = ""   # "YYYY-MM-DD HH:MM:SS", empty if never
    dateadded: str = ""

    @property
    def label(self) -> str:
        return f"{', '.join(self.artists)} - {self.title}"


@dataclass
class MatchResult:
    track: Track
    video: Video | None
    score: float
    method: str  # exact | fuzzy | forced | skipped | none


def track_key(track: Track) -> str:
    return f"{track.artists[0]} - {track.title}"


class Matcher:
    def __init__(self, videos: list[Video], artist_threshold: int = 85, title_threshold: int = 88,
                 overrides_file: Path | None = None):
        self.videos = videos
        self.by_id = {v.musicvideoid: v for v in videos}
        self.artist_threshold = artist_threshold
        self.title_threshold = title_threshold
        self.by_title: dict[str, list[Video]] = defaultdict(list)
        self.by_artist: dict[str, list[Video]] = defaultdict(list)
        self._norm_title: dict[int, str] = {}
        for v in videos:
            nt = norm_title(v.title)
            self._norm_title[v.musicvideoid] = nt
            self.by_title[nt].append(v)
            for a in artist_variants(v.artists):
                self.by_artist[a].append(v)
        self._artist_keys = list(self.by_artist)
        self.force: dict[str, int] = {}
        self.skip: set[str] = set()
        if overrides_file and overrides_file.is_file():
            data = yaml.safe_load(overrides_file.read_text(encoding="utf-8")) or {}
            self.force = {k.lower(): int(v) for k, v in (data.get("force") or {}).items()}
            self.skip = {k.lower() for k in data.get("skip") or []}
            log.info("Overrides: %d forced, %d skipped", len(self.force), len(self.skip))

    def _artist_score(self, track_artists: set[str], video: Video) -> float:
        video_artists = artist_variants(video.artists)
        if track_artists & video_artists:
            return 100.0
        return max(
            (fuzz.token_set_ratio(a, b) for a in track_artists for b in video_artists),
            default=0.0,
        )

    def match(self, track: Track) -> MatchResult:
        key = track_key(track).lower()
        if key in self.skip:
            return MatchResult(track, None, 0, "skipped")
        if key in self.force and self.force[key] in self.by_id:
            return MatchResult(track, self.by_id[self.force[key]], 100, "forced")

        t_artists = artist_variants(track.artists)
        titles = title_variants(track.title)
        if not titles or not t_artists:
            return MatchResult(track, None, 0, "none")

        # 1. Same normalized title, artist close enough.
        best: tuple[float, Video] | None = None
        for t_title in titles:
            for v in self.by_title.get(t_title, []):
                a = self._artist_score(t_artists, v)
                if a >= self.artist_threshold and (best is None or a > best[0]):
                    best = (a, v)
        if best:
            return MatchResult(track, best[1], best[0], "exact")

        # 2. Fuzzy: find artists that look alike, then the closest title among their videos.
        candidates: dict[int, Video] = {}
        for a in t_artists:
            if a in self.by_artist:
                candidates.update({v.musicvideoid: v for v in self.by_artist[a]})
            for name, score, _ in process.extract(a, self._artist_keys, scorer=fuzz.ratio, limit=5):
                if score >= self.artist_threshold:
                    candidates.update({v.musicvideoid: v for v in self.by_artist[name]})
        scored = []
        for v in candidates.values():
            vt = self._norm_title[v.musicvideoid]
            s = max(max(fuzz.ratio(t, vt), fuzz.token_sort_ratio(t, vt)) for t in titles)
            if s >= self.title_threshold:
                scored.append((s, v))
        if scored:
            s, v = max(scored, key=lambda x: x[0])
            return MatchResult(track, v, s, "fuzzy")
        return MatchResult(track, None, 0, "none")
