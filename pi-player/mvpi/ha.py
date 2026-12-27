"""Home Assistant: the data for the info panel (REST API, long-lived token), and pausing music."""

from __future__ import annotations

import asyncio
import io
import logging
from datetime import datetime, timezone

import aiohttp
from PIL import Image

log = logging.getLogger(__name__)


class HomeAssistant:
    def __init__(self, url: str, token: str, session: aiohttp.ClientSession, verify_ssl: bool = True):
        self.url = url.rstrip("/")
        self.session = session
        self.ssl = None if verify_ssl else False     # False: encrypted, certificate not checked
        self.headers = {"Authorization": f"Bearer {token}"}
        self._images: dict[str, Image.Image] = {}

    async def state(self, entity_id: str) -> dict | None:
        try:
            async with self.session.get(f"{self.url}/api/states/{entity_id}", headers=self.headers,
                                        ssl=self.ssl, timeout=aiohttp.ClientTimeout(total=5)) as r:
                return await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

    async def forecast(self, entity_id: str) -> dict:
        """Today's daily forecast (temperature = high, templow, precipitation_probability), or {}."""
        try:
            async with self.session.post(f"{self.url}/api/services/weather/get_forecasts?return_response",
                                         headers=self.headers, json={"entity_id": entity_id, "type": "daily"},
                                         ssl=self.ssl, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status != 200:
                    return {}
                body = await r.json()
            days = ((body.get("service_response") or {}).get(entity_id) or {}).get("forecast") or []
            return days[0] if days else {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError, TypeError):
            return {}

    async def entity_ids(self) -> list[str]:
        """Every entity id Home Assistant has (one larger request: used rarely)."""
        try:
            async with self.session.get(f"{self.url}/api/states", headers=self.headers, ssl=self.ssl,
                                        timeout=aiohttp.ClientTimeout(total=20)) as r:
                return [e["entity_id"] for e in await r.json()] if r.status == 200 else []
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
            return []

    async def states(self, ids: list[str]) -> dict[str, dict | None]:
        got = await asyncio.gather(*(self.state(i) for i in ids))
        return dict(zip(ids, got))

    async def call(self, domain: str, service: str, data: dict) -> bool:
        try:
            async with self.session.post(f"{self.url}/api/services/{domain}/{service}", headers=self.headers,
                                         json=data, ssl=self.ssl, timeout=aiohttp.ClientTimeout(total=10)) as r:
                return r.status < 300
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False

    async def image(self, path: str) -> Image.Image | None:
        """A picture HA serves (entity_picture), cached by URL."""
        if not path:
            return None
        if path not in self._images:
            url = path if path.startswith("http") else self.url + path
            try:
                async with self.session.get(url, headers=self.headers, ssl=self.ssl,
                                            timeout=aiohttp.ClientTimeout(total=10)) as r:
                    if r.status != 200:
                        return None
                    img = Image.open(io.BytesIO(await r.read()))
                    img.load()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                return None
            if len(self._images) > 20:
                self._images.pop(next(iter(self._images)))
            self._images[path] = img
        return self._images[path]


def _num(st: dict | None) -> float | None:
    try:
        return float(st["state"]) if st else None
    except (KeyError, TypeError, ValueError):
        return None


# PC Monitor's sensors. Home Assistant names entities after the sensor's display name, so a sensor can
# be "..._download" rather than "..._net_down": every spelling is tried, the first one found wins.
PC_KEYS = {"cpu": ("cpu",), "ram": ("ram",), "net_down": ("net_down", "download"),
           "net_up": ("net_up", "upload"), "top_cpu": ("top_cpu", "top_process_cpu"),
           "top_ram": ("top_ram", "top_process_ram"), "freq": ("cpu_freq", "cpu_frequency"), "swap": ("swap",),
           "procs": ("processes",), "boot": ("last_boot",)}
SERVER_KEYS = {"temp": ("cpu_temperature", "temp"), "load": ("load",)}    # only the Linux hosts have these


def pc_disk_ids(all_ids, prefix: str, disks: list[str]) -> dict[str, str]:
    """Disk letter -> its "used %" entity, found in Home Assistant's entity list: PC Monitor names them
    after the disk, e.g. sensor.hackintosh_disk_c_windows_used."""
    out = {}
    for d in disks:
        exact = f"{prefix}disk_{d}"
        cands = sorted(e for e in all_ids if e == exact or (e.startswith(exact + "_") and e.endswith("_used")))
        if d == "root" and f"{prefix}disk_used" in all_ids:      # "Disk / used": the slash leaves no name
            cands = [f"{prefix}disk_used"]
        if cands:
            out[d] = cands[0]
    return out


def pc_entities(prefix: str, disks: list[str], disk_ids: dict[str, str] | None = None) -> list[str]:
    disk_ids = disk_ids or {}
    return [prefix + n for names in PC_KEYS.values() for n in names] + \
           [disk_ids.get(d, f"{prefix}disk_{d}") for d in disks]


def server_entities(prefix: str) -> list[str]:
    """The sensors only PC Monitor on Linux has, besides pc_entities."""
    return [prefix + n for names in SERVER_KEYS.values() for n in names]


def _pick(st: dict, prefix: str, key: str) -> dict | None:
    for n in PC_KEYS.get(key) or SERVER_KEYS[key]:
        if st.get(prefix + n):
            return st[prefix + n]
    return None


def pc_from_states(st: dict[str, dict | None], prefix: str, disks: list[str],
                   disk_ids: dict[str, str] | None = None) -> dict | None:
    """The PC Monitor sensors (X:\\PC_Monitor) as the panel wants them; None when the PC is off."""
    disk_ids = disk_ids or {}
    cpu = _pick(st, prefix, "cpu")
    if not cpu or cpu.get("state") in (None, "unavailable", "unknown"):
        return None
    ram = _pick(st, prefix, "ram") or {}
    ra = ram.get("attributes") or {}
    out = {
        "cpu": _num(cpu), "cores": (cpu.get("attributes") or {}).get("cores") or [],
        "ram": _num(ram), "ram_used": ra.get("used_gb"), "ram_total": ra.get("total_gb"),
        "down": _num(_pick(st, prefix, "net_down")), "up": _num(_pick(st, prefix, "net_up")),
        "top_cpu": ((_pick(st, prefix, "top_cpu") or {}).get("attributes") or {}).get("processes") or [],
        "top_ram": ((_pick(st, prefix, "top_ram") or {}).get("attributes") or {}).get("processes") or [],
        "freq": _num(_pick(st, prefix, "freq")), "swap": _num(_pick(st, prefix, "swap")),
        "procs": _num(_pick(st, prefix, "procs")), "boot": (_pick(st, prefix, "boot") or {}).get("state"),
        "disks": [],
    }
    temp, load = _num(_pick(st, prefix, "temp")), _pick(st, prefix, "load")
    if temp is not None:
        out["temp"] = temp
    if _num(load) is not None:
        la = load.get("attributes") or {}
        out["load"] = [v for v in (_num(load), la.get("load_5"), la.get("load_15")) if v is not None]
    for d in disks:
        s = st.get(disk_ids.get(d, f"{prefix}disk_{d}"))
        if not s:
            continue
        a = s.get("attributes") or {}
        out["disks"].append({"mount": a.get("mount") or f"{d.upper()}:", "label": a.get("label") or "",
                             "used": _num(s), "free": a.get("free_gb"),
                             "total": a.get("total_gb")})
    return out


def _parse_time(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s) if s else None
    except ValueError:
        return None


def music_from_state(st: dict | None, now: datetime | None = None) -> dict | None:
    """A media_player (the Music Assistant player of this Pi) while it plays or is paused."""
    if not st or st.get("state") not in ("playing", "paused"):
        return None
    a = st.get("attributes") or {}
    pos = a.get("media_position")
    upd = _parse_time(a.get("media_position_updated_at"))
    if pos is not None and upd and st["state"] == "playing":
        pos = float(pos) + ((now or datetime.now(timezone.utc)) - upd).total_seconds()
    dur = a.get("media_duration")
    if pos is not None and dur:
        pos = min(float(pos), float(dur))
    return {"state": st["state"], "title": a.get("media_title") or "", "artist": a.get("media_artist") or "",
            "album": a.get("media_album_name") or "", "position": pos, "duration": dur,
            "picture": a.get("entity_picture") or "", "player": a.get("friendly_name") or "",
            "queue": a.get("active_queue") or ""}       # Music Assistant's queue id (its player id)


def weather_text(st: dict | None) -> str:
    if not st or st.get("state") in (None, "unavailable", "unknown"):
        return ""
    a = st.get("attributes") or {}
    t = a.get("temperature")
    cond = str(st["state"]).replace("partlycloudy", "partly cloudy").replace("-", " ")
    return f"{t:.0f} {a.get('temperature_unit', '°C')}, {cond}" if isinstance(t, (int, float)) else cond


def _local_hm(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        from datetime import datetime
        return datetime.fromisoformat(iso).astimezone().strftime("%H:%M")
    except ValueError:
        return ""


def weather_info(st: dict | None, sun: dict | None = None, fc: dict | None = None) -> dict | None:
    """Weather details for the gadget layout, from a weather entity, sun.sun and the day's forecast."""
    if not st or st.get("state") in (None, "unavailable", "unknown"):
        return None
    a = st.get("attributes") or {}
    sa = (sun or {}).get("attributes") or {}
    fc = fc or {}
    return {
        "cond": st.get("state"), "place": a.get("friendly_name", ""),
        "temp": a.get("temperature"), "unit": a.get("temperature_unit", "°C"),
        "feels": a.get("apparent_temperature"), "humidity": a.get("humidity"),
        "pressure": a.get("pressure"), "pressure_unit": a.get("pressure_unit", "hPa"),
        "wind": a.get("wind_speed"), "wind_unit": a.get("wind_speed_unit", "km/h"), "bearing": a.get("wind_bearing"),
        "visibility": a.get("visibility"), "visibility_unit": a.get("visibility_unit", "km"),
        "clouds": a.get("cloud_coverage"),
        "hi": fc.get("temperature"), "lo": fc.get("templow"), "precip": fc.get("precipitation_probability"),
        "sunrise": _local_hm(sa.get("next_rising")), "sunset": _local_hm(sa.get("next_setting")),
        "night": (sun or {}).get("state") == "below_horizon",
    }


PRINTER_KEYS = ("print_status", "print_progress", "time_remaining", "time_elapsed", "print_filename",
                "print_layer", "nozzle_temperature", "nozzle_target", "bed_temperature", "bed_target")


def printer_entities(prefix: str) -> list[str]:
    return [prefix + k for k in PRINTER_KEYS]


def printer_from_states(st: dict, prefix: str, printing: list[str]) -> dict | None:
    """The 3D printer (ankerctl sensors <prefix>print_status ...) while it prints, else None."""
    def val(k):
        s = st.get(prefix + k)
        v = s.get("state") if s else None
        return None if v in (None, "unknown", "unavailable", "") else v

    def num(k):
        try:
            return float(val(k))
        except (TypeError, ValueError):
            return None
    status = (val("print_status") or "").lower()
    if status not in [x.lower() for x in printing]:
        return None
    name = val("print_filename") or ""
    if name.lower().endswith(".gcode"):
        name = name[:-6]
    return {"status": status, "progress": num("print_progress"), "remaining": num("time_remaining"),
            "elapsed": num("time_elapsed"), "file": name, "layer": val("print_layer"),
            "nozzle": num("nozzle_temperature"), "nozzle_target": num("nozzle_target"),
            "bed": num("bed_temperature"), "bed_target": num("bed_target")}
