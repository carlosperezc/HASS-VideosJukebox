"""Kodi going away: the jukebox must stay up, go unavailable, and recover by itself."""

import asyncio
import json

import pytest

from mvjukebox.ha_mqtt import HAMqtt
from mvjukebox.kodi import KodiError
from mvjukebox.matcher import Video
from tests.test_engine import advance, make_engine


class DeadKodi:
    host = "dead"

    async def music_videos(self):
        raise KodiError("unreachable")


class LiveKodi:
    host = "live"

    async def music_videos(self):
        return [Video(1, "Song", ("Artist",), 1990, "smb://x/1.mkv")]


def test_kodi_stops_mid_playback(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, bumpers=True)
        published = []

        async def pub():
            published.append((e.state, e.kodi_connected))
        e._publish_cb = pub
        await e.start()
        await e.handle("Player.OnPlay", {})
        await advance(e, kodi)
        await advance(e, kodi)            # now on a bumper slice
        e._start_clip_timer(30)
        assert e.state == "playing" and e.active

        await e.on_kodi_connection(False)  # Kodi quit / Xbox switched off
        assert (e.state, e.active, e.kodi_connected) == ("unavailable", False, False)
        assert e._clip_task is None and e.now_playing == {}
        n = len(published)
        await e.on_kodi_connection(False)  # every failed reconnect: no extra noise
        assert len(published) == n

        calls_before = list(kodi.playlist)
        await e.start()                    # Play while Kodi is down: refused, nothing sent
        assert kodi.playlist == calls_before and not e.active

        kodi.position = -1                 # Kodi restarted: nothing playing
        await e.on_kodi_connection(True)
        assert (e.state, e.kodi_connected) == ("idle", True)
        await e.start()                    # and Play works again
        assert e.active and kodi.position == 0
    asyncio.run(run())


def test_availability_follows_kodi(tmp_path):
    e, _ = make_engine(tmp_path)
    ha = HAMqtt(e.s, e)
    assert ha.availability == "online"
    e.kodi_connected = False
    assert ha.availability == "offline"


def test_library_fallbacks(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path)
        e.kodi, e.library_kodi = DeadKodi(), LiveKodi()
        vids = await e._load_videos()              # library Kodi up, Xbox down
        assert [v.musicvideoid for v in vids] == [1]
        assert json.loads((tmp_path / "library.json").read_text())[0]["id"] == 1

        e.library_kodi = DeadKodi()                # both down: saved copy
        vids = await e._load_videos()
        assert vids[0].title == "Song" and vids[0].artists == ("Artist",)

        (tmp_path / "library.json").unlink()       # both down, no copy: clear error
        with pytest.raises(KodiError):
            await e._load_videos()
    asyncio.run(run())
