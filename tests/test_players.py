import asyncio
import json
import time

from mvjukebox.caption import CaptionServer
from mvjukebox.players import Player, Players

from tests.test_engine import FakeKodi, make_engine


def test_registry(tmp_path):
    ps = Players(Player("10.0.0.1", "Living room"), tmp_path / "players.json", ttl=60)
    assert ps.pairs() == [("Living room", "10.0.0.1")]
    assert ps.register("10.0.0.2", "Office PC", 8081)
    assert not ps.register("10.0.0.2", "Office PC", 8081)        # nothing new: no republish
    assert ps.pairs() == [("Living room", "10.0.0.1"), ("Office PC", "10.0.0.2")]
    # survives a restart
    again = Players(Player("10.0.0.1", "Living room"), tmp_path / "players.json", ttl=60)
    assert again.get("10.0.0.2").port == 8081
    # silent players drop off, except the configured one and the selected one
    ps.by_host["10.0.0.2"].last_seen = time.time() - 120
    assert not ps.expire(keep="10.0.0.2")
    assert ps.expire() and ps.get("10.0.0.2") is None and ps.get("10.0.0.1")
    assert not ps.leave("10.0.0.1")                              # the configured one never leaves


def test_switch_player(tmp_path):
    async def run():
        e, old = make_engine(tmp_path)
        made = []

        def make_kodi(p):
            k = FakeKodi()
            k.host = p.host
            made.append(k)
            return k

        e.make_kodi = make_kodi
        e.players = Players(Player("", "Xbox"))
        old.host = ""
        e.player_host = ""

        async def listen(handler, on_connect):
            await on_connect(True)
            await asyncio.Event().wait()
        FakeKodi.listen = lambda self, h, c: listen(h, c)

        await e.start()
        await e.handle("Player.OnPlay", {})
        assert e.active
        answer = await e.on_register("10.0.0.9", {"name": "Office PC", "port": 8080})
        assert answer == {"ok": True, "selected": False, "player": "Office PC"}
        await e.select_player("10.0.0.9")
        assert e.player_host == "10.0.0.9" and e.kodi is made[0]
        assert made[0].playlist, "the mix starts again on the new player"
        assert json.loads((tmp_path / "state.json").read_text())["player"] == "10.0.0.9"
        await e.stop_listening()
        del FakeKodi.listen
    asyncio.run(run())


def test_register_endpoint(tmp_path):
    async def run():
        cs = CaptionServer("", "http://x", 0)
        seen = {}

        async def on_register(host, info):
            seen[host] = info
            return {"ok": True}
        cs.on_register = on_register
        server = await asyncio.start_server(cs._handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        body = json.dumps({"name": "Office PC", "port": 8080}).encode()
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"POST /register HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                b"Content-Length: %d\r\n\r\n" % len(body) + body)
        await w.drain()
        reply = await r.read()
        w.close()
        server.close()
        assert reply.startswith(b"HTTP/1.1 200") and reply.endswith(b'{"ok": true}')
        assert seen == {"127.0.0.1": {"name": "Office PC", "port": 8080}}
    asyncio.run(run())
