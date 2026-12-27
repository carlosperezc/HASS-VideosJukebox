"""The videos' equalizer: bass, mid and treble in mpv, changed live.

It sits in mpv and not in the jukebox's conversion: there, each change would need a new stream, and the
loudness measured for each file would no longer match. mpv takes new gains while it plays (af-command),
but goes back to the gains the filter was made with on a seek or a new file: the agent makes the filter
again before each video, and sends the gains again after a seek.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

BANDS = ("bass", "mid", "treble")
MAX_DB = 10
LABEL = "eq"
FLAT = {"on": True, "bass": 0, "mid": 0, "treble": 0}


def clean(new: dict | None, old: dict | None = None) -> dict:
    """The settings in `new` over `old` (else flat): whole dB within +/- MAX_DB. Junk values are left out."""
    out = dict(old or FLAT)
    if not isinstance(new, dict):
        return out
    for b in BANDS:
        v = new.get(b)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[b] = max(-MAX_DB, min(MAX_DB, round(v)))
    if isinstance(new.get("on"), bool):
        out["on"] = new["on"]
    return out


def gains(eq: dict) -> dict:
    """What the filter gets: the bands (0 when off), and `pre`, the level taken off first so that a
    boosted band does not distort."""
    g = {b: eq[b] if eq["on"] else 0 for b in BANDS}
    g["pre"] = -max(0, *g.values())
    return g


def graph(eq: dict) -> str:
    """mpv's audio filter with these settings."""
    g = gains(eq)
    return (f"@{LABEL}:lavfi=[volume@pre=volume={g['pre']}dB,bass@bass=g={g['bass']}:f=100,"
            f"equalizer@mid=g={g['mid']}:f=1000:t=o:w=2,treble@treble=g={g['treble']}:f=8000]")


def commands(eq: dict) -> list[tuple[str, ...]]:
    """The mpv commands that change the filter while it plays; the level first when it goes down."""
    g = gains(eq)
    names = {"bass": "bass", "mid": "equalizer", "treble": "treble"}
    return [("af-command", LABEL, "volume", f"{g['pre']}dB", "volume@pre"),
            *(("af-command", LABEL, "g", str(g[b]), f"{names[b]}@{b}") for b in BANDS)]


def load(path: Path | None) -> dict:
    try:
        return clean(json.loads(path.read_text(encoding="utf-8"))) if path else dict(FLAT)
    except (OSError, ValueError):
        return dict(FLAT)


def save(path: Path | None, eq: dict) -> None:
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(eq), encoding="utf-8")
    tmp.replace(path)
