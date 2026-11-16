"""Simulation for developing without phones or a Pi: fake phones that report to the real HTTP endpoint (same code path as the real
app), fake video angles replayed from generated clips, and a fake band on the mixer (see audio.SimAudio)."""
import json
import math
import os
import subprocess
import threading
import time
import urllib.request
from typing import Dict, List

from . import assets

# (id, model, hue, angle name, mixer channels, script, battery drain %/min). The first three are the classic trio.
ALL_PHONES = [("sim-horns", "Pixel 8a", 40, "Horns", [0, 1], "normal", 0.18),
              ("sim-stefan", "Pixel 7a", 200, "the owner + Noah", [2, 3], "tips", 0.9),
              ("sim-wide", "Pixel 8a", 120, "Wide", [4, 5, 6, 7], "flaky", 0.3),
              ("sim-drums", "Pixel 8a", 300, "Drums", [8, 9], "normal", 0.2),
              ("sim-keys", "Pixel 7a", 80, "Keys", [10], "hot", 0.25),
              ("sim-bass", "Pixel 8a", 160, "Bass", [11], "normal", 0.2),
              ("sim-crowd", "Pixel 7a", 250, "Crowd", [], "weak", 0.3),
              ("sim-side", "Pixel 8a", 20, "Side", [], "charging", 0.0)]
PHONES = [(pid, model, hue) for pid, model, hue, *_ in ALL_PHONES]


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def make_video(path: str, hue: float, seconds: int = 12):
    vf = f"testsrc2=s=1920x1080:r=30,hue=h={hue}"
    _ffmpeg("-f", "lavfi", "-i", vf, "-t", str(seconds), "-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-bf", "0",
            "-sc_threshold", "0", "-b:v", "5M", "-pix_fmt", "yuv420p", "-f", "mpegts", path)


def make_snapshot(path: str, hue: float, tilted: bool = False):
    vf = f"testsrc2=s=640x360:r=1,hue=h={hue}" + (",rotate=0.45:c=black" if tilted else "")
    _ffmpeg("-f", "lavfi", "-i", vf, "-frames:v", "1", "-q:v", "6", path)


def build(workdir: str, band: str = "Band AeBungus", logo_png: str = "", n: int = 3) -> Dict:
    """Generate the sim media once. Returns {angle_id: ts_path}; also creates assets/<band>/logos/logo.ts."""
    os.makedirs(workdir, exist_ok=True)
    files, snaps = {}, {}
    for pid, _model, hue in PHONES[:n]:
        p = os.path.join(workdir, pid + "-1080.ts")
        if not os.path.exists(p):
            make_video(p, hue)
        files[pid] = p
        for tilted in (False, True):
            sp = os.path.join(workdir, f"{pid}{'-tilt' if tilted else ''}.jpg")
            if not os.path.exists(sp):
                make_snapshot(sp, hue, tilted)
            snaps[(pid, tilted)] = sp
    logo = os.path.join(workdir, "assets", band, "logos", "logo-1080.ts")
    for stale in (os.path.join(workdir, "assets", band, "logos", "logo.ts"),):     # 720p logo from before 0.14
        if os.path.exists(stale):
            os.remove(stale)
    if not os.path.exists(logo):
        src = logo_png if logo_png and os.path.exists(logo_png) else os.path.join(workdir, "logo.png")
        if not os.path.exists(src):
            _ffmpeg("-f", "lavfi", "-i", "color=c=0xe8a317:s=900x300", "-frames:v", "1", src)
        assets.make_clip(src, logo, seconds=8)
    return {"files": files, "snaps": snaps, "assets": os.path.join(workdir, "assets"), "band": band}


class FakePhone(threading.Thread):
    def __init__(self, base: str, pid: str, model: str, snaps: Dict, hue: float, drain_per_min: float, script: str = "normal"):
        super().__init__(daemon=True)
        self.base, self.pid, self.model, self.snaps, self.script = base, pid, model, snaps, script
        self.battery = 92.0; self.drain = drain_per_min; self.t0 = time.time(); self.stop = threading.Event()
        self.snapshot_every = 8; self.last_snap = 0.0; self.want_stream = False; self.recording = False; self.zoom = 1.0
        self.sending = False; self.snap_now = False
        self.free_gb = 38.0

    def _post(self, path: str, data: bytes, ctype="application/json", timeout=3):
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": ctype}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()

    def status(self) -> dict:
        t = time.time() - self.t0
        tilt = 0 if self.script != "tips" or t < 45 else 62            # the 'tips' phone falls over after 45 s
        return {"id": self.pid, "model": self.model, "app": "sim", "battery_pct": int(self.battery), "charging": self.script == "charging",
                "minutes_left": int(self.battery / self.drain) if self.drain else None, "temp_c": round(33 + 6 * min(1, t / 300) + 2 * math.sin(t / 20), 1),
                "thermal": 2 if (self.script == "hot" and t > 30) else 0, "free_gb": round(self.free_gb - t * 0.006, 1),
                "storage_minutes_left": int((self.free_gb - t * 0.006) * 1024 / 375), "wifi_rssi": -52 - int(8 * abs(math.sin(t / 30))) - (30 if self.script == "weak" else 0),
                "wifi_mbps": 433, "recording": self.recording, "rec_seconds": int(t), "streaming": self.sending, "stream_ok": self.sending,
                "stream_sizes": ["1080p", "720p"], "zoom": self.zoom, "tilt_deg": tilt, "orientation": "landscape", "error": None}

    def _offline(self) -> bool:
        t = time.time() - self.t0
        return self.script == "flaky" and 30 < (t % 90) < 55        # drops off the Wi-Fi now and then

    def run(self):
        threading.Thread(target=self._snap_loop, daemon=True).start()
        while not self.stop.is_set():
            if self._offline():
                self.sending = False
                self.stop.wait(1.0); continue
            self.battery = max(1.0, self.battery - self.drain / 60 * 0.5)
            try:
                reply = json.loads(self._post("/api/phone/poll?wait=4", json.dumps(self.status()).encode(), timeout=8))
                want = bool(reply.get("stream"))
                if want and not self.sending:
                    threading.Timer(0.3, self._stream_up).start()   # like a real phone: a moment to start the SRT sender
                elif not want:
                    self.sending = False
                self.want_stream = want
                self.snapshot_every = reply.get("snapshot_every", self.snapshot_every)
                for c in reply.get("commands", []):
                    if c["cmd"] == "zoom": self.zoom = c["value"]
                    elif c["cmd"] == "snapshot": self.snap_now = True
                    elif c["cmd"] == "rec_stop": self.recording = False
                    elif c["cmd"] == "rec_start": self.recording = True
            except Exception:
                self.stop.wait(1.0)

    def _stream_up(self):
        if self.want_stream:
            self.sending = True

    def _snap_loop(self):
        while not self.stop.is_set():
            due = self.snapshot_every and time.time() - self.last_snap > self.snapshot_every
            if (self.snap_now or due) and not self._offline():
                self.snap_now = False
                try:
                    tilted = self.status()["tilt_deg"] > 25
                    with open(self.snaps[(self.pid, tilted)], "rb") as fh:
                        self._post(f"/api/phone/snapshot?id={self.pid}", fh.read(), "image/jpeg")
                    self.last_snap = time.time()
                except Exception:
                    pass
            self.stop.wait(0.25)


def start_phones(base: str, snaps: Dict, n: int = 3) -> List[FakePhone]:
    out = []
    for pid, model, hue, _name, _ch, script, drain in ALL_PHONES[:n]:
        p = FakePhone(base, pid, model, snaps, hue, drain, script); p.start(); out.append(p)
    return out


def angle_names(n: int = 3):
    """(id, angle name, mixer channels) for the sim phones, to name the angles on first run."""
    return [(pid, name, ch) for pid, _m, _h, name, ch, _s, _d in ALL_PHONES[:n]]
