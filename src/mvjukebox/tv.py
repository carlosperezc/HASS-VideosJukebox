"""TV shows from the Kodi library: browsing (show > season > episode) and the random TV channel."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field, replace

from rapidfuzz import fuzz, process

from mvjukebox.search import _norm


@dataclass(frozen=True)
class Episode:
    episodeid: int
    tvshowid: int
    season: int
    episode: int
    title: str
    playcount: int = 0
    file: str = ""

    @property
    def code(self) -> str:
        return f"S{self.season:02d}E{self.episode:02d}"


@dataclass
class Show:
    tvshowid: int
    title: str
    year: int = 0
    lang: str = ""                  # from the folder: TVShowsES -> "ES"
    episodes: list[int] = field(default_factory=list)   # episode ids in (season, episode) order
    tag: str = ""                   # " [ES]" when not in the main language

    @property
    def label(self) -> str:
        label = self.title
        if self.year and not self.title.rstrip().endswith(f"({self.year})"):
            label = f"{self.title} ({self.year})"
        return label + self.tag


_LANG = re.compile(r"/TVShows([A-Za-z]{2})/", re.IGNORECASE)


def lang_of(path: str) -> str:
    """The language code of a show folder such as smb://nas/TVShows/TVShowsES/Show/ ("" if none)."""
    m = _LANG.search(path or "")
    return m.group(1).upper() if m else ""


def _sort_key(title: str) -> str:
    t = _norm(title)
    return t[4:] if t.startswith("the ") else t


def _pick(dups: list[Episode]) -> Episode:
    """Of several files filed as the same episode, the one whose file name has the episode title
    (a misnamed file gets the title of the number it was given), else the first."""
    for e in dups:
        if _norm(e.title) and _norm(e.title) in _norm(e.file.rsplit("/", 1)[-1]):
            return e
    return dups[0]


class TvLibrary:
    def __init__(self, shows: list[Show] | None = None, episodes: list[Episode] | None = None,
                 main_lang: str = "EN"):
        self.episodes: dict[int, Episode] = {e.episodeid: e for e in episodes or []}
        by_show: dict[int, list[Episode]] = {}
        for e in self.episodes.values():
            by_show.setdefault(e.tvshowid, []).append(e)
        self.shows: dict[int, Show] = {}
        for s in sorted(shows or [], key=lambda s: (_sort_key(s.title), s.year)):
            groups: dict[tuple[int, int], list[Episode]] = {}
            for e in sorted(by_show.get(s.tvshowid, []), key=lambda e: (e.season, e.episode, e.episodeid)):
                # the same episode filed twice (two files): keep one; unnumbered episodes all stay
                groups.setdefault((e.season, e.episode) if e.episode else (e.season, -e.episodeid), []).append(e)
            eps = [_pick(g) for g in groups.values()]
            eps.sort(key=lambda e: (e.season, e.episode, e.episodeid))
            if eps:   # shows with no episode in the library are left out
                tag = f" [{s.lang}]" if s.lang and s.lang != main_lang.upper() else ""
                self.shows[s.tvshowid] = replace(s, episodes=[e.episodeid for e in eps], tag=tag)
        self._index = [(s, set(_norm(s.title).split()) | ({s.lang.lower()} if s.tag else set()))
                       for s in self.shows.values()]

    def __len__(self) -> int:
        return len(self.shows)

    # ------------------------------------------------------------------ browsing

    def search(self, query: str, limit: int = 100) -> list[Show]:
        """Every word of the query must start a word of the title ("big bang" finds The Big Bang
        Theory); accents and case are ignored. Typos fall back to a fuzzy match."""
        q = _norm(query)
        tokens = q.split()
        if not tokens:
            return list(self.shows.values())[:limit]
        hits = [s for s, words in self._index if all(any(w.startswith(t) for w in words) for t in tokens)]
        if hits:
            hits.sort(key=lambda s: (_norm(s.title) != q, not _norm(s.title).startswith(q)))
            return hits[:limit]
        choices = {i: _norm(s.title) for i, (s, _) in enumerate(self._index)}
        found = process.extract(q, choices, scorer=fuzz.WRatio, limit=limit, score_cutoff=80)
        return [self._index[i][0] for _, _, i in found]

    def seasons(self, tvshowid: int) -> list[tuple[int, int]]:
        """(season, number of episodes), specials (season 0) last."""
        counts: dict[int, int] = {}
        for eid in self.shows[tvshowid].episodes if tvshowid in self.shows else []:
            season = self.episodes[eid].season
            counts[season] = counts.get(season, 0) + 1
        return sorted(counts.items(), key=lambda c: (c[0] == 0, c[0]))

    def season_episodes(self, tvshowid: int, season: int) -> list[Episode]:
        show = self.shows.get(tvshowid)
        return [self.episodes[e] for e in show.episodes if self.episodes[e].season == season] if show else []

    def from_episode(self, episodeid: int) -> list[int]:
        """The episode, then the ones after it in the show (specials only when starting from one)."""
        ep = self.episodes.get(episodeid)
        if not ep:
            return []
        ids = [e for e in self.shows[ep.tvshowid].episodes
               if (self.episodes[e].season == 0) == (ep.season == 0)]
        return ids[ids.index(episodeid):]


class Channel:
    """Random episodes from a set of shows. Each show gets the same share of airtime whatever its
    number of episodes, the same show never airs twice in a row (when there are two or more), and
    an episode comes back only after every other episode of its show has aired."""

    def __init__(self, lib: TvLibrary, show_ids: list[int]):
        self.lib = lib
        self.show_ids = [s for s in show_ids if s in lib.shows]
        self._decks: dict[int, list[int]] = {}
        self._last: int | None = None

    def _deal(self, sid: int) -> int | None:
        for _ in range(2):
            deck = self._decks.setdefault(sid, [])
            while deck:
                eid = deck.pop()
                if eid in self.lib.episodes:      # the library may have changed since the shuffle
                    return eid
            deck.extend(self.lib.shows[sid].episodes if sid in self.lib.shows else [])
            random.shuffle(deck)
        return None

    def take(self, n: int) -> list[int]:
        out: list[int] = []
        shows = [s for s in self.show_ids if s in self.lib.shows]
        for _ in range(n if shows else 0):
            choices = [s for s in shows if s != self._last] or shows
            sid = random.choice(choices)
            eid = self._deal(sid)
            if eid is None:
                break
            self._last = sid
            out.append(eid)
        return out


def unique_labels(pairs: list[tuple[str, int]], max_len: int = 120) -> dict[str, int]:
    """label -> id, with labels cut to max_len and made unique (Home Assistant select options)."""
    out: dict[str, int] = {}
    for label, key in pairs:
        label = label[:max_len]
        if label in out:
            label = f"{label[:max_len - 8]} #{key}"
        out[label] = key
    return out
