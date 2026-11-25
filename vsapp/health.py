"""The rig's health, sampled every second into the 48 h history (2026-11-24): how late the picture is at each stage, how much is
queued, CPU per job, the machine (load, heat, throttling, memory), MediaMTX and what the viewers report from their own end.

Built because the Pi ran seconds late and we could only guess where: stage delays are counted in frames (lagprobe), CPU per job is
read from /proc (procstat). Read it at GET /api/health (live) and /api/health?past=1 (earlier power-ons)."""
import http.client
import json
import os
import resource
import subprocess
import threading
import time
from typing import Callable, Dict, Optional

from .procstat import CpuMeter, read_meminfo
from .telemetry import Telemetry

SERIES = [
    # how late (s): frames held inside each stage, and the source's own arrival
    "lag_in_s", "lag_logo_s", "lag_mux_s", "lag_hls_s", "lag_webrtc_s",
    # queued in front of each stage (s of picture)
    "q_engine_s", "q_logo_s", "q_mux_s", "q_hls_s", "q_webrtc_s", "q_hdmi_s",
    # what the viewers say (worst open viewer): picture time behind the Pi's clock, and their own player buffer right now
    "viewer_lag_s", "viewer_buffer_s", "viewer_fps", "viewers",
    "prog_kbps", "mtx_in_kbps", "mtx_out_kbps",
    # CPU, % of one core (the Pi has 4: 400 = everything)
    "cpu_total", "cpu_app", "cpu_short_jobs", "cpu_usb", "cpu_phones", "cpu_guests", "cpu_logo", "cpu_mux", "cpu_hls", "cpu_webrtc",
    "cpu_hdmi", "cpu_mediamtx", "cpu_lights",
    "load1", "temp_c", "throttled", "mem_avail_mb", "cma_free_mb",
]

# A job is found by a piece of its command line (a restarted ffmpeg gets a new pid; the line stays the same).
JOBS = {"usb": "--stream-mmap", "phones": "mode=listener", "guests": "rtsp://127.0.0.1:8554", "logo": "overlay@lg",
        "mux": "-f s16le -ar 48000", "hls": "-f hls", "webrtc": "libopus", "mediamtx": "mediamtx.yml", "lights": "stage_lighting/run.py"}

LATE_S = 1.5             # a stage holding more than this is an event
VIEWER_TTL_S = 15.0      # a viewer that stopped reporting is gone


def _throttled() -> Optional[float]:
    """vcgencmd get_throttled as a number (0 = fine; bit 0 under-voltage now, bit 2 throttled now, 16+ = since boot). None off a Pi."""
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2).stdout
        return float(int(out.strip().split("=")[1], 16))
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


class HealthMonitor:
    def __init__(self, engine, root: Optional[str], read_rig: Callable[[], dict], mtx_api: Optional[str] = "http://127.0.0.1:9997",
                 proc_root: str = "/proc", clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic):
        self.engine, self.read_rig, self.mtx_api, self.proc_root = engine, read_rig, mtx_api, proc_root
        self.clock, self.mono = clock, mono
        self.tm = Telemetry(root, SERIES, clock=clock)
        self.cpu = CpuMeter(proc_root, clock=mono)
        self.viewers: Dict[str, dict] = {}
        self._lock = threading.Lock()
        self._prev: Dict[str, float] = {}
        self._times = os.times()
        self._ru = resource.getrusage(resource.RUSAGE_CHILDREN)
        self._t = mono()
        self._throttle_at, self._throttle = -1e9, None
        self._mtx = (None, None, None)
        self._mtx_at, self._mtx_prev = -1e9, None
        self._late: Dict[str, bool] = {}
        self.latest: Dict[str, Optional[float]] = {}
        for s in getattr(engine, "sinks", {}).values():
            s.on_respawn = lambda name: self.tm.event("PLAYER-RESTART", 2, f"the {name} player stopped and was started again")

    # --- inputs from elsewhere ---------------------------------------------------------------
    def event(self, kind: str, sev: int, text: str):
        self.tm.event(kind, sev, text)

    def viewer(self, b: dict, ip: str):
        """A viewer's own numbers (program.js, every 5 s). Kept per viewer for VIEWER_TTL_S."""
        vid = str(b.get("id") or ip)[:40]
        num = lambda k: (float(b[k]) if isinstance(b.get(k), (int, float)) and abs(float(b[k])) < 1e6 else None)
        with self._lock:
            self.viewers[vid] = {"t": self.mono(), "page": str(b.get("page") or "")[:20], "mode": str(b.get("mode") or "")[:10],
                                 "lag_s": num("lag_s"), "buffer_s": num("buffer_s"), "fps": num("fps"), "dropped": num("dropped"),
                                 "freezes": num("freezes"), "ip": ip}

    # --- sampling ----------------------------------------------------------------------------
    def _mtx_stats(self):
        """MediaMTX's program path every 2 s: bytes in and out (kbit/s)."""
        if not self.mtx_api or self.mono() - self._mtx_at < 2.0:
            return self._mtx
        now = self.mono(); self._mtx_at = now
        try:
            host = self.mtx_api.split("//", 1)[-1]
            c = http.client.HTTPConnection(host.split(":")[0], int(host.split(":")[1]) if ":" in host else 80, timeout=0.5)
            c.request("GET", "/v3/paths/get/program"); r = c.getresponse(); j = json.loads(r.read() or b"{}"); c.close()
            if r.status != 200:
                raise ValueError(r.status)
            cur = (now, j.get("bytesReceived") or j.get("inboundBytes") or 0, j.get("bytesSent") or j.get("outboundBytes") or 0)
            prev, self._mtx_prev = self._mtx_prev, cur
            if prev and cur[0] > prev[0] and cur[1] >= prev[1] and cur[2] >= prev[2]:
                dt = cur[0] - prev[0]
                self._mtx = ((cur[1] - prev[1]) * 8 / 1000 / dt, (cur[2] - prev[2]) * 8 / 1000 / dt, None)
        except (OSError, ValueError, http.client.HTTPException):
            self._mtx = (None, None, None)
        return self._mtx

    def sample(self) -> Dict[str, Optional[float]]:
        now = self.mono(); dt = max(1e-3, now - self._t); self._t = now
        h = self.engine.health()
        v: Dict[str, Optional[float]] = {}
        # program rate: turns queued bytes into seconds of picture
        pb = h.get("prog_bytes") or 0
        rate = (pb - self._prev.get("prog_bytes", pb)) / dt
        self._prev["prog_bytes"] = pb
        v["prog_kbps"] = round(rate * 8 / 1000, 1)
        secs = lambda b: round(b / rate, 2) if rate > 20_000 and b is not None else None
        v["lag_in_s"] = h.get("in_backlog_s")
        v["q_engine_s"] = round(h.get("engine_q_frames", 0) / 30.0, 2)
        for stage in ("logo", "mux"):
            st = h.get(stage)
            v[f"lag_{stage}_s"] = st and st.get("lag_s")
            v[f"q_{stage}_s"] = st and secs(st.get("q_bytes"))
        sinks = h.get("sinks") or {}
        for k in ("hls", "webrtc", "hdmi"):
            s = sinks.get(k)
            if k != "hdmi":
                v[f"lag_{k}_s"] = s and s.get("lag_s")
            v[f"q_{k}_s"] = s and secs(s.get("q_bytes"))
        # viewers
        with self._lock:
            for vid in [k for k, x in self.viewers.items() if now - x["t"] > VIEWER_TTL_S]:
                del self.viewers[vid]
            vs = list(self.viewers.values())
        worst = lambda k, f=max: (f(x[k] for x in vs if x[k] is not None) if any(x[k] is not None for x in vs) else None)
        v["viewer_lag_s"], v["viewer_buffer_s"], v["viewer_fps"], v["viewers"] = worst("lag_s"), worst("buffer_s"), worst("fps", min), len(vs)
        v["mtx_in_kbps"], v["mtx_out_kbps"], _ = self._mtx_stats()
        # CPU
        c = self.cpu.measure({"hdmi": [sinks["hdmi"]["pid"]] if sinks.get("hdmi", {}).get("pid") else []}, by_cmdline=JOBS)
        v["cpu_total"] = None if c.get("total_pct") is None else round(c["total_pct"] * (os.cpu_count() or 1), 1)
        for k in list(JOBS) + ["hdmi"]:
            v[f"cpu_{k}"] = c.get(k)
        t, ru = os.times(), resource.getrusage(resource.RUSAGE_CHILDREN)
        ok = dt >= 0.5                     # a sample moments after the last (the very first one) would divide by almost nothing
        v["cpu_app"] = round(100 * ((t.user - self._times.user) + (t.system - self._times.system)) / dt, 1) if ok else None
        v["cpu_short_jobs"] = round(100 * ((ru.ru_utime - self._ru.ru_utime) + (ru.ru_stime - self._ru.ru_stime)) / dt, 1) if ok else None
        self._times, self._ru = t, ru
        # the machine
        try:
            r = self.read_rig()
        except Exception:
            r = {}
        v["load1"], v["temp_c"] = r.get("load"), r.get("temp_c")
        if now - self._throttle_at >= 10.0:
            self._throttle_at, self._throttle = now, _throttled()
        v["throttled"] = self._throttle
        v.update(read_meminfo(self.proc_root))
        self._events(v)
        self.latest = v
        self.tm.sample(v)
        return v

    def _events(self, v: Dict[str, Optional[float]]):
        """A stage starting to run late (and getting better again) is an event, so the history says when it began."""
        names = {"lag_in_s": "the camera's picture arriving", "lag_logo_s": "the logo stage", "lag_mux_s": "the show-sound mux",
                 "lag_hls_s": "the HLS player", "lag_webrtc_s": "the WebRTC sender", "viewer_lag_s": "a viewer"}
        for k, what in names.items():
            x = v.get(k)
            late = x is not None and x > LATE_S
            if late and not self._late.get(k):
                self.tm.event("LATE", 2, f"{what} is {x:.1f} s behind")
            elif not late and self._late.get(k) and x is not None:
                self.tm.event("ON-TIME", 1, f"{what} caught up ({x:.1f} s)")
            self._late[k] = late

    def run(self, stop: threading.Event):
        while not stop.is_set():
            t0 = self.mono()
            try:
                self.sample()
            except Exception as e:           # health must never take anything down
                print("health sample error:", e, flush=True)
            stop.wait(max(0.05, 1.0 - (self.mono() - t0)))
        self.tm.close()

    # --- reading -----------------------------------------------------------------------------
    def live(self, since: float = 0.0) -> dict:
        d = self.tm.live(since)
        with self._lock:
            d["viewers"] = [dict(x, age_s=round(self.mono() - x["t"], 1)) for x in self.viewers.values()]
        for x in d["viewers"]:
            x.pop("t", None)
        d["latest"] = self.latest
        return d

    def past(self) -> list:
        return self.tm.past()
