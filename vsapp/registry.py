"""Phone registry: latest status per phone, alerts derived from it, one-shot command queues and the latest snapshot."""
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

MAX_QUEUED = 20


def alerts_for(r: dict, age: float, want_stream: bool, phone_mode: str = "record_stream") -> List[dict]:
    """Everything worth the operator's attention about one phone. level: warn (amber) or bad (red)."""
    out: List[dict] = []

    def add(kind, level, text):
        out.append({"kind": kind, "level": level, "text": text})

    if age > 15:
        add("contact", "bad" if age > 45 else "warn", f"no contact for {int(age)} s")
    pct, charging = r.get("battery_pct"), r.get("charging")
    if pct is not None and not charging:
        if pct < 10:
            add("battery", "bad", f"battery {pct}%")
        elif pct < 20:
            add("battery", "warn", f"battery {pct}%")
    ml = r.get("minutes_left")
    if ml is not None and ml < 30 and not charging:
        add("time_left", "warn", f"about {int(ml)} min of battery left")
    th, temp = r.get("thermal") or 0, r.get("temp_c")
    if th >= 3:
        add("heat", "bad", "overheating")
    elif th >= 2 or (temp is not None and temp >= 40):
        add("heat", "warn", f"hot ({temp:.0f} C)" if temp is not None else "hot")
    free, sm = r.get("free_gb"), r.get("storage_minutes_left")
    if free is not None and free < 2:
        add("storage", "bad", f"storage almost full ({free:.1f} GB)")
    elif (free is not None and free < 10) or (sm is not None and sm < 20):
        add("storage", "warn", f"storage low ({free:.0f} GB)" if free is not None else "storage low")
    rssi = r.get("wifi_rssi")
    if rssi is not None and rssi < -75:
        add("wifi", "warn", f"weak Wi-Fi ({rssi} dBm)")
    tilt = r.get("tilt_deg")
    if tilt is not None and abs(tilt) > 25:
        add("tipped", "bad", f"tipped over? ({abs(tilt):.0f} deg off)")
    if phone_mode != "idle" and r.get("recording") is False:
        add("recording", "warn", "not recording")
    if want_stream and (r.get("streaming") is False or r.get("stream_ok") is False):
        add("stream", "warn", "stream is down")
    if r.get("error"):
        add("error", "warn", str(r["error"]))
    return out


class Registry:
    def __init__(self, now: Callable[[], float] = time.time):
        self.now = now
        self._lock = threading.Lock()
        self._last: Dict[str, dict] = {}
        self._seen: Dict[str, float] = {}
        self._cmds: Dict[str, List[dict]] = {}
        self._snap: Dict[str, Tuple[bytes, float]] = {}

    def ids(self) -> List[str]:
        with self._lock:
            return sorted(self._last)

    def report(self, r: dict) -> List[dict]:
        """Store a phone's status; returns (and clears) the commands waiting for it."""
        pid = str(r["id"])
        with self._lock:
            self._last[pid] = dict(r)
            self._seen[pid] = self.now()
            cmds = self._cmds.pop(pid, [])
        return cmds[:MAX_QUEUED]

    def take(self, pid: str) -> List[dict]:
        """The commands waiting for a phone (cleared), without a new status report: used while a long-poll waits."""
        with self._lock:
            return self._cmds.pop(pid, [])[:MAX_QUEUED]

    def age(self, pid: str) -> Optional[float]:
        with self._lock:
            seen = self._seen.get(pid)
        return None if seen is None else self.now() - seen

    def queue(self, pid: str, cmd: dict):
        with self._lock:
            q = self._cmds.setdefault(pid, [])
            q.append(cmd)
            del q[:-MAX_QUEUED]

    def set_snapshot(self, pid: str, jpeg: bytes):
        with self._lock:
            self._snap[pid] = (jpeg, self.now())

    def get_snapshot(self, pid: str) -> Tuple[Optional[bytes], Optional[float]]:
        with self._lock:
            return self._snap.get(pid, (None, None))

    def view(self, pid: str, want_stream: bool, phone_mode: str = "record_stream") -> Optional[dict]:
        with self._lock:
            r = self._last.get(pid)
            if r is None:
                return None
            age = self.now() - self._seen[pid]
            snap = self._snap.get(pid)
            v = dict(r)
        v["age"] = age
        v["snapshot_age"] = (self.now() - snap[1]) if snap else None
        v["alerts"] = alerts_for(r, age, want_stream, phone_mode)
        return v
