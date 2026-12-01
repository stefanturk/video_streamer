#!/usr/bin/env python3
"""Lab for the show-sound mux's picture hold (2026-11-30). Runs the app's exact mux_cmd as a separate process (the show is untouched):
a recorded TS paced at real time as the picture (timestamps rewritten to a steady 30 fps clock, optionally squeezed), and a real-time
s16le pump as the sound, started `--audio-late` seconds after the picture. Prints, per second, how long the picture and the sound were
held inside the mux.

  python3 tools/mux_lab.py FILE.ts [--secs 40] [--audio-late 1.0] [--squeeze 0.05 --squeeze-from 15 --squeeze-to 35]
"""
import argparse
import os
import shlex
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vsswitch import ts                       # noqa: E402
from vsswitch.core import Splitter            # noqa: E402
from vsapp.engine import mux_cmd              # noqa: E402

FPS, STEP = 30, 3000


def load_frames(path, n):
    sp, out = Splitter(), []
    with open(path, "rb") as fh:
        while len(out) < n:
            b = fh.read(1 << 20)
            if not b:
                break
            out += sp.feed(b)
    while out and not out[0].key:
        out.pop(0)
    return out[:n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--secs", type=float, default=40)
    ap.add_argument("--audio-late", type=float, default=0.0)
    ap.add_argument("--squeeze", type=float, default=0.0)
    ap.add_argument("--squeeze-from", type=float, default=1e9)
    ap.add_argument("--squeeze-to", type=float, default=1e9)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--cmd", default=None, help="a mux command to try instead, {fd} = the sound pipe")
    a = ap.parse_args()

    frames = load_frames(a.file, int(a.secs * FPS) + 10)
    r, w = os.pipe()
    p = subprocess.Popen(shlex.split(a.cmd.replace("{fd}", str(r)) if a.cmd else mux_cmd(a.ffmpeg, r)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         pass_fds=(r,))
    os.close(r)
    t0 = time.monotonic() + 0.2
    vin, vout, aout = [], [], []      # (wall, pts) ; vin wall per frame
    pump = {"t0": None}
    stop = threading.Event()

    def video():
        out_pts, cc, i = 90000.0, {}, 0
        while i < len(frames) and not stop.is_set():
            due = t0 + i / FPS
            d = due - time.monotonic()
            if d > 0:
                time.sleep(d)
            f = frames[i]
            el = i / FPS
            sq = a.squeeze if a.squeeze_from <= el < a.squeeze_to else 0.0
            delta = int(out_pts) - f.pts
            buf = []
            for pk in (f.psi if f.key else []) + f.packets:
                pid = ts.parse(pk).pid
                if ts.has_payload(pk):
                    cc[pid] = (cc.get(pid, -1) + 1) & 15
                buf.append(ts.rewrite(pk, delta, cc.get(pid, 0)))
            try:
                p.stdin.write(b"".join(buf)); p.stdin.flush()
            except OSError:
                break
            vin.append((time.monotonic(), int(out_pts)))
            out_pts += STEP * (1 - sq)
            i += 1
        stop.set()

    def sound():
        start = t0 + a.audio_late
        time.sleep(max(0, start - time.monotonic()))
        blk = b"\x10\x00" * 2 * 960          # 20 ms of a tiny DC, stereo s16
        pump["t0"] = time.monotonic(); n = 0
        while not stop.is_set():
            due = pump["t0"] + n * 0.02
            d = due - time.monotonic()
            if d > 0:
                time.sleep(d)
            try:
                os.write(w, blk)
            except OSError:
                break
            n += 1

    def read():
        buf = b""
        while True:
            c = p.stdout.read1(65536)
            if not c:
                break
            now = time.monotonic()
            buf += c
            k = len(buf) // 188 * 188
            for j in range(0, k, 188):
                pk = buf[j:j + 188]
                info = ts.parse(pk)
                o = info.payload_off
                if info.pusi and ts.has_payload(pk) and o + 14 <= 188 and pk[o:o + 3] == b"\x00\x00\x01" and pk[o + 7] & 0x80:
                    sid, pts = pk[o + 3], ts.decode_pts(pk[o + 9:o + 14])
                    (vout if 0xE0 <= sid <= 0xEF else aout).append((now, pts))
            buf = buf[k:]

    th = [threading.Thread(target=f, daemon=True) for f in (video, sound, read)]
    for t in th:
        t.start()
    th[0].join()
    time.sleep(1.0)
    n_before = len(vout)
    try:
        p.stdin.close()
    except OSError:
        pass
    os.close(w)
    th[2].join(timeout=5)
    p.kill()
    print(f"frames out before closing the input: {n_before}; after (everything ffmpeg still held): {len(vout)}")

    # picture hold: k-th frame out vs k-th frame in (copy: same order)
    # ffmpeg drops the frames it saw while starting up; with the input closed everything else came out, so the first frame out is
    # input frame j = (frames in - frames out)
    j = max(0, len(vin) - len(vout))
    k = min(len(vin) - j, len(vout))
    vh = [(vin[i + j][0] - t0, vout[i][0] - vin[i + j][0]) for i in range(k)]
    print(f"frames ffmpeg dropped while starting: {j}; first pts in {vin[0][1]}, first kept in {vin[j][1]}, first out {vout[0][1]}; out-(kept-first)= {vout[0][1]-(vin[j][1]-vin[0][1])}")
    # sound hold: an output audio PTS (relative to the first) was pumped at pump.t0 + that much
    ah = []
    if aout and pump["t0"]:
        a0 = aout[0][1]
        for wall, pts in aout:
            ah.append((wall - t0, wall - (pump["t0"] + ((pts - a0) & ts.MASK33) / 90000.0)))
    print(f"audio_late={a.audio_late} squeeze={a.squeeze} [{a.squeeze_from},{a.squeeze_to}) frames in={len(vin)} out={len(vout)} audio pes={len(aout)}")
    print(" sec  picture_hold  sound_hold(rel)")
    for s in range(int(a.secs)):
        v = [h for t, h in vh if s <= t < s + 1]
        au = [h for t, h in ah if s <= t < s + 1]
        print(f"{s:4d}  {statistics.median(v) if v else float('nan'):10.3f}  {statistics.median(au) if au else float('nan'):10.3f}")


if __name__ == "__main__":
    main()
