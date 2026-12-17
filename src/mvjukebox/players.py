"""The players the jukebox can play on: Kodis, and Pi screen players (pi-player/).

The configured Kodi (KODI_HOST) is always on the list. Any other Kodi with the MV Jukebox add-on
registers itself every minute (POST /register on the caption server, see caption.py); one not heard
from for `ttl` seconds drops off the list, unless it is the one selected.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class Player:
    host: str
    name: str
    port: int = 8080
    ws_port: int = 9090
    static: bool = False            # the configured Kodi: never expires
    last_seen: float = field(default=0.0)
    problem: str = ""               # what the add-on reports is wrong (e.g. remote control off)
    kind: str = "kodi"              # "kodi", or "pi" for a Pi screen player (port = its agent's port)


class Players:
    def __init__(self, default: Player, file: Path | None = None, ttl: float = 180):
        default.static = True
        self.default_host = default.host
        self.by_host: dict[str, Player] = {default.host: default}
        self.file = file
        self.ttl = ttl
        self._load()

    def _load(self) -> None:
        if not self.file:
            return
        try:
            for d in json.loads(self.file.read_text(encoding="utf-8")):
                p = Player(**{k: v for k, v in d.items() if k in Player.__dataclass_fields__})
                if p.host != self.default_host:     # the configured one keeps KODI_NAME
                    p.static = False
                    self.by_host[p.host] = p
        except (OSError, ValueError, TypeError):
            pass

    def save(self) -> None:
        if not self.file:
            return
        try:
            self.file.write_text(json.dumps([asdict(p) for p in self.by_host.values()]), encoding="utf-8")
        except OSError as err:
            log.warning("Cannot save the player list: %s", err)

    def get(self, host: str | None) -> Player | None:
        return self.by_host.get(host or "")

    def register(self, host: str, name: str, port: int = 8080, ws_port: int = 9090,
                 problem: str = "", custom_name: bool = True, kind: str = "kodi") -> bool:
        """Record a Kodi announcing itself. True when the list shown in Home Assistant changes.
        custom_name False (Kodi's own device name, often just "Kodi"): the configured Kodi keeps
        its configured name."""
        name = (name or host).strip()[:40]
        p = self.by_host.get(host)
        if p is not None and p.static and not custom_name:
            name = p.name
        kind = kind if kind in ("kodi", "pi") else "kodi"
        if p is not None and p.static:
            kind = p.kind                   # the configured Kodi stays a Kodi
        changed = p is None or (p.name, p.port, p.ws_port, p.problem, p.kind) != (name, port, ws_port, problem, kind)
        if p is None:
            log.info("New %s player: %s (%s:%s)", kind, name, host, port)
            p = self.by_host[host] = Player(host, name, port, ws_port, kind=kind)
        p.name, p.port, p.ws_port, p.problem, p.kind = name, port, ws_port, problem, kind
        p.last_seen = time.time()
        if changed:
            self.save()
        return changed

    def leave(self, host: str, keep: str | None = None) -> bool:
        p = self.by_host.get(host)
        if p is None or p.static or host == keep:
            return False
        del self.by_host[host]
        log.info("Player left: %s (%s)", p.name, host)
        self.save()
        return True

    def expire(self, keep: str | None = None) -> bool:
        """Drop players not heard from in ttl seconds (never the configured one or `keep`)."""
        now = time.time()
        gone = [h for h, p in self.by_host.items()
                if not p.static and h != keep and now - p.last_seen > self.ttl]
        for h in gone:
            log.info("Player %s (%s) stopped announcing itself", self.by_host[h].name, h)
            del self.by_host[h]
        if gone:
            self.save()
        return bool(gone)

    def pairs(self) -> list[tuple[str, str]]:
        """(label, host) for every player, configured one first."""
        ps = sorted(self.by_host.values(), key=lambda p: (not p.static, p.name.lower()))
        return [(p.name, p.host) for p in ps]
