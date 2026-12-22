"""The bar screen as one of lcd_notifier's displays (X:\\lcd_notifier, LCD_Display docs/MULTI_DISPLAY.md).

It announces itself (retained) on <announce>/<id> like the LCD displays: protocol 2, feature
"alert_v2", so lcd_notifier sends it semantic alerts {"title", "text", "level", "icon", "duration"}.
<topic>/status is "online" while connected ("offline" as the last will). Each <topic>/cmd/alert
becomes a banner on the screen. Pages, variables and other commands are ignored; lcd_notifier
sends this display only what its config routes to it (alerts.devices, printer.devices ...).
lcd_notifier's summary (retained JSON on its summary.topic: systems, problems, backups) feeds the
"Home lab" page.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger("lcdbus")

LEVELS = ("info", "ok", "warn", "alarm")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
VAR_RE = re.compile(r"\{[A-Za-z0-9_]+\}")   # display variables: this screen holds none


@dataclass
class Alert:
    title: str
    text: str           # lines joined with " · "
    level: str          # info / ok / warn / alarm
    seconds: float
    icon: str = ""      # weather (sun rain ...) or status (ok warn alarm door door_open shield ...)
    color: str = ""     # "#rrggbb": accent instead of the level's (lcd_notifier reminders: the bin's colour)


def parse_alert(payload: bytes | str) -> Alert | None:
    """An alert command (protocol 1 or 2) as a banner, or None when there is nothing to show."""
    raw = payload.decode(errors="replace") if isinstance(payload, bytes) else payload
    try:
        b = json.loads(raw)
    except ValueError:
        b = {"text": raw}
    if not isinstance(b, dict):
        b = {"text": str(b)}
    lines = [ln.strip() for ln in VAR_RE.sub("", str(b.get("text") or "")).splitlines()]
    lines = [ln for ln in lines if ln]
    title = str(b.get("title") or "").strip()
    if not title and not lines:
        return None                       # a widgets-only alert: nothing this screen can draw
    if not title:
        title, lines = lines[0], lines[1:]
    level = str(b.get("level") or "info").lower()
    try:
        secs = float(b.get("duration") or 15)
    except (TypeError, ValueError):
        secs = 15.0
    color = str(b.get("color") or "").strip()
    return Alert(title, "  ·  ".join(lines), level if level in LEVELS else "info", max(3.0, min(secs, 120.0)),
                 str(b.get("icon") or "").strip().lower(), color if COLOR_RE.fullmatch(color) else "")


def announcement(ident: str, name: str, topic: str, width: int, height: int) -> dict:
    return {"id": ident, "name": name, "topic": topic, "proto": 2, "features": ["alert_v2"],
            "screen": {"type": "colour", "width": width, "height": height}, "model": "mvpi"}


class LcdBus:
    """MQTT client (paho, in its own thread). on_alert is called from that thread."""

    def __init__(self, host: str, port: int, user: str, password: str, ident: str, name: str,
                 announce: str, topic: str, size: tuple[int, int], on_alert: Callable[[Alert], None],
                 summary_topic: str = "", on_summary: Callable[[dict], None] | None = None,
                 group_topic: str = "lcd/global"):
        self.host, self.port = host, port
        self.user, self.password = user, password
        self.ident, self.name = ident, name
        self.announce_topic = f"{announce.rstrip('/')}/{ident}"
        self.topic = (topic or f"lcd/{ident}").rstrip("/")
        self.size = size
        self.on_alert = on_alert
        self.summary_topic = summary_topic
        self.group_topic = (group_topic or "").rstrip("/")   # every display's alerts (HA's text alerts)
        self.on_summary = on_summary
        self.client = None
        self.extra: list[tuple[str, Callable[[str, bytes], None]]] = []   # (topic prefix, handler): other users
        self.on_connected: list[Callable[[], None]] = []                  # called after each (re)connect

    def listen(self, prefix: str, handler: Callable[[str, bytes], None]) -> None:
        """Every message under prefix (subscribed as prefix#) goes to handler(topic, payload)."""
        self.extra.append((prefix, handler))

    def publish(self, topic: str, payload: str, retain: bool = True, qos: int = 0) -> None:
        c = self.client
        if c is not None and c.is_connected():
            c.publish(topic, payload, qos=qos, retain=retain)

    def connected(self) -> bool:
        return self.client is not None and self.client.is_connected()

    def start(self) -> None:
        import paho.mqtt.client as mqtt
        try:
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"mvpi-{self.ident}")
        except AttributeError:                       # paho 1.x
            c = mqtt.Client(client_id=f"mvpi-{self.ident}")
        if self.user:
            c.username_pw_set(self.user, self.password)
        c.will_set(self.topic + "/status", "offline", qos=1, retain=True)
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        c.on_disconnect = lambda *a: log.warning("MQTT disconnected")
        c.reconnect_delay_set(2, 60)
        c.connect_async(self.host, self.port, keepalive=60)
        c.loop_start()
        self.client = c
        log.info("MQTT: %s as display %r on %s", self.host, self.name, self.topic)

    def stop(self) -> None:
        c, self.client = self.client, None
        if c:
            try:
                c.publish(self.topic + "/status", "offline", qos=1, retain=True).wait_for_publish(2)
            except Exception:                        # not connected: the last will says it
                pass
            c.disconnect()
            c.loop_stop()

    def _on_connect(self, client, userdata, flags, rc, props=None) -> None:
        if getattr(rc, "is_failure", rc != 0):
            log.warning("MQTT connect refused: %s (check MQTT_USER / MQTT_PASS in mvpi.env)", rc)
            return
        client.subscribe(self.topic + "/cmd/alert", qos=1)
        if self.group_topic:
            client.subscribe(self.group_topic + "/cmd/alert", qos=1)
        if self.summary_topic and self.on_summary:
            client.subscribe(self.summary_topic, qos=1)
        client.publish(self.announce_topic, json.dumps(announcement(self.ident, self.name, self.topic, *self.size)),
                       qos=1, retain=True)
        client.publish(self.topic + "/status", "online", qos=1, retain=True)
        for prefix, _ in self.extra:
            client.subscribe(prefix + "#", qos=1)
        log.info("MQTT connected, announced on %s", self.announce_topic)
        for f in self.on_connected:
            try:
                f()
            except Exception:  # noqa: BLE001
                log.exception("MQTT on_connected")

    def _on_message(self, client, userdata, msg) -> None:
        for prefix, handler in self.extra:
            if msg.topic.startswith(prefix):
                handler(msg.topic, msg.payload)
                return
        if msg.topic == self.summary_topic:
            try:
                body = json.loads(msg.payload)
            except ValueError:
                log.warning("bad summary on %s", msg.topic)
                return
            if isinstance(body, dict) and self.on_summary:
                self.on_summary(body)
            return
        try:
            a = parse_alert(msg.payload)
        except Exception:
            log.exception("bad alert")
            return
        if a:
            log.info("alert [%s] %s: %s", a.level, a.title, a.text)
            self.on_alert(a)
