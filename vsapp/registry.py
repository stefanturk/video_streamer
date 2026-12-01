"""Phone registry: latest status per phone, alerts derived from it, one-shot command queues and the latest snapshot."""
import re
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

MAX_QUEUED = 20


WARN_MIN = 60          # minutes of battery or storage left before a phone gets an amber alert (the owner, 2026-11-22)
BAD_MIN = 20           # ... and a red one under this
OFFLINE_S = 15         # silent this long = not connected: the tile blanks and only the contact alert is left


def _ago(age: float) -> str:
    return f"last seen {int(age)} s ago" if age < 120 else f"last seen {int(age // 60)} min ago"


_NUMS = ("battery_pct", "minutes_left", "temp_c", "free_gb", "total_gb", "storage_minutes_left", "wifi_rssi", "wifi_mbps", "tilt_deg", "zoom",
         "zoom_min", "zoom_max", "rec_seconds", "charge_rate", "enc_ms", "send_ms")
_BOOLS = ("recording", "streaming", "stream_ok", "charging", "feature", "follows_record", "guest", "landscape", "camera", "mic")
_STRS = ("model", "app", "orientation", "error", "stream_size", "enc_mode")


def clean_report(r: dict) -> dict:
    """A phone's (or anyone's) report with every known field forced to its type: a wrong type becomes missing, never an
    exception later in /state. Unknown fields are dropped. Anything on the LAN can post here, so nothing is trusted."""
    out = {"id": str(r.get("id", ""))[:64]}
    for k in _NUMS:
        v = r.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf"):
            out[k] = v
        elif k in r:
            out[k] = None
    th = r.get("thermal")
    out["thermal"] = int(th) if isinstance(th, (int, float)) and not isinstance(th, bool) and th == th and abs(th) != float("inf") else 0
    for k in _BOOLS:
        if k in r:
            out[k] = r[k] if isinstance(r[k], bool) else None
    for k in _STRS:
        if k in r:
            out[k] = None if r[k] is None else str(r[k])[:80]
    out["files"] = _files(r.get("files")) if r.get("guest") is not True else []
    out["uploads"] = _uploads(r.get("uploads")) if r.get("guest") is not True else []
    return out


MAX_FILES, MAX_UPLOADS = 200, 4
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _int(v, lo=0):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") and v >= lo else None


def _name(v):
    if not isinstance(v, str):
        return None
    n = v.replace("\\", "/").rsplit("/", 1)[-1][:96]
    return n if n and n not in (".", "..") else None


def _files(v) -> List[dict]:
    """The phone's own 4K files (MediaStore id, name, size, optional SHA-256, still-pending flag). Capped and typed."""
    out: List[dict] = []
    for f in (v if isinstance(v, list) else []):
        if not isinstance(f, dict):
            continue
        fid, size, name = _int(f.get("id"), 0), _int(f.get("size"), 0), _name(f.get("name"))
        if fid is None or size is None or name is None:
            continue
        item = {"id": fid, "name": name, "size": size, "t": _int(f.get("t"), 0) or 0}
        if isinstance(f.get("sha"), str) and _HEX64.fullmatch(f["sha"]):
            item["sha"] = f["sha"]
        if f.get("pending") is True:
            item["pending"] = True
        out.append(item)
        if len(out) >= MAX_FILES:
            break
    return out


def _uploads(v) -> List[dict]:
    out: List[dict] = []
    for u in (v if isinstance(v, list) else []):
        if not isinstance(u, dict):
            continue
        fid, sent, size, name = _int(u.get("id"), 0), _int(u.get("sent"), 0), _int(u.get("size"), 0), _name(u.get("name"))
        if None in (fid, sent, size, name):
            continue
        out.append({"id": fid, "name": name, "sent": sent, "size": size, "state": str(u.get("state", ""))[:24]})
        if len(out) >= MAX_UPLOADS:
            break
    return out


def minutes_to_full(pct, charging, rate_pct_per_h) -> Optional[int]:
    """How long until 100 %, from how fast it is filling now. None when not charging, no rate yet, or not filling."""
    if not charging or pct is None or rate_pct_per_h is None:
        return None
    if pct >= 100:
        return 0
    if rate_pct_per_h <= 0.5:
        return None
    return int((100 - pct) / rate_pct_per_h * 60)


def alerts_for(r: dict, age: float, want_stream: bool, phone_mode: str = "record_stream") -> List[dict]:
    """Everything worth the operator's attention about one phone. level: warn (amber) or bad (red)."""
    out: List[dict] = []

    def add(kind, level, text):
        out.append({"kind": kind, "level": level, "text": text})

    if age > OFFLINE_S:
        # We cannot know anything current about a phone we cannot hear: its last battery, tilt or storage are stale, so say
        # only that it is not connected and what fixes that.
        add("contact", "bad" if age > 45 else "warn", f"not connected ({_ago(age)}): open the app or fix its Wi-Fi")
        return out
    # Battery and storage warn only when they would run out within WARN_MIN (the owner: longer than that is nominal).
    pct, charging, ml = r.get("battery_pct"), r.get("charging"), r.get("minutes_left")
    if pct is not None and not charging:
        if ml is not None:
            if ml < WARN_MIN:
                add("battery", "bad" if ml < BAD_MIN else "warn", f"battery {pct}% · ~{int(ml)} min left")
        elif pct < 20:                              # no drain estimate yet: go by the percentage
            add("battery", "bad" if pct < 10 else "warn", f"battery {pct}%")
    elif pct is not None and charging and (r.get("charge_rate") or 0) < -1.0 and pct < 100:
        # plugged in but the camera draws more than the charger gives: it will still run flat, just slower
        add("battery", "bad" if pct < 10 else "warn", f"charging but still draining ({pct}%): use a stronger charger")
    th, temp = r.get("thermal") or 0, r.get("temp_c")
    hint = ": move it off the charger" if r.get("charging") else ""
    if th >= 4:
        add("heat", "bad", "too hot: recording stops to protect the phone" + hint)
    elif th >= 3:
        add("heat", "bad", "overheating: stream paused (still recording)" + hint)
    elif th >= 2 or (temp is not None and temp >= 40):
        add("heat", "warn", (f"hot ({temp:.0f} C)" if temp is not None else "hot") + hint)
    free, sm = r.get("free_gb"), r.get("storage_minutes_left")
    gb = f" ({free:.0f} GB)" if free is not None else ""
    if sm is not None and sm < WARN_MIN:
        add("storage", "bad" if sm < BAD_MIN else "warn", f"storage full in ~{int(sm)} min{gb}")
    elif free is not None and free < 2:
        add("storage", "bad", f"storage almost full{gb}")
    rssi = r.get("wifi_rssi")
    if rssi is not None and rssi < -75:
        add("wifi", "warn", f"weak Wi-Fi ({rssi} dBm)")
    tilt = r.get("tilt_deg")
    if tilt is not None and abs(tilt) > 25:
        if r.get("guest") is True:                  # a guest holds the phone or props it up level: far off level means put down or pocketed
            add("tipped", "warn", f"not being held? (phone put down or in a pocket, {abs(tilt):.0f} deg off level)")
        else:
            add("tipped", "bad", f"tipped over? ({abs(tilt):.0f} deg off)")
    err = r.get("error")
    if phone_mode not in ("idle", "stream") and r.get("recording") is False:
        add("recording", "bad" if err else "warn", f"not recording: {err}" if err else "not recording")
        err = None                                  # the reason is already on the line above
    if want_stream and (r.get("streaming") is False or r.get("stream_ok") is False):
        add("stream", "warn", "stream is down")
    if err and not any(a["kind"] in str(err).lower() for a in out):   # "battery low" next to a battery alert says nothing new
        add("error", "warn", str(err))
    return out


CHARGE_PCT = 30         # a phone under this that is not charging gets a "plug it in" reminder
LOW_FREE_GB = 2         # storage is low under this many GB (or under WARN_MIN minutes of recording left)


def needs_for(r: dict, age: float, copy_to: Optional[str], todo: int) -> List[dict]:
    """What needs the operator to decide or lend a hand for one phone (never automatic): copy a phone's files off when its storage
    runs low (a button, only when a destination is ready), and plug a low battery in. `copy_to` names the ready destination (None =
    nothing to copy to); `todo` is how many of the phone's files are not safely copied yet."""
    if age > OFFLINE_S:
        return []
    out: List[dict] = []
    pct, charging = r.get("battery_pct"), r.get("charging")
    if pct is not None and not charging and pct < CHARGE_PCT:
        out.append({"kind": "charge", "level": "bad" if pct < 10 else "warn", "action": None,
                    "text": f"battery {pct}%: plug it in before the next show"})
    free, sm = r.get("free_gb"), r.get("storage_minutes_left")
    if (sm is not None and sm < WARN_MIN) or (free is not None and free < LOW_FREE_GB):
        gb = f" ({free:.0f} GB left)" if free is not None else ""
        if todo and copy_to:
            out.append({"kind": "storage", "level": "warn", "action": "collect",
                        "text": f"low on storage{gb}. Copy its {todo} file{'s' if todo != 1 else ''} to {copy_to} now?"})
        elif todo:
            out.append({"kind": "storage", "level": "warn", "action": None,
                        "text": f"low on storage{gb}, and no destination is ready to copy its {todo} file{'s' if todo != 1 else ''} to"})
        else:
            out.append({"kind": "storage", "level": "warn", "action": None,
                        "text": f"low on storage{gb}: free some space on the phone"})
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
        has_files = "files" in r
        r = clean_report(r)
        pid = str(r["id"])
        with self._lock:
            if not has_files and pid in self._last and r.get("guest") is not True:
                r["files"] = self._last[pid].get("files", [])        # a report without the list (an old app) keeps the last one
            self._last[pid] = dict(r)
            self._seen[pid] = self.now()
            cmds = self._cmds.pop(pid, [])
        return cmds[:MAX_QUEUED]

    def files_of(self, pid: str) -> List[dict]:
        with self._lock:
            return [dict(f) for f in (self._last.get(pid) or {}).get("files", [])]

    def last_of(self, pid: str) -> Optional[dict]:
        with self._lock:
            r = self._last.get(pid)
            return None if r is None else dict(r)

    def take(self, pid: str) -> List[dict]:
        """The commands waiting for a phone (cleared), without a new status report: used while a long-poll waits."""
        with self._lock:
            return self._cmds.pop(pid, [])[:MAX_QUEUED]

    def age(self, pid: str) -> Optional[float]:
        with self._lock:
            seen = self._seen.get(pid)
        return None if seen is None else self.now() - seen

    def forget(self, pid: str):
        with self._lock:
            for d in (self._last, self._seen, self._cmds, self._snap):
                d.pop(pid, None)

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

    def view(self, pid: str, want_stream: bool, phone_mode: str = "record_stream", tilt_zero: float = 0.0) -> Optional[dict]:
        with self._lock:
            r = self._last.get(pid)
            if r is None:
                return None
            if tilt_zero and r.get("tilt_deg") is not None:
                r = dict(r, tilt_deg=r["tilt_deg"] - tilt_zero)       # "angled correctly" was re-set: judge the tilt from there
            age = self.now() - self._seen[pid]
            snap = self._snap.get(pid)
            v = dict(r)
        files = v.pop("files", [])                       # the list is for the Storage sheet; /state carries only the totals
        v["files_n"], v["files_gb"] = len(files), sum(f["size"] for f in files) / 1e9
        v["age"] = age
        v["offline"] = age > OFFLINE_S
        v["minutes_to_full"] = minutes_to_full(r.get("battery_pct"), r.get("charging"), r.get("charge_rate"))
        v["snapshot_age"] = (self.now() - snap[1]) if snap else None
        v["alerts"] = alerts_for(r, age, want_stream, phone_mode)
        return v
