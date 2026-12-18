"""The Pi agent with a fake mpv, driven over real HTTP/websocket by the jukebox's PiClient.

Run from the repository root:  .venv/Scripts/python -m pytest pi-player/tests
"""

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "pi-player"), str(ROOT / "src"), str(ROOT)]

from aiohttp import web  # noqa: E402

from mvjukebox.config import PiSettings  # noqa: E402
from mvjukebox.matcher import Video  # noqa: E402
from mvjukebox.pi import PiClient  # noqa: E402
from mvjukebox.transcode import Transcoder  # noqa: E402
from mvpi import ha  # noqa: E402
from mvpi.agent import Agent, Config  # noqa: E402
from tests.test_engine import make_engine  # noqa: E402


class FakeMpv:
    def __init__(self):
        self.on_event = None
        self.ready = asyncio.Event()
        self.ready.set()
        self.cmds: list[tuple] = []
        self.props: dict = {"time-pos": 0.0}
        self.entry = 0

    async def command(self, *args, timeout=5):
        self.cmds.append(args)
        if args[0] == "loadfile":
            self.entry += 1
            return {"playlist_entry_id": self.entry}
        return None

    async def get(self, prop, default=None):
        return self.props.get(prop, default)

    async def set(self, prop, value):
        self.cmds.append(("set", prop, value))
        self.props[prop] = value
        if prop == "pause" and self.on_event:
            await self.on_event({"event": "property-change", "name": "pause", "data": value})

    async def emit(self, **msg):
        await self.on_event(msg)

    def last(self, name):
        return [c for c in self.cmds if c[0] == name]


def test_config_sections(tmp_path):
    f = tmp_path / "c.yaml"
    f.write_text("name: Bar\nscreen: {width: 1280, video_width: 600}\n"
                 "home_assistant: {url: http://ha:8123, music_player: media_player.bar, poll_s: 3}\n"
                 "pc: {name: PC1, prefix: sensor.pc1_, disks: [c]}\n", encoding="utf-8")
    c = Config.load(str(f))
    assert (c.name, c.width, c.video_width, c.height) == ("Bar", 1280, 600, 462)
    assert (c.ha_url, c.music_player, c.ha_poll_s) == ("http://ha:8123", "media_player.bar", 3)
    assert (c.pc_name, c.pc_prefix, c.pc_disks) == ("PC1", "sensor.pc1_", ["c"])


def test_ha_parsing():
    st = {"sensor.h_cpu": {"state": "12.5", "attributes": {"cores": [1, 2]}},
          "sensor.h_ram": {"state": "40", "attributes": {"used_gb": 8, "total_gb": 16}},
          "sensor.h_net_down": {"state": "100"}, "sensor.h_net_up": {"state": "5"},
          "sensor.h_top_cpu": {"state": "x", "attributes": {"processes": [{"name": "x", "cpu": 1}]}},
          "sensor.h_disk_c": {"state": "70", "attributes": {"mount": "C:", "label": "WIN", "free_gb": 10}}}
    pc = ha.pc_from_states(st, "sensor.h_", ["c", "d"])
    assert pc["cpu"] == 12.5 and pc["ram_used"] == 8 and pc["disks"] == [
        {"mount": "C:", "label": "WIN", "used": 70.0, "free": 10, "total": None}]
    assert ha.pc_from_states({"sensor.h_cpu": {"state": "unavailable"}}, "sensor.h_", []) is None
    m = ha.music_from_state({"state": "paused", "attributes": {"media_title": "T", "media_position": 30,
                                                               "media_duration": 100}})
    assert m["title"] == "T" and m["position"] == 30
    assert ha.music_from_state({"state": "idle"}) is None
    assert ha.weather_text({"state": "partlycloudy", "attributes": {"temperature": -3.6}}) == "-4 °C, partly cloudy"


async def start_agent(port: int, tmp_path):
    mpv = FakeMpv()
    cfg = Config(port=port, shm_dir=str(tmp_path), jukebox_url="http://127.0.0.1:1")
    agent = Agent(cfg, mpv=mpv)
    runner = web.AppRunner(agent.app())
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    return agent, mpv, runner


async def until(cond, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


def test_jukebox_drives_agent(tmp_path):
    """Engine -> PiClient -> HTTP/websocket -> Agent -> (fake) mpv, and back."""
    async def run():
        port = 18090
        agent, mpv, runner = await start_agent(port, tmp_path)
        e, _ = make_engine(tmp_path, n_videos=5)
        for i in e.videos:
            e.videos[i] = Video(i, f"Song {i}", ("Artist",), 1990, f"smb://nas/MusicVideos/v{i}.mkv")
        tc = Transcoder(PiSettings(stream_url="http://jb:8199"))

        async def duration(path):
            return 100.0
        tc.duration = duration
        pi = PiClient("127.0.0.1", port, e.resolve, tc, {"smb://nas/MusicVideos/": "/mv/"})
        e.kodi = pi
        e.kodi_connected = False
        listen = asyncio.create_task(pi.listen(e.handle, e.on_kodi_connection))
        await until(lambda: e.kodi_connected and agent.clients)

        await e.start()
        await until(lambda: e.state == "playing")
        load = mpv.last("loadfile")[-1]
        assert load[1].startswith("http://jb:8199/stream/") and load[2] == "replace"
        assert agent.mode == "video" and ("set", "video-margin-ratio-right", 0.5729) in mpv.cmds
        assert agent.current["meta"]["title"] == e.now_playing["title"]
        assert any(c[0] == "overlay-add" and c[1] == 0 and c[2] == 820 for c in mpv.cmds)   # panel beside the video

        # first frame -> OnAVStart -> caption on the Pi
        await mpv.emit(event="playback-restart")
        await until(lambda: e._caption_task is not None)
        await e._caption_task
        await until(lambda: any(c[0] == "overlay-add" and c[1] == 1 for c in mpv.cmds))

        # pause from HA -> agent -> mpv -> "paused" event -> engine state
        await e.pause()
        await until(lambda: e.state == "paused")
        assert mpv.props["pause"] is True
        await e.pause()
        await until(lambda: e.state == "playing")

        # end of file -> next item loads by itself
        first = e.now_playing["musicvideoid"]
        await mpv.emit(event="end-file", reason="eof", playlist_entry_id=mpv.entry)
        await until(lambda: e.now_playing.get("musicvideoid") != first)
        assert len(mpv.last("loadfile")) == 2

        # the "stop" end-file of a replaced stream is ignored
        n = len(mpv.last("loadfile"))
        await mpv.emit(event="end-file", reason="stop", playlist_entry_id=mpv.entry - 1)
        await asyncio.sleep(0.2)
        assert len(mpv.last("loadfile")) == n and e.state == "playing"

        # position for the bumper/progress logic comes from mpv's time-pos
        mpv.props["time-pos"] = 42.0
        props = await pi.player_props()
        assert props["time"]["seconds"] == 42 and props["totaltime"]["minutes"] == 1

        await e.stop()
        await until(lambda: mpv.last("stop"))
        await until(lambda: e.state == "idle", timeout=6)
        assert agent.current is None

        listen.cancel()
        await pi.aclose()
        await runner.cleanup()
    asyncio.run(run())


def test_music_and_video_share_audio(tmp_path):
    async def run():
        agent, mpv, runner = await start_agent(18091, tmp_path)
        calls = []

        class FakeHA:
            async def call(self, domain, service, data):
                calls.append((domain, service, data["entity_id"]))
                return True
        agent.ha = FakeHA()
        agent.cfg.music_player = "media_player.bar"
        agent.music = {"state": "playing", "title": "Song"}
        await agent.play({"id": 1, "url": "http://x/a.ts", "meta": {}})
        assert calls == [("media_player", "media_pause", "media_player.bar")]      # music paused for the video
        await agent.play({"id": 1, "url": "http://x/a.ts", "meta": {}, "seek": True})
        assert len(calls) == 1                                                       # a seek does not
        await runner.cleanup()
    asyncio.run(run())


def test_rotation_maps_the_landscape_layout_onto_a_portrait_screen():
    from PIL import Image
    from mvpi.agent import margin_side, rotate_box
    W, H = 1920, 480
    img = Image.new("RGB", (100, 40), "red")
    img.putpixel((0, 0), (0, 255, 0))                     # top-left marker
    # 90 clockwise: the layout's top-left goes to the screen's top-right
    out, x, y = rotate_box(img, 0, 0, W, H, 90)
    assert out.size == (40, 100) and (x, y) == (H - 40, 0)
    assert out.getpixel((39, 0)) == (0, 255, 0)
    # a box on the right of the layout ends at the bottom of the screen
    out, x, y = rotate_box(img, W - 100, H - 40, W, H, 90)
    assert (x, y) == (0, W - 100) and y + out.height == W
    out, x, y = rotate_box(img, 0, 0, W, H, 270)
    assert (x, y) == (0, W - 100) and out.getpixel((0, 99)) == (0, 255, 0)
    out, x, y = rotate_box(img, 0, 0, W, H, 180)
    assert (x, y) == (W - 100, H - 40)
    assert rotate_box(img, 5, 6, W, H, 0)[1:] == (5, 6)
    assert [margin_side(r) for r in (0, 90, 180, 270)] == ["right", "bottom", "left", "top"]


def test_mpv_is_killed_when_it_grows_too_big(monkeypatch):
    import asyncio
    import sys
    from mvpi import mpv as mpvmod

    async def go():
        m = mpvmod.Mpv([], "unused", max_rss_mb=100)
        m.proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(30)")
        sizes = iter([50, 80, 150])
        monkeypatch.setattr(mpvmod, "rss_mb", lambda pid: next(sizes, 150))
        await asyncio.wait_for(m._wait_or_too_big(), 15)
        return m.proc.returncode
    assert asyncio.run(go()) is not None


def test_rss_mb_unknown_pid():
    from mvpi.mpv import rss_mb
    assert rss_mb(999999999) == 0


def test_video_stretch_uses_the_aspect_override_not_keepaspect(tmp_path):
    async def go(stretch):
        mpv = FakeMpv()
        cfg = Config(shm_dir=str(tmp_path), width=1920, height=480, video_width=960, rotate=270,
                     video_stretch=stretch)
        agent = Agent(cfg, mpv=mpv)
        await agent.set_mode("video", force=True)
        return mpv.props
    props = asyncio.run(go(True))
    assert props["video-aspect-override"] == "2.0000" and "keepaspect" not in props
    assert props["video-rotate"] == 270 and props["video-margin-ratio-top"] == 0.5
    assert asyncio.run(go(False))["video-aspect-override"] == "-1"


def test_pc_sensors_named_after_their_display_names_are_found():
    """Home Assistant names PC Monitor's entities after the sensor names: download, top_process_cpu,
    disk_c_windows_used."""
    all_ids = ["sensor.h_cpu", "sensor.h_disk_c_windows_used", "sensor.h_disk_c_windows_free",
               "sensor.h_disk_d_used", "light.x"]
    ids = ha.pc_disk_ids(all_ids, "sensor.h_", ["c", "d", "z"])
    assert ids == {"c": "sensor.h_disk_c_windows_used", "d": "sensor.h_disk_d_used"}
    assert "sensor.h_disk_c_windows_used" in ha.pc_entities("sensor.h_", ["c"], ids)
    st = {"sensor.h_cpu": {"state": "12", "attributes": {"cores": [1, 2]}},
          "sensor.h_download": {"state": "541"}, "sensor.h_upload": {"state": "20"},
          "sensor.h_top_process_cpu": {"state": "a", "attributes": {"processes": [{"name": "a"}]}},
          "sensor.h_disk_c_windows_used": {"state": "69.5", "attributes": {"mount": "C:", "label": "WINDOWS",
                                                                              "free_gb": 283.5}}}
    pc = ha.pc_from_states(st, "sensor.h_", ["c"], ids)
    assert pc["down"] == 541 and pc["up"] == 20 and pc["top_cpu"][0]["name"] == "a"
    assert pc["disks"] == [{"mount": "C:", "label": "WINDOWS", "used": 69.5, "free": 283.5, "total": None}]


def test_gadget_idle_layout_draws_with_and_without_data():
    from datetime import datetime
    from mvpi.panel import Fonts, PanelData, render
    sun = {"state": "above_horizon", "attributes": {"next_rising": "2026-12-18T12:27:19+00:00",
                                                     "next_setting": "2026-12-18T21:15:46+00:00"}}
    wx = ha.weather_info({"state": "rainy", "attributes": {"temperature": 3, "friendly_name": "Laval",
                                                          "wind_bearing": 200, "humidity": 80}},
                         sun, {"temperature": 5, "templow": -1, "precipitation_probability": 70})
    assert wx["hi"] == 5 and wx["lo"] == -1 and wx["precip"] == 70 and wx["sunrise"] and not wx["night"]
    assert ha.weather_info({"state": "unavailable"}) is None
    pc = {"cpu": 12, "ram": 40, "ram_used": 25.6, "ram_total": 64, "down": 900, "up": 20,
          "disks": [{"mount": "C:", "label": "WINDOWS", "used": 70, "free": 280}]}
    for data in (PanelData(now=datetime(2026, 12, 17, 20, 41), pc=pc, wx=wx, net=[(1, 2), (500, 30), (None, None)]),
                 PanelData(now=datetime(2026, 12, 17, 20, 41), pc=dict(pc, cores=[5, 90], top_ram=[{"name": "a", "mem_mb": 2048}],
                                                                         boot="2026-12-17T11:57:01+00:00"),
                           cpu_hist=[(10, (5, 15)), (None, ()), (50, (40, 60))], page=1),
                 PanelData(now=datetime(2026, 2, 1, 0, 0))):
        img = render("idle", data, Fonts(), (1920, 480), "HACKINTOSH")
        assert img.size == (1920, 480)
