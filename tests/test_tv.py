"""TV page: browsing, the random channel, playing a show from an episode, and the song caption."""

import asyncio
import re
from collections import Counter

from mvjukebox.ha_mqtt import TV_SHOW_PLACEHOLDER, HAMqtt
from mvjukebox.tv import Channel, Episode, Show, TvLibrary, lang_of, unique_labels
from tests.test_engine import make_engine


def lib():
    shows = [Show(1, "The Simpsons", 1989, "EN"), Show(2, "Friends", 1994), Show(3, "Scrubs", 2001),
             Show(4, "Scrubs", 2026), Show(5, "Empty Show", 2020), Show(6, "Los Simpson", 1989, "ES")]
    eps = []
    eid = 100
    for sid, seasons, per in ((1, 3, 20), (2, 2, 5), (3, 1, 4), (4, 1, 2), (6, 1, 1)):
        for se in range(1, seasons + 1):
            for ep in range(1, per + 1):
                eid += 1
                eps.append(Episode(eid, sid, se, ep, f"Ep {se}-{ep}", playcount=1 if ep == 1 else 0))
    eps.append(Episode(999, 1, 0, 1, "Special"))
    eps.append(Episode(5000, 3, 1, 2, "Ep 1-2"))            # same episode, a second file
    # a misnamed file filed under S01E03 (Kodi gives it that episode's title): keep the right one
    eps.append(Episode(4001, 2, 1, 3, "Ep 1-3", file="smb://nas/Friends - S01E03 - Ep 1-4.mkv"))
    eps.append(Episode(4002, 2, 1, 3, "Ep 1-3", file="smb://nas/Friends - S01E03 - Ep 1-3.mkv"))
    return TvLibrary(shows, eps)


def test_library_and_search():
    t = lib()
    assert 5 not in t.shows                                   # no episodes: not listed
    assert [s.label for s in t.shows.values()] == ["Friends (1994)", "Los Simpson (1989) [ES]", "Scrubs (2001)",
                                                    "Scrubs (2026)", "The Simpsons (1989)"]   # "The" ignored
    assert [s.tvshowid for s in t.search("simpson es")] == [6]       # the language tag is searchable
    assert lang_of("smb://nas/TVShows/TVShowsFR/Six pieds sous terre (2001)/") == "FR"
    assert [s.tvshowid for s in t.search("simp")] == [6, 1]
    assert [s.tvshowid for s in t.search("scrubs")] == [3, 4]
    assert [s.tvshowid for s in t.search("frends")] == [2]    # typo: fuzzy
    assert t.seasons(1) == [(1, 20), (2, 20), (3, 20), (0, 1)]  # specials last
    seq = t.from_episode(t.season_episodes(1, 3)[18].episodeid)
    assert [t.episodes[e].code for e in seq] == ["S03E19", "S03E20"]
    assert t.from_episode(999) == [999]
    assert len(t.shows[3].episodes) == 4 and 5000 not in t.shows[3].episodes   # duplicate dropped
    friends = t.season_episodes(2, 1)
    assert len(friends) == 5 and friends[2].episodeid == 4002                  # the file named after it


def test_channel_is_fair_and_varied():
    t = lib()
    ch = Channel(t, [1, 2])                                  # 60 episodes vs 10
    picks = ch.take(400)
    shows = [t.episodes[e].tvshowid for e in picks]
    counts = Counter(shows)
    assert all(a != b for a, b in zip(shows, shows[1:]))    # never the same show twice in a row
    assert counts[1] == counts[2] == 200
    first_friends = [e for e in picks if t.episodes[e].tvshowid == 2][:10]
    assert len(set(first_friends)) == 10                     # every episode before any repeat
    assert Channel(t, [3]).take(3)                           # one show: repeats allowed


def test_unique_labels():
    assert list(unique_labels([("A", 1), ("A", 2)])) == ["A", "A #2"]


def setup(tmp_path):
    e, kodi = make_engine(tmp_path)
    e.tv = lib()

    async def show_caption(*a):
        kodi.captions.append(a)
        return "addon"
    kodi.captions = []
    kodi.show_caption = show_caption
    return e, kodi


def test_channel_playback(tmp_path):
    async def run():
        e, kodi = setup(tmp_path)
        await e.start_channel()                              # empty channel: nothing happens
        assert not e.active
        await e.tv_select_show(1)
        await e.set_in_channel(True)
        await e.set_in_channel(True, 3)
        assert e.tv_channel == [1, 3]
        await e.start_channel()
        await e.handle("Player.OnPlay", {})
        assert e.mode == "channel" and all("episodeid" in i for i in kodi.playlist)
        assert e.now_playing["kind"] == "episode" and e.now_playing["show"] in ("The Simpsons", "Scrubs")
        for _ in range(30):
            await kodi.goto("next")
            await e.handle("Player.OnPlay", {})
            assert len(kodi.playlist) - 1 - kodi.position == e.s.lookahead   # never runs dry
        ha = HAMqtt(e.s, e)
        ha._compute_selects()
        assert ha.sel["up_next"].options[1].startswith("1. ")
        assert re.search(r" – S\d\dE\d\d · ", ha.sel["up_next"].options[1])
        await e.restart()                                    # Reshuffle restarts the channel
        assert e.mode == "channel"
        await e.set_in_channel(False, 3)
        assert e.tv_channel == [1]
        e2, _ = make_engine(tmp_path)                        # the channel survives a restart
        assert e2.tv_channel == [1] and e2.tv_show == 1
    asyncio.run(run())


def test_play_episode_then_following(tmp_path):
    async def run():
        e, kodi = setup(tmp_path)
        ep = e.tv.season_episodes(2, 2)[3]                   # Friends S02E04, then S02E05, then ends
        await e.play_episode(ep.episodeid)
        await e.handle("Player.OnPlay", {})
        assert [i["episodeid"] for i in kodi.playlist] == [ep.episodeid, ep.episodeid + 1]
        assert e.mode == "episodes" and e.now_playing["code"] == "S02E04"
        await asyncio.sleep(0.01)
        assert e.artwork == f"episode:{ep.episodeid}".encode() and e.artwork_version == 1
        await e.start()                                      # a mix takes over again
        assert e.mode == "music" and "musicvideoid" in kodi.playlist[0]
    asyncio.run(run())


def test_ha_tv_selects(tmp_path):
    async def run():
        e, _ = setup(tmp_path)
        ha = HAMqtt(e.s, e)
        ha._compute_selects()
        assert ha.sel["tv_show"].options[0] == TV_SHOW_PLACEHOLDER and len(ha.sel["tv_show"].options) == 6
        assert ha.sel["tv_season"].options == [ha.sel["tv_season"].placeholder]
        await e.tv_search("the simpsons")                   # one hit: opened right away
        assert e.tv_show == 1
        ha._compute_selects()
        assert ha.sel["tv_season"].options[1:] == ["Season 1 · 20 episodes", "Season 2 · 20 episodes",
                                                   "Season 3 · 20 episodes", "Specials · 1 episode"]
        await e.tv_select_season(2)
        await e.tv_search("scrubs")                          # browsed show stays selectable
        ha._compute_selects()
        assert ha.sel["tv_show"].label_of(1) == "The Simpsons (1989)"
        eps = ha.sel["tv_episode"].options
        assert eps[1] == "S02E01 · Ep 2-1 ✓" and eps[2] == "S02E02 · Ep 2-2"
        await e.tv_select_show(3)                            # one season: chosen for you
        assert e.tv_season == 1
    asyncio.run(run())


def test_song_caption(tmp_path):
    async def run():
        e, kodi = setup(tmp_path)
        e.s.song_info.delay_seconds = 0
        e.song_info_on = True
        await e.start()
        await e.handle("Player.OnPlay", {})
        await e.handle("Player.OnAVStart", {})
        await asyncio.sleep(0.05)
        vid = kodi.playlist[kodi.position]["musicvideoid"]
        assert kodi.captions == [("Artist", f"Song {vid}", 1990, 5, None)]
        await e.set_song_info(False)
        await kodi.goto("next")
        await e.handle("Player.OnPlay", {})
        await e.handle("Player.OnAVStart", {})
        await asyncio.sleep(0.05)
        assert len(kodi.captions) == 1
    asyncio.run(run())
