"""Registers this Kodi with MV Jukebox, so Home Assistant can pick it as the player.

Runs in the background from Kodi's start. Every minute it sends POST <jukebox>/register with this
Kodi's name and ports (the jukebox takes the address from the connection), and tells the jukebox
when Kodi closes. The jukebox address is the add-on setting "Jukebox address", e.g.
http://192.168.1.20:8199 (the same as the jukebox's CAPTION_URL). The last result is left in
Window(Home).Property(mvjukebox.register).
"""

import json
import time
from urllib.request import Request, urlopen

import xbmc
import xbmcaddon
import xbmcgui

HOME = xbmcgui.Window(10000)
STATUS = "mvjukebox.register"
EVERY = 60


def rpc(method, params=None):
    req = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        req["params"] = params
    try:
        return json.loads(xbmc.executeJSONRPC(json.dumps(req))).get("result")
    except ValueError:
        return None


def kodi_setting(name):
    res = rpc("Settings.GetSettingValue", {"setting": name})
    return res.get("value") if isinstance(res, dict) else None


def status(text):
    HOME.setProperty(STATUS, "%s %s" % (time.strftime("%H:%M:%S"), text))


def announce(url, leaving=False):
    addon = xbmcaddon.Addon()                  # read again: the settings may have changed
    custom = addon.getSettingString("player_name").strip()
    body = {"name": custom or xbmc.getInfoLabel("System.FriendlyName") or "Kodi",
            "custom_name": bool(custom),
            "port": kodi_setting("services.webserverport") or 8080, "ws_port": 9090}
    problems = []
    if kodi_setting("services.webserver") is False:
        problems.append("HTTP remote control is off")
    if kodi_setting("services.esallinterfaces") is False:
        problems.append("remote control from other systems is off")
    body["problem"] = "; ".join(problems)
    if leaving:
        body["leaving"] = True
    req = Request(url.rstrip("/") + "/register", data=json.dumps(body).encode("utf-8"),
                  headers={"Content-Type": "application/json"})
    try:
        answer = json.loads(urlopen(req, timeout=5).read().decode("utf-8") or "{}")
        status("%s as %s%s%s" % ("left" if leaving else "registered", body["name"],
                                 " (playing here)" if answer.get("selected") else "",
                                 " - " + body["problem"] if body["problem"] else ""))
    except Exception as err:  # noqa: BLE001 - the jukebox may be down: try again next time
        status("cannot reach %s: %r" % (url, err))


class Monitor(xbmc.Monitor):
    def __init__(self):
        super().__init__()
        self.changed = False

    def onSettingsChanged(self):
        self.changed = True


def main():
    monitor = Monitor()
    url = ""
    while not monitor.abortRequested():
        url = xbmcaddon.Addon().getSettingString("jukebox_url").strip()
        if url:
            announce(url)
        else:
            status("no jukebox address in the add-on settings")
        monitor.changed = False
        for _ in range(EVERY):
            if monitor.waitForAbort(1) or monitor.changed:
                break
    if url:
        announce(url, leaving=True)


main()
