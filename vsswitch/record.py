"""Record everything the Pi receives (storage step 7). Raw MPEG-TS bytes are tapped off each source's read loop into a bounded queue
and written by one thread per source, so a slow or failing disk can only cost recorded bytes (counted as drops), never the live feed.

  <root>/<show-id>/<source>.ts      one append file per source per show (a phone that drops and returns keeps writing the same file)
  <root>/<show-id>/manifest.json    per source: file, bytes, gaps, drops, first/last time, state; plus why recording stopped, if it did

Safe by construction: it only starts on a real mounted drive with room (not RAM, not the root filesystem unless allowed), it stops by
itself below a free-space floor, and names are reduced to plain file names."""
import json
import os
import queue
import re
import shutil
import threading
import time
from typing import Callable, Dict, Optional

GAP_S = 3.0              # a source silent this long and then back counts as a gap in its file
QUIET_S = 2.0            # after a clip is closed its name is ignored this long: the old reader's last chunk must not open a new file
CHECK_S = 5.0            # how often the writers look at free space
MANIFEST_S = 10.0
SYNC_S = 5.0             # a power cut loses at most this much of a recording: the writers push their file to the disk this often
_RAMFS = ("tmpfs", "ramfs", "devtmpfs")


def _plain(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(s))[:80].lstrip(".") or "x"


def mount_ok(path: str, allow_root: bool = False) -> bool:
    """Is `path` on a real disk of its own? Not missing, not RAM, and not the root filesystem unless allow_root (a Pi booting from its SSD)."""
    if not os.path.isdir(path):
        return False
    mp = os.path.realpath(path)
    while not os.path.ismount(mp):
        mp = os.path.dirname(mp)
    if mp == "/" and not allow_root:
        return False
    try:
        best = ("", "")
        for line in open("/proc/mounts"):
            dev, where, fs = line.split()[:3]
            if where == mp and len(where) >= len(best[0]):
                best = (where, fs)
        if best[1] in _RAMFS:
            return False
    except OSError:
        pass                                                    # no /proc/mounts (macOS): the checks above are all we can do
    return True


class _Src:
    def __init__(self, name, fname, max_chunks):
        self.name, self.file = name, fname
        self.closed = False
        self.q: "queue.Queue" = queue.Queue(maxsize=max_chunks)
        self.bytes = self.gaps = self.drops = 0
        self.first = self.last = None
        self.state = "ok"
        self.thread: Optional[threading.Thread] = None


class Recorder:
    def __init__(self, root: str, floor_bytes: int = 20 * 10 ** 9, allow_root: bool = False, now: Callable[[], float] = time.time,
                 free: Callable[[str], int] = lambda p: shutil.disk_usage(p).free, mount_ok: Optional[Callable[[str], bool]] = None,
                 opener: Optional[Callable] = None, max_chunks: int = 2048, log: Callable = lambda *a: None):
        self.root, self.floor, self.now, self.free, self.max_chunks, self.log = root, floor_bytes, now, free, max_chunks, log
        self.mount_ok = mount_ok or (lambda p: globals()["mount_ok"](p, allow_root))
        self.opener = opener or (lambda p: open(p, "ab"))
        self.lock = threading.Lock()
        self.show: Optional[str] = None
        self.dir = ""
        self.sources: Dict[str, _Src] = {}         # one per clip, keyed "name", then "name-2", "name-3"...
        self.current: Dict[str, str] = {}          # name -> key of the clip it is writing now
        self.quiet: Dict[str, float] = {}          # name -> ignore its bytes until then (just closed)
        self.clips: Dict[str, int] = {}            # name -> how many clips it has had this show
        self.stopped: Optional[str] = None
        self.started = 0.0
        self._last_check = 0.0
        self._last_manifest = 0.0

    # --- control --------------------------------------------------------------------------------
    def start(self, show_id: str) -> str:
        """Begin recording into <root>/<show_id>. Returns "" when recording, else why it is not (shown on the iPad)."""
        self.stop()
        if not os.path.isdir(self.root):
            return "recording folder not found: is the drive plugged in and mounted?"      # never created here: it could land on the SD card
        if not self.mount_ok(self.root):
            return "no recording drive: the Pi is not recording"
        if self.free(self.root) < self.floor:
            return "not enough space on the recording drive"
        with self.lock:
            self.show = _plain(show_id); self.dir = os.path.join(self.root, self.show)
            self.sources, self.current, self.clips, self.quiet = {}, {}, {}, {}
            self.stopped, self.started = None, self.now()
            self._last_check = self.now(); self._last_manifest = 0.0
            try:
                os.makedirs(self.dir, exist_ok=True)
            except OSError as e:
                self.show = None
                return f"cannot create the show folder: {e}"
        self._manifest()
        return ""

    def stop(self):
        with self.lock:
            if self.show is None:
                return
            srcs = list(self.sources.values())
            self.show = None
        for s in srcs:
            if s.closed:
                continue                                           # its writer was already told to finish
            try:
                s.q.put(None, timeout=2)
            except queue.Full:
                pass
        for s in srcs:
            if s.thread:
                s.thread.join(timeout=5)
        self._manifest(final=True)

    def close(self, name: str):
        """End this name's current clip (a guest left). Its next bytes start a new file, name-2.ts, so each visit is its own video."""
        with self.lock:
            key = self.current.pop(name, None)
            s = self.sources.get(key) if key else None
            if s is None or s.closed:
                return
            s.closed = True
            self.quiet[name] = self.now() + QUIET_S
        try:
            s.q.put_nowait(None)                                   # the writer flushes and closes by itself; never wait here
        except queue.Full:
            s.drops += 1
            s.closed = False; self.current[name] = key              # cannot finish it right now: keep it as it was

    # --- the tap (called from each source's read loop: must never block) -------------------------------
    def tap(self, name: str, data: bytes):
        if self.show is None or self.stopped:
            return
        s = self.sources.get(self.current.get(name, ""))
        if s is None:
            with self.lock:
                if self.show is None:
                    return
                s = self.sources.get(self.current.get(name, ""))
                if s is None:
                    if self.now() < self.quiet.get(name, 0.0):
                        return
                    n = self.clips[name] = self.clips.get(name, 0) + 1
                    key = name if n == 1 else f"{name}-{n}"
                    s = self.sources[key] = _Src(key, _plain(key) + ".ts", self.max_chunks)
                    self.current[name] = key
                    s.thread = threading.Thread(target=self._writer, args=(s,), daemon=True, name=f"rec-{name}")
                    s.thread.start()
        if s.state == "failed":
            return
        try:
            s.q.put_nowait((self.now(), data))
        except queue.Full:
            s.drops += 1

    # --- the writer thread -------------------------------------------------------------------------
    def _writer(self, s: _Src):
        fh = None
        last_sync = self.now()
        try:
            fh = self.opener(os.path.join(self.dir, s.file))
        except OSError as e:
            s.state = "failed"; self.log("record: cannot open", s.file, e); return
        try:
            while True:
                item = s.q.get()
                if item is None:
                    break
                t, data = item
                if s.last is not None and t - s.last > GAP_S:
                    s.gaps += 1
                if s.first is None:
                    s.first = t
                s.last = t
                try:
                    fh.write(data); s.bytes += len(data)
                except OSError as e:
                    s.state = "failed"; self.log("record: write failed", s.file, e); break
                self._housekeeping()
                if self.now() - last_sync >= SYNC_S:
                    last_sync = self.now(); self._sync(fh)
            if s.state != "failed":
                try: fh.flush()
                except OSError: s.state = "failed"
                self._sync(fh)
        finally:
            try: fh.close()
            except OSError: pass

    @staticmethod
    def _sync(fh):
        """Flush Python's buffer and ask the OS to put it on the disk. A test double without a real file is simply skipped."""
        try:
            fh.flush(); os.fsync(fh.fileno())
        except (OSError, AttributeError, ValueError):
            pass

    def _housekeeping(self):
        now = self.now()
        if now - self._last_check >= CHECK_S:
            self._last_check = now
            try:
                if self.free(self.root) < self.floor:
                    self.stopped = "disk floor"; self.log("record: stopped, disk below the floor")
            except OSError:
                self.stopped = "disk error"
        if now - self._last_manifest >= MANIFEST_S:
            self._manifest()

    # --- reporting ----------------------------------------------------------------------------------
    def status(self) -> dict:
        with self.lock:
            return {"recording": self.show is not None and not self.stopped, "show": self.show, "stopped": self.stopped,
                    "sources": {n: {"bytes": s.bytes, "gaps": s.gaps, "drops": s.drops, "state": s.state} for n, s in self.sources.items()}}

    def _manifest(self, final: bool = False):
        with self.lock:
            if not self.dir or (self.show is None and not final):
                return
            self._last_manifest = self.now()
            m = {"show": os.path.basename(self.dir), "started": self.started, "stopped": self.stopped,
                 "sources": {n: {"file": s.file, "bytes": s.bytes, "gaps": s.gaps, "drops": s.drops, "first": s.first, "last": s.last, "state": s.state}
                             for n, s in self.sources.items()}}
        try:
            tmp = os.path.join(self.dir, "manifest.json.tmp")
            with open(tmp, "w") as fh:
                json.dump(m, fh, indent=1)
            os.replace(tmp, os.path.join(self.dir, "manifest.json"))
        except OSError:
            pass
