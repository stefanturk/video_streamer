"""Videos that guests send in (storage step 9a): "I filmed it earlier, here it is". Anyone on the film link may send one; junk is fine as
long as it fits. Everything is bounded and nothing is trusted: server-made file names with a safe extension, a size cap, a per-address
hourly quota, at most two at once, a free-space floor, resumable pieces, ffprobe must see a video, a SHA-256 index answers a repeat
with "duplicate", files sit in <record-dir>/guest-uploads/ and are never served back or run. No drive set = no uploads, said plainly."""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, Optional, Tuple

CHUNK_MAX = 32 << 20
ABANDON_S = 24 * 3600     # stray .part files
IDLE_S = 300              # an upload with no new piece for this long gives its slot back
DONE_KEEP_S = 600         # a finished upload's answer is kept this long (a dropped reply can be asked again)
EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".3gp"}


def ffprobe_video(path: str) -> bool:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm", "-select_streams", "v:0", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                           capture_output=True, timeout=30)
        return r.returncode == 0 and b"video" in r.stdout
    except (OSError, subprocess.SubprocessError):
        return False


class GuestUploads:
    def __init__(self, root: Optional[str], now: Callable[[], float] = time.time, floor_bytes: int = 20 * 10 ** 9, max_file: int = 8 * 10 ** 9,
                 per_ip_hour: int = 20 * 10 ** 9, max_active: int = 2, free: Callable[[str], int] = lambda p: shutil.disk_usage(p).free,
                 is_video: Callable[[str], bool] = ffprobe_video, mount_ok: Optional[Callable[[str], bool]] = None, log: Callable = lambda *a: None):
        self.root, self.now, self.floor, self.max_file, self.per_ip, self.max_active = root, now, floor_bytes, max_file, per_ip_hour, max_active
        self.free, self.is_video, self.log = free, is_video, log
        if mount_ok is None:
            from vsswitch.record import mount_ok as real
            mount_ok = real
        self.mount_ok = mount_ok
        self.show_tag: Callable[[], Optional[str]] = lambda: None   # the current or last show's folder name: a video is filed under it
        self.lock = threading.Lock()
        self.up: Dict[str, dict] = {}                 # token -> {ip, size, ext, t, got}
        self.ip_log: Dict[str, list] = {}             # ip -> [(time, bytes)] announced in the last hour
        self.writers: Dict[str, threading.Lock] = {}
        self.done: Dict[str, tuple] = {}              # token -> (ip, result, time)
        self.idx_lock = threading.Lock()

    @property
    def dir(self) -> str:
        return os.path.join(self.root or "", "guest-uploads")

    @staticmethod
    def safe_ext(name: str) -> str:
        ext = os.path.splitext(str(name))[1].lower()
        return ext if ext in EXTS else ".bin"

    def _ready(self) -> Optional[Tuple[int, dict]]:
        if not self.root or not os.path.isdir(self.root):
            return 503, {"error": "uploads are off: no recording drive is set on the Pi"}
        if not self.mount_ok(self.root):
            return 503, {"error": "uploads are off: the recording drive is not mounted"}
        return None

    def _part(self, token: str) -> str:
        return os.path.join(self.dir, token + ".part")

    # --- the three calls ---------------------------------------------------------------------------
    def start(self, ip: str, name: str, size, max_file: Optional[int] = None, per_ip: Optional[int] = None) -> Tuple[int, dict]:
        bad = self._ready()
        if bad:
            return bad
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            return 400, {"error": "size must be a positive number"}
        cap = min(self.max_file, max_file) if max_file else self.max_file       # a smaller cap can be given per call (the internet door)
        if size > cap:
            return 413, {"error": f"too big: the limit is {cap // 10 ** 9 or 1} GB per video" if cap >= 10 ** 9 else f"too big: the limit is {cap // 10 ** 6} MB per video"}
        with self.lock:
            self._expire()
            for t in [t for t, u in self.up.items() if u["ip"] == ip]:       # one open upload per address: a new start replaces the old
                self._drop(t)
            self.ip_log = {k: [x for x in v if self.now() - x[0] < 3600] for k, v in self.ip_log.items() if any(self.now() - x[0] < 3600 for x in v)}
            if len(self.up) >= self.max_active:
                return 429, {"error": "the Pi is receiving other videos: try again in a minute"}
            used = sum(b for t, b in self.ip_log.get(ip, []) if self.now() - t < 3600)
            if used + size > (min(self.per_ip, per_ip) if per_ip else self.per_ip):
                return 429, {"error": "that is a lot from this phone: try again later"}
            reserved = sum(u["size"] - u["got"] for u in self.up.values())
            if self.free(self.root) - reserved - size < self.floor:
                return 507, {"error": "the Pi has no room for that"}
            os.makedirs(self.dir, exist_ok=True)
            token = secrets.token_urlsafe(24)
            self.up[token] = {"ip": ip, "size": size, "ext": self.safe_ext(name), "t": self.now(), "seen": self.now(), "got": 0, "show": self._tag()}
            self.ip_log.setdefault(ip, []).append((self.now(), size))
            return 201, {"token": token, "chunk": CHUNK_MAX}

    def _tag(self) -> Optional[str]:
        try:
            t = self.show_tag()
        except Exception:
            return None
        return t if isinstance(t, str) and t.replace("-", "").isalnum() else None     # it becomes a folder name: only plain characters

    def count(self, tag: Optional[str]) -> int:
        """How many finished videos are filed under that show (the iPad's Files sheet says it). Unfinished .part files are not counted."""
        if not isinstance(tag, str) or not tag.replace("-", "").isalnum():
            return 0
        try:
            return sum(1 for f in os.listdir(os.path.join(self.dir, tag)) if f.startswith("up-"))
        except OSError:
            return 0

    def status(self, token: str, ip: str) -> Tuple[int, dict]:
        with self.lock:
            d = self.done.get(token) if isinstance(token, str) else None
            if d and d[0] == ip:
                return 200, dict(d[1])
            u = self.up.get(token) if isinstance(token, str) else None
            if u is None or u["ip"] != ip:
                return 404, {"error": "unknown upload"}
            return 200, {"received": u["got"], "size": u["size"], "state": "partial"}

    def chunk(self, token: str, ip: str, offset: int, stream, length: int) -> Tuple[int, dict]:
        """Take `length` bytes from `stream` at `offset`. 200 {received|state}, 409 {received} when the offset is not where we are."""
        with self.lock:
            d = self.done.get(token) if isinstance(token, str) else None
            if d and d[0] == ip:
                return 200, dict(d[1])
            u = self.up.get(token) if isinstance(token, str) else None
            if u is None or u["ip"] != ip:
                return 404, {"error": "unknown upload"}
            wl = self.writers.setdefault(token, threading.Lock())
        if not wl.acquire(blocking=False):
            return 409, {"error": "busy", "received": u["got"]}
        try:
            if length < 0 or length > CHUNK_MAX or offset < 0 or offset + length > u["size"]:
                return 400, {"error": "bad range", "received": u["got"]}
            if offset != u["got"]:
                return 409, {"error": "wrong offset", "received": u["got"]}
            part = self._part(token)
            try:
                with open(part, "r+b" if os.path.exists(part) else "wb") as fh:
                    fh.seek(offset); fh.truncate(offset)         # a retry rewrites from its offset: stray bytes of a stalled piece vanish
                    left = length
                    while left > 0:
                        blk = stream.read(min(1 << 20, left))
                        if not blk:
                            break
                        fh.write(blk); left -= len(blk)
                    fh.flush(); os.fsync(fh.fileno())
            except OSError as e:                                 # includes a read timeout: say what really landed
                self.log("upload piece failed", e)
                u["got"] = self._size(part)
                return 408, {"error": "the piece did not finish", "received": u["got"]}
            u["got"] = self._size(part); u["seen"] = self.now()
            if u["got"] < offset + length:                       # the sender hung up early
                return 400, {"error": "short piece", "received": u["got"]}
            if u["got"] < u["size"]:
                return 200, {"received": u["got"], "state": "partial"}
            return 200, self._finish(token, u)
        finally:
            wl.release()

    @staticmethod
    def _size(path: str) -> int:
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _finish(self, token: str, u: dict) -> dict:
        part = self._part(token)
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            for blk in iter(lambda: fh.read(1 << 20), b""):
                h.update(blk)
        sha = h.hexdigest()
        idx_path = os.path.join(self.dir, "index.json")
        with self.idx_lock:
            try:
                idx = json.load(open(idx_path))
            except (OSError, ValueError):
                idx = {}
            state = "stored"
            if sha in idx:
                state = "duplicate"
            elif not self.is_video(part):
                state = "not a video"
            if state == "stored":
                folder = os.path.join(self.dir, u["show"]) if u.get("show") else self.dir      # filed with the show it belongs to
                os.makedirs(folder, exist_ok=True)
                while True:
                    name = time.strftime("up-%Y%m%d-%H%M%S-", time.localtime(self.now())) + secrets.token_hex(4) + u["ext"]
                    if not os.path.exists(os.path.join(folder, name)):
                        break
                os.replace(part, os.path.join(folder, name))
                idx[sha] = {"name": name, "size": u["size"], "t": self.now(), "show": u.get("show")}
                with open(idx_path + ".tmp", "w") as fh:
                    json.dump(idx, fh)
                os.replace(idx_path + ".tmp", idx_path)
                self.log("guest video stored", name, u["size"])
            else:
                os.remove(part)
        result = {"state": state, "received": u["size"]}
        with self.lock:
            self.up.pop(token, None); self.writers.pop(token, None)
            self.done[token] = (u["ip"], result, self.now())
        return result

    # --- housekeeping -------------------------------------------------------------------------------
    def _drop(self, t: str):
        self.up.pop(t, None); self.writers.pop(t, None)
        try:
            os.remove(self._part(t))
        except OSError:
            pass

    def _expire(self):
        for t in [t for t, u in self.up.items() if self.now() - u["seen"] > IDLE_S]:
            self._drop(t)
        for t in [t for t, d in self.done.items() if self.now() - d[2] > DONE_KEEP_S]:
            self.done.pop(t, None)

    def sweep(self):
        """Forget abandoned uploads, and delete stray .part files (left by a restart) older than a day."""
        with self.lock:
            self._expire()
            live = {t + ".part" for t in self.up}
            try:
                for f in os.listdir(self.dir):
                    p = os.path.join(self.dir, f)
                    if f.endswith(".part") and f not in live and time.time() - os.path.getmtime(p) > ABANDON_S:
                        os.remove(p)
            except OSError:
                pass
