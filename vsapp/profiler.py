"""A sampling profiler for the running app (2026-12-11, found the Pi's video app at 50-70% of a core with nothing to show for it).

`sample(secs)` looks at every Python thread many times a second and reports, per thread, how much CPU it used (from /proc on the Pi) and
which functions it was in WHILE it was using CPU, so waiting in a socket or a sleep does not count. It changes nothing and costs about
one percent of a core while it runs (the app serves it at /api/profile?secs=N, capped). Where /proc is missing (the Mac) the CPU
numbers are None and every sample counts."""
import collections
import os
import sys
import threading
import time
from typing import Callable, Dict, Optional

DEFAULT_SECS = 10.0
MAX_SECS = 30.0
INTERVAL = 0.05


def clamp_secs(v) -> float:
    try:
        s = float(v)
    except (TypeError, ValueError):
        return DEFAULT_SECS
    return max(1.0, min(MAX_SECS, s))


def _tick_hz() -> int:
    try:
        return os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError, AttributeError):
        return 100


def thread_cpu_proc(root: str = "/proc/self/task") -> Callable[[], Optional[Dict[int, float]]]:
    """A reader of {native thread id: cumulative CPU seconds}, or one that returns None where /proc has no per-thread files."""
    hz = _tick_hz()

    def read():
        if not os.path.isdir(root):
            return None
        out = {}
        for tid in os.listdir(root):
            try:
                with open(os.path.join(root, tid, "stat")) as fh:
                    s = fh.read()
                f = s[s.rindex(")") + 2:].split()
                out[int(tid)] = (int(f[11]) + int(f[12])) / hz
            except (OSError, ValueError, IndexError):
                continue
        return out
    return read


def fake_thread_cpu(rates: Dict[str, float]) -> Callable[[], Dict[int, float]]:
    """For tests: {thread name: CPU seconds per second} -> a reader whose numbers grow at those rates."""
    t0 = time.monotonic()

    def read():
        now = time.monotonic() - t0
        out = {}
        for t in threading.enumerate():
            if t.name in rates and t.native_id is not None:
                out[t.native_id] = rates[t.name] * now
        return out
    return read


def _entry(frame) -> str:
    """The function a thread was started with: the frame just below threading's own run()."""
    f = frame
    while f is not None and f.f_back is not None:
        b = f.f_back
        if b.f_code.co_name == "run" and os.path.basename(b.f_code.co_filename) == "threading.py":
            return f.f_code.co_name
        f = b
    return frame.f_code.co_name if frame is not None else ""


def sample(secs: float = DEFAULT_SECS, interval: float = INTERVAL, thread_cpu: Optional[Callable] = None, top: int = 6) -> dict:
    secs = clamp_secs(secs) if secs >= 1.0 else max(0.05, float(secs))      # (a test may ask for a fraction of a second)
    reader = thread_cpu if thread_cpu is not None else thread_cpu_proc()
    me = threading.get_ident()
    start_cpu = reader()
    cpu_known = start_cpu is not None
    last_cpu = dict(start_cpu or {})
    counts: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    on_cpu = collections.Counter()
    entries: Dict[str, str] = {}
    n = 0
    t0 = time.monotonic()
    while time.monotonic() - t0 < secs:
        time.sleep(interval)
        n += 1
        names = {t.ident: t for t in threading.enumerate()}
        now_cpu = reader() if cpu_known else None
        frames = sys._current_frames()
        for ident, frame in frames.items():
            if ident == me:
                continue
            t = names.get(ident)
            name = t.name if t is not None else str(ident)
            if now_cpu is not None and t is not None and t.native_id is not None:
                busy = now_cpu.get(t.native_id, 0.0) - last_cpu.get(t.native_id, 0.0) > 0.0
            else:
                busy = True
            if not busy:
                continue
            on_cpu[name] += 1
            entries.setdefault(name, _entry(frame))
            while frame.f_back is not None and frame.f_code.co_name in ("<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>"):
                frame = frame.f_back                                     # a comprehension is reported as the function that holds it
            code = frame.f_code
            via, f = "", frame
            while f is not None:                                       # the nearest function of ours: who asked for this work
                fn = f.f_code.co_filename
                if os.sep + "vsapp" + os.sep in fn or os.sep + "vsswitch" + os.sep in fn or fn.endswith("test_profiler.py"):
                    via = "%s %s:%d" % (f.f_code.co_name, os.path.basename(fn), f.f_lineno)
                    break
                f = f.f_back
            counts[name][(code.co_name, "%s:%d" % (os.path.basename(code.co_filename), frame.f_lineno), via)] += 1
        if now_cpu is not None:
            last_cpu = now_cpu
    dt = time.monotonic() - t0
    end_cpu = reader() if cpu_known else None
    by_name_cpu: Dict[str, float] = {}
    if cpu_known and end_cpu is not None:
        native = {t.native_id: t.name for t in threading.enumerate() if t.native_id is not None}
        for tid, v in end_cpu.items():
            if tid in native and tid in (start_cpu or {}):
                by_name_cpu[native[tid]] = by_name_cpu.get(native[tid], 0.0) + (v - start_cpu[tid]) / dt * 100.0
    rows = []
    for name, c in on_cpu.items():
        tops = [{"function": fn, "where": where, "via": via, "pct": round(100.0 * k / c, 1)} for (fn, where, via), k in counts[name].most_common(top)]
        rows.append({"thread": name, "entry": entries.get(name, ""), "cpu_pct": round(by_name_cpu[name], 1) if name in by_name_cpu else None,
                     "samples_on_cpu": c, "top": tops})
    for name, v in by_name_cpu.items():                                         # a busy thread that never showed up in a sample
        if name not in on_cpu and v >= 1.0:
            rows.append({"thread": name, "entry": "", "cpu_pct": round(v, 1), "samples_on_cpu": 0, "top": []})
    rows.sort(key=lambda r: (-(r["cpu_pct"] or 0.0), -r["samples_on_cpu"]))
    return {"secs": round(dt, 2), "samples": n, "cpu_known": cpu_known, "threads": rows}
