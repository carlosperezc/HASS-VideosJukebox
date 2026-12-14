import asyncio

from mvjukebox.kodi import Kodi, KodiError
from mvjukebox.matcher import Video
from tests.test_engine import make_engine


class ScanningKodi:
    """Kodi stand-in: busy for a few polls after VideoLibrary.Scan, then has one more video."""
    host = "headless"

    def __init__(self, busy_polls=2, fail=False):
        self.busy_polls, self.fail, self.calls = busy_polls, fail, []
        self.videos = [Video(1, "Old", ("A",), 1990, "")]

    async def call(self, method, params=None, timeout=None):
        self.calls.append(method)
        if method == "VideoLibrary.Scan":
            if self.fail:
                raise KodiError("unreachable")
            self.scanning = self.busy_polls
            self.videos = self.videos + [Video(2, "New", ("B",), 2026, "")]
            return "OK"
        if method == "XBMC.GetInfoBooleans":
            n = getattr(self, "scanning", 0)
            self.scanning = max(0, n - 1)
            return {"Library.IsScanningVideo": n > 0}

    is_scanning = Kodi.is_scanning
    scan_and_wait = Kodi.scan_and_wait

    async def music_videos(self):
        return self.videos


def test_scan_and_wait_polls_until_done():
    async def run():
        k = ScanningKodi(busy_polls=3)
        await k.scan_and_wait("smb://x/", poll=0.01)
        assert k.calls.count("VideoLibrary.Scan") == 1
        assert k.calls.count("XBMC.GetInfoBooleans") >= 4   # before + while busy + done
    asyncio.run(run())


def test_scan_then_refresh_uses_library_kodi(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path)
        lib = ScanningKodi(busy_polls=1)
        e.library_kodi = lib
        e.videos = {1: lib.videos[0]}
        refreshed = []

        async def fake_refresh():
            e.videos = {v.musicvideoid: v for v in await e._load_videos()}
            refreshed.append(True)
        e.safe_refresh = fake_refresh
        await e.scan_and_refresh()
        assert "VideoLibrary.Scan" in lib.calls and refreshed
        assert e.last_scan and e.last_scan_added == 1 and not e.scanning
    asyncio.run(run())


def test_failed_scan_still_refreshes(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path)
        e.library_kodi = ScanningKodi(fail=True)
        refreshed = []

        async def fake_refresh():
            refreshed.append(True)
        e.safe_refresh = fake_refresh
        await e.scan_and_refresh()
        assert refreshed and not e.scanning and e.last_scan == 0
    asyncio.run(run())
