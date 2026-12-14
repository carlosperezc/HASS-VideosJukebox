import asyncio

from mvjukebox.ha_mqtt import SEARCH_PLACEHOLDER, HAMqtt
from mvjukebox.matcher import Video
from mvjukebox.search import LibrarySearch
from tests.test_engine import make_engine

LIB = {v.musicvideoid: v for v in [
    Video(1, "Billie Jean", ("Michael Jackson",), 1982, ""),
    Video(2, "Thriller", ("Michael Jackson",), 1982, ""),
    Video(3, "Like a Prayer", ("Madonna",), 1989, ""),
    Video(4, "Hips Don't Lie", ("Shakira",), 2006, ""),
    Video(5, "Jackson", ("Johnny Cash",), 1967, ""),
    Video(6, "Canción de amor", ("Beyoncé",), 2010, ""),
]}


def ids(q):
    return [v.musicvideoid for v in LibrarySearch(LIB)(q)]


def test_search():
    assert ids("mich jack") == [1, 2]                 # word prefixes, artist results
    assert ids("Jackson") == [5, 1, 2]                # exact title first, then the artist
    assert ids("hips dont") == [4]                    # apostrophes ignored
    assert ids("cancion") == [6] and ids("beyonce") == [6]   # accents ignored
    assert ids("madona") == [3]                       # typo: fuzzy fallback
    assert ids("") == [] and ids("zzzz qqqq") == []


def test_play_result_idle_and_playing(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10)
        await e.search("song 7")
        assert e.search_results[0] == 7
        await e.play_video(7)                         # idle: starts the mix with it first
        await e.handle("Player.OnPlay", {})
        assert e.active and kodi.playlist[kodi.position]["musicvideoid"] == 7
        await e.play_video(3)                         # playing: jumps to it
        await e.handle("Player.OnPlay", {})
        assert kodi.playlist[kodi.position]["musicvideoid"] == 3
    asyncio.run(run())


def test_ha_result_labels(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path, n_videos=3)
        ha = HAMqtt(e.s, e)
        ha._compute_selects()
        assert ha.sel["search_results"].options == [SEARCH_PLACEHOLDER]
        await e.search("song 2")
        ha._compute_selects()
        labels = ha.sel["search_results"].options
        assert labels[1] == "1. Artist – Song 2 (1990)" and ha.sel["search_results"].map[labels[1]] == 2
    asyncio.run(run())
