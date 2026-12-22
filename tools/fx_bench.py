#!/usr/bin/env python3
"""What each live effect costs this Mac (2026-12-21): run it while the Video Streamer app is open with cameras live (the Mac camera and a phone), on the program.

For each effect, in turn, it switches the effect on (the pulsing ones held "Always on" so the cost is steady, then put back as they were), waits for the stage to settle, and
watches for a while. The table says, per effect: CPU of the whole program (the app and every ffmpeg it started) and of the effect's own ffmpeg stage, in % of ONE core;
the worst lateness of the stage's picture; and the worst number of frames waiting in the engine's queue (late/dropped frames show up here first). The effects touch the stream
only, never a recording. Nothing is saved except the "Always on" settings it put back.

    python3 tools/fx_bench.py [--url http://127.0.0.1:9200] [--seconds 12] [--settle 4] [--only warp,melt]

A real run needs the app and live cameras; the parsing below is pure and tested (vsapp/tests/test_fx_bench.py)."""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from typing import Dict, List, Optional, Tuple

ORDER = ["neon", "cycle", "warp", "rgb", "melt", "classic", "softglow", "ripple", "ring", "aura", "bloom", "sparks"]
CPU_TIME = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$")     # ps cputime: [H:]MM:SS.ss


def cpu_seconds(text: str) -> Optional[float]:
    m = CPU_TIME.match((text or "").strip())
    if not m:
        return None
    h, mi, s = m.groups()
    return int(h or 0) * 3600 + int(mi) * 60 + float(s)


def parse_ps(text: str) -> Dict[int, Tuple[int, float, str]]:
    """`ps -axo pid=,ppid=,cputime=,command=` -> {pid: (ppid, cpu seconds, command)}."""
    out = {}
    for line in text.splitlines():
        f = line.split(None, 3)
        if len(f) < 4 or not f[0].isdigit() or not f[1].isdigit():
            continue
        c = cpu_seconds(f[2])
        if c is not None:
            out[int(f[0])] = (int(f[1]), c, f[3])
    return out


def tree(procs: Dict[int, Tuple[int, float, str]], root: int) -> List[int]:
    kids: Dict[int, List[int]] = {}
    for pid, (pp, _, _) in procs.items():
        kids.setdefault(pp, []).append(pid)
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        if p in procs:
            out.append(p)
        todo += kids.get(p, [])
    return out


def is_stage(cmd: str) -> bool:
    """The program stage's ffmpeg (the one that carries the filter and the logo): it listens for typed commands every 0.02 s."""
    return "ffmpeg" in cmd and "-stats_period" in cmd and "-filter_complex" in cmd


def cpu_split(procs: Dict[int, Tuple[int, float, str]], root: int) -> Tuple[float, float]:
    """(cpu seconds so far of everything under `root` including it, of the stage ffmpeg alone)."""
    pids = tree(procs, root)
    return sum(procs[p][1] for p in pids), sum(procs[p][1] for p in pids if is_stage(procs[p][2]))


def percent(before: float, after: float, wall: float) -> float:
    return round(100.0 * max(0.0, after - before) / wall, 1) if wall > 0 else 0.0


def worst(samples: List[dict], key: str) -> Optional[float]:
    v = [s[key] for s in samples if s.get(key) is not None]
    return max(v) if v else None


def samples_of(live: dict) -> List[dict]:
    """The health history's columns and rows (/api/health) as one dict per sample."""
    cols = live.get("columns") or []
    return [dict(zip(cols, r)) for r in live.get("rows") or []]


def table(rows: List[dict]) -> str:
    head = f"{'effect':<14}{'program CPU %':>14}{'stage CPU %':>13}{'worst late s':>14}{'worst queue frames':>20}"
    lines = [head, "-" * len(head)]
    for r in rows:
        f = lambda v, d=1: "-" if v is None else f"{v:.{d}f}"
        lines.append(f"{r['name']:<14}{f(r['cpu']):>14}{f(r['stage']):>13}{f(r['late'], 2):>14}{f(r['queue'], 0):>20}")
    return "\n".join(lines)


def _get(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read())


def _post(url: str, body: dict):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read()


def app_pid(port: int) -> Optional[int]:
    r = subprocess.run(["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"], capture_output=True, text=True)
    return int(r.stdout.split()[0]) if r.stdout.split() else None


def snapshot(pid: int) -> Dict[int, Tuple[int, float, str]]:
    return parse_ps(subprocess.run(["ps", "-axo", "pid=,ppid=,cputime=,command="], capture_output=True, text=True).stdout)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:9200")
    ap.add_argument("--seconds", type=float, default=12.0, help="how long to watch each effect")
    ap.add_argument("--settle", type=float, default=4.0, help="how long to wait after switching it on")
    ap.add_argument("--only", default="", help="comma list of effect ids (default: all)")
    a = ap.parse_args(argv)
    port = int(re.search(r":(\d+)", a.url.split("//", 1)[-1]).group(1))
    try:
        st = _get(a.url + "/state")
    except Exception as e:
        print(f"Cannot reach the app at {a.url} ({e}). Open Video Streamer first.", file=sys.stderr)
        return 2
    fl = st.get("filters") or {}
    if not fl.get("available"):
        print("Effects are not available on this machine (Mac only).", file=sys.stderr)
        return 2
    pid = app_pid(port)
    if pid is None:
        print(f"Nothing is listening on port {port}.", file=sys.stderr)
        return 2
    items = {i["id"]: i for i in fl.get("items", [])}
    ids = [i for i in (a.only.split(",") if a.only else ORDER) if i in items]
    rows = []
    holds = {i: bool(items[i].get("hold")) for i in ids}
    try:
        for name in [None] + ids:
            if name is None:
                _post(a.url + "/api/filter", {"id": None})
            else:
                if items[name]["kind"] == "curve":
                    _post(a.url + "/api/filter/set", {"id": name, "hold": True})          # a pulse would be a different cost every moment: hold it on
                _post(a.url + "/api/filter", {"id": name})
            time.sleep(a.settle)
            t0, p0 = time.time(), snapshot(pid)
            time.sleep(a.seconds)
            t1, p1 = time.time(), snapshot(pid)
            (c0, s0), (c1, s1) = cpu_split(p0, pid), cpu_split(p1, pid)
            try:
                live = samples_of(_get(f"{a.url}/api/health?since={t0}"))                   # rows are stamped with the wall clock
            except Exception:
                live = []
            rows.append({"name": "(none)" if name is None else items[name]["name"], "cpu": percent(c0, c1, t1 - t0), "stage": percent(s0, s1, t1 - t0),
                         "late": worst(live, "lag_logo_s"), "queue": (worst(live, "q_engine_s") or 0) * 30 if live else None})
    finally:
        try:
            _post(a.url + "/api/filter", {"id": None})
            for i, h in holds.items():
                if items[i]["kind"] == "curve":
                    _post(a.url + "/api/filter/set", {"id": i, "hold": h})                 # put "Always on" back as it was
        except Exception as e:
            print(f"Could not put the effects back as they were ({e}): turn them off by hand.", file=sys.stderr)
    print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
