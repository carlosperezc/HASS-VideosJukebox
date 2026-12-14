import json

from mvjukebox.ha_mqtt import LIBRARY_ENTITIES, HAMqtt
from tests.test_engine import make_engine


def test_discovery(tmp_path):
    e, _ = make_engine(tmp_path)
    ha = HAMqtt(e.s, e)
    cfgs = dict(ha.discovery())
    assert cfgs["h/select/mv_jukebox/mix/config"]["options"] == ["Mix"]
    assert "h/switch/mv_jukebox/bumpers/config" in cfgs
    buttons = [c["payload_press"] for t, c in cfgs.items() if "/button/" in t]
    assert set(buttons) == {"play", "pause", "stop", "next", "previous", "reshuffle", "refresh", "scan", "scraper",
                            "tv_channel", "tv_shuffle_show", "tv_clear"}
    ids = [c["unique_id"] for c in cfgs.values()]
    assert len(ids) == len(set(ids))
    for c in cfgs.values():
        json.dumps(c)
        assert c["device"]["identifiers"] == ["mv_jukebox"]
        topics = [a["topic"] for a in c["availability"]]
        assert c["availability_mode"] == "all" and topics[0] == "t/service"
        library = c["unique_id"].removeprefix("mv_jukebox_") in LIBRARY_ENTITIES
        assert topics == (["t/service"] if library else ["t/service", "t/status"]), c["unique_id"]
