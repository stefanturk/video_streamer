"""Offline check (Mac, no Pi): how the show-sound mux (engine.mux_cmd) reacts when the picture stops for GAP seconds with
continuous timestamps, as when the featured angle drops. Usage: python3 tools/mux_gap_repro.py GAP_SECONDS [out.ts].
Prints the stalls in the mux output."""
import os, subprocess, sys, threading, time, math, struct, shlex
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vsapp.engine import mux_cmd
FF = "ffmpeg"
GAP = float(sys.argv[1]) if len(sys.argv) > 1 else 3.0
OUT = sys.argv[2] if len(sys.argv) > 2 else "/tmp/gap_out.ts"
ar, aw = os.pipe()
mux = subprocess.Popen(shlex.split(mux_cmd(FF, ar)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=(ar,), stderr=subprocess.DEVNULL)
os.close(ar)
t0 = time.monotonic()
log = []
def reader():
    f = open(OUT, "wb")
    while True:
        b = os.read(mux.stdout.fileno(), 65536)
        if not b: break
        log.append((time.monotonic() - t0, len(b))); f.write(b)
    f.close()
def vid(offset, secs):
    p = subprocess.Popen([FF, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25", "-t", str(secs),
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-bf", "0", "-output_ts_offset", str(offset), "-f", "mpegts", "pipe:1"], stdout=subprocess.PIPE)
    while True:
        b = p.stdout.read(4096)
        if not b: break
        mux.stdin.write(b); mux.stdin.flush()
def video():
    vid(1.0, 4); time.sleep(GAP); vid(1.0 + 4 + 0.04, 4)   # PTS continuous (like the switcher's rebase), wall gap of GAP
    mux.stdin.close()
def audio():
    n = 0; blk = 960
    start = time.monotonic()
    total = 12.0 + GAP
    while n * blk / 48000 < total:
        s = b"".join(struct.pack("<hh", int(8000 * math.sin(2 * math.pi * 440 * (n * blk + i) / 48000)), 0) for i in range(blk))
        os.write(aw, s); n += 1
        d = start + n * blk / 48000 - time.monotonic()
        if d > 0: time.sleep(d)
    os.close(aw)
ts = [threading.Thread(target=f) for f in (reader, video, audio)]
[t.start() for t in ts]; [t.join() for t in ts]
mux.wait()
# inter-arrival gaps of the mux output
prev = 0; worst = []
for t, n in log:
    if t - prev > 0.4: worst.append((round(prev, 2), round(t - prev, 2)))
    prev = t
print("output chunks", len(log), "stalls >0.4s (at, length):", worst)
