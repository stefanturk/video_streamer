#!/usr/bin/env python3
"""Watch the show sound live (2026-11-29, the /watch dropouts): polls the Pi's /state twice a second, prints one line whenever
something lost or invented sound, and writes every sample to a CSV. Read-only: it never changes anything on the Pi.

    tools/sound_watch.py                      # http://192.168.8.161:9200, CSV in out/sound_watch-<time>.csv
    tools/sound_watch.py --url http://127.0.0.1:9200 --every 0.5

Each line: time, what changed since the last sample (trims = sound thrown away, dry = silence played while the lights were sending,
lost = packets that never arrived, mux/sink drops), and the cushion, pump and mux timings that explain it. Press Enter to mark a
moment ("now" from the owner's ears) in the CSV."""
import argparse
import csv
import json
import os
import sys
import threading
import time
import urllib.request

COUNTERS = ("packets", "lost", "trims", "trimmed_ms", "dry", "silence_ms", "reprimes", "k_gaps", "a_gaps")
GAUGES = ("buffered_ms", "buf_min_ms", "buf_max_ms", "pump_write_max_ms", "pump_late_max_ms", "k_gap_max_ms", "a_gap_max_ms",
          "level_peak_db", "gain_db", "out_db", "muted", "source")
MUX = ("bypassed", "bypasses", "restarts", "dropped", "in_gap_max_ms", "in_write_max_ms", "out_gap_max_ms")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://192.168.8.161:9200")
    ap.add_argument("--every", type=float, default=0.5)
    ap.add_argument("--csv", default=None)
    a = ap.parse_args()
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = a.csv or os.path.join(here, "out", time.strftime("sound_watch-%Y%m%d-%H%M%S.csv"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    marks = []
    threading.Thread(target=lambda: [marks.append(time.time()) for _ in iter(sys.stdin.readline, "")], daemon=True).start()
    cols = ["t", "mark", "mode"] + list(COUNTERS) + list(GAUGES) + ["mux_" + k for k in MUX] + ["sinks_dropped"]
    prev = None
    seen = set()
    print(f"writing {path}  (Enter = mark a glitch you heard)")
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(cols)
        while True:
            t = time.time()
            try:
                with urllib.request.urlopen(a.url.rstrip("/") + "/state", timeout=3) as r:
                    d = json.load(r)
            except Exception as e:
                print(time.strftime("%T"), "no answer:", e); time.sleep(a.every); continue
            s = d.get("sound") or {}
            m = s.get("mux") or {}
            sd = s.get("sinks_dropped") or {}
            mark = ""
            while marks:
                marks.pop(); mark = "HEARD"
            row = [round(t, 2), mark, d.get("mode")] + [s.get(k) for k in COUNTERS] + [s.get(k) for k in GAUGES] + \
                  [m.get(k) for k in MUX] + [json.dumps(sd, sort_keys=True)]
            w.writerow(row); fh.flush()
            cur = {k: s.get(k) or 0 for k in COUNTERS}
            cur.update({"mux_dropped": m.get("dropped") or 0, "bypasses": m.get("bypasses") or 0, "restarts": m.get("restarts") or 0})
            cur.update({"sink_" + k: v for k, v in sd.items()})
            if prev is not None:
                diff = {k: cur[k] - prev.get(k, 0) for k in cur if k != "packets" and cur[k] != prev.get(k, 0)}
                pk = cur["packets"] - prev.get("packets", 0)
                if diff or mark:
                    print(time.strftime("%T"), mark or "    ", " ".join(f"{k}+{v:g}" for k, v in diff.items()),
                          f"| pkts {pk} buf {s.get('buffered_ms')} [{s.get('buf_min_ms')}-{s.get('buf_max_ms')}]"
                          f" pump w{s.get('pump_write_max_ms')} late{s.get('pump_late_max_ms')}"
                          f" mux in-gap {m.get('in_gap_max_ms')} in-w {m.get('in_write_max_ms')} out-gap {m.get('out_gap_max_ms')}"
                          f" lvl {s.get('level_peak_db')}dB gain {s.get('gain_db')}", flush=True)
            for ev in s.get("events") or []:
                key = (ev.get("t"), ev.get("kind"))
                if key not in seen:
                    seen.add(key)
                    if prev is not None:
                        print(time.strftime("%T", time.localtime(ev.get("t") or 0)), "PAUSE", ev.get("kind"), f"{ev.get('gap_ms')} ms", flush=True)
            if prev is None or not prev.get("_rate_t") or t - prev["_rate_t"] >= 30:
                print(time.strftime("%T"), "     ", f"mode {d.get('mode')} picture rate {m.get('pts_rate')} (1.0 = real time)"
                      f" jumps {m.get('pts_jumps')} mux q {m.get('q_bytes')} frames in/out {m.get('frames_in')}/{m.get('frames_out')}", flush=True)
                cur["_rate_t"] = t
            else:
                cur["_rate_t"] = prev["_rate_t"]
            prev = cur
            time.sleep(max(0.0, a.every - (time.time() - t)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
