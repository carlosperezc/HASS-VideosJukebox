"""Kodi mixes: mixes built from Kodi's own music video metadata (year, date added, plays),
so videos that are in no Music Assistant playlist can be explored too.

Rule keys (all optional, combined with AND):
    years: [from, to]     video year in this range (inclusive)
    added_days: N         added to Kodi in the last N days
    played_days: N        last played in the last N days
    min_plays: N          play count at least N
    max_plays: N          play count at most N (0 = never played)
    artists: [names]      only these artists (exact name, case ignored)
    sort: newest | last_played | most_played | year
    limit: N              keep only the first N after sorting (needs sort)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from .matcher import Video

log = logging.getLogger(__name__)

SORTS = {
    "newest": (lambda v: v.dateadded, lambda v: bool(v.dateadded)),
    "last_played": (lambda v: v.lastplayed, lambda v: bool(v.lastplayed)),
    "most_played": (lambda v: (v.playcount, v.lastplayed), lambda v: v.playcount > 0),
    "year": (lambda v: v.year, lambda v: v.year > 0),
}

DEFAULT_KODI_MIXES: dict[str, dict] = {
    "Kodi: New videos": {"sort": "newest", "limit": 100},
    "Kodi: Recently played": {"sort": "last_played", "limit": 100},
    "Kodi: Most played": {"sort": "most_played", "limit": 100},
    "Kodi: Never played": {"max_plays": 0},
    "Kodi: 70s": {"years": [1970, 1979]},
    "Kodi: 80s": {"years": [1980, 1989]},
    "Kodi: 90s": {"years": [1990, 1999]},
    "Kodi: 2000s": {"years": [2000, 2009]},
    "Kodi: 2010s": {"years": [2010, 2019]},
    "Kodi: 2020s": {"years": [2020, 2029]},
}


@dataclass(frozen=True)
class KodiRule:
    years: tuple[int, int] | None = None
    added_days: int | None = None
    played_days: int | None = None
    min_plays: int | None = None
    max_plays: int | None = None
    artists: frozenset[str] = frozenset()
    sort: str | None = None
    limit: int | None = None

    @classmethod
    def parse(cls, name: str, raw: dict | None) -> KodiRule:
        raw = dict(raw or {})
        unknown = set(raw) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Kodi mix {name!r}: unknown keys {sorted(unknown)}")
        years = raw.get("years")
        if years is not None:
            if isinstance(years, int):
                years = [years, years]
            if len(years) != 2:
                raise ValueError(f"Kodi mix {name!r}: years must be [from, to]")
            years = (int(years[0]), int(years[1]))
        sort = raw.get("sort")
        if sort is not None and sort not in SORTS:
            raise ValueError(f"Kodi mix {name!r}: sort must be one of {sorted(SORTS)}")
        if raw.get("limit") is not None and sort is None:
            raise ValueError(f"Kodi mix {name!r}: limit needs a sort")

        def num(key):
            return None if raw.get(key) is None else int(raw[key])
        return cls(years=years, added_days=num("added_days"), played_days=num("played_days"),
                   min_plays=num("min_plays"), max_plays=num("max_plays"),
                   artists=frozenset(str(a).lower() for a in raw.get("artists") or []),
                   sort=sort, limit=num("limit"))

    def select(self, videos: list[Video], now: datetime | None = None) -> list[int]:
        now = now or datetime.now()

        def since(days: int) -> str:
            return (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        out = videos
        if self.years:
            lo, hi = self.years
            out = [v for v in out if lo <= v.year <= hi]
        if self.added_days is not None:
            cut = since(self.added_days)
            out = [v for v in out if v.dateadded and v.dateadded >= cut]
        if self.played_days is not None:
            cut = since(self.played_days)
            out = [v for v in out if v.lastplayed and v.lastplayed >= cut]
        if self.min_plays is not None:
            out = [v for v in out if v.playcount >= self.min_plays]
        if self.max_plays is not None:
            out = [v for v in out if v.playcount <= self.max_plays]
        if self.artists:
            out = [v for v in out if any(a.lower() in self.artists for a in v.artists)]
        if self.sort:
            key, has = SORTS[self.sort]
            out = sorted((v for v in out if has(v)), key=key, reverse=self.sort != "year")
            if self.limit is not None:
                out = out[: self.limit]
        return [v.musicvideoid for v in out]

    def describe(self) -> str:
        parts = []
        if self.years:
            lo, hi = self.years
            parts.append(f"from {lo}" if lo == hi else f"from {lo}–{hi}")
        if self.added_days is not None:
            parts.append(f"added in the last {self.added_days} days")
        if self.played_days is not None:
            parts.append(f"played in the last {self.played_days} days")
        if self.max_plays == 0:
            parts.append("never played")
        elif self.max_plays is not None:
            parts.append(f"played at most {self.max_plays} times")
        if self.min_plays:
            parts.append(f"played at least {self.min_plays} times")
        if self.artists:
            parts.append("by " + ", ".join(sorted(self.artists)))
        if self.sort:
            label = {"newest": "newest", "last_played": "most recently played",
                     "most_played": "most played", "year": "newest by year"}[self.sort]
            parts.append(f"the {self.limit} {label}" if self.limit else f"sorted by {label}")
        return "Kodi videos " + (", ".join(parts) if parts else "(all)")


def parse_rules(raw: dict | None) -> dict[str, KodiRule]:
    """Parse the kodi_mixes section; a bad rule is logged and skipped, not fatal."""
    rules: dict[str, KodiRule] = {}
    for name, r in (DEFAULT_KODI_MIXES if raw is None else raw or {}).items():
        try:
            rules[str(name)] = KodiRule.parse(str(name), r)
        except (ValueError, TypeError) as err:
            log.error("%s; mix skipped", err)
    return rules
