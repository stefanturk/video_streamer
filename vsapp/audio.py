"""Audio information for the brain. The mixer USB device is owned by stage_lighting, so we ask its /state instead of opening it twice."""
import json
import math
import threading
import time
import urllib.request
from typing import Callable, List, Optional, Tuple

from .brain import meter_from_state, parse_lights_state, silent_for_from_state

Audio = Tuple[List[float], Optional[bool]]


class LightsAudio:
    """Polls stage_lighting's /state 4 times a second (it answers in 2-4 ms). If it stops answering (or goes stale) the
    result is 'unknown'."""

    def __init__(self, url: str = "http://127.0.0.1:9000/state", now: Callable[[], float] = time.time, stale_s: float = 3.0):
        self.url, self.now, self.stale_s = url, now, stale_s
        self._val: Audio = ([], None); self._at = 0.0; self._sf: Optional[float] = None; self._meter: Optional[dict] = None
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self):
        while not self._stop.is_set():
            self.poll_once()
            time.sleep(0.25)

    def poll_once(self):
        try:
            with urllib.request.urlopen(self.url, timeout=1.5) as r:
                obj = json.loads(r.read())
                self._val, self._sf, self._meter = parse_lights_state(obj), silent_for_from_state(obj), meter_from_state(obj)
                self._at = self.now()
        except Exception:
            pass

    def get(self) -> Audio:
        return self._val if self.now() - self._at <= self.stale_s else ([], None)

    @property
    def online(self) -> bool:
        return self.now() - self._at <= self.stale_s

    @property
    def meter(self) -> Optional[dict]:
        """The lights' kick/snare meter and silence line, or None (stale, or an older lights build)."""
        return self._meter if self.online else None

    def set_floor(self, value: float) -> float:
        """Move the lights' silence line (the threshold Auto Dim and our auto backdrop share). Returns what the lights took."""
        url = self.url.rsplit("/", 1)[0] + "/mic_lights"
        req = urllib.request.Request(url, data=json.dumps({"sound_floor": float(value)}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=3.0) as r:
            got = json.loads(r.read()).get("sound_floor")
        if self._meter is not None and got is not None:
            self._meter = dict(self._meter, floor=int(round(float(got))))
        return float(got if got is not None else value)

    @property
    def silent_for(self) -> Optional[float]:
        """The lights' Auto Dim clock, or None (stale, or an older lights build)."""
        return self._sf if self.online else None


class SimAudio:
    """Fake band: 8 channels. Every few seconds a different instrument leads; every ~40 s there is a gap of silence."""

    def __init__(self, now: Callable[[], float] = time.time, channels: int = 8):
        self.now, self.n, self.t0 = now, channels, now()

    def get(self) -> Audio:
        t = self.now() - self.t0
        if (t % 40.0) > 31.0:                         # 9 s of silence
            return [0.0] * self.n, True
        lead = int(t // 5) % self.n
        lv = [0.04 + 0.03 * (1 + math.sin(t * 3 + i)) for i in range(self.n)]
        lv[lead] = 0.7 + 0.2 * math.sin(t * 5)
        return lv, False

    online = True

    @property
    def silent_for(self) -> float:
        t = self.now() - self.t0
        return max(0.0, (t % 40.0) - 31.0)
