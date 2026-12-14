"""Runs the user's video scraper (runscrapper.sh on the Docker server) over SSH.

The SSH key is restricted on the server side with a forced command, so it can only start that
script (under flock, so two runs never overlap). Whatever command we send is ignored."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from pathlib import Path

log = logging.getLogger(__name__)

BUSY_EXIT = 75   # what the forced command returns when a run is already in progress


class ScraperRunner:
    def __init__(self, target: str, key_file: Path, known_hosts: Path, log_file: Path,
                 timeout_hours: float = 3.0):
        self.target = target              # user@host, empty = scraper not configured
        self.key_file = key_file
        self.known_hosts = known_hosts
        self.log_file = log_file
        self.timeout = timeout_hours * 3600
        self.status = "idle"              # idle | running | ok | failed | busy | not configured
        self.started: float = 0
        self.finished: float = 0
        self.exit_code: int | None = None
        self.tail: deque[str] = deque(maxlen=15)

    @property
    def configured(self) -> bool:
        return bool(self.target) and self.key_file.is_file()

    def command(self) -> list[str]:
        return ["ssh", "-F", "/dev/null", "-i", str(self.key_file), "-T",
                "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", f"UserKnownHostsFile={self.known_hosts}",
                "-o", "ServerAliveInterval=60", "-o", "ConnectTimeout=15",
                self.target, "run"]

    async def run(self) -> bool:
        """Run the scraper to the end. Returns True when it ran (whatever its result)."""
        if self.status == "running":
            log.info("The video scraper is already running")
            return False
        if not self.configured:
            self.status = "not configured"
            log.warning("Video scraper not configured: set SCRAPER_SSH and put the key at %s", self.key_file)
            return False
        self.status, self.started, self.exit_code = "running", time.time(), None
        self.tail.clear()
        log.info("Starting the video scraper on %s", self.target)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("w", encoding="utf-8") as out:
            out.write(f"== video scraper started {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.command(), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            except OSError as err:
                self.status, self.finished = "failed", time.time()
                self.tail.append(f"cannot start ssh: {err}")
                log.error("Cannot start ssh: %s", err)
                return False

            async def pump() -> None:
                assert proc.stdout
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").rstrip()
                    out.write(line + "\n")
                    out.flush()
                    if line.strip():
                        self.tail.append(line[:200])
            try:
                await asyncio.wait_for(pump(), self.timeout)
                code = await proc.wait()
            except asyncio.TimeoutError:
                proc.kill()
                code = await proc.wait()
                self.tail.append(f"stopped after {self.timeout / 3600:.1f} h")
            self.exit_code = code
            self.finished = time.time()
            self.status = "ok" if code == 0 else "busy" if code == BUSY_EXIT else "failed"
            out.write(f"== finished {time.strftime('%Y-%m-%d %H:%M:%S')}, exit code {code}\n")
        log.info("Video scraper finished: %s (exit %s, %.0f s)", self.status, code, self.finished - self.started)
        return self.status != "busy"
