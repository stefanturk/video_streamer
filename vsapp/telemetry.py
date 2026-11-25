"""Health history (2026-11-24): what the rig was doing, second by second, for the last 48 hours of on-time.

Same shape as stage_lighting's telemetry: one folder per power-on under `root`, named by its start time in ms:
  meta.json     {"t0_wall", "sample_s", "series": [column names]}
  samples.f32   one row of float32 per sample, no timestamps (row i is t0_wall + i * sample_s); -1 = no value
  events.jsonl  [t_rel, kind, sev, text, count]: a kind repeating within EVENT_MERGE_S is one line with a count
Written every FLUSH_S with fsync (a power cut loses at most that), and on close. Mostly for Claude to read through /api/health;
the iPad's Health sheet draws the same numbers. Not show based: show start and stop are events on it."""
import json
import os
import shutil
import struct
import threading
import time
from collections import deque
from typing import Callable, Dict, List, Optional

KEEP_S = 48 * 3600
FLUSH_S = 30.0
EVENT_MERGE_S = 60.0
LIVE_ROWS = 3600                     # the last hour stays in memory for live reads


class Telemetry:
    def __init__(self, root: Optional[str], series: List[str], clock: Callable[[], float] = time.time, sample_s: float = 1.0):
        self.root, self.series, self.clock, self.sample_s = root, list(series), clock, sample_s
        self.t0 = clock()
        self._fmt = "<%df" % len(self.series)
        self._rows: "deque" = deque(maxlen=LIVE_ROWS)         # (t_wall, [values])
        self._events: "deque" = deque(maxlen=500)              # [t_rel, kind, sev, text, count]
        self._pending_rows: List[bytes] = []
        self._pending_ev: List[list] = []
        self._open_ev: Dict[str, list] = {}                     # kind -> its last event (still mergeable)
        self._lock = threading.Lock()
        self._last_flush = time.monotonic()
        self.dir: Optional[str] = None
        if root:
            try:
                os.makedirs(root, exist_ok=True)
                self._prune()
                self.dir = os.path.join(root, str(int(self.t0 * 1000)))
                os.makedirs(self.dir, exist_ok=True)
                with open(os.path.join(self.dir, "meta.json"), "w") as fh:
                    json.dump({"t0_wall": self.t0, "sample_s": sample_s, "series": self.series}, fh)
            except OSError:
                self.dir = None

    # --- writing ----------------------------------------------------------------------------
    def sample(self, values: Dict[str, Optional[float]]):
        row = []
        for k in self.series:
            v = values.get(k)
            row.append(-1.0 if v is None else float(v))
        with self._lock:
            self._rows.append((self.clock(), row))
            self._pending_rows.append(struct.pack(self._fmt, *row))
        if time.monotonic() - self._last_flush >= FLUSH_S:
            self.flush()

    def event(self, kind: str, sev: int, text: str):
        """sev: 1 = note, 2 = warning, 3 = bad."""
        t_rel = round(self.clock() - self.t0, 3)
        with self._lock:
            last = self._open_ev.get(kind)
            if last is not None and t_rel - last[0] <= EVENT_MERGE_S:
                last[0], last[2], last[3], last[4] = t_rel, max(last[2], sev), text, last[4] + 1
                return
            ev = [t_rel, kind, sev, text, 1]
            self._open_ev[kind] = ev
            self._events.append(ev)
            self._pending_ev.append(ev)

    def flush(self):
        with self._lock:
            rows, self._pending_rows = self._pending_rows, []
            # events still open for merging are written once they can no longer change, or at close
            now_rel = self.clock() - self.t0
            done = [e for e in self._pending_ev if now_rel - e[0] > EVENT_MERGE_S]
            self._pending_ev = [e for e in self._pending_ev if e not in done]
            self._last_flush = time.monotonic()
        self._write(rows, done)

    def close(self):
        with self._lock:
            rows, self._pending_rows = self._pending_rows, []
            evs, self._pending_ev = self._pending_ev, []
        self._write(rows, evs)

    def _write(self, rows: List[bytes], evs: List[list]):
        if not self.dir:
            return
        try:
            if rows:
                with open(os.path.join(self.dir, "samples.f32"), "ab") as fh:
                    fh.write(b"".join(rows)); fh.flush(); os.fsync(fh.fileno())
            if evs:
                with open(os.path.join(self.dir, "events.jsonl"), "a") as fh:
                    fh.write("".join(json.dumps(e) + "\n" for e in evs)); fh.flush(); os.fsync(fh.fileno())
        except OSError:
            pass

    # --- reading ----------------------------------------------------------------------------
    def live(self, since: float = 0.0) -> dict:
        with self._lock:
            rows = [[round(t, 1)] + r for t, r in self._rows if t > since]
            evs = [[round(self.t0 + e[0], 1)] + e[1:] for e in self._events]
        return {"t0_wall": self.t0, "columns": ["t"] + self.series, "rows": rows, "events": evs}

    @staticmethod
    def read_samples(run_dir: str) -> List[List[float]]:
        with open(os.path.join(run_dir, "meta.json")) as fh:
            n = len(json.load(fh)["series"])
        try:
            with open(os.path.join(run_dir, "samples.f32"), "rb") as fh:
                data = fh.read()
        except OSError:
            return []
        size = 4 * n
        whole = len(data) - len(data) % size                   # a row cut short by a power cut is dropped
        return [list(struct.unpack_from("<%df" % n, data, o)) for o in range(0, whole, size)]

    def past(self, max_points: int = 600) -> List[dict]:
        """Earlier power-ons (not this one), each thinned to at most max_points rows: every bucket keeps its highest value per
        column, so a spike of lag or CPU is never thinned away."""
        out = []
        for run in self._runs():
            if run == self.dir:
                continue
            try:
                with open(os.path.join(run, "meta.json")) as fh:
                    meta = json.load(fh)
                rows = self.read_samples(run)
            except (OSError, ValueError, KeyError):
                continue
            step = max(1, -(-len(rows) // max_points))
            thin = []
            for i in range(0, len(rows), step):
                chunk = rows[i:i + step]
                thin.append([round(meta["t0_wall"] + i * meta["sample_s"], 1)] + [max(c) for c in zip(*chunk)])
            evs = []
            try:
                with open(os.path.join(run, "events.jsonl")) as fh:
                    for line in fh:
                        e = json.loads(line)
                        evs.append([round(meta["t0_wall"] + e[0], 1)] + e[1:])
            except (OSError, ValueError):
                pass
            out.append({"t0_wall": meta["t0_wall"], "columns": ["t"] + meta["series"], "rows": thin, "events": evs})
        return out

    def _runs(self) -> List[str]:
        if not self.root:
            return []
        try:
            names = sorted((n for n in os.listdir(self.root) if n.isdigit()), key=int)
        except OSError:
            return []
        return [os.path.join(self.root, n) for n in names]

    def _prune(self):
        """Keep the newest runs whose on-time adds up to KEEP_S; the new run is about to start, so older ones get the whole budget."""
        total = 0.0
        for run in reversed(self._runs()):
            try:
                with open(os.path.join(run, "meta.json")) as fh:
                    meta = json.load(fh)
                dur = os.path.getsize(os.path.join(run, "samples.f32")) / (4 * len(meta["series"])) * meta["sample_s"]
            except (OSError, ValueError, KeyError, ZeroDivisionError):
                dur = 0.0
            if total + dur > KEEP_S:                   # a run that would reach past 48 h goes whole
                shutil.rmtree(run, ignore_errors=True); total = KEEP_S; continue
            total += dur
