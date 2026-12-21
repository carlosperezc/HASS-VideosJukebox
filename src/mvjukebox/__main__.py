"""Entry point.

    mv-jukebox                 run the service
    mv-jukebox --report        match every playlist once, print coverage and missing songs, exit
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal

from mvjukebox.caption import CaptionServer
from mvjukebox.config import load_settings
from mvjukebox.engine import Engine
from mvjukebox.ha_mqtt import HAMqtt
from mvjukebox.kodi import Kodi
from mvjukebox.ma import MusicAssistant
from mvjukebox.pi import PiClient
from mvjukebox.transcode import Transcoder

log = logging.getLogger("mvjukebox")


async def report(show_missing: int) -> None:
    s = load_settings()
    kodi = Kodi(s.kodi_host, s.kodi_port, s.kodi_ws_port, s.kodi_user, s.kodi_pass)
    ma = MusicAssistant(s.ma_url, s.ma_token)

    async def nop() -> None:
        return None

    engine = Engine(s, kodi, ma, nop, library_kodi=library_kodi(s))
    try:
        await engine.refresh()
    finally:
        await kodi.aclose()
        await ma.aclose()
    print(f"\n{'Playlist':32} {'videos':>7} {'tracks':>7} {'%':>6}")
    for st in sorted(engine.playlist_stats.values(), key=lambda x: x.name.lower()):
        pct = 100 * st.matched / st.total if st.total else 0
        print(f"{st.name[:32]:32} {st.matched:7} {st.total:7} {pct:6.1f}")
    print(f"\n{'Mix':32} {'unique videos':>14}")
    for m in engine.mixes.values():
        print(f"{m.name[:32]:32} {len(m.video_ids):14}")
    print(f"\nBumper files: {len(engine.bumper_files)}")
    if show_missing:
        for st in engine.playlist_stats.values():
            if st.missing:
                print(f"\n-- {st.name}: first {min(show_missing, len(st.missing))} of {len(st.missing)} missing")
                for m in st.missing[:show_missing]:
                    print("   ", m)


def library_kodi(s) -> Kodi | None:
    if s.kodi_library_host and s.kodi_library_host != s.kodi_host:
        return Kodi(s.kodi_library_host, s.kodi_library_port, user=s.kodi_user, password=s.kodi_pass)
    return None


async def run() -> None:
    s = load_settings()
    kodi = Kodi(s.kodi_host, s.kodi_port, s.kodi_ws_port, s.kodi_user, s.kodi_pass)
    lib_kodi = library_kodi(s)
    ma = MusicAssistant(s.ma_url, s.ma_token)
    ha: HAMqtt | None = None

    async def publish() -> None:
        if ha:
            await ha.publish_state()

    transcoder = Transcoder(s.pi, loudness_file=s.data_dir / "loudness.json",
                            bars_file=s.data_dir / "bars.json")

    def make_kodi(p):
        if p.kind == "pi":     # Pi screen player: same interface, videos converted live
            if not s.pi.stream_url:
                log.error("A Pi player needs STREAM_URL (or CAPTION_URL): how the Pi reaches this jukebox")
            return PiClient(p.host, p.port, lambda item: engine.resolve(item), transcoder, s.pi.path_map)
        return Kodi(p.host, p.port, p.ws_port, s.kodi_user, s.kodi_pass)

    engine = Engine(s, kodi, ma, publish, library_kodi=lib_kodi, make_kodi=make_kodi)
    ha = HAMqtt(s, engine)
    si = s.song_info
    engine.captions = CaptionServer(si.font, si.public_url, si.port, si.blur)
    engine.captions.on_register = engine.on_register
    engine.captions.on_stream = transcoder.stream
    await engine.resume_player()      # the Kodi chosen last, if it is still on the list

    # First library load. Never block startup on it: if Kodi or Music Assistant is down, the
    # device still appears in Home Assistant (unavailable) and the refresh loop retries every minute.
    try:
        await engine.refresh()
    except Exception as err:  # noqa: BLE001
        log.error("Initial library load failed (%s); retrying every minute", err)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    tasks = [
        asyncio.create_task(ha.run(), name="mqtt"),
        asyncio.create_task(engine.refresh_loop(), name="refresh"),
        asyncio.create_task(engine.captions.run(), name="captions"),
        asyncio.create_task(engine.players_loop(), name="players"),
    ]
    if engine._listen_task is None:
        engine.start_listening()
    await stop.wait()
    log.info("Shutting down")
    for t in tasks:
        t.cancel()
    await engine.stop_listening()
    await asyncio.gather(*tasks, return_exceptions=True)
    await engine.kodi.aclose()
    if lib_kodi:
        await lib_kodi.aclose()
    await ma.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="mv-jukebox")
    parser.add_argument("--report", action="store_true", help="match playlists once, print coverage, exit")
    parser.add_argument("--missing", type=int, default=0, help="with --report: list up to N missing songs per playlist")
    args = parser.parse_args()
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(report(args.missing) if args.report else run())


if __name__ == "__main__":
    main()
