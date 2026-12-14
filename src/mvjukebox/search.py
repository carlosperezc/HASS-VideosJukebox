"""Search the Kodi music video library by artist and title."""

from __future__ import annotations

from rapidfuzz import fuzz, process

from .matcher import Video, _base, _clean


def _norm(text: str) -> str:
    return " ".join(_clean(_base(text)).split())


class LibrarySearch:
    """Every word of the query must start a word of the artist or title ("mich jack" finds
    Michael Jackson); accents, case and punctuation are ignored. When nothing matches that way,
    a fuzzy match catches typos ("madona", "beyonse")."""

    def __init__(self, videos: dict[int, Video]):
        self._items = []
        for v in videos.values():
            artist, title = _norm(" ".join(v.artists)), _norm(v.title)
            self._items.append((v, artist, title, set(f"{artist} {title}".split())))

    def __call__(self, query: str, limit: int = 25) -> list[Video]:
        q = _norm(query)
        tokens = q.split()
        if not tokens:
            return []
        scored = []
        for v, artist, title, words in self._items:
            if not all(any(w.startswith(t) for w in words) for t in tokens):
                continue
            score = 0
            if q == title or q == artist:
                score += 6
            elif q in title or q in artist:
                score += 3
            if all(any(w.startswith(t) for w in artist.split()) for t in tokens):
                score += 2                                  # an artist search: list their videos
            scored.append((-score, artist, title, v))
        if scored:
            scored.sort(key=lambda s: s[:3])
            return [s[3] for s in scored[:limit]]
        # nothing word-for-word: fuzzy, for typos
        choices = {i: f"{a} {t}" for i, (_, a, t, _) in enumerate(self._items)}
        hits = process.extract(q, choices, scorer=fuzz.WRatio, limit=limit, score_cutoff=80)
        return [self._items[i][0] for _, _, i in hits]
