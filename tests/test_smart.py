from datetime import datetime

import pytest

from mvjukebox.smart import DEFAULT_KODI_MIXES, KodiRule, parse_rules
from mvjukebox.matcher import Video

NOW = datetime(2026, 12, 12, 12, 0, 0)
V = [
    #     id  title   artists   year  file plays lastplayed              dateadded
    Video(1, "A", ("Madonna",), 1984, "", 3, "2026-12-11 10:00:00", "2025-03-01 00:00:00"),
    Video(2, "B", ("Prince",), 1987, "", 0, "", "2026-12-10 00:00:00"),
    Video(3, "C", ("Shakira",), 2005, "", 1, "2026-01-01 00:00:00", "2026-11-20 00:00:00"),
    Video(4, "D", ("Unknown",), 0, "", 0, "2026-12-12 09:00:00", "2025-04-01 00:00:00"),
    Video(5, "E", ("Madonna",), 1990, "", 5, "2025-06-01 00:00:00", "2025-03-02 00:00:00"),
]


def sel(raw):
    return KodiRule.parse("t", raw).select(V, now=NOW)


def test_rules():
    assert sel({"years": [1980, 1989]}) == [1, 2]
    assert sel({"max_plays": 0}) == [2, 4]
    assert sel({"sort": "newest", "limit": 2}) == [2, 3]
    assert sel({"sort": "last_played", "limit": 3}) == [4, 1, 3]   # 2 never played: excluded
    assert sel({"sort": "most_played"}) == [5, 1, 3]               # unplayed excluded
    assert sel({"added_days": 30}) == [2, 3]
    assert sel({"played_days": 7}) == [1, 4]
    assert sel({"years": [1980, 1999], "artists": ["madonna"]}) == [1, 5]
    assert sel({}) == [1, 2, 3, 4, 5]


def test_bad_rules_are_skipped_not_fatal():
    with pytest.raises(ValueError):
        KodiRule.parse("x", {"limit": 5})
    with pytest.raises(ValueError):
        KodiRule.parse("x", {"genre": "rock"})
    rules = parse_rules({"ok": {"years": [1980, 1989]}, "bad": {"sort": "random"}})
    assert list(rules) == ["ok"]


def test_defaults_and_off():
    assert list(parse_rules(None)) == list(DEFAULT_KODI_MIXES)
    assert parse_rules({}) == {}


def test_describe():
    assert KodiRule.parse("x", {"sort": "newest", "limit": 100}).describe() == "Kodi videos the 100 newest"
    assert "never played" in KodiRule.parse("x", {"years": [1980, 1989], "max_plays": 0}).describe()
