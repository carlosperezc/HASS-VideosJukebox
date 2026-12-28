"""mvdeck: the Stream Deck + controller against a fake Music Assistant and a fake deck."""
import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mvdeck import ui                                    # noqa: E402
from mvdeck.controller import Config, Controller         # noqa: E402
from mvdeck.ma import MusicAssistant, elapsed            # noqa: E402
from mvdeck.__main__ import load_config                  # noqa: E402
from mvpi.panel import Fonts                             # noqa: E402


def track(i, fav=False):
    return {"queue_item_id": "q%d" % i, "name": "Song %d" % i, "duration": 200,
            "media_item": {"name": "Song %d" % i, "uri": "library://track/%d" % i, "item_id": str(i),
                           "media_type": "track", "favorite": fav, "artists": [{"name": "Artist %d" % i}]}}


class FakeMA:
    def __init__(self):
        self.calls = []
        self.players_ = [
            {"player_id": "bar", "display_name": "Bar screen", "available": True, "volume_level": 30,
             "volume_muted": False, "state": "idle"},
            {"player_id": "salon", "display_name": "Salon", "available": True, "volume_level": 20,
             "volume_muted": False, "state": "playing"},
        ]
        self.queues = {"salon": {"queue_id": "salon", "state": "playing", "items": 5, "current_index": 1,
                                 "elapsed_time": 50, "shuffle_enabled": False, "repeat_mode": "off",
                                 "current_item": track(1)},
                       "bar": {"queue_id": "bar", "state": "idle", "items": 0}}
        self.lists = [{"name": "Chill", "uri": "library://playlist/1", "item_id": "1", "is_editable": True},
                      {"name": "Radio", "uri": "x://radio", "item_id": "2", "is_editable": False}]

    async def __call__(self, command, **args):
        self.calls.append((command, args))
        if command == "player_queues/shuffle":
            self.queues[args["queue_id"]]["shuffle_enabled"] = args["shuffle_enabled"]
        if command == "player_queues/repeat":
            self.queues[args["queue_id"]]["repeat_mode"] = args["repeat_mode"]
        if command == "players/cmd/volume_set":
            next(p for p in self.players_ if p["player_id"] == args["player_id"])["volume_level"] = args["volume_level"]

    async def players(self, only=None):
        out = []
        for p in self.players_:
            p = dict(p, _name=p["display_name"])
            out.append(p)
        return sorted(out, key=lambda p: p["_name"].lower())

    async def queue(self, pid):
        return self.queues.get(pid, {})

    async def queue_items(self, qid, offset, limit):
        return [track(i) for i in range(offset, min(offset + limit, self.queues[qid].get("items", 0)))]

    async def playlists(self, editable=False):
        return [p for p in self.lists if p["is_editable"]] if editable else list(self.lists)

    image_url = MusicAssistant.image_url

    base = "http://ma:8095"

    async def fetch(self, url):
        return None


class FakeSurface:
    def __init__(self):
        self.keys, self.strip, self.brightness, self.writes = {}, None, None, 0

    def set_key(self, i, img):
        assert img.size == (ui.KEY, ui.KEY)
        self.keys[i] = img
        self.writes += 1

    def set_strip(self, img):
        assert img.size == ui.STRIP
        self.strip = img
        self.writes += 1

    def set_brightness(self, pct):
        self.brightness = pct


@pytest.fixture(autouse=True)
def no_bar_screen_agent(monkeypatch):
    """No real agent in tests: the deck sees no video unless a test fakes one."""
    async def none(self, method, path, body=None):
        return None
    monkeypatch.setattr(Controller, "_agent", none)


@pytest.fixture
def env(tmp_path):
    ma = FakeMA()
    surf = FakeSurface()
    cfg = Config(default_player="Salon", state_file=str(tmp_path / "state.json"))
    return ma, surf, Controller(cfg, ma, surf, Fonts()), cfg


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


async def settle(c, secs=0.05):
    await asyncio.sleep(secs)
    while c._tasks:
        await asyncio.gather(*list(c._tasks))


def test_draws_everything_once_then_only_changes(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.draw()
        first = surf.writes
        c.draw()
        return first, surf.writes
    first, again = run(go())
    assert first == 9 and again == 9                   # 8 keys + strip, nothing resent
    assert c.pl["player_id"] == "salon"                # default_player
    assert c.next_item["name"] == "Song 2"
    assert surf.brightness == 70


def test_transport_keys(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        for k in (0, 1, 2, 3, 5, 6, 6):
            c.key(k, True)
            c.key(k, False)
            await settle(c)
    run(go())
    cmds = [x[0] for x in ma.calls]
    assert cmds == ["music/favorites/add_item", "player_queues/previous", "player_queues/play_pause",
                    "player_queues/next", "player_queues/shuffle", "player_queues/repeat", "player_queues/repeat"]
    assert ma.calls[4][1] == {"queue_id": "salon", "shuffle_enabled": True}
    assert [a["repeat_mode"] for cmd, a in ma.calls if cmd.endswith("repeat")] == ["all", "one"]


def test_like_toggles(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.key(0, True)                          # the cover likes
        await settle(c)
        c.key(0, True)
        await settle(c)
        c.key(7, True)                          # stop
        await settle(c)
    run(go())
    assert ma.calls[2] == ("player_queues/stop", {"queue_id": "salon"})
    assert ma.calls[0] == ("music/favorites/add_item", {"item": "library://track/1"})
    assert ma.calls[1][0] == "music/favorites/remove_item" and ma.calls[1][1]["library_item_id"] == "1"


def test_volume_dial_sends_only_the_last_value(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        for _ in range(5):
            c.dial_turn(0, 1)
        state = c.strip_state()
        await settle(c, 0.4)
        return state
    state = run(go())
    sets = [a for cmd, a in ma.calls if cmd == "players/cmd/volume_set"]
    assert sets == [{"player_id": "salon", "volume_level": 30}]       # 20 + 5 x 2
    assert state["over1"]["value"] == "30%"


def test_fast_turns_redraw_once(env):
    """Ticks only change the value; the deck is redrawn once after them, showing the last value."""
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.draw()
        before = surf.writes
        strip = surf.strip
        for _ in range(8):
            c.dial_turn(0, 1)
        during = surf.writes - before
        await asyncio.sleep(0.2)
        return during, surf.strip is not strip
    during, redrawn = run(go())
    assert during == 0 and redrawn


def test_seek_dial(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.dial_turn(1, 3)
        c.dial_turn(1, -1)
        await settle(c, 0.9)
    run(go())
    seeks = [a for cmd, a in ma.calls if cmd == "player_queues/seek"]
    assert len(seeks) == 1 and 59 <= seeks[0]["position"] <= 61          # 50 + 2 x 5
    assert c.seek_target is None


def test_queue_dial_then_push_jumps(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.dial_turn(2, 2)
        await settle(c, 0.3)
        s = c.strip_state()
        c.dial_push(2, True)
        await settle(c)
        return s
    s = run(go())
    assert s["queue"]["title"] == "Song 3" and s["queue"]["active"]
    assert ("player_queues/play_index", {"queue_id": "salon", "index": 3}) in ma.calls


def test_playlist_dial_push_plays_hold_adds(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.dial_turn(3, 1)
        await settle(c)
        assert c.strip_state()["lists"]["title"] == "Chill"
        c.dial_push(3, True)
        c.push4_at -= 1.0                                 # held 1 s
        c.dial_push(3, False)
        await settle(c)
        c.dial_turn(3, 1)
        await settle(c)
        c.dial_push(3, True)
        c.dial_push(3, False)                             # short: play
        await settle(c)
    run(go())
    assert ("music/playlists/add_playlist_tracks", {"db_playlist_id": "1", "uris": ["library://track/1"]}) in ma.calls
    plays = [a for cmd, a in ma.calls if cmd == "player_queues/play_media"]
    assert plays == [{"queue_id": "salon", "media": "x://radio", "option": "replace"}]


def test_adding_to_a_read_only_playlist_is_refused(env):
    ma, surf, c, _ = env

    async def go():
        await c.refresh()
        c.dial_turn(3, 2)                                  # Radio
        await settle(c)
        c.touch("long", 700)
        await settle(c)
    run(go())
    assert not any(cmd == "music/playlists/add_playlist_tracks" for cmd, _ in ma.calls)
    assert "can't be changed" in c.msg[0]


def test_speaker_page_moves_the_music(env, tmp_path):
    ma, surf, c, cfg = env

    async def go():
        await c.refresh()
        c.key(4, True)
        assert c.page == "speakers"
        c.draw()
        c.key(0, True)                                     # Bar screen (sorted first)
        await settle(c)
    run(go())
    assert ("player_queues/transfer", {"source_queue_id": "salon", "target_queue_id": "bar",
                                       "auto_play": True}) in ma.calls
    assert c.page == "music" and c.pl["player_id"] == "bar"
    assert json.loads(Path(cfg.state_file).read_text()) == {"player": "bar"}


def test_dims_when_idle(env):
    ma, surf, c, _ = env
    ma.queues["salon"]["state"] = "paused"

    async def go():
        await c.refresh()
        c.touched -= 1000
        c.draw()
        assert surf.brightness == 10
        c.key(9, True)                                     # any touch wakes it
        assert surf.brightness == 70
    run(go())


def test_image_url_through_the_proxy():
    ma = FakeMA()
    item = {"image": {"path": "/music/a b/cover.jpg", "provider": "filesystem_local", "remotely_accessible": False}}
    url = ma.image_url(item, 240)
    assert url.startswith("http://ma:8095/imageproxy?path=%252Fmusic%252Fa%2520b") and "provider=filesystem_local" in url
    assert ma.image_url({"image": {"path": "https://x/y.jpg", "remotely_accessible": True}}) == "https://x/y.jpg"
    assert ma.image_url({"media_item": {"metadata": {"images": [{"type": "thumb", "path": "p", "provider": "z"}]}}})
    assert ma.image_url({}) is None


def test_elapsed_runs_while_playing():
    import time
    q = {"state": "playing", "elapsed_time": 10, "elapsed_time_last_updated": time.time() - 5}
    assert 14.9 < elapsed(q) < 15.5
    assert elapsed({"state": "paused", "elapsed_time": 10, "elapsed_time_last_updated": 0}) == 10


def test_config_section(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("deck:\n  default_player: Bar screen\n  brightness: 50\n  bogus: 1\n")
    cfg = load_config(str(p))
    assert cfg.default_player == "Bar screen" and cfg.brightness == 50
    assert load_config(str(tmp_path / "missing.yaml")).ma_url.startswith("http://music-assistant.local")


# ---------------------------------------------------------------- the PC page
from mvdeck.pcpage import HaPage, PcPage                 # noqa: E402

PC_KEYS = [{"label": "Claude", "entity": "button.hackintosh_launch_claude"},
           {"label": "Écrans", "entity": "switch.ecrans"},
           {"label": "Bureau", "entity": "light.bureau", "then": [{"service": "select.select_option",
                                                                   "data": {"option": "5"}}]}]


class FakeHA:
    url = "http://ha"
    headers = {}
    ssl = None

    def __init__(self, pc_on=True):
        self.calls = []
        self.st = {"switch.ecrans": {"state": "on"}, "light.bureau": {"state": "off"}}
        if pc_on:
            self.st.update({
                "button.hackintosh_launch_claude": {"state": "unknown"},
                "sensor.hackintosh_media_title": {"state": "Song", "attributes": {
                    "title": "Song", "artist": "Band", "album": "LP", "state": "playing", "position": 10,
                    "duration": 100, "position_at": __import__("time").time()}},
                "number.hackintosh_volume": {"state": "40"},
                "switch.hackintosh_mute": {"state": "off"},
                "image.hackintosh_media_art": {"state": "2026", "attributes": {}}})
        else:
            for e in ("button.hackintosh_launch_claude", "sensor.hackintosh_media_title",
                      "number.hackintosh_volume", "switch.hackintosh_mute", "image.hackintosh_media_art"):
                self.st[e] = {"state": "unavailable"}

    async def states(self, ids):
        return {i: self.st.get(i) for i in ids}

    async def call(self, domain, service, data):
        self.calls.append((domain, service, data))
        return True


def pc_env(tmp_path, pc_on=True):
    ma, surf, ha = FakeMA(), FakeSurface(), FakeHA(pc_on)
    page = PcPage({"keys": PC_KEYS, "media": "hackintosh"}, ha, None, Fonts())
    cfg = Config(default_player="Salon", state_file=str(tmp_path / "s.json"))
    return ma, surf, ha, Controller(cfg, ma, surf, Fonts(), page)


def test_swipe_flips_to_the_pc_page_and_its_keys_work(tmp_path):
    ma, surf, ha, c = pc_env(tmp_path)

    async def go():
        await c.refresh()
        c.touch("drag", 600, 50, 300)                    # swipe left
        await settle(c)
        assert c.page == "PC"
        for k in (0, 1, 2):
            c.key(k, True)
            await settle(c)
        c.dial_turn(0, 3)
        await settle(c, 0.4)
        c.dial_push(0, True)
        c.touch("short", 50)                             # zone 1: previous
        c.touch("short", 700)                            # zone 4: next
        await settle(c)
        c.dial_turn(3, 1)                                # dial 4 on the PC page: back to music
    run(go())
    assert ("button", "press", {"entity_id": "button.hackintosh_launch_claude"}) in ha.calls
    assert ("homeassistant", "toggle", {"entity_id": "switch.ecrans"}) in ha.calls
    assert ("homeassistant", "toggle", {"entity_id": "light.bureau"}) in ha.calls
    assert ("select", "select_option", {"option": "5"}) in ha.calls                 # the "then" step
    assert ("number", "set_value", {"entity_id": "number.hackintosh_volume", "value": 46}) in ha.calls
    assert ("switch", "toggle", {"entity_id": "switch.hackintosh_mute"}) in ha.calls
    assert ("button", "press", {"entity_id": "button.hackintosh_media_previous"}) in ha.calls
    assert ("button", "press", {"entity_id": "button.hackintosh_media_next"}) in ha.calls
    assert c.page == "music"
    assert not ma.calls                                    # nothing went to Music Assistant


def test_dial1_push_swaps_bar_and_pc_volume(tmp_path):
    import time as _t
    from mvdeck import controller as ctl
    ma, surf, ha, c = pc_env(tmp_path)

    async def go():
        await c.refresh()
        assert c.page == "music"
        c.dial_push(0, True)
        c.dial_push(0, False)                            # short push: dial 1 now on the PC
        assert c.vol_pc
        c.dial_turn(0, 2)
        await settle(c, 0.4)
        assert c.strip_state().get("vol_label") == "PC volume" or c.msg
        c.dial_push(0, True)
        c.push1_at = _t.time() - 1                       # held: mute the PC
        c.dial_push(0, False)
        await settle(c)
        c.vol_pc_at = _t.time() - ctl.PC_VOL_S - 1       # untouched a while: back to the bar
        c.msg = None
        assert "vol_label" not in c.strip_state() and not c.vol_pc
        c.dial_turn(0, 1)
        await settle(c, 0.4)
    run(go())
    assert ("number", "set_value", {"entity_id": "number.hackintosh_volume", "value": 44}) in ha.calls
    assert ("switch", "toggle", {"entity_id": "switch.hackintosh_mute"}) in ha.calls
    assert [a for cmd, a in ma.calls if cmd == "players/cmd/volume_set"] == [{"player_id": "salon", "volume_level": 22}]


def test_pc_off_greys_out_and_ignores_presses(tmp_path):
    ma, surf, ha, c = pc_env(tmp_path, pc_on=False)

    async def go():
        await c.refresh()
        c.flip(1)
        await settle(c)
        c.key(0, True)                                     # Claude launcher: PC off
        c.dial_turn(0, 2)
        c.touch("short", 300)
        await settle(c, 0.4)
        c.key(1, True)                                     # Écrans is an HA switch: still works
        await settle(c)
    run(go())
    assert ha.calls == [("homeassistant", "toggle", {"entity_id": "switch.ecrans"})]
    assert c.pc.available("switch.ecrans") and not c.pc.pc_online()
    assert surf.strip.size == ui.STRIP


def test_pc_page_drawing(tmp_path):
    ma, surf, ha, c = pc_env(tmp_path)

    async def go():
        await c.refresh()
        c.flip(1)
        await settle(c)
    run(go())
    imgs = c.pc.key_images()
    assert len(imgs) == 8 and all(i.size == (ui.KEY, ui.KEY) for i in imgs)
    assert set(surf.keys) == set(range(8))


def test_image_url_uses_proxy_id_and_a_valid_size():
    from mvdeck.ma import MusicAssistant
    ma = MusicAssistant("http://ma:8095", "t", None)
    item = {"image": {"path": "a/cover.jpg", "provider": "fs", "proxy_id": "abc", "remotely_accessible": False}}
    assert ma.image_url(item, 240) == "http://ma:8095/imageproxy/abc?size=256"
    del item["image"]["proxy_id"]
    assert ma.image_url(item, 100).endswith("&size=160")


def test_push_dial_2_goes_through_all_pages_and_ha_pages_work(tmp_path):
    ma, surf, ha = FakeMA(), FakeSurface(), FakeHA(True)
    ha.st["light.salon"] = {"state": "off"}
    ha.st["scene.film"] = {"state": "2026-12-17"}
    pc = PcPage({"keys": PC_KEYS, "media": "hackintosh"}, ha, None, Fonts())
    lights = HaPage({"name": "Lights", "keys": [{"label": "Salon", "entity": "light.salon"},
                                                 {"label": "Film", "entity": "scene.film"}]}, ha, None, Fonts())
    cfg = Config(default_player="Salon", state_file=str(tmp_path / "s.json"))
    c = Controller(cfg, ma, surf, Fonts(), pc, [lights])
    seen = []

    async def go():
        await c.refresh()
        for _ in range(3):
            seen.append(c.page)
            c.dial_push(1, True)
            c.dial_push(1, False)
            await settle(c)
        seen.append(c.page)
        c.dial_push(1, True)                     # to PC, then Lights
        c.dial_push(1, True)
        await settle(c)
        c.key(0, True)
        c.key(1, True)
        c.key(5, True)                           # no key there: nothing
        await settle(c)
    run(go())
    assert seen == ["music", "PC", "Lights", "music"]
    assert c.page == "Lights"
    assert ("homeassistant", "toggle", {"entity_id": "light.salon"}) in ha.calls
    assert ("scene", "turn_on", {"entity_id": "scene.film"}) in ha.calls
    assert not any(cmd.endswith("play_pause") for cmd, _ in ma.calls)   # dial 2 no longer plays/pauses
    assert surf.strip.size == ui.STRIP and len(lights.key_images()) == 8


def test_music_page_follows_the_video_playing_on_the_bar_screen(tmp_path):
    ma, surf, ha = FakeMA(), FakeSurface(), FakeHA(True)
    cfg = Config(default_player="Salon", state_file=str(tmp_path / "s.json"))
    c = Controller(cfg, ma, surf, Fonts(), None, [], ha)
    agent = {"state": "playing", "volume": 80, "frame": 0,
             "video": {"artist": "Madonna", "title": "Ray of Light", "year": 1998, "mix": "2000s",
                       "duration": 304, "position": 105, "up_next": ["Coldplay – God Put a Smile Upon Your Face"]}}
    posts = []

    async def fake_agent(method, path, body=None):
        if method == "POST":
            posts.append((path, body))
            return {"ok": True}
        return agent if path == "/status" else None
    c._agent = fake_agent

    async def go():
        await c.refresh()
        c.draw()
        st = c.video_strip_state()
        assert st["title"] == "Ray of Light" and st["artist"] == "Madonna · 1998"
        assert st["queue"]["title"] == "God Put a Smile Upon Your Face" and st["queue"]["sub"] == "Coldplay"
        c.key(2, True)                          # play/pause: the video, not Music Assistant
        c.key(3, True)                          # next: the jukebox
        c.key(1, True)
        c.key(7, True)                          # stop: the jukebox
        c.dial_turn(0, -5)                      # volume: the video's
        await settle(c, 0.4)
        agent["state"], agent["video"] = "idle", None
        await c.refresh()
    run(go())
    assert ("/pause", {"pause": True}) in posts and ("/volume", {"volume": 70}) in posts
    assert ("button", "press", {"entity_id": "button.jukebox_next"}) in ha.calls
    assert ("button", "press", {"entity_id": "button.jukebox_previous"}) in ha.calls
    assert ("button", "press", {"entity_id": "button.jukebox_stop"}) in ha.calls
    assert not any(cmd.startswith("player_queues/") for cmd, _ in ma.calls)
    assert c.video is None and not c.vmode()              # back to Music Assistant


def test_video_volume_follows_the_dial_at_once(tmp_path):
    """Each tick reaches the bar's player straight away (no waiting for the knob to stop), one request
    at a time and always the latest value; the strip ends on the value you hear."""
    ma, surf, ha = FakeMA(), FakeSurface(), FakeHA(True)
    cfg = Config(default_player="Salon", state_file=str(tmp_path / "s.json"))
    c = Controller(cfg, ma, surf, Fonts(), None, [], ha)
    agent = {"state": "playing", "volume": 50, "frame": 0, "video": {"artist": "A", "title": "T"}}
    posts = []

    async def fake_agent(method, path, body=None):
        if method == "POST":
            posts.append(body["volume"])
            await asyncio.sleep(0.01)
            agent["volume"] = body["volume"]
            return {"ok": True, "volume": body["volume"]}
        return agent if path == "/status" else None
    c._agent = fake_agent

    async def go():
        await c.refresh()
        c.dial_turn(0, 1)
        await asyncio.sleep(0.005)
        first = list(posts)
        for _ in range(4):
            c.dial_turn(0, 1)
            await asyncio.sleep(0.03)
        await asyncio.sleep(0.1)
        return first
    first = run(go())
    assert first == [52]                                  # sent before the knob stops
    assert posts[-1] == 60 and agent["volume"] == 60
    assert posts == sorted(posts) and len(posts) <= 5
    assert c.video["volume"] == 60 and c.video_strip_state()["volume"] == 60


def test_strip_drawn_in_a_thread_keeps_up(env):
    """With the real deck the strip is drawn in a worker thread: turning stays free, a few drawings
    at most, and the last one shows the last value."""
    ma, surf, c, _ = env
    surf.threaded = True
    strips = []
    plain = surf.set_strip

    def set_strip(img):
        strips.append(img)
        plain(img)
    surf.set_strip = set_strip

    async def go():
        await c.refresh()
        for _ in range(10):
            c.dial_turn(0, 1)
            await asyncio.sleep(0.01)
        await settle(c, 0.6)
        return c.strip_state()
    st = run(go())
    assert 1 <= len(strips) <= 4
    assert st["over1"]["value"] == "40%"


# ---------------------------------------------------------------- icon sets
def test_icon_set_finds_pictures_by_name_kind_and_state():
    from mvdeck.iconset import IconSet, slug
    s = IconSet.load("forge")
    assert s and slug("Écrans") == "ecrans" and slug("VS Code") == "vs_code"
    assert s.key("play").size == (120, 120)                              # media_play
    assert s.key("app_claude") is not None and s.key("Claude") is not None
    on, off = s.key("ecrans", True), s.key("ecrans", False)              # switch_ecrans_on / _off
    assert on.tobytes() != off.tobytes()
    lit, dark = s.key("shuffle", True), s.key("shuffle", False)          # one picture: darker while off
    assert sum(dark.convert("L").getdata()) < sum(lit.convert("L").getdata())
    assert s.key("no such icon") is None
    assert IconSet.load("") is None and IconSet.load("not-a-set") is None


def test_icon_set_on_the_deck_keys():
    from mvdeck.iconset import IconSet
    from mvdeck.pcpage import HaPage
    fonts = Fonts()
    ui.use_icons(IconSet.load("forge"))
    try:
        assert ui.key_icon(fonts, "prev", tint="purple", off_tint=None).tobytes() == ui.ICONS.key("previous").tobytes()
        cover = ui.key_cover(fonts, None, True)
        assert cover.tobytes() == ui.ICONS.key("cover_frame").tobytes()       # the empty frame
        page = HaPage({"keys": [{"label": "Écrans", "entity": "switch.x"}, {"label": "Salon", "entity": "light.s"},
                                {"label": "Bureau", "entity": "light.b"}]}, None, None, fonts)
        page.states = {"switch.x": {"state": "on"}, "light.s": {"state": "on"}, "light.b": {"state": "off"}}
        imgs = page.key_images()
        assert imgs[0].tobytes() == ui.ICONS.key("ecrans", True).tobytes()
        assert imgs[2].tobytes() == ui.ICONS.key("bureau", False).tobytes()
        assert imgs[1].tobytes() != ui.ICONS.key("bureau", True).tobytes()   # no picture: drawn
    finally:
        ui.use_icons(None)


def sound_env(tmp_path, video=None, has_eq=True):
    """The deck with its Sound page and a fake agent on the bar screen."""
    posts = []
    st = {"state": "playing" if video else "idle", "video": video, "volume": 60, "frame": 0}
    if has_eq:
        st["eq"] = {"on": True, "bass": 0, "mid": 0, "treble": 0}
    ma, surf = FakeMA(), FakeSurface()
    c = Controller(Config(default_player="Salon", state_file=str(tmp_path / "s.json")), ma, surf, Fonts(), sound=True)

    async def agent(method, path, body=None):
        if method == "GET":
            return dict(st)
        posts.append((path, body))
        if path == "/eq":
            if not has_eq:
                return None
            st["eq"] = dict(body)
        return {"ok": True, **(body or {})}
    c._agent = c.eq.agent = agent
    return ma, surf, c, posts


VIDEO = {"title": "T", "artist": "A", "duration": 200, "position": 5}


def test_sound_page_presets_dials_and_volume(tmp_path, monkeypatch):
    monkeypatch.setattr("mvdeck.controller.HOLD_S", 0.05)
    ma, surf, c, posts = sound_env(tmp_path, VIDEO)

    async def go():
        await c.refresh()
        assert c.pages() == ["music"]                            # not in dial 2's round of pages
        c.dial_push(1, True)
        assert c.page == "music"
        await asyncio.sleep(0.1)
        assert c.page == "Sound"                                 # opens while still held
        c.dial_push(1, False)
        assert c.page == "Sound"                                 # letting go is not a push
        await settle(c)
        c.key(1, True)                                           # Bass
        await settle(c)
        assert posts[-1] == ("/eq", {"on": True, "bass": 6, "mid": 0, "treble": 0})
        assert c.eq.preset() == "Bass"
        c.dial_turn(3, -2)                                       # dial 4: treble, not the next page
        await settle(c)
        assert c.page == "Sound" and posts[-1][1]["treble"] == -2 and c.eq.preset() == "Custom"
        c.dial_turn(1, 50)
        await settle(c)
        assert posts[-1][1]["bass"] == 10                        # kept within the range
        c.key(6, True)
        await settle(c)
        assert posts[-1][1] == {"on": False, "bass": 10, "mid": 0, "treble": -2}
        c.dial_turn(0, 5)                                        # dial 1: the video's volume
        await settle(c, 0.1)
        assert posts[-1] == ("/volume", {"volume": 70})
        c.draw()
        assert surf.strip is not None
        c.key(7, True)
        assert c.page == "music"
    run(go())


def test_holding_dials_on_the_sound_page(tmp_path, monkeypatch):
    monkeypatch.setattr("mvdeck.controller.HOLD_S", 0.05)
    ma, surf, c, posts = sound_env(tmp_path, VIDEO)

    async def hold(i, secs=0.1):
        c.dial_push(i, True)
        await asyncio.sleep(secs)
        c.dial_push(i, False)
        await settle(c)

    async def go():
        await c.refresh()
        await hold(1)
        c.key(2, True)                                           # Rock: 4, -2, 3
        await settle(c)
        await hold(3, 0.01)                                      # a short push does nothing
        assert c.eq.eq["treble"] == 3
        await hold(3)
        assert posts[-1] == ("/eq", {"on": True, "bass": 4, "mid": -2, "treble": 0})
        await hold(2)
        assert posts[-1][1]["mid"] == 0
        await hold(0)                                            # mute, on the video
        assert posts[-1] == ("/mute", {"mute": True})
        await hold(1)
        assert c.page == "music"
        await hold(1)
        await hold(1, 0.01)                                      # a short push on Sound: next page
        assert c.page == "music"
    run(go())


def test_strip_says_what_the_dials_do(tmp_path):
    ma, surf, c, posts = sound_env(tmp_path)

    async def go():
        await c.refresh()
        assert c.acts() == [[("Push", "mute")], [("Hold", "sound")], [("Push", "play it")],
                            [("Push", "play"), ("Hold", "add song")]]
        c.page = "Sound"
        assert c.acts()[1:] == [[("Push", "page"), ("Hold", "music")], [("Hold", "0 dB")], [("Hold", "0 dB")]]
    run(go())
    ma, surf, c, posts = sound_env(tmp_path, VIDEO)

    async def video():
        await c.refresh()
        assert c.acts()[2:] == [[], []]                          # dials 3 and 4 do nothing with a video
        widest = [[("Push", "bar vol"), ("Hold", "mute")], [("Push", "page"), ("Hold", "music")],
                  [("Push", "play it")], [("Push", "play"), ("Hold", "add song")]]
        for dial in widest:
            text = "   ".join("%s %s" % a for a in dial)
            assert Fonts().get(13, True).getlength(text) < ui.ZONE - 6
    run(video())


def test_sound_page_volume_is_the_musics_without_a_video(tmp_path):
    ma, surf, c, posts = sound_env(tmp_path)

    async def go():
        await c.refresh()
        c.page = "Sound"
        c.dial_turn(0, 5)
        await settle(c, 0.4)
        assert ("players/cmd/volume_set", {"player_id": "salon", "volume_level": 30}) in ma.calls
        assert not posts
    run(go())


def test_sound_page_without_an_equalizer_in_the_agent(tmp_path):
    ma, surf, c, posts = sound_env(tmp_path, VIDEO, has_eq=False)

    async def go():
        await c.refresh()
        c.page = "Sound"
        c.key(1, True)
        c.dial_turn(2, 1)
        await settle(c)
        assert not posts and not c.eq.ok
        c.draw()
    run(go())


def airplay(**source):
    """The "bar" player as Music Assistant shows it while a phone plays to it over AirPlay."""
    src = "airplay_receiver://audio_source/bar"
    return {"player_id": "bar", "display_name": "Bar screen", "available": True, "volume_level": 30,
            "volume_muted": None, "state": "playing", "playback_state": "playing", "active_source": src,
            "source_list": [{"id": "bar", "name": "Music Assistant Queue", "can_play_pause": True},
                            {"id": src, "name": "AirPlay Receiver (Bar screen)", "can_play_pause": False,
                             "can_next_previous": False, "can_seek": False, **source}],
            "current_media": {"uri": src, "title": "Song A", "artist": "Artist A", "album": "Album A",
                              "image_url": "http://ma:8095/imageproxy/abc?size=0&fmt=jpg", "duration": 318,
                              "elapsed_time": 0, "elapsed_time_last_updated": time.time() - 60}}


def airplay_env(tmp_path, **source):
    ma, surf = FakeMA(), FakeSurface()
    ma.players_[0] = airplay(**source)
    ma.queues["bar"] = {}                              # MA answers null: no active queue
    cfg = Config(default_player="bar", state_file=str(tmp_path / "state.json"))
    return ma, surf, Controller(cfg, ma, surf, Fonts())


def test_airplay_is_shown_from_the_player(tmp_path):
    ma, surf, c = airplay_env(tmp_path)

    async def go():
        await c.refresh()
        c.draw()
        s = c.strip_state()
        assert (s["title"], s["artist"], s["state"], s["dur"]) == ("Song A", "Artist A", "playing", 318)
        assert 59 <= s["pos"] <= 62
        assert s["queue"]["title"] == "AirPlay"
        assert c.cover_url == "http://ma:8095/imageproxy/abc?size=256&fmt=jpg"
    run(go())


def test_airplay_keys_leave_the_old_queue_alone(tmp_path):
    ma, surf, c = airplay_env(tmp_path)

    async def go():
        await c.refresh()
        for k in (0, 1, 2, 3, 5, 6):
            c.key(k, True)
            await settle(c)
            assert "AirPlay" in c.strip_state()["msg"]
        c.dial_turn(1, 2)
        await settle(c)
        assert c.seek_target is None and not ma.calls
        c.key(7, True)
        await settle(c)
        assert ma.calls == [("players/cmd/stop", {"player_id": "bar"})]
        await c._choose({"player_id": "salon", "_name": "Salon"})
        assert len(ma.calls) == 1                      # no old queue moved to the new speaker
    run(go())


def test_outside_source_that_can_be_controlled(tmp_path):
    ma, surf, c = airplay_env(tmp_path, can_play_pause=True, can_next_previous=True)

    async def go():
        await c.refresh()
        c.key(2, True)
        c.key(3, True)
        await settle(c)
        assert [x[0] for x in ma.calls] == ["players/cmd/play_pause", "players/cmd/next"]
    run(go())


def test_nothing_playing_without_a_queue(tmp_path):
    ma, surf, c = airplay_env(tmp_path)
    ma.players_[0].update(state="idle", playback_state="idle")

    async def go():
        await c.refresh()
        c.draw()
        assert c.q == {} and not c.strip_state()["title"]
    run(go())
