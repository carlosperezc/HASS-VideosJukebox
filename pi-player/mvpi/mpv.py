"""mpv, driven through its JSON IPC socket.

mpv runs for good in idle mode with a window (on the bare console: DRM/KMS, no desktop), so the
info panel overlay is on screen even when nothing plays. Videos are loaded with `loadfile`.
mpv is restarted if it dies.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger(__name__)


def rss_mb(pid: int) -> int:
    """Resident memory of a process in MB (0 if unknown, e.g. not on Linux)."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


class MpvError(Exception):
    pass


class Mpv:
    def __init__(self, args: list[str], socket_path: str,
                 on_event: Callable[[dict], Awaitable[None]] | None = None, max_rss_mb: int = 0):
        self.args = args
        self.max_rss_mb = max_rss_mb   # restart mpv above this (0: never); the Pi freezes when it swaps
        self.socket_path = socket_path
        self.on_event = on_event
        self.proc: asyncio.subprocess.Process | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._reader_task: asyncio.Task | None = None
        self.ready = asyncio.Event()
        self._planned = False          # restart() asked for this stop: come back at once, quietly

    async def run(self) -> None:
        """Keep mpv running; reconnect after a crash."""
        while True:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(self.socket_path)
            cmd = [*self.args, "--idle=yes", "--force-window=immediate",
                   f"--input-ipc-server={self.socket_path}"]
            log.info("Starting mpv: %s", " ".join(cmd))
            self.proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL)
            try:
                await self._connect()
                await self.command("observe_property", 1, "pause")
                self.ready.set()
                if self.on_event:
                    await self.on_event({"event": "mpv-started"})
                await self._wait_or_too_big()
            except Exception as err:  # noqa: BLE001
                log.error("mpv IPC failed: %s", err)
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
                await self.proc.wait()
            self.ready.clear()
            self._fail_pending(MpvError("mpv stopped"))
            planned, self._planned = self._planned, False
            if planned:
                log.info("mpv stopped for its planned restart")
            else:
                log.warning("mpv exited (code %s); restarting in 3 s", self.proc.returncode)
            if self.on_event:
                await self.on_event({"event": "mpv-stopped", "planned": planned})
            await asyncio.sleep(0.2 if planned else 3)

    def rss(self) -> int:
        """mpv's memory now, in MB (0 when it is not running)."""
        if self.proc is None or self.proc.returncode is not None:
            return 0
        return rss_mb(self.proc.pid)

    async def restart(self) -> None:
        """Stop mpv on purpose (at a quiet moment, to give back the memory it leaks): run() starts it
        again at once. Returns when the new mpv is ready (or after 15 s)."""
        if self.proc is None or self.proc.returncode is not None:
            return
        self._planned = True
        self.ready.clear()
        with contextlib.suppress(ProcessLookupError):
            self.proc.kill()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._back(), 15)

    async def _back(self) -> None:
        while self._planned or not self.ready.is_set():
            await asyncio.sleep(0.1)

    async def _wait_or_too_big(self) -> None:
        """Wait for mpv to end; kill it first if its memory passes max_rss_mb."""
        if not self.max_rss_mb:
            await self.proc.wait()
            return
        while self.proc.returncode is None:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.proc.wait(), 2)
                return
            mb = rss_mb(self.proc.pid)
            if mb > self.max_rss_mb:
                log.error("mpv uses %d MB (limit %d): restarting it", mb, self.max_rss_mb)
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
                await self.proc.wait()

    async def _connect(self) -> None:
        for _ in range(100):                       # mpv creates the socket a moment after starting
            if os.path.exists(self.socket_path):
                break
            if self.proc and self.proc.returncode is not None:
                raise MpvError("mpv exited at start")
            await asyncio.sleep(0.1)
        reader, self._writer = await asyncio.open_unix_connection(self.socket_path)
        self._reader_task = asyncio.create_task(self._read(reader))

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            rid = msg.get("request_id")
            if rid in self._pending:
                fut = self._pending.pop(rid)
                if not fut.done():
                    if msg.get("error") == "success":
                        fut.set_result(msg.get("data"))
                    else:
                        fut.set_exception(MpvError(str(msg.get("error"))))
            elif "event" in msg and self.on_event:
                try:
                    await self.on_event(msg)
                except Exception:  # noqa: BLE001
                    log.exception("mpv event handler failed for %s", msg.get("event"))

    def _fail_pending(self, err: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()

    async def command(self, *args: Any, timeout: float = 5) -> Any:
        if self._writer is None:
            raise MpvError("mpv is not running")
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._writer.write(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
        await self._writer.drain()
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    async def get(self, prop: str, default: Any = None) -> Any:
        try:
            return await self.command("get_property", prop)
        except MpvError:
            return default

    async def set(self, prop: str, value: Any) -> None:
        await self.command("set_property", prop, value)
