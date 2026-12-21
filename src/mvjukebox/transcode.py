"""Live conversion for the Pi screen players.

The Pi 2 decodes only H.264 in hardware, and most music videos are H.265. Each video is converted
while it plays: ffmpeg reads the original file (mounted read-only in the container) and writes
H.264 at the Pi's video size as MPEG-TS, which the caption server streams at /stream/<token>.ts.
Encoding uses the host's Intel GPU (VAAPI) when it works, else x264 on the CPU.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from mvjukebox.config import PiSettings

log = logging.getLogger(__name__)

CHUNK = 64 * 1024


def map_path(kodi_path: str, path_map: dict[str, str]) -> str | None:
    """Kodi's path of a file (smb://nas/MusicVideos/a/b.mkv) -> the path inside this container,
    using the longest matching prefix. None when no prefix matches (the file is not mounted)."""
    if not kodi_path or kodi_path.startswith("stack://"):
        return None
    best = ""
    for prefix in path_map:
        if kodi_path.startswith(prefix) and len(prefix) > len(best):
            best = prefix
    if not best:
        return None
    rest = kodi_path[len(best):]
    if "://" in best:                           # URLs may carry %20 and friends
        rest = unquote(rest)
    return path_map[best].rstrip("/") + "/" + rest.lstrip("/")


LRA = 11.0          # loudness range kept (LU)


def audio_filter(s: PiSettings, measured: dict | None = None) -> str:
    """The -af chain: the configured tone filters, then loudness normalization. With the file's
    measured loudness the correction is one even gain (linear); without, loudnorm levels it live."""
    parts = [s.audio_filter.strip().strip(",")] if s.audio_filter.strip() else []
    if s.loudness:
        ln = f"loudnorm=I={s.loudness:g}:TP={s.true_peak:g}:LRA={LRA:g}"
        if measured:
            ln += (":measured_I={input_i}:measured_TP={input_tp}:measured_LRA={input_lra}"
                   ":measured_thresh={input_thresh}:offset={target_offset}:linear=true").format(**measured)
        parts.append(ln)
    return ",".join(parts)


def ffmpeg_args(s: PiSettings, src: str, start: float = 0.0, vaapi: bool = False,
                measured: dict | None = None) -> list[str]:
    """The ffmpeg command line converting src (from `start` seconds) to an H.264 MPEG-TS stream."""
    if s.fit == "stretch":
        fit = f"scale=w={s.width}:h={s.height},setsar=1"
    else:
        fit = (f"scale=w={s.width}:h={s.height}:force_original_aspect_ratio=decrease"
               f":force_divisible_by=2")
        if s.fit != "keep":
            fit += f",pad={s.width}:{s.height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    args = [s.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if vaapi:
        args += ["-vaapi_device", s.vaapi_device]
    if start > 0:
        args += ["-ss", f"{start:.3f}"]          # before -i: fast seek
    args += ["-i", src, "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn"]
    if vaapi:
        args += ["-vf", f"{fit},format=nv12,hwupload", "-c:v", "h264_vaapi",
                 "-b:v", s.video_bitrate, "-maxrate", s.video_bitrate, "-g", "50"]
    else:
        args += ["-vf", f"{fit},format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                 "-profile:v", "high", "-level", "4.0", "-b:v", s.video_bitrate,
                 "-maxrate", s.video_bitrate, "-bufsize", "5M", "-g", "50"]
    af = audio_filter(s, measured)
    if af:
        args += ["-af", af]
    args += ["-c:a", "aac", "-b:a", s.audio_bitrate, "-ac", "2", "-ar", "48000",
             "-f", "mpegts", "-muxdelay", "0", "pipe:1"]
    return args


@dataclass
class StreamJob:
    src: str
    start: float
    created: float


class Transcoder:
    """Hands out stream tokens and runs ffmpeg for them."""

    def __init__(self, s: PiSettings, ttl: float = 600, loudness_file: Path | None = None):
        self.s = s
        self.ttl = ttl
        self.jobs: dict[str, StreamJob] = {}
        self._vaapi: bool | None = None if s.encoder == "auto" else s.encoder == "vaapi"
        self.running: set[asyncio.subprocess.Process] = set()
        self.loudness_file = loudness_file
        self.loud: dict[str, dict] = {}         # file -> its measured loudness (+ "mtime", "target")
        if loudness_file and loudness_file.is_file():
            try:
                self.loud = json.loads(loudness_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as err:
                log.warning("Cannot read %s: %s", loudness_file, err)
        self._to_measure: list[str] = []
        self._measuring: asyncio.Task | None = None

    # ------------------------------------------------------------------ loudness

    def measured(self, src: str) -> dict | None:
        """The file's measurement, if it is still valid (same file, same target)."""
        m = self.loud.get(src)
        try:
            ok = m and m.get("target") == self.s.loudness and m.get("mtime") == os.path.getmtime(src)
        except OSError:
            ok = False
        return m if ok else None

    def prepare(self, paths: list[str]) -> None:
        """Measure these files' loudness in the background, one at a time (the next videos)."""
        if not self.s.loudness:
            return
        for p in paths:
            if p and p not in self._to_measure and not self.measured(p):
                self._to_measure.append(p)
        if self._to_measure and (self._measuring is None or self._measuring.done()):
            self._measuring = asyncio.create_task(self._measure_queue())

    async def _measure_queue(self) -> None:
        while self._to_measure:
            src = self._to_measure.pop(0)
            if self.measured(src) or not Path(src).is_file():
                continue
            m = await self.measure(src)
            if m:
                self.loud[src] = m
                while len(self.loud) > 20000:
                    self.loud.pop(next(iter(self.loud)))
                self._save_loudness()

    async def measure(self, src: str) -> dict | None:
        """loudnorm's first pass over the file's audio: input_i, input_tp, input_lra, input_thresh, target_offset."""
        af = audio_filter(self.s)
        af = (af + ":" if af.endswith(f"LRA={LRA:g}") else af + ",loudnorm=") + "print_format=json"
        args = [self.s.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-vn", "-sn", "-dn",
                "-i", src, "-map", "0:a:0?", "-af", af, "-f", "null", "-"]
        t0 = time.monotonic()
        try:
            p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL,
                                                     stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(p.communicate(), 300)
        except (OSError, asyncio.TimeoutError) as e:
            log.info("Loudness of %s not measured: %s", Path(src).name, e)
            return None
        text = err.decode(errors="replace")
        try:
            data = json.loads(text[text.rindex("{"):text.rindex("}") + 1])
            m = {k: float(data[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
        except (ValueError, KeyError):
            log.info("Loudness of %s not measured (no audio?)", Path(src).name)
            return None
        if m["input_i"] < -70:                   # silence: nothing to correct
            return None
        m.update(mtime=os.path.getmtime(src), target=self.s.loudness)
        log.info("Loudness %s: %.1f LUFS (%.0f s to measure)", Path(src).name, m["input_i"], time.monotonic() - t0)
        return m

    def _save_loudness(self) -> None:
        if not self.loudness_file:
            return
        try:
            tmp = self.loudness_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.loud), encoding="utf-8")
            tmp.replace(self.loudness_file)
        except OSError as err:
            log.warning("Cannot save %s: %s", self.loudness_file, err)

    def new(self, src: str, start: float = 0.0) -> str:
        """A token for converting src from `start` seconds; the URL is <stream_url>/stream/<token>.ts."""
        now = time.time()
        for tok in [t for t, j in self.jobs.items() if now - j.created > self.ttl]:
            del self.jobs[tok]
        tok = secrets.token_urlsafe(12)
        self.jobs[tok] = StreamJob(src, max(0.0, start), now)
        return tok

    def url(self, token: str) -> str:
        return f"{self.s.stream_url}/stream/{token}.ts"

    async def vaapi(self) -> bool:
        """Whether VAAPI H.264 encoding works here (tried once: one second of a test picture)."""
        if self._vaapi is None:
            if not Path(self.s.vaapi_device).exists():
                self._vaapi = False
            else:
                args = [self.s.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                        "-vaapi_device", self.s.vaapi_device, "-f", "lavfi", "-i",
                        "testsrc=size=640x360:rate=25", "-t", "1", "-vf", "format=nv12,hwupload",
                        "-c:v", "h264_vaapi", "-f", "null", "-"]
                try:
                    p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL,
                                                             stderr=asyncio.subprocess.PIPE)
                    _, err = await asyncio.wait_for(p.communicate(), 30)
                    self._vaapi = p.returncode == 0
                    if not self._vaapi:
                        log.info("VAAPI encoding unavailable (%s); using x264", err.decode(errors="replace")[-200:].strip())
                except (OSError, asyncio.TimeoutError) as e:
                    log.info("VAAPI test failed (%s); using x264", e)
                    self._vaapi = False
            log.info("Live conversion uses %s", "the GPU (VAAPI)" if self._vaapi else "the CPU (x264)")
        return self._vaapi

    async def duration(self, src: str) -> float:
        """Length of a file in seconds (0 if ffprobe cannot tell)."""
        try:
            p = await asyncio.create_subprocess_exec(
                self.s.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                "default=noprint_wrappers=1:nokey=1", src,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(p.communicate(), 20)
            return float(out.decode().strip() or 0)
        except (OSError, ValueError, asyncio.TimeoutError):
            return 0.0

    async def stream(self, token: str) -> AsyncIterator[bytes] | None:
        """The converted bytes for a token, or None for an unknown token or a missing file."""
        job = self.jobs.get(token.removesuffix(".ts"))
        if job is None or not Path(job.src).is_file():
            if job is not None:
                log.warning("Video file not found in the container: %s", job.src)
            return None
        return self._run(job)

    async def _run(self, job: StreamJob) -> AsyncIterator[bytes]:
        vaapi = await self.vaapi()
        args = ffmpeg_args(self.s, job.src, job.start, vaapi, self.measured(job.src))
        log.debug("ffmpeg: %s", " ".join(args))
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        self.running.add(proc)
        sent = 0
        try:
            assert proc.stdout is not None
            while chunk := await proc.stdout.read(CHUNK):
                sent += len(chunk)
                yield chunk
        finally:
            self.running.discard(proc)
            if proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
            with contextlib.suppress(Exception):
                _, err = await asyncio.wait_for(proc.communicate(), 5)
                if proc.returncode not in (0, -9, 137, None) and err:
                    log.warning("ffmpeg failed on %s: %s", Path(job.src).name,
                                err.decode(errors="replace").strip()[-300:])
            log.debug("Stream of %s ended after %d kB", Path(job.src).name, sent // 1024)
