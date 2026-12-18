"""The video on the bar screen as a Home Assistant media player, through the mqtt_media_player
integration (HACS: bkbilly/mqtt_media_player), which makes a media_player from MQTT discovery.

The agent publishes the discovery config (retained) and, when they change, the state, title, artist,
mix (as the album), duration, position, volume, mute and a frame of the video (as the cover). Home
Assistant sends back play/pause, next/previous (passed on to the jukebox, which picks the next video),
volume, mute and play_media: a sound or a TTS message, played over whatever is on (the video is turned
down meanwhile).

Music on this Pi is not here: it is Music Assistant's own media player (squeezelite).
"""
from __future__ import annotations

import base64
import json

CMDS = ("play", "pause", "playpause", "next", "previous", "volume", "mute", "playmedia")


class MediaPlayer:
    def __init__(self, ident: str, name: str, availability: str, discovery: str = "homeassistant",
                 node: str = "mvpi"):
        self.ident, self.name = ident, name
        self.base = f"mvpi/{ident}/media"
        self.availability = availability             # the display's status topic: online / offline (last will)
        self.config_topic = f"{discovery.rstrip('/')}/media_player/{node}/{ident}_video/config"
        self.sent: dict[str, str] = {}
        self.pos_at = 0.0

    def t(self, name: str) -> str:
        return f"{self.base}/{name}"

    def cmd_prefix(self) -> str:
        return self.t("cmd/")

    def discovery(self) -> dict:
        s = {k: self.t(k) for k in ("state", "title", "artist", "album", "duration", "position", "volume",
                                     "mute", "albumart", "mediatype")}
        c = {k: self.t("cmd/" + k) for k in CMDS}
        return {
            "name": self.name,
            "availability": {"topic": self.availability, "payload_available": "online",
                             "payload_not_available": "offline"},
            "device": {"identifiers": [f"mvpi_{self.ident}"], "name": self.name, "manufacturer": "MV Jukebox",
                       "model": "Pi player (mvpi)"},
            **{f"state_{k}_topic": v for k, v in s.items()},
            "command_play_topic": c["play"], "command_pause_topic": c["pause"],
            "command_playpause_topic": c["playpause"], "command_next_topic": c["next"],
            "command_previous_topic": c["previous"], "command_volume_topic": c["volume"],
            "command_mute_topic": c["mute"], "command_playmedia_topic": c["playmedia"],
        }

    def updates(self, snap: dict, now: float, force: bool = False) -> list[tuple[str, str]]:
        """(topic, payload) for what changed since last time. snap: state, title, artist, album,
        duration, position, volume (0-100), muted, frame (jpeg bytes) and frame_n."""
        state = snap.get("state") or "idle"
        out = {
            "state": state,
            "title": snap.get("title") or "",
            "artist": snap.get("artist") or "",
            "album": snap.get("album") or "",
            "duration": str(int(snap["duration"])) if snap.get("duration") else "",
            "mediatype": "video",
        }
        if snap.get("volume") is not None:
            out["volume"] = "%.2f" % (max(0.0, min(100.0, float(snap["volume"]))) / 100)
        if snap.get("muted") is not None:
            out["mute"] = "mute" if snap["muted"] else "unmute"
        art_key = "%s#%s" % (state != "idle", snap.get("frame_n") or 0)
        if force or self.sent.get("_art") != art_key:
            self.sent["_art"] = art_key
            fr = snap.get("frame") if state != "idle" else None
            out["albumart"] = base64.b64encode(fr).decode() if fr else ""
        pos = snap.get("position")
        # the position: on a change of state or title, and every 10 s while playing
        moved = force or out["state"] != self.sent.get("state") or out["title"] != self.sent.get("title") \
            or (state == "playing" and now - self.pos_at >= 10)
        if moved:
            out["position"] = str(int(pos)) if pos is not None and state != "idle" else ""
            self.pos_at = now
        res = []
        for k, v in out.items():
            if force or k in ("albumart", "position") or self.sent.get(k) != v:
                if k not in ("albumart", "position"):
                    self.sent[k] = v
                res.append((self.t(k), v))
        return res


def parse_command(prefix: str, topic: str, payload: bytes | str) -> tuple[str, object] | None:
    """(command, value) from a command message, or None."""
    if not topic.startswith(prefix):
        return None
    cmd = topic[len(prefix):]
    text = (payload.decode(errors="replace") if isinstance(payload, bytes) else payload).strip()
    if cmd == "volume":
        try:
            return cmd, max(0.0, min(1.0, float(text)))
        except ValueError:
            return None
    if cmd == "mute":
        return cmd, text.lower() == "mute"
    if cmd == "playmedia":
        try:
            body = json.loads(text)
        except ValueError:
            body = {"media_id": text}
        url = body.get("media_id") if isinstance(body, dict) else None
        return (cmd, str(url)) if url else None
    if cmd in CMDS:
        return cmd, None
    return None
