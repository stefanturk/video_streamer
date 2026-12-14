"""Record everything the Pi receives (storage step 7). Raw MPEG-TS bytes are tapped off each source's read loop into a bounded queue
and written by one thread per source, so a slow or failing disk can only cost recorded bytes (counted as drops), never the live feed.

  <root>/<show-id>/<source>.ts      one append file per source per show (a phone that drops and returns keeps writing the same file);
                                    written as <source>.ts.part and renamed when the clip ends, so a half-written file is never taken
                                    for a whole one (a .part left by a crash or a pulled cable is renamed at the next start: nothing is lost)
  <root>/<show-id>/manifest.json    per source: file, bytes, gaps, drops, first/last time, state; plus why recording stopped, if it did

Safe by construction: it only starts on a real mounted drive with room (not RAM, not the root filesystem unless allowed), it stops by
itself below a free-space floor, and names are reduced to plain file names.

When the drive goes away or turns read-only mid-show it says so (status() "problem" and "failed"), drops bytes instead of blocking the
feed, and carries on in a new numbered file (name-2.ts) as soon as the drive is back; set_root() moves the show to another drive the
same way. On FAT32 a clip is cut into pieces below its 4 GB file limit (name.ts, name-p2.ts, ...); on exFAT it never is."""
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
CHECK_S = 5.0            # how often the writers look at free space (and the watcher at the drive itself)
MANIFEST_S = 10.0
SYNC_S = 5.0             # a power cut loses at most this much of a recording: the writers push their file to the disk this often
FAT32_SPLIT = int(3.9e9) # FAT32 cannot hold a file of 4 GB: a clip there is cut into pieces this big
FAT32_FS = ("vfat", "msdos", "fat", "fat32")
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


def fs_type(path: str) -> str:
    """The filesystem `path` lives on, from /proc/mounts ('' if unknown, e.g. on a Mac)."""
    try:
        mp = os.path.realpath(path)
        while not os.path.ismount(mp):
            mp = os.path.dirname(mp)
        best = ("", "")
        for line in open("/proc/mounts"):
            dev, where, fs = line.split()[:3]
            if where == mp and len(where) >= len(best[0]):
                best = (where, fs)
        return best[1]
    except OSError:
        return ""


def writable(path: str) -> bool:
    """Can we write there right now? Not mounted read-only (statvfs), and a tiny test file can be made and removed."""
    try:
        if os.statvfs(path).f_flag & getattr(os, "ST_RDONLY", 1):
            return False
    except (OSError, AttributeError):
        return False
    probe = os.path.join(path, ".vs-write-test")
    try:
        with open(probe, "wb") as fh:
            fh.write(b"ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def _final_name(part: str) -> str:
    """x.ts.part -> x.ts, or x-recovered.ts (-2, -3...) if x.ts is taken: a rename never replaces a recording."""
    base = part[:-len(".part")]
    if not os.path.exists(base):
        return base
    stem = base[:-3] if base.endswith(".ts") else base
    for n in range(1, 1000):
        cand = f"{stem}-recovered{'' if n == 1 else '-' + str(n)}.ts"
        if not os.path.exists(cand):
            return cand
    return base + ".x"


def _finish_part(part: str) -> Optional[str]:
    try:
        if not os.path.exists(part):
            return None
        final = _final_name(part)
        os.rename(part, final)
        return final
    except OSError:
        return None                                              # the drive is gone: renamed at the next start


class _Src:
    def __init__(self, name, base, fname, max_chunks, folder):
        self.name, self.base, self.file, self.dir = name, base, fname, folder
        self.pieces = [fname]
        self.closed = False
        self.q: "queue.Queue" = queue.Queue(maxsize=max_chunks)
        self.bytes = self.gaps = self.drops = self.lost = 0
        self.worst_gap_s = 0.0               # frames that never reached tap() (camera buffer overflow) and the longest stretch
        self.first = self.last = None
        self.state = "ok"
        self.usb = False                     # a USB camera that was plugged in when this clip began (asked of Recorder.is_usb): its file gets the show mix
        self.thread: Optional[threading.Thread] = None


class Recorder:
    def __init__(self, root: str, floor_bytes: int = 20 * 10 ** 9, allow_root: bool = False, now: Callable[[], float] = time.time,
                 free: Callable[[str], int] = lambda p: shutil.disk_usage(p).free, mount_ok: Optional[Callable[[str], bool]] = None,
                 opener: Optional[Callable] = None, max_chunks: int = 2048, log: Callable = lambda *a: None,
                 writable: Callable[[str], bool] = writable, fstype: Callable[[str], str] = fs_type, split_bytes: int = FAT32_SPLIT,
                 watch_s: float = CHECK_S):
        self.root, self.floor, self.now, self.free, self.max_chunks, self.log = root, floor_bytes, now, free, max_chunks, log
        self.allow_root = allow_root
        self.is_usb: Callable[[str], bool] = lambda name: False     # set by the engine: is this source a USB camera that is plugged in? (2026-12-13: not by its name)
        self.mount_ok = mount_ok or (lambda p: globals()["mount_ok"](p, self.allow_root))
        self.opener = opener or (lambda p: open(p, "ab"))
        self.writable, self.fstype, self.split_bytes, self.watch_s = writable, fstype, split_bytes, watch_s
        self.lock = threading.Lock()
        self.show: Optional[str] = None
        self.dir = ""
        self.sources: Dict[str, _Src] = {}         # one per clip, keyed "name", then "name-2", "name-3"...
        self.current: Dict[str, str] = {}          # name -> key of the clip it is writing now
        self.quiet: Dict[str, float] = {}          # name -> ignore its bytes until then (just closed)
        self.clips: Dict[str, int] = {}            # name -> how many clips it has had this show
        self.failed: Dict[str, str] = {}           # name -> why its recording broke (cleared once the drive is fine again)
        self.problem = ""                          # what is wrong with the drive right now ('' = nothing)
        self.split = 0                             # bytes per piece on this drive (0 = never split)
        self.stopped: Optional[str] = None
        self.started = 0.0
        self._last_check = 0.0
        self._last_manifest = 0.0
        self._watch_stop = threading.Event()

    # --- control --------------------------------------------------------------------------------
    def _root_problem(self, root: str) -> str:
        if not root or not os.path.isdir(root) or not self.mount_ok(root):
            return "the recording drive is missing"
        if not self.writable(root):
            return "the recording drive is read-only"
        return ""

    def _split_for(self, root: str) -> int:
        try:
            return self.split_bytes if (self.fstype(root) or "").lower() in FAT32_FS else 0
        except OSError:
            return 0

    def _recover_parts(self, root: str):
        """Clips a crash or a pulled cable left as .part get their .ts name (never over an existing file)."""
        try:
            shows = [os.path.join(root, d) for d in os.listdir(root)]
        except OSError:
            return
        busy = {os.path.join(s.dir, p + ".part") for s in self.sources.values() if not s.closed and s.state != "failed" for p in s.pieces[-1:]}
        for d in shows:
            try:
                names = os.listdir(d) if os.path.isdir(d) else []
            except OSError:
                continue
            for n in names:
                p = os.path.join(d, n)
                if n.endswith(".ts.part") and p not in busy and _finish_part(p):
                    self.log("record: recovered", p)

    def start(self, show_id: str) -> str:
        """Begin recording into <root>/<show_id>. Returns "" when recording, else why it is not (shown on the iPad)."""
        self.stop()
        if not os.path.isdir(self.root):
            return "recording folder not found: is the drive plugged in and mounted?"      # never created here: it could land on the SD card
        if not self.mount_ok(self.root):
            return "no recording drive: the Pi is not recording"
        if not self.writable(self.root):
            return "the recording drive is read-only: the Pi is not recording"
        if self.free(self.root) < self.floor:
            return "not enough space on the recording drive"
        self._recover_parts(self.root)
        split = self._split_for(self.root)
        with self.lock:
            self.show = _plain(show_id); self.dir = os.path.join(self.root, self.show)
            self.sources, self.current, self.clips, self.quiet, self.failed = {}, {}, {}, {}, {}
            self.problem, self.split = "", split
            self.stopped, self.started = None, self.now()
            self._last_check = self.now(); self._last_manifest = 0.0
            try:
                os.makedirs(self.dir, exist_ok=True)
            except OSError as e:
                self.show = None
                return f"cannot create the show folder: {e}"
        self._manifest()
        if self.watch_s > 0:
            self._watch_stop = threading.Event()
            threading.Thread(target=self._watch, args=(self._watch_stop,), daemon=True, name="rec-watch").start()
        return ""

    def _watch(self, stop: threading.Event):
        while not stop.wait(self.watch_s):
            try:
                self.check()
            except Exception as e:                                 # the watcher must never take anything down
                self.log("record: check error", e)

    def check(self) -> str:
        """Is the drive still there and writable? Called every few seconds during a show. A problem ends every clip (each name is
        marked failed and its bytes are dropped); once the drive is fine again the next bytes open new numbered files. Returns the
        problem ('' = all well)."""
        with self.lock:
            if self.show is None:
                return ""
            root, folder = self.root, self.dir
        try:
            prob = self._root_problem(root)
        except OSError:
            prob = "the recording drive is not answering"
        if prob:
            with self.lock:
                if self.show is None:
                    return ""
                if prob != self.problem:
                    self.log("record:", prob)
                self.problem = prob
                for name in list(self.current):
                    self.failed.setdefault(name, prob)
            self._end_all()
            return prob
        with self.lock:
            if not (self.problem or self.failed):
                return ""
        try:
            os.makedirs(folder, exist_ok=True)                     # the drive is back (or it was one bad file): carry on
        except OSError as e:
            with self.lock:
                self.problem = f"cannot write to the recording drive: {e}"
            return self.problem
        self._recover_parts(root)
        with self.lock:
            self.log("record: the drive is fine again, recording carries on in new files")
            self.problem, self.failed = "", {}
        return ""

    def set_root(self, root: str, allow_root: bool = False) -> str:
        """Record somewhere else from now on (the drive manager picked another drive). Mid-show every clip ends where it is and the
        next bytes start new numbered files in <root>/<show>. Returns '' or why the new place cannot be written."""
        with self.lock:
            same = root == self.root
            self.root, self.allow_root = root, allow_root
            live = self.show is not None
            show = self.show or ""
        if same or not live:
            return ""
        self._end_all()
        prob = self._root_problem(root)
        folder = os.path.join(root, show)
        if not prob:
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError as e:
                prob = f"cannot create the show folder: {e}"
        split = self._split_for(root) if not prob else 0
        with self.lock:
            self.dir, self.split, self.problem = folder, split, prob
            self.failed = {n: prob for n in self.clips} if prob else {}
        self.log("record: moved to", root, prob)
        if not prob:
            self._manifest()
        return prob

    def _end_all(self):
        """Every clip being written finishes (flushed, renamed to .ts); the next bytes of a name start a new clip."""
        with self.lock:
            srcs = [self.sources[k] for k in self.current.values() if k in self.sources]
            self.current = {}
            for s in srcs:
                s.closed = True
        for s in srcs:
            try:
                s.q.put_nowait(None)
            except queue.Full:
                s.drops += 1                                       # its writer is stuck on a dead drive: it ends when that write fails

    def stop(self):
        self._watch_stop.set()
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
        if self.show is None or self.stopped or self.problem:
            return
        s = self.sources.get(self.current.get(name, ""))
        if s is None:
            with self.lock:
                if self.show is None or self.problem or name in self.failed:
                    return
                s = self.sources.get(self.current.get(name, ""))
                if s is None:
                    if self.now() < self.quiet.get(name, 0.0):
                        return
                    n = self.clips[name] = self.clips.get(name, 0) + 1
                    key = name if n == 1 else f"{name}-{n}"
                    s = self.sources[key] = _Src(key, name, _plain(key) + ".ts", self.max_chunks, self.dir)
                    try:
                        s.usb = bool(self.is_usb(name))
                    except Exception:
                        s.usb = False
                    self.current[name] = key
                    s.thread = threading.Thread(target=self._writer, args=(s, self.split), daemon=True, name=f"rec-{name}")
                    s.thread.start()
        if s.state == "failed":
            return
        try:
            s.q.put_nowait((self.now(), data))
        except queue.Full:
            s.drops += 1

    def note_lost(self, name: str, n: int, gap_s: float):
        """The camera reader saw n frames missing before the recorder (see FrameWatch). Called from its read loop: must never block."""
        with self.lock:
            s = self.sources.get(self.current.get(name, ""))
            if s is None:
                return
            s.lost += int(n); s.worst_gap_s = max(s.worst_gap_s, round(float(gap_s), 3))

    # --- the writer thread -------------------------------------------------------------------------
    def _fail(self, s: _Src, why: str):
        """This clip cannot be written: an alarm on the iPad, and the name's next bytes wait for the drive to be fine again."""
        s.state = "failed"
        with self.lock:
            if self.current.get(s.base) == s.name:
                self.current.pop(s.base, None)
            if self.show is not None:
                self.failed.setdefault(s.base, why)

    def _writer(self, s: _Src, split: int = 0):
        part = os.path.join(s.dir, s.file + ".part")
        last_sync = self.now()
        try:
            fh = self.opener(part)
        except OSError as e:
            self._fail(s, f"cannot open {s.file}: {e}"); self.log("record: cannot open", s.file, e); return
        in_piece = 0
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
                    if split and in_piece and in_piece + len(data) > split:          # FAT32: the next piece before the 4 GB limit
                        fh.flush(); self._sync(fh); fh.close(); _finish_part(part)
                        piece = f"{s.file[:-3]}-p{len(s.pieces) + 1}.ts"
                        s.pieces.append(piece)
                        part = os.path.join(s.dir, piece + ".part")
                        fh = self.opener(part); in_piece = 0
                    fh.write(data); s.bytes += len(data); in_piece += len(data)
                except OSError as e:
                    self._fail(s, f"write failed: {e}"); self.log("record: write failed", s.file, e); break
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
            _finish_part(part)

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
            return {"recording": self.show is not None and not self.stopped and not self.problem, "show": self.show, "stopped": self.stopped,
                    "problem": self.problem, "failed": sorted(self.failed), "root": self.root,
                    "sources": {n: {"bytes": s.bytes, "gaps": s.gaps, "drops": s.drops, "state": s.state,
                                       "lost": s.lost, "worst_gap_s": s.worst_gap_s} for n, s in self.sources.items()}}

    def _manifest(self, final: bool = False):
        with self.lock:
            if not self.dir or (self.show is None and not final):
                return
            self._last_manifest = self.now()
            m = {"show": os.path.basename(self.dir), "started": self.started, "stopped": self.stopped, "problem": self.problem,
                 "sources": {n: {"file": s.file, "pieces": list(s.pieces), "folder": s.dir, "bytes": s.bytes, "gaps": s.gaps, "drops": s.drops,
                                 "lost": s.lost, "worst_gap_s": s.worst_gap_s, "first": s.first, "last": s.last, "state": s.state, "usb": s.usb}
                             for n, s in self.sources.items()}}
        try:
            tmp = os.path.join(self.dir, "manifest.json.tmp")
            with open(tmp, "w") as fh:
                json.dump(m, fh, indent=1)
            os.replace(tmp, os.path.join(self.dir, "manifest.json"))
        except OSError:
            pass
