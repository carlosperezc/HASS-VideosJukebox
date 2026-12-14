import asyncio
import sys

from mvjukebox.scraper import BUSY_EXIT, ScraperRunner
from tests.test_engine import make_engine


def runner(tmp_path, code: str, configured=True):
    key = tmp_path / "ssh" / "key"
    if configured:
        key.parent.mkdir(parents=True, exist_ok=True)
        key.write_text("k")
    r = ScraperRunner("admin@host", key, tmp_path / "kh", tmp_path / "scraper.log")
    r.command = lambda: [sys.executable, "-c", code]          # stands in for ssh + the forced command
    return r


def test_ok_failed_busy_unconfigured(tmp_path):
    async def run():
        r = runner(tmp_path, "print('Downloading 3 videos'); print('All folders processed.')")
        assert await r.run() and r.status == "ok" and r.exit_code == 0
        assert list(r.tail)[-1] == "All folders processed."
        assert "All folders processed." in (tmp_path / "scraper.log").read_text()

        r = runner(tmp_path, "import sys; print('boom'); sys.exit(2)")
        assert await r.run() and r.status == "failed" and r.exit_code == 2

        r = runner(tmp_path, f"import sys; sys.exit({BUSY_EXIT})")
        assert not await r.run() and r.status == "busy"

        r = runner(tmp_path / "x", "print(1)", configured=False)
        assert not await r.run() and r.status == "not configured"
    asyncio.run(run())


def test_engine_scans_after_scraper(tmp_path):
    async def run():
        e, _ = make_engine(tmp_path)
        e.scraper = runner(tmp_path, "print('done')")
        seen, scanned = [], []

        async def pub():
            seen.append(e.scraper.status)
        e._publish_cb = pub

        async def scan():
            scanned.append(True)
        e.scan_and_refresh = scan
        await e.run_scraper()
        assert "running" in seen and seen[-1] == "ok" and scanned == [True]

        e.scraper = runner(tmp_path, f"import sys; sys.exit({BUSY_EXIT})")
        scanned.clear()
        await e.run_scraper()                      # someone else's run: no extra scan
        assert scanned == []
    asyncio.run(run())
