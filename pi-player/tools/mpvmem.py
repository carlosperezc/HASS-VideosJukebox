#!/usr/bin/env python3
"""Watch mpv's memory on the Pi player, to find what makes it grow.

  mpvmem.py log      one line in the log: time, mpv's memory, what is on screen (run every minute
                     by mpvmem.timer)
  mpvmem.py report   what grew it: MB per hour by page, by decoder, by video, and the restarts

Log: /var/log/mpvmem.csv (about 100 kB a day). Reads mpv over its socket and the player's /status.
"""
import csv
import json
import os
import socket
import sys
import time
import urllib.request
from collections import defaultdict

LOG = os.environ.get("MPVMEM_LOG", "/var/log/mpvmem.csv")
SOCK = "/run/mvpi/mpv.sock"
STATUS = "http://127.0.0.1:8090/status"
FIELDS = ["ts", "pid", "rss_mb", "mode", "state", "video", "hwdec", "codec", "size"]


def mpv_pid() -> int:
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                with open(f"/proc/{d}/comm") as f:
                    if f.read().strip() == "mpv":
                        return int(d)
            except OSError:
                pass
    return 0


def rss_mb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return 0


def mpv_props(*names: str) -> dict:
    out = {}
    try:
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(2)
        s.connect(SOCK)
        for i, n in enumerate(names, 1):
            s.sendall((json.dumps({"command": ["get_property", n], "request_id": 900 + i}) + "\n").encode())
        buf, want = b"", len(names)
        while want:
            buf += s.recv(65536)
            *lines, buf = buf.split(b"\n")
            for ln in lines:
                m = json.loads(ln)
                rid = m.get("request_id")
                if rid and 900 < rid <= 900 + len(names):
                    out[names[rid - 901]] = m.get("data")
                    want -= 1
        s.close()
    except (OSError, ValueError):
        pass
    return out


def log() -> None:
    pid = mpv_pid()
    st = {}
    try:
        with urllib.request.urlopen(STATUS, timeout=3) as r:
            st = json.load(r)
    except (OSError, ValueError):
        pass
    v = st.get("video") or {}
    p = mpv_props("hwdec-current", "video-codec", "width", "height") if v else {}
    row = {"ts": int(time.time()), "pid": pid, "rss_mb": rss_mb(pid) if pid else 0,
           "mode": st.get("mode", "?"), "state": st.get("state", "?"),
           "video": f"{v.get('artist', '')} – {v.get('title', '')}" if v else "",
           "hwdec": p.get("hwdec-current") or "", "codec": (p.get("video-codec") or "").split(" ")[0],
           "size": f"{p.get('width')}x{p.get('height')}" if p.get("width") else ""}
    new = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def report() -> None:
    with open(LOG, newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) < 2:
        print("Not enough data yet.")
        return
    by = {k: defaultdict(lambda: [0.0, 0.0]) for k in ("mode", "hwdec", "codec", "size", "video")}
    restarts, peak = [], 0
    for a, b in zip(rows, rows[1:]):
        if a["pid"] != b["pid"]:
            restarts.append((time.strftime("%m-%d %H:%M", time.localtime(int(b["ts"]))), a["rss_mb"]))
            continue
        dt = (int(b["ts"]) - int(a["ts"])) / 3600
        if not 0 < dt < 0.1:                      # a gap (Pi off, timer stopped): skip
            continue
        dmb = int(b["rss_mb"]) - int(a["rss_mb"])
        peak = max(peak, int(b["rss_mb"]))
        for k in by:
            key = a[k] or "-"
            by[k][key][0] += dmb
            by[k][key][1] += dt
    t0, t1 = (time.strftime("%m-%d %H:%M", time.localtime(int(r["ts"]))) for r in (rows[0], rows[-1]))
    print(f"{t0} to {t1}, {len(rows)} samples, peak {peak} MB, now {rows[-1]['rss_mb']} MB")
    for k in ("mode", "hwdec", "codec", "size"):
        print(f"\nMB per hour by {k}:")
        for key, (mb, h) in sorted(by[k].items(), key=lambda x: -x[1][1]):
            print(f"  {key[:30]:30} {mb / h:+7.1f} MB/h  over {h:5.1f} h")
    vids = [(mb / h, mb, h, key) for key, (mb, h) in by["video"].items() if key != "-" and h > 0.03]
    vids.sort(reverse=True)
    print("\nVideos that grew it most (MB/h, MB, minutes):")
    for rate, mb, h, key in vids[:8]:
        print(f"  {rate:+7.1f} {mb:+5.0f} {h * 60:4.0f}  {key[:60]}")
    print(f"\nRestarts ({len(restarts)}):", ", ".join(f"{t} at {mb} MB" for t, mb in restarts[-10:]) or "none")


if __name__ == "__main__":
    {"log": log, "report": report}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: print(__doc__))()
