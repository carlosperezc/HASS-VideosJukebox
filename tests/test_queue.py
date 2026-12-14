import asyncio

from mvjukebox.ha_mqtt import UP_NEXT_PLACEHOLDER, HAMqtt
from tests.test_engine import make_engine


def playing(kodi):
    return kodi.playlist[kodi.position].get("musicvideoid")


def test_upcoming_matches_play_order(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10)
        await e.start()
        await e.handle("Player.OnPlay", {})
        up = e.upcoming(25)
        assert len(up) == 9 and playing(kodi) not in up       # everything else in the mix
        for expected in up[:5]:                               # and it really plays in that order
            await kodi.goto("next")
            await e.handle("Player.OnPlay", {})
            assert playing(kodi) == expected
    asyncio.run(run())


def test_jump_far_ahead_then_shuffle_continues(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10)
        await e.start()
        await e.handle("Player.OnPlay", {})
        up = e.upcoming(25)
        target = up[6]                                        # beyond Kodi's playlist: still in the queue
        await e.jump(target)
        await e.handle("Player.OnPlay", {})
        assert playing(kodi) == target
        rest = e.upcoming(25)
        assert target not in rest
        assert rest[:6] == up[:6]                             # what was next is still next
    asyncio.run(run())


def test_jump_within_kodi_playlist(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10)
        await e.start()
        await e.handle("Player.OnPlay", {})
        target = e.upcoming()[2]                              # already queued in Kodi
        await e.jump(target)
        await e.handle("Player.OnPlay", {})
        assert playing(kodi) == target
    asyncio.run(run())


def test_jump_skips_bumper_and_idle_is_ignored(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10, bumpers=True)
        await e.jump(3)                                       # not playing: nothing happens
        assert kodi.playlist == []
        await e.start()
        await e.handle("Player.OnPlay", {})
        e.since_bumper = e.bumper_gap                         # a bumper would be due now
        target = e.upcoming()[-1]
        await e.jump(target)
        await e.handle("Player.OnPlay", {})
        assert playing(kodi) == target                        # the chosen video, not a bumper first
    asyncio.run(run())


def test_ha_options(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=4)
        ha = HAMqtt(e.s, e)
        ha._compute_selects()
        assert ha.sel["up_next"].options == [UP_NEXT_PLACEHOLDER]  # idle: nothing to pick
        await e.start()
        await e.handle("Player.OnPlay", {})
        ha._compute_selects()
        labels = ha.sel["up_next"].options
        assert labels[1].startswith("1. Artist – Song ") and len(labels) == 4
        assert ha.sel["up_next"].map[labels[1]] == e.upcoming()[0]
    asyncio.run(run())
