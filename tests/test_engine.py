"""Engine tests against a fake Kodi that behaves like the real video playlist."""

import asyncio
from pathlib import Path

from mvjukebox.config import BumperSettings, MatchSettings, Settings
from mvjukebox.engine import Engine, MixInfo
from mvjukebox.matcher import Video


class FakeKodi:
    host = "fake"

    def __init__(self):
        self.playlist: list[dict] = []
        self.position = -1
        self.speed = 0
        self.calls: list[str] = []

    async def active_video_player(self):
        return 1 if self.position >= 0 else None

    async def stop(self):
        self.position = -1

    async def playlist_clear(self):
        self.playlist = []

    async def playlist_add(self, items):
        self.playlist += items

    async def playlist_remove(self, pos):
        assert pos != self.position, "Kodi cannot remove the playing item"
        del self.playlist[pos]
        if pos < self.position:
            self.position -= 1

    async def playlist_items(self):
        return self.playlist

    async def open_playlist(self, pos=0):
        self.position, self.speed = pos, 1

    async def player_props(self, playerid=1):
        return {"playlistid": 1, "position": self.position, "speed": self.speed,
                "totaltime": {"hours": 0, "minutes": 0, "seconds": 30}}

    async def goto(self, to):
        if isinstance(to, int):
            self.position = to
        else:
            self.position += 1 if to == "next" else -1

    async def notify(self, *a, **k):
        pass

    async def artwork(self, kind, item_id):
        return f"{kind}:{item_id}".encode()

    async def play_pause(self, play="toggle"):
        self.speed = 1 if play is True else 0


def make_engine(tmp_path: Path, n_videos=10, bumpers=False):
    s = Settings(ma_url="", ma_token="", kodi_host="", kodi_name="Kodi", kodi_port=0, kodi_ws_port=0, kodi_user="", kodi_pass="",
                 kodi_library_host="", kodi_library_port=0, mqtt_host="", mqtt_port=0, mqtt_user="", mqtt_pass="", mqtt_prefix="t", discovery_prefix="h",
                 device_name="d", data_dir=tmp_path, lookahead=3, history=2, no_repeat_last=3,
                 bumpers=BumperSettings(every_min=2, every_max=2), match=MatchSettings())
    kodi = FakeKodi()

    async def nop():
        pass

    e = Engine(s, kodi, None, nop)
    e.videos = {i: Video(i, f"Song {i}", ("Artist",), 1990, "") for i in range(1, n_videos + 1)}
    e.mixes = {"Mix": MixInfo("Mix", ["p"], list(e.videos), n_videos)}
    e.selected_mix = "Mix"
    e.bumpers_on = bumpers
    e.bumper_files = ["smb://nas/b/1.mp4", "smb://nas/b/2.mp4"]
    e.kodi_connected = True
    return e, kodi


async def advance(e, kodi):
    await kodi.goto("next")
    await e.handle("Player.OnPlay", {})


def test_window_and_loop(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=5)
        await e.start()
        await e.handle("Player.OnPlay", {})
        assert len(kodi.playlist) == 4 and kodi.position == 0
        played = []
        for _ in range(12):  # more than the mix size: it must loop
            played.append(kodi.playlist[kodi.position]["musicvideoid"])
            await advance(e, kodi)
            # window: never more than `history` items behind, always `lookahead` ahead
            assert kodi.position <= e.s.history
            assert len(kodi.playlist) - 1 - kodi.position == e.s.lookahead
            assert len(kodi.playlist) == len(e.window)
        assert sorted(played[:5]) == [1, 2, 3, 4, 5]     # each video once per round
        assert e.state == "playing" and e.now_playing["title"].startswith("Song")
    asyncio.run(run())


def test_bumpers_and_toggle(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path, n_videos=10, bumpers=True)
        await e.start()
        await e.handle("Player.OnPlay", {})
        kinds = []
        for _ in range(9):
            kinds.append("b" if "file" in kodi.playlist[kodi.position] else "v")
            await advance(e, kodi)
        assert "".join(kinds) == "vvbvvbvvb"   # every_min = every_max = 2
        await e.set_bumpers(False)
        assert all("file" not in i for i in kodi.playlist[kodi.position + 1:])
        for _ in range(6):
            await advance(e, kodi)
            assert "file" not in kodi.playlist[kodi.position]
        # previous goes back within the window
        before = kodi.playlist[kodi.position]
        await e.previous()
        await e.handle("Player.OnPlay", {})
        assert kodi.playlist[kodi.position + 1] == before
    asyncio.run(run())


def test_external_playback_releases(tmp_path):
    async def run():
        e, kodi = make_engine(tmp_path)
        await e.start()
        await e.handle("Player.OnPlay", {})
        kodi.player_props_orig = kodi.player_props

        async def other(playerid=1):
            return {"playlistid": -1, "position": -1, "speed": 1}
        kodi.player_props = other
        await e.handle("Player.OnPlay", {})
        assert not e.active and e.state == "idle"
    asyncio.run(run())


def test_unknown_video_is_skipped(tmp_path):
    """A video re-filed in Kodi gets a new id: Kodi refuses the old one, the jukebox skips it."""
    async def run():
        from mvjukebox.kodi import KodiError
        e, kodi = make_engine(tmp_path, n_videos=6)
        e.mixes["Mix"].video_ids = [1, 2, 3, 4, 5, 6]
        orig = kodi.playlist_add

        async def picky_add(items):
            if any(i.get("musicvideoid") == 3 for i in items):
                raise KodiError("Playlist.Add: Invalid params.")
            await orig(items)
        kodi.playlist_add = picky_add
        e._refresh_later = lambda delay=120: asyncio.sleep(0)
        await e.start()
        await e.handle("Player.OnPlay", {})
        for _ in range(10):
            assert len(kodi.playlist) == len(e.window)          # never out of step with Kodi
            assert all(i["musicvideoid"] != 3 for i in kodi.playlist)
            await kodi.goto("next")
            await e.handle("Player.OnPlay", {})
            assert len(kodi.playlist) - 1 - kodi.position == e.s.lookahead
        assert 3 not in e.mixes["Mix"].video_ids and 3 not in e.videos
    asyncio.run(run())
