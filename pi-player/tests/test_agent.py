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


def test_frame_is_turned_back_upright():
    import io
    from PIL import Image
    from mvpi.agent import upright_jpeg

    def jpeg(w, h):
        im = Image.new("RGB", (w, h), "black")
        im.paste((255, 0, 0), (0, 0, w // 4, h // 4))        # a red corner: top left when upright
        b = io.BytesIO(); im.save(b, "JPEG"); return b.getvalue()
    sideways = Image.open(io.BytesIO(jpeg(960, 480))).rotate(-270, expand=True)   # as mpv saves it (270 cw)
    b = io.BytesIO(); sideways.save(b, "JPEG")
    out = Image.open(io.BytesIO(upright_jpeg(b.getvalue(), 270, 960, 480)))
    assert out.size == (960, 480) and out.getpixel((10, 10))[0] > 200        # upright, red top left
    flat = jpeg(960, 480)
    assert upright_jpeg(flat, 270, 960, 480) == flat                          # already upright: untouched
    assert upright_jpeg(flat, 0, 960, 480) == flat


def test_volume_is_kept_across_mpv_restarts(tmp_path):
    async def run():
        vf = tmp_path / "state" / "volume"
        mpv = FakeMpv()
        agent = Agent(Config(shm_dir=str(tmp_path), volume_file=str(vf), start_volume=50), mpv=mpv)
        mpv.on_event = agent.on_mpv
        assert agent.saved_volume() == 50                    # nothing kept yet: the default
        await mpv.emit(event="mpv-started")
        assert ("set", "volume", 50) in mpv.cmds
        await agent.set_volume(37)                           # the deck's dial or Home Assistant
        assert vf.read_text().strip() == "37"
        mpv.cmds.clear()
        await mpv.emit(event="mpv-started")                  # a planned restart: back to 37, not 100
        assert ("set", "volume", 37) in mpv.cmds
        await agent.set_volume(150)
        assert agent.saved_volume() == 100                   # kept within 0-100
        vf.write_text("junk")
        assert agent.saved_volume() == 50
        off = Agent(Config(shm_dir=str(tmp_path), volume_file="", start_volume=40), mpv=FakeMpv())
        await off.set_volume(80)
        assert off.saved_volume() == 40                      # not kept: always the default
    asyncio.run(run())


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


def test_server_page_like_the_pcs(tmp_path):
    """Each host under `servers:` gets its own idle page after the PC's, while its sensors come."""
    from mvpi.panel import SERVER_PAGE, Fonts, PanelData, render
    cfg = tmp_path / "config.yaml"
    cfg.write_text("servers:\n  - {name: srv, prefix: sensor.srv_, disks: [root, mnt_data]}\n", encoding="utf-8")
    c = Config.load(str(cfg))
    c.shm_dir, c.idle_page_s, c.pc_disks, c.printer_prefix = str(tmp_path), 1, [], ""
    agent = Agent(c, mpv=FakeMpv())
    states = {"sensor.srv_cpu": {"state": "12", "attributes": {"cores": [10, 14, 11, 13]}},
              "sensor.srv_ram": {"state": "72", "attributes": {"used_gb": 10.7, "total_gb": 15.5}},
              "sensor.srv_download": {"state": "244"}, "sensor.srv_upload": {"state": "113"},
              "sensor.srv_cpu_temperature": {"state": "42.0"},
              "sensor.srv_load": {"state": "0.71", "attributes": {"load_5": 1.66, "load_15": 2.8}},
              "sensor.srv_disk_used": {"state": "16.2", "attributes": {"mount": "/", "free_gb": 754.7, "total_gb": 940.9}},
              "sensor.srv_disk_mnt_data_used": {"state": "30", "attributes": {"mount": "/mnt/data"}}}

    class FakeHa:
        async def entity_ids(self):
            return list(states)

        async def states(self, ids):
            return {i: states.get(i) for i in ids}
    agent.ha = FakeHa()
    asyncio.run(agent.poll_ha())
    pc = agent.servers[0]["pc"]
    assert agent.pc is None and pc["temp"] == 42 and pc["load"] == [0.71, 1.66, 2.8] and pc["down"] == 244
    assert [d["mount"] for d in pc["disks"]] == ["/", "/mnt/data"] and pc["disks"][0]["used"] == 16.2
    import mvpi.agent as am
    real = am.time.monotonic
    base = real()
    try:
        seen = set()
        for i in range(4):
            am.time.monotonic = lambda i=i: base + i
            seen.add(agent.idle_page())
    finally:
        am.time.monotonic = real
    assert seen == {0, SERVER_PAGE}
    data = asyncio.run(agent.panel_data())
    data.page = SERVER_PAGE
    page = render("idle", data, Fonts(), (1920, 480))
    assert page.size == (1920, 480) and page.tobytes() != render("idle", PanelData(now=data.now), Fonts(), (1920, 480)).tobytes()
    del states["sensor.srv_cpu"]                       # the host is off: its page goes, no crash if it was showing
    asyncio.run(agent.poll_ha())
    assert agent.servers[0]["pc"] is None and agent.idle_page() == 0
    data = asyncio.run(agent.panel_data())
    data.page = SERVER_PAGE
    render("idle", data, Fonts(), (1920, 480))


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


def test_lcd_notifier_alerts_become_banners():
    """lcd_notifier's alerts (protocol 2 alert_v2, or protocol 1 text) as the bar screen shows them."""
    from mvpi.lcdbus import announcement, parse_alert
    a = parse_alert(b'{"title":"Docker","text":"pihole stopped\\nexit code 137","level":"alarm","duration":20}')
    assert (a.title, a.text, a.level, a.seconds) == ("Docker", "pihole stopped  ·  exit code 137", "alarm", 20)
    a = parse_alert('{"text":"Rain at 15:00\\n{temp} C","duration":0}')     # protocol 1: no title, a variable
    assert (a.title, a.text, a.level, a.seconds) == ("Rain at 15:00", "C", "info", 15)
    assert parse_alert('{"widgets":[{"type":"text"}]}') is None             # nothing a banner can show
    assert parse_alert('{"title":"x","level":"weird","duration":999}').level == "info"
    assert parse_alert("plain words").title == "plain words"
    ann = announcement("bar", "bar", "lcd/bar", 1920, 462)
    assert ann["proto"] == 2 and "alert_v2" in ann["features"] and ann["screen"]["width"] == 1920


def test_banner_takes_the_alert_level_colour(tmp_path):
    from mvpi.panel import ACCENT, RED, Fonts, PanelData, render
    long = "pihole stopped, exit code 137, restarted 3 times in the last hour " * 3
    for level, colour in (("alarm", RED), ("info", ACCENT)):
        img = render("idle", PanelData(toast=("Docker", long, level)), Fonts(), (1920, 462))
        assert img.getpixel((25, 40)) == colour                              # the level stripe
    agent = Agent(Config(shm_dir=str(tmp_path)), mpv=FakeMpv())
    agent.notify("3D print", "45 %", 5000, "ok")
    assert agent.toast == ("3D print", "45 %", "ok", "")


def test_home_lab_page_comes_from_lcd_notifiers_summary(tmp_path):
    from mvpi.panel import RED, Fonts, PanelData, render
    lab = {"systems": [{"name": "HA", "level": "ok", "text": "OK"}, {"name": "Docker", "level": "down", "text": "DOWN"}],
           "problems": ["Docker DOWN"], "backups": [{"text": "NAS ok 12 Dec", "level": "ok"}], "time": 1797570287}
    agent = Agent(Config(shm_dir=str(tmp_path), idle_page_s=1), mpv=FakeMpv())
    assert agent.fresh_homelab() is None and agent.idle_page() == 0
    agent.set_homelab(lab)
    assert agent.fresh_homelab()["problems"] == ["Docker DOWN"]
    import mvpi.agent as am
    real = am.time.monotonic
    try:                                     # pages turn every idle_page_s: clock, then home lab (PC is off)
        base = real()
        seen = []
        for i in range(4):
            am.time.monotonic = lambda i=i: base + i
            seen.append(agent.idle_page())
    finally:
        am.time.monotonic = real
    assert set(seen) == {0, 2}
    img = render("idle", PanelData(page=2, homelab=lab), Fonts(), (1920, 462))
    from mvpi.panel import grid_in
    tx, tw = grid_in(1, 2)                   # the tiles: 5 across the two middle grid columns
    assert img.getpixel((tx + (tw - 4 * 14) // 5 + 14 + 3, 140)) == RED      # Docker's tile stripe


def test_3d_print_replaces_weather_while_printing():
    from mvpi.panel import Fonts, PanelData, render
    st = {f"sensor.p_{k}": {"state": v} for k, v in dict(
        print_status="printing", print_progress="57", time_remaining="4800", time_elapsed="7500",
        print_filename="Benchy.gcode", print_layer="unknown", nozzle_temperature="210").items()}
    pr = ha.printer_from_states(st, "sensor.p_", ["printing", "paused"])
    assert pr["progress"] == 57 and pr["file"] == "Benchy" and pr["layer"] is None and pr["bed"] is None
    st["sensor.p_print_status"] = {"state": "complete"}
    assert ha.printer_from_states(st, "sensor.p_", ["printing"]) is None
    render("idle", PanelData(printer=pr), Fonts(), (1920, 462))


def test_notifications_fill_the_stats_column_while_music_plays(tmp_path):
    """HA's weather / door alerts: the latest weather replaces the previous one in the recent list; with music
    the notification takes the PC column, then the recent list does; the weather icon is animated."""
    from mvpi.lcdbus import parse_alert
    from mvpi.panel import Fonts, PanelData, render
    a = parse_alert('{"title":"Porte ouverte","level":"warn","icon":"door_open","text":"Porte arriere\\n17:08"}')
    assert a.icon == "door_open" and a.text == "Porte arriere  \u00b7  17:08"
    agent = Agent(Config(shm_dir=str(tmp_path)), mpv=FakeMpv())
    agent.notify("Montreal", "-3 C", 10000, "info", "snow")
    agent.notify(a.title, a.text, 8000, a.level, a.icon)
    agent.notify("Montreal", "-4 C", 10000, "info", "cloudy")
    assert [n["title"] for n in agent.notes] == ["Porte ouverte", "Montreal"] and agent.notes[-1]["text"] == "-4 C"
    music = {"title": "Pride", "artist": "U2", "state": "playing", "position": 10, "duration": 200}
    img = render("music", PanelData(music=music, toast=agent.toast), Fonts(), (1920, 462))
    assert img.info["anim"][0] == "cloudy"
    notes = list(agent.notes)[::-1]
    img = render("music", PanelData(music=music, notes=notes), Fonts(), (1920, 462))
    assert "anim" not in img.info                       # the recent list is still
    img = render("video", PanelData(video={"artist": "x"}, toast=("Porte", "x", "warn", "door_open")), Fonts(), (1100, 462))
    assert img.getpixel((40, 462 - 20)) != img.getpixel((40, 300))   # the card sits in the bottom strip


def test_panel_screenshot(tmp_path):
    from PIL import Image
    agent = Agent(Config(shm_dir=str(tmp_path), width=1920, height=462), mpv=FakeMpv())
    agent.panel_img = (Image.new("RGB", (1100, 462), (1, 2, 3)), 820)

    async def go():
        from aiohttp.test_utils import make_mocked_request
        r = await agent.h_panel(make_mocked_request("GET", "/panel"))
        return Image.open(__import__("io").BytesIO(r.body))
    img = asyncio.run(go())
    assert img.size == (1920, 462) and img.getpixel((900, 10)) == (1, 2, 3)


def test_storage_tiles_and_pages(tmp_path):
    from unittest import mock
    from mvpi.panel import Fonts, PanelData, render
    agent = Agent(Config(shm_dir=str(tmp_path), tile_s=10, idle_page_s=10), mpv=FakeMpv())
    agent.wx = {"cond": "sunny", "temp": 3}
    lab = {"systems": [], "pools": [{"name": "tank", "pct": 74, "free": 7700, "ok": True}],
           "shares": [{"name": "media", "pool": "tank", "used": 12400, "pct": 43}],
           "disks": [{"name": "sda", "temp": 52}],
           "jobs": [{"name": "media", "failed": True, "files": 3, "gb": 1.0, "last": 1797000000}],
           "bkdisks": [{"name": "4tb_a", "used": 100, "free": 21}]}
    agent.set_homelab(lab)
    seen = set()
    for i in range(5):
        with mock.patch("time.monotonic", return_value=agent.homelab["_at"] + i * 10):
            seen.add(agent.music_tile())
    assert seen == {"notes", "weather", "nas", "shares", "backups"}
    for tile in seen:
        img = render("music", PanelData(music={"title": "x"}, wx=agent.wx, homelab=lab, tile=tile), Fonts(), (1920, 462))
        assert ("scene" in img.info) == (tile == "weather")
    for page in (3, 4):
        img = render("idle", PanelData(homelab=lab, page=page), Fonts(), (1920, 462))
        assert img.info["meters"][0] == ("nas_page" if page == 3 else "backups_page")
        assert "meters" not in render("idle", PanelData(homelab=lab, page=page, toast=("a", "b")), Fonts(),
                                      (1920, 462)).info


def test_meters_grow_then_match_the_panel(tmp_path):
    from mvpi import meters
    from mvpi.panel import Fonts, PanelData, render
    lab = {"pools": [{"name": "tank", "pct": 74, "free": 7700, "ok": True}],
           "jobs": [{"name": "media", "files": 3, "gb": 1.0, "last": 1797000000}],
           "bkdisks": [{"name": "4tb_a", "used": 60, "free": 21}]}
    for tile in ("nas", "backups"):
        img = render("music", PanelData(music={"title": "x"}, homelab=lab, tile=tile), Fonts(), (1920, 462))
        name, lst = img.info["meters"]
        bx = meters.box(lst, img.size)
        base = img.crop(bx)
        assert meters.frame(base, lst, bx[:2], meters.DONE_S).tobytes() == base.tobytes()   # ends as drawn
        assert meters.frame(base, lst, bx[:2], 0).tobytes() != base.tobytes()               # starts empty
        assert meters.frame(base, lst, bx[:2], meters.GROW_S + 0.5).tobytes() != base.tobytes()  # shines
    agent = Agent(Config(shm_dir=str(tmp_path)), mpv=FakeMpv())
    first = asyncio.run(agent._meters_for(img, 0))
    assert first is not None and agent._meters
    assert asyncio.run(agent._meters_for(img, 0)) is None and agent._meters      # same tile: carries on
    agent._meters = None
    assert asyncio.run(agent._meters_for(img, 0)) is None and agent._meters is None   # done: stays still


def test_weather_scene_frames(tmp_path):
    from mvpi import scenes
    from mvpi.panel import Fonts, PanelData, render
    img = render("idle", PanelData(wx={"cond": "rainy", "temp": 4}), Fonts(), (1920, 462))
    spec = img.info["scene"]
    frames = scenes.frames(spec)
    assert len(frames) == scenes.FRAMES and frames[0].size == (spec.w, spec.h)
    assert frames[0].tobytes() != frames[5].tobytes()          # it moves
    agent = Agent(Config(shm_dir=str(tmp_path), rotate=90), mpv=FakeMpv())
    key, sd = agent._scene_prepare(spec)
    raw, x, y, w, h = sd["frames"][0]
    assert key == spec.key and (w, h) == (spec.h, spec.w) and len(raw) == w * h * 4
    assert sd["bw"] >= spec.w * scenes.SLIDE and len(sd["strip"]) == sd["bw"] * spec.h * 4
    layer = scenes.frames(spec, only=0, layer=True)[0]
    assert layer.mode == "RGBA" and layer.getpixel((0, 0))[3] == 255     # corner: opaque
    assert layer.getpixel((spec.w // 2, spec.h - 30))[3] < 255           # middle: the photo shows through
    # the photo slides there and back, never out of the strip
    xs = [scenes.slide_x(300, t) for t in range(0, 200, 3)]
    assert min(xs) >= 0 and max(xs) <= 300 and max(xs) > 290 and min(xs) < 10
    assert scenes.slide_x(0, 5) == 0
    # a notification on screen: no animation (it would cover the banner)
    img = render("idle", PanelData(wx={"cond": "rainy", "temp": 4}, toast=("Door", "open")), Fonts(), (1920, 462))
    assert "scene" not in img.info


def test_strip_view_matches_crop():
    """mpv reads the window at offset/stride from the turned strip: it must be the turned crop."""
    from PIL import Image
    from mvpi.agent import rotate_box, strip_view
    from mvpi.panel import bgra
    bw, w, h, ox = 23, 9, 5, 7
    st = Image.new("RGB", (bw, h))
    st.putdata([(i % 251, i // 251, 7) for i in range(bw * h)])
    for rot in (0, 90, 180, 270):
        turned = bgra(rotate_box(st, 0, 0, 1920, 462, rot)[0])
        want = bgra(rotate_box(st.crop((ox, 0, ox + w, h)), 0, 0, 1920, 462, rot)[0])
        off, stride = strip_view(bw, w, h, ox, rot)
        ww, hh = (h, w) if rot in (90, 270) else (w, h)
        got = b"".join(turned[off + r * stride: off + r * stride + ww * 4] for r in range(hh))
        assert got == want, rot


def test_station_clock():
    from datetime import datetime
    from mvpi.gadgets import second_angle, station_clock
    from mvpi.panel import Fonts, PanelData, render
    assert second_angle(datetime(2026, 1, 1, 10, 0, 0)) == 0
    assert abs(second_angle(datetime(2026, 1, 1, 10, 0, 29, 250000)) - 180) < 0.01
    assert second_angle(datetime(2026, 1, 1, 10, 0, 59)) == 0          # waits at 12
    assert station_clock(datetime(2026, 1, 1, 10, 9), 250, 90).size == (250, 250)
    assert "clock" in render("idle", PanelData(), Fonts(), (1920, 462)).info
    assert "clock" not in render("idle", PanelData(toast=("a", "b")), Fonts(), (1920, 462)).info


def test_home_assistant_media_player(tmp_path):
    from mvpi.hamedia import MediaPlayer, parse_command

    class Bus:
        topic = "lcd/bar"

        def __init__(self):
            self.pub = []

        def publish(self, topic, payload, retain=True, qos=0):
            self.pub.append((topic, payload))

        def connected(self):
            return True

    mp = MediaPlayer("bar", "Bar screen video", "lcd/bar/status")
    d = mp.discovery()
    assert mp.config_topic == "homeassistant/media_player/mvpi/bar_video/config"
    assert d["availability"]["topic"] == "lcd/bar/status" and d["command_next_topic"] == "mvpi/bar/media/cmd/next"
    assert parse_command(mp.cmd_prefix(), "mvpi/bar/media/cmd/volume", b"0.4") == ("volume", 0.4)
    assert parse_command(mp.cmd_prefix(), "mvpi/bar/media/cmd/mute", b"mute") == ("mute", True)
    assert parse_command(mp.cmd_prefix(), "mvpi/bar/media/cmd/playmedia",
                         b'{"media_type": "music", "media_id": "http://ha/tts.mp3"}') == ("playmedia", "http://ha/tts.mp3")
    assert parse_command(mp.cmd_prefix(), "mvpi/bar/media/cmd/bogus", b"") is None

    agent = Agent(Config(shm_dir=str(tmp_path)), mpv=FakeMpv())
    agent.bus, agent.media = Bus(), mp
    agent.mpv.props.update(volume=80, mute=False)
    agent.current = {"id": 1, "meta": {"title": "Song", "artist": "Band", "mix": "80s", "duration": 200}, "entry": 1}
    agent.frame, agent.frame_n = b"\xff\xd8jpeg", 1

    async def go():
        snap = await agent._media_snapshot()
        first = dict(mp.updates(snap, 100.0, force=True))
        assert first["mvpi/bar/media/state"] == "playing" and first["mvpi/bar/media/title"] == "Song"
        assert first["mvpi/bar/media/volume"] == "0.80" and first["mvpi/bar/media/albumart"]
        assert first["mvpi/bar/media/position"] == "0"
        assert mp.updates(snap, 101.0) == []                         # nothing changed: nothing sent
        assert "mvpi/bar/media/position" in dict(mp.updates(snap, 111.0))   # every 10 s while playing
        await agent._media_do("pause", None)
        await agent._media_do("next", None)
        await agent._media_do("volume", 0.5)
        agent.current = None
        idle = dict(mp.updates(await agent._media_snapshot(), 120.0))
        assert idle["mvpi/bar/media/state"] == "idle" and idle["mvpi/bar/media/albumart"] == ""
    asyncio.run(go())
    assert ("set", "pause", True) in agent.mpv.cmds and ("set", "volume", 50) in agent.mpv.cmds
    assert ("mvjukebox/cmd", "next") in agent.bus.pub

def test_page_backgrounds(tmp_path):
    """The full-width idle pages take their photo from the config; a missing file: the plain colour."""
    from PIL import Image
    from mvpi.panel import Fonts, PanelData, render
    photo = tmp_path / "nas.png"
    Image.new("RGB", (480, 320), (200, 40, 40)).save(photo)
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"backgrounds: {{nas: {photo.as_posix()}, backups: {tmp_path.as_posix()}/none.png, dim: 0.5}}\n",
                   encoding="utf-8")
    bgs = Config.load(str(cfg)).backgrounds
    assert bgs["dim"] == 0.5
    lab = {"pools": [{"name": "tank", "pct": 50, "free": 1000}], "jobs": [{"name": "a", "files": 1, "gb": 1}]}
    nas = render("idle", PanelData(homelab=lab, page=3, backgrounds=bgs), Fonts(), (1920, 480))
    r, g, b = nas.getpixel((1900, 470))
    assert r > 90 and r > g + 40                   # the red photo, half dimmed
    bk = render("idle", PanelData(homelab=lab, page=4, backgrounds=bgs), Fonts(), (1920, 480))
    assert bk.getpixel((1900, 470)) == (6, 8, 12)


def test_video_bezel(tmp_path):
    """Video mode: one photo across the screen; the bezel is opaque outside its rounded opening and
    clear inside, and the panel is the photo's right half."""
    from PIL import Image
    from mvpi.panel import Fonts, PanelData, render, video_bezel
    photo = tmp_path / "video.png"
    img = Image.new("RGB", (1920, 480), (200, 40, 40))
    img.paste((40, 40, 200), (960, 0, 1920, 480))            # left red, right blue
    img.save(photo)
    data = PanelData(backgrounds={"video": photo.as_posix(), "glass": 0}, span=(1920, 960),
                     video={"artist": "A", "title": "T"})
    bz = video_bezel(data, (960, 480))
    assert bz.size == (960, 480)
    assert bz.getpixel((2, 2))[3] == 255                       # the corner: the photo
    assert bz.getpixel((480, 240))[3] == 0                     # the middle: the video shows through
    r, g, b, _ = bz.getpixel((2, 240))
    assert r > b                                                # the left half of the photo
    pan = render("video", data, Fonts(), (960, 480))
    r, g, b = pan.getpixel((950, 240))[:3]
    assert b > r                                                # the panel: its right half
    plain = video_bezel(PanelData(), (960, 480))
    assert plain.getpixel((2, 2))[3] == 255 and plain.getpixel((480, 240))[3] == 0


def test_title_slides_in_and_out():
    from mvpi.agent import TITLE_IN_S, TITLE_OUT_S, title_offset
    assert title_offset(600, 10.0, 10.0, None) == 600                 # starts behind the edge
    assert 0 < title_offset(600, 10.0 + TITLE_IN_S / 2, 10.0, None) < 600
    assert title_offset(600, 10.0 + TITLE_IN_S, 10.0, None) == 0     # in place
    assert title_offset(600, 50.0, 10.0, 50.0) == 0                  # going out
    assert title_offset(600, 50.0 + TITLE_OUT_S, 10.0, 50.0) == 600  # gone



def test_title_lines_fit_their_pictures():
    """Each sliding line is its own picture: letters inside, nothing cut at the top or bottom."""
    from mvpi import panel
    from mvpi.panel import Fonts
    f = Fonts()
    v = {"artist": "Gyllenhaal Jg", "title": "Quit Playing Games (With My Heart)", "year": 1997, "album": "Ägypten"}
    for mode, size, n in (("video", (960, 480), 2), ("music", (1920, 480), 3)):
        lines = panel.title_lines(mode, v, size)
        assert len(lines) == n
        for line in lines:
            img, pad = panel.title_line_image(line, f)
            a = img.getchannel("A")
            assert img.size[0] == line[6] and a.getextrema()[1] == 255
            assert max(a.getpixel((x, 0)) for x in range(img.width)) == 0               # room above
            assert max(a.getpixel((x, img.height - 1)) for x in range(img.width)) == 0  # and below


def test_music_page_cover_rounded_and_up_next():
    from datetime import datetime
    from PIL import Image
    from mvpi import panel
    from mvpi.panel import Fonts, PanelData
    art = panel.rounded_cover(Image.new("RGB", (300, 300), (200, 30, 30)), 420)
    assert art.getpixel((0, 0))[3] == 0 and art.getpixel((210, 210))[3] == 255     # corners cut
    m = {"state": "playing", "title": "Song", "artist": "Band", "album": "LP", "position": 10, "duration": 200,
         "cover": Image.new("RGB", (300, 300), (200, 30, 30)), "up_next": ["Other Band – Next Song"]}
    img = panel.render("music", PanelData(now=datetime(2026, 12, 20, 20, 0), music=m, title_layer=True),
                       Fonts(), (1920, 480))
    assert img.size == (1920, 480)


def test_music_up_next_reads_the_queue(tmp_path):
    from mvpi.agent import Agent, Config
    calls = []

    class FakeMA:
        async def players(self, only):
            calls.append(("players", only))
            return [{"player_id": "aa:bb", "_name": "Bar screen"}]

        async def queue(self, pid):
            return {"queue_id": "aa:bb", "current_index": 4, "items": 9}

        async def queue_items(self, qid, offset, limit):
            calls.append(("items", offset))
            return [{"media_item": {"name": "Next Song", "artists": [{"name": "Other Band"}]}},
                    {"name": "Loose Track"}]
    import os
    a = Agent(Config(ma_url="http://ma:8095", shm_dir=str(tmp_path)))
    a.session = object()
    a._ma = FakeMA()
    os.environ["MA_TOKEN"] = "x"
    try:
        first = asyncio.run(a.music_up_next("Bar screen"))
        again = asyncio.run(a.music_up_next("Bar screen"))
    finally:
        del os.environ["MA_TOKEN"]
    assert first == again == ["Other Band – Next Song", "Loose Track"]
    assert calls == [("players", ["Bar screen"]), ("items", 5)]          # the queue's items read once


def test_new_track_shows_at_once_and_queue_is_not_read_every_second(tmp_path):
    from mvpi.agent import Agent, Config
    a = Agent(Config(shm_dir=str(tmp_path)))
    reads = []

    class FakeHA:
        async def image(self, path):
            return None
    a.ha = FakeHA()

    async def up_next(player, queue_id=""):
        reads.append(player)
        return ["B – Next"]
    a.music_up_next = up_next

    async def nothing(*_a, **_k):
        return None
    a.set_mode = nothing

    def st(title):
        return {"state": "playing", "attributes": {"media_title": title, "media_artist": "A", "friendly_name": "Bar screen",
                                                   "media_position": 1, "media_duration": 200}}

    async def go():
        await a.update_music(st("One"))
        await a.update_music(st("One"))                 # a second later: same track
        await a.update_music(st("Two"))                 # the next track: read the queue at once
    asyncio.run(go())
    assert reads == ["Bar screen", "Bar screen"]
    assert a.music["title"] == "Two" and a.music["up_next"] == ["B – Next"]


def test_up_next_uses_home_assistants_queue_id(tmp_path):
    """HA names the player "Den Bar Screen", MA "Bar screen": the queue id from HA is used as is."""
    from mvpi.agent import Agent, Config

    class FakeMA:
        async def players(self, only):
            return []

        async def queue(self, pid):
            assert pid == "aa:bb:cc:00:11:22"
            return {"queue_id": pid, "current_index": 0, "items": 2}

        async def queue_items(self, qid, offset, limit):
            return [{"media_item": {"name": "Next", "artists": [{"name": "Band"}]}}]
    import os
    a = Agent(Config(ma_url="http://ma:8095", shm_dir=str(tmp_path)))
    a.session, a._ma = object(), FakeMA()
    os.environ["MA_TOKEN"] = "x"
    try:
        got = asyncio.run(a.music_up_next("Den Bar Screen", "aa:bb:cc:00:11:22"))
    finally:
        del os.environ["MA_TOKEN"]
    assert got == ["Band – Next"]


def test_ma_speaker_takes_home_assistants_name(tmp_path):
    from mvpi.agent import Agent, Config
    calls = []
    current = {"name": None, "default_name": "Bar screen"}

    async def fake_ma(command, **args):
        calls.append(command)
        if command == "config/players/get":
            return dict(current)
        current["name"] = args["values"]["name"]
    import os
    a = Agent(Config(ma_url="http://ma:8095", shm_dir=str(tmp_path)))
    a.session, a._ma = object(), fake_ma
    os.environ["MA_TOKEN"] = "x"
    try:
        asyncio.run(a.ma_name("aa:bb", "Den Bar Screen"))
        asyncio.run(a.ma_name("aa:bb", "Den Bar Screen"))       # already named: nothing saved
    finally:
        del os.environ["MA_TOKEN"]
    assert calls == ["config/players/get", "config/players/save", "config/players/get"]
    assert current["name"] == "Den Bar Screen"


def test_mpv_restarts_only_between_videos_when_big(tmp_path):
    from mvpi.agent import Agent, Config

    class FakeMpv:
        def __init__(self):
            self.ready, self.restarts, self.mb = asyncio.Event(), 0, 350
            self.ready.set()

        def rss(self):
            return self.mb

        async def restart(self):
            self.restarts += 1
            self.ready.set()

    async def run():
        m = FakeMpv()
        a = Agent(Config(shm_dir=str(tmp_path)), mpv=m)
        a.current = {"id": 1, "meta": {}, "entry": 1}
        a.quiet_restart("test")                 # a video is playing: never
        await asyncio.sleep(0)
        assert m.restarts == 0
        a.current = None
        m.mb = 250
        a.quiet_restart("test")                 # small: no need
        await asyncio.sleep(0)
        assert m.restarts == 0
        m.mb = 350
        a.quiet_restart("between two videos")
        assert not m.ready.is_set()             # a play arriving now waits
        await asyncio.sleep(0.01)
        assert m.restarts == 1 and m.ready.is_set() and not a._restarting
    asyncio.run(run())


def test_equalizer_live_kept_and_set_again(tmp_path):
    from mvpi import eq

    async def run():
        cfg = Config(shm_dir=str(tmp_path), volume_file="", eq_file=str(tmp_path / "state" / "eq.json"),
                     jukebox_url="http://127.0.0.1:1")
        mpv = FakeMpv()
        agent = Agent(cfg, mpv=mpv)
        mpv.on_event = agent.on_mpv
        await mpv.emit(event="mpv-started")
        assert mpv.last("af") == [("af", "add", eq.graph(eq.FLAT))]
        await agent.play({"id": 1, "url": "http://x/1.ts"})
        assert len(mpv.last("af")) == 1                          # already made with these settings
        await agent.set_eq({"bass": 6, "treble": 99, "mid": "junk"})
        assert agent.eq == {"on": True, "bass": 6, "mid": 0, "treble": 10}
        live = mpv.last("af-command")
        assert ("af-command", "eq", "g", "6", "bass@bass") in live
        assert ("af-command", "eq", "volume", "-10dB", "volume@pre") in live      # room for the boost
        assert len(mpv.last("af")) == 1                          # not made again: no gap
        mpv.cmds.clear()
        await mpv.emit(event="playback-restart")                 # a seek: mpv is back to the old gains
        await agent._eq_task
        assert mpv.last("af-command") == live
        await agent.play({"id": 2, "url": "http://x/2.ts"})      # the next video starts with them
        names = [c[0] for c in mpv.cmds]
        assert mpv.last("af") == [("af", "add", eq.graph(agent.eq))]
        assert names.index("af") < names.index("loadfile")
        mpv.cmds.clear()
        await agent.set_eq({"on": False})                        # off: flat, the bands are remembered
        assert ("af-command", "eq", "g", "0", "bass@bass") in mpv.last("af-command")
        assert Agent(cfg, mpv=FakeMpv()).eq == {"on": False, "bass": 6, "mid": 0, "treble": 10}
    asyncio.run(run())


def test_equalizer_over_http(tmp_path):
    import aiohttp

    async def run():
        port = 18093
        agent, mpv, runner = await start_agent(port, tmp_path)
        agent.cfg.eq_file = ""
        try:
            async with aiohttp.ClientSession() as s:
                async with s.post(f"http://127.0.0.1:{port}/eq", json={"on": True, "mid": -3}) as r:
                    assert (await r.json())["eq"]["mid"] == -3
                async with s.post(f"http://127.0.0.1:{port}/mute", json={"mute": True}) as r:
                    assert r.status == 200 and mpv.props["mute"] is True
                async with s.get(f"http://127.0.0.1:{port}/status") as r:
                    st = await r.json()
                    assert st["eq"]["mid"] == -3 and st["muted"] is True
        finally:
            await runner.cleanup()
    asyncio.run(run())
