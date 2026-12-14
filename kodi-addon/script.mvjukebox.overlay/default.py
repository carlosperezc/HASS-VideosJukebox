"""MTV-style song caption: artist, "title" and year in the lower-left corner of the video.

Run by MV Jukebox with Addons.ExecuteAddon, params "key=value" (values URL-encoded):
artist, title, year, seconds, and optionally image, w, h: the caption already drawn by the
jukebox in its own font (a PNG to download, sized for a 1080-line screen). Without an image, or
if the download fails, the text is written with the skin's fonts.

The caption is a skinned dialog over the video (1280x720 coordinates); Kodi slides it in and out
with the dialog's open/close animations. Pressing a key on the remote takes it away at once. A new caption replaces one
still on screen. What happened last is left in Window(Home).Property(mvjukebox.debug), which
MV Jukebox can read over JSON-RPC.
"""

import json
import os
import sys
import time
import traceback
from urllib.parse import unquote
from urllib.request import urlopen

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

HOME = xbmcgui.Window(10000)
TOKEN = "mvjukebox.caption"
DEBUG = "mvjukebox.debug"
ADDON_PATH = xbmcaddon.Addon().getAddonInfo("path")
S = 720 / 1080.0          # dialog coordinates are 1280x720; the jukebox draws for 1080 lines

args = dict(a.split("=", 1) for a in sys.argv[1:] if "=" in a)


def arg(name, default=""):
    return unquote(args.get(name, default)).strip()


def debug(text):
    HOME.setProperty(DEBUG, "%s %s" % (time.strftime("%H:%M:%S"), text))


def download(url, how):
    """(path for Kodi to show, file to delete afterwards) for the caption PNG, or (None, None).
    how: "url" (default: Kodi loads the URL itself), "special" (downloaded, shown from
    special://temp/) or "native" (downloaded, shown from the OS path). On the Xbox only "url"
    shows the picture."""
    if how == "url":
        return url, None
    try:
        data = urlopen(url, timeout=3).read()
    except Exception as err:  # noqa: BLE001 - any network problem: fall back to the skin font
        debug("download failed: %r" % err)
        return None, None
    name = "mvjukebox-%s-%s" % (int(time.time()), url.rsplit("/", 1)[-1])
    special = "special://temp/" + name
    native = xbmcvfs.translatePath(special)
    with open(native, "wb") as f:
        f.write(data)
    return (native if how == "native" else special), native


def forget(url):
    """Drop a caption from Kodi's texture cache: each one is shown once, keeping them wastes space."""
    try:
        found = json.loads(xbmc.executeJSONRPC(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "Textures.GetTextures",
            "params": {"properties": ["url"], "filter": {"field": "url", "operator": "is", "value": url}}})))
        for t in found.get("result", {}).get("textures", []):
            xbmc.executeJSONRPC(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "Textures.RemoveTexture",
                                            "params": {"textureid": t["textureid"]}}))
    except Exception as err:  # noqa: BLE001 - only housekeeping
        debug("cache clean-up failed: %r" % err)


# remote keys that take the caption away (mouse moves and other noise do not)
KEYS = {1, 2, 3, 4, 7, 9, 10, 11, 12, 13, 14, 15, 18, 24, 68, 77, 78, 79, 92, 117, 122, 229}
IMAGE = 10


class Caption(xbmcgui.WindowXMLDialog):
    """Skinned dialog (resources/skins/Default/720p/mvjukebox-caption.xml): Kodi draws it over
    the playing video and runs the slide in/out itself (WindowOpen/WindowClose animations)."""

    size = None

    def onInit(self):
        if self.size:
            iw, ih = self.size
            img = self.getControl(IMAGE)
            img.setWidth(iw)
            img.setHeight(ih)
            img.setPosition(43, 720 - 63 - ih)

    def onAction(self, action):
        if action.getId() in KEYS:
            HOME.setProperty(TOKEN, "")      # a key: the caption goes away, the next key works


def main():
    artist, title, year = arg("artist"), arg("title"), arg("year")
    try:
        seconds = max(1.0, float(arg("seconds", "5")))
    except ValueError:
        seconds = 5.0
    if not (artist or title):
        debug("no text")
        return

    token = str(time.time())
    HOME.setProperty(TOKEN, token)          # an older caption still showing sees this and goes away

    how = arg("how", "url")
    image, tmp = download(arg("image"), how) if arg("image") else (None, None)

    dialog = Caption("mvjukebox-caption.xml", ADDON_PATH, "Default", "720p")
    if image:
        dialog.size = (int(int(arg("w", "800") or 800) * S), int(int(arg("h", "200") or 200) * S))
        dialog.setProperty("image", image)
    else:
        dialog.setProperty("artist", artist)
        dialog.setProperty("title", '"%s"' % title if title else "")
        dialog.setProperty("year", year)
    dialog.setProperty("label", arg("label"))
    xbmc.sleep(100)                          # let a caption still showing start sliding out
    dialog.show()
    debug("showing %s: %s - %s" % ("image (%s) %s" % (how, image) if image else "text", artist, title))

    monitor = xbmc.Monitor()
    end = time.time() + 0.6 + seconds
    while time.time() < end and HOME.getProperty(TOKEN) == token:
        if monitor.waitForAbort(0.1):
            break
    dialog.close()                           # plays the slide-out
    xbmc.sleep(600)
    del dialog
    if image and how == "url":
        forget(image)
    if tmp:
        try:
            os.remove(tmp)
        except OSError:
            pass
    if HOME.getProperty(TOKEN) == token:
        HOME.clearProperty(TOKEN)
    debug("done: %s - %s" % (artist, title))


try:
    main()
except Exception:  # noqa: BLE001 - leave the reason where MV Jukebox can read it
    debug("error: " + traceback.format_exc()[-900:])
    raise
