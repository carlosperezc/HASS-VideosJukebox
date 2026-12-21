"""Pi screen player: path mapping, ffmpeg command, registration, and the engine driving a PiClient
against a fake agent."""

import asyncio
import json
import time

from mvjukebox.config import PiSettings
from mvjukebox.matcher import Video
from mvjukebox.pi import PiClient
from mvjukebox.players import Player, Players
from mvjukebox.transcode import Transcoder, ffmpeg_args, map_path

from tests.test_engine import make_engine

PATHS = {"smb://nas/MusicVideos/": "/musicvideos/", "smb://nas/MusicVideos/MTV Bumpers/": "/bumpers/"}


def test_map_path():
    assert map_path("smb://nas/MusicVideos/a/b c.mkv", PATHS) == "/musicvideos/a/b c.mkv"
    assert map_path("smb://nas/MusicVideos/MTV Bumpers/x.mp4", PATHS) == "/bumpers/x.mp4"   # longest prefix
    assert map_path("smb://nas/MusicVideos/a%20b/c.mkv", PATHS) == "/musicvideos/a b/c.mkv"
    assert map_path("nfs://other/x.mkv", PATHS) is None
    assert map_path("stack://smb://nas/MusicVideos/a.mkv , smb://nas/MusicVideos/b.mkv", PATHS) is None
    assert map_path("", PATHS) is None


def test_ffmpeg_args():
    s = PiSettings()
    x = ffmpeg_args(s, "/v/a.mkv", 12.5)
    assert x.index("-ss") < x.index("-i") and x[x.index("-ss") + 1] == "12.500"
    assert "libx264" in x and "h264_vaapi" not in x
    assert x[x.index("-f", x.index("-i")) + 1] == "mpegts" and x[-1] == "pipe:1"
    assert any("force_original_aspect_ratio=decrease" in a and "w=854:h=480" in a for a in x)
    v = ffmpeg_args(s, "/v/a.mkv", 0, vaapi=True)
    assert "-ss" not in v and "h264_vaapi" in v and v[v.index("-vaapi_device") + 1] == s.vaapi_device
    assert any(a.endswith("hwupload") for a in v)


def test_transcoder_tokens(tmp_path):
    s = PiSettings(stream_url="http://jukebox:8199")
    tc = Transcoder(s, ttl=60)
    tok = tc.new("/v/a.mkv", 3)
    assert tc.url(tok) == f"http://jukebox:8199/stream/{tok}.ts"
    assert tc.jobs[tok].start == 3
    tc.jobs[tok].created -= 120
    tc.new("/v/b.mkv")                       # old tokens expire
    assert tok not in tc.jobs

    async def run():
        assert await tc.stream("nope.ts") is None
        t2 = tc.new(str(tmp_path / "missing.mkv"))
        assert await tc.stream(t2 + ".ts") is None      # file not mounted
    asyncio.run(run())


def test_register_pi(tmp_path):
    ps = Players(Player("10.0.0.1", "Kodi"), tmp_path / "players.json")
    assert ps.register("10.0.0.9", "Bar screen", 8090, kind="pi")
    assert ps.get("10.0.0.9").kind == "pi"
    assert not ps.register("10.0.0.9", "Bar screen", 8090, kind="pi")
    ps.register("10.0.0.1", "Kodi", kind="pi")               # the configured Kodi stays a Kodi
    assert ps.get("10.0.0.1").kind == "kodi"
    again = Players(Player("10.0.0.1", "Kodi"), tmp_path / "players.json")
    assert again.get("10.0.0.9").kind == "pi"


class FakeAgent:
    """Records what the client asks the Pi agent to do."""

    def __init__(self, client: PiClient):
        self.c = client
        self.sent: list[tuple[str, dict]] = []
        self.position = 0.0

        async def post(path, body=None, timeout=10):
            self.sent.append((path, body or {}))
            return {"ok": True}
        client._post = post

        class Resp:
            def __init__(r, d):
                r._d = d
                r.status_code = 200

            def json(r):
                return r._d

        async def get(path, timeout=None):
            return Resp({"state": "playing", "id": client.load_id, "position": self.position})
        client._http.get = get

    def plays(self):
        return [b for p, b in self.sent if p == "/play"]

    async def event(self, ev, **kw):
        await self.c._on_agent({"event": ev, "id": self.c.load_id, **kw})
        await settle(self.c)


async def settle(c: PiClient):
    for _ in range(20):
        await asyncio.sleep(0)
        if c._tasks:
            await asyncio.gather(*list(c._tasks))


def make_pi(tmp_path, bumpers=False):
    e, _ = make_engine(tmp_path, n_videos=6, bumpers=bumpers)
    for i in e.videos:
        e.videos[i] = Video(i, f"Song {i}", ("Artist",), 1990, f"smb://nas/MusicVideos/v{i}.mkv")
    e.bumper_files = ["smb://nas/MusicVideos/MTV Bumpers/1.mp4"]
    tc = Transcoder(PiSettings(stream_url="http://jb:8199"))

    async def duration(path):
        return 200.0 if "Bumpers" in path or "bumpers" in path else 180.0
    tc.duration = duration
    pi = PiClient("10.0.0.9", 8090, e.resolve, tc, PATHS)
    pi._handler = e.handle
    e.kodi = pi
    return e, pi, FakeAgent(pi)


def test_engine_on_pi(tmp_path):
    async def run():
        e, pi, agent = make_pi(tmp_path)
        await e.start()
        await settle(pi)
        assert e.state == "playing" and e.active
        assert len(pi.items) == 4 and pi.pos == 0
        first = agent.plays()[-1]
        assert first["url"].startswith("http://jb:8199/stream/") and first["url"].endswith(".ts")
        assert first["meta"]["title"].startswith("Song") and first["meta"]["duration"] == 180.0
        assert len(first["meta"]["up_next"]) == 3
        assert pi.tc.jobs[first["url"].rsplit("/", 1)[1][:-3]].src.startswith("/musicvideos/v")

        # the agent reports the first frame: song caption gets scheduled on Kodi's OnAVStart
        await agent.event("started")
        assert e._caption_task is not None
        e._caption_task.cancel()

        # end of file: the client moves on by itself, the engine tops the window up
        played = [e.now_playing["musicvideoid"]]
        for _ in range(8):
            await agent.event("eof")
            played.append(e.now_playing["musicvideoid"])
            assert len(pi.items) - 1 - pi.pos == e.s.lookahead
            assert pi.pos <= e.s.history
        assert sorted(played[:6]) == [1, 2, 3, 4, 5, 6]

        # pause / resume round trip through the agent's events
        await e.pause()
        assert agent.sent[-1] == ("/pause", {"pause": True})
        await agent.event("paused")
        assert e.state == "paused"
        await e.pause()
        assert agent.sent[-1] == ("/pause", {"pause": False})
        await agent.event("resumed")
        assert e.state == "playing"

        # next / previous / stop
        before = e.now_playing["musicvideoid"]
        await e.next()
        await settle(pi)
        assert e.now_playing["musicvideoid"] != before
        await e.previous()
        await settle(pi)
        assert e.now_playing["musicvideoid"] == before
        await e.stop()
        assert agent.sent[-1][0] == "/stop"
        await asyncio.sleep(3.2)                   # the engine's "really stopped?" check
        await settle(pi)
        assert e.state == "idle" and not e.active
    asyncio.run(run())


def test_bumper_slice_on_pi(tmp_path):
    async def run():
        e, pi, agent = make_pi(tmp_path, bumpers=True)
        e.s.bumpers.every_min = e.s.bumpers.every_max = 1
        await e.start()
        await settle(pi)
        await agent.event("started")
        e._caption_task and e._caption_task.cancel()
        await agent.event("eof")                   # -> bumper (200 s file: a slice of it plays)
        assert e.now_playing["kind"] == "bumper"
        n = len(agent.plays())
        await agent.event("started")
        plays = agent.plays()
        assert len(plays) == n + 1 and plays[-1]["seek"] is True     # same item, new start
        assert 0 < plays[-1]["meta"]["start"] <= 200
        assert e._clip_task is not None                              # timer moves on after the slice
        e._cancel_clip()
        # the seek's own "started" must not start another slice
        await agent.event("started")
        assert len(agent.plays()) == n + 1
    asyncio.run(run())


def test_unmapped_items_are_refused(tmp_path):
    async def run():
        e, pi, agent = make_pi(tmp_path)
        e.videos[3] = Video(3, "Song 3", ("Artist",), 1990, "nfs://elsewhere/v3.mkv")
        await e.start(first=3)                    # forced into the first window
        await settle(pi)
        ids = [it["musicvideoid"] for it in pi.items]
        assert 3 not in ids and len(ids) >= 4     # dropped like an item Kodi refuses
        assert e.state == "playing"
        assert 3 not in e.mixes["Mix"].video_ids
        if e._refresh_soon:
            e._refresh_soon.cancel()
    asyncio.run(run())


def test_register_through_engine(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path)
        e.make_kodi = lambda p: None
        e.players = Players(Player("", "Kodi"))
        ans = await e.on_register("10.0.0.9", {"name": "Bar screen", "port": 8090, "type": "pi"})
        assert ans["ok"] and e.players.get("10.0.0.9").kind == "pi"
    asyncio.run(run())


def test_ffmpeg_pads_every_video_to_one_size():
    from mvjukebox.config import PiSettings
    s = PiSettings()
    vf = ffmpeg_args(s, "/v/a.mkv")[ffmpeg_args(s, "/v/a.mkv").index("-vf") + 1]
    assert "pad=854:480:(ow-iw)/2:(oh-ih)/2:black" in vf
    s.fit = "stretch"
    vf = ffmpeg_args(s, "/v/a.mkv")[ffmpeg_args(s, "/v/a.mkv").index("-vf") + 1]
    assert vf.startswith("scale=w=854:h=480,setsar=1") and "pad=" not in vf
    s.fit = "keep"
    vf = ffmpeg_args(s, "/v/a.mkv")[ffmpeg_args(s, "/v/a.mkv").index("-vf") + 1]
    assert "pad=" not in vf and "decrease" in vf
