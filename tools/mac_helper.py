#!/usr/bin/env python3
"""The storage helper: where phones send their 4K files (storage step 4, 0.24). Standard library only. It runs on the Pi next to the
2TB drive (the default destination), or on a Mac or any computer. Every connection goes TOWARD this helper: the Pi polls GET /status
and announces files; phones PUT chunks. Nothing here reaches out.

    python3 tools/mac_helper.py --dest ~/Movies/VideoStreamer [--port 9300] [--state ~/.video_streamer_helper]
    # on the Pi, with the drive mounted at /mnt/show2tb (refuses to write anything while it is not mounted):
    python3 tools/mac_helper.py --dest /mnt/show2tb/video_streamer/phones --require-mount --label "Pi 2TB drive" --kind pi-drive --floor-gb 20

Pi/iPad side (needs the helper key, printed on start):   GET /status, POST /announce, POST /ack      header X-Helper-Key
Phone side (the per-file token IS the credential):       HEAD /put/<token>, PUT /put/<token>?offset=N   (X-Sha256 on the last chunk)

A file counts as copied only when its whole-file SHA-256 matched. It lands in <dest>/<phone>/<name>, never overwrites (a different
file with a taken name gets _2, _3), and an identical one already there is not stored twice."""
import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

CHUNK = 1 << 20
EXPIRE_S = 7 * 86400          # an announced upload nobody has touched for a week lets go of its reserved space and its part file
DONE_KEEP_S = 90 * 86400      # a phone may ask "was it received?" long after the Pi has acknowledged it
_RAMFS = {"tmpfs", "ramfs", "devtmpfs"}
MAX_SPEEDTEST = 128 << 20     # the Pi's speed test sends at most this much in one go (it is thrown away)
MAX_PUT = 256 << 20           # one PUT carries at most this much (the phone sends 16-64 MB pieces)
SAFE = re.compile(r"[^A-Za-z0-9._-]")


def mount_ok(path: str, allow_root: bool = False) -> bool:
    """Is `path` on a real disk of its own? Not missing, not RAM, and not the root filesystem unless allow_root (same rule as
    vsswitch.record.mount_ok; copied so this file still runs alone on a Mac or a friend's computer)."""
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
        pass
    return True


def safe_name(s: str, fallback: str = "file") -> str:
    s = SAFE.sub("_", os.path.basename(str(s).replace("\\", "/")))[:96].lstrip(".")
    return s or fallback


def _fsync_dir(path):
    """Push a folder's entries (a rename, a new name) to the disk, so a power cut cannot lose a file we already called verified."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_atomic(path, text):
    """Temp file, fsync, rename over the old one, fsync the folder: the old file stays whole if power drops mid-write."""
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        fh.write(text); fh.flush(); os.fsync(fh.fileno())
    os.replace(tmp, path)
    _fsync_dir(os.path.dirname(os.path.abspath(path)))


def parse_wifi(text: str):
    """The Mac's current Wi-Fi from `system_profiler SPAirPortDataType`: {name, band, rate} of the network it is on, never a neighbour's.
    None when it is not on Wi-Fi (2026-12-11, E2: the Pi suggests the faster band when a copy is slow)."""
    lines = text.splitlines()
    for n, ln in enumerate(lines):
        if ln.strip() != "Current Network Information:":
            continue
        base = len(ln) - len(ln.lstrip())
        out = {}
        for m in lines[n + 1:]:
            ind = len(m) - len(m.lstrip())
            if m.strip() and ind <= base:
                break
            s = m.strip()
            if ind == base + 2 and s.endswith(":") and "name" not in out:
                out["name"] = s[:-1]
            elif s.startswith("Channel:"):
                band = re.search(r"\((\d(?:\.\d)?)\s?GHz", s)
                out["band"] = "2.4 GHz" if band and band.group(1) == "2" else (band.group(1) + " GHz" if band else "")
            elif s.startswith("Transmit Rate:"):
                try:
                    out["rate"] = int(float(s.split(":", 1)[1].split()[0]))
                except (ValueError, IndexError):
                    pass
        return {"name": out.get("name", ""), "band": out.get("band", ""), "rate": out.get("rate", 0)} if out.get("name") else None
    return None


def parse_ips(text: str) -> list:
    """Every real IPv4 address of this computer from `ifconfig -a` (macOS) or `ip -4 -o addr` (Linux): not loopback, link-local or a tunnel's.
    The Pi keeps this list: a name like showmac.local can point at an address from the network the Mac has just left (2026-12-12)."""
    out, iface = [], ""
    for ln in text.splitlines():
        if ln and not ln[0].isspace() and ":" in ln.split()[0]:
            iface = ln.split(":")[0].split()[0]                    # ifconfig: "en0: flags=..."
        m = re.match(r"\s*\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)", ln)     # ip: "2: eth0    inet 192.168.8.161/24 ..."
        if m:
            iface, ip = m.group(1), m.group(2)
        else:
            m = re.match(r"\s+inet\s+(\d+\.\d+\.\d+\.\d+)\s+(?:-->\s+\S+\s+)?netmask", ln)
            ip = m.group(1) if m else ""
            if m and "-->" in ln:
                continue                                           # a point-to-point tunnel
        if ip and not ip.startswith(("127.", "169.254.")) and not iface.startswith(("lo", "utun", "tun", "docker", "veth", "br-", "awdl", "llw")) and ip not in out:
            out.append(ip)
    return out


class IpWatch:
    """This computer's addresses, read at most every half minute (a failing read is just an empty list)."""
    EVERY_S = 30.0

    def __init__(self, read=None, now=time.time):
        self._read, self._now, self._at, self._val = read or self._system, now, None, []

    @staticmethod
    def _system() -> str:
        for cmd in (["ifconfig", "-a"], ["ip", "-4", "-o", "addr", "show"]):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
                if out.strip():
                    return out
            except (OSError, subprocess.SubprocessError):
                continue
        return ""

    def get(self) -> list:
        t = self._now()
        if self._at is None or t - self._at >= self.EVERY_S:
            self._at = t
            try:
                self._val = parse_ips(self._read())
            except (OSError, subprocess.SubprocessError, ValueError):
                self._val = []
        return list(self._val)


class WifiWatch:
    """Reads the Mac's Wi-Fi at most once a minute. system_profiler takes seconds, so get() NEVER waits for it: it returns the last answer and,
    when that is a minute old, starts a read in the background (`background=False` reads in place, for tests). Any failure is just 'unknown'."""
    EVERY_S = 60.0

    def __init__(self, read=None, now=time.time, background: bool = True):
        self._read = read or self._system_profiler
        self._now = now; self._at = None; self._val = None; self._bg = background; self._busy = False
        self._lock = threading.Lock()

    @staticmethod
    def _system_profiler() -> str:
        return subprocess.run(["system_profiler", "SPAirPortDataType"], capture_output=True, text=True, timeout=20).stdout

    def _look(self):
        try:
            v = parse_wifi(self._read())
        except (OSError, subprocess.SubprocessError, ValueError):
            v = None
        with self._lock:
            self._val = v; self._busy = False

    def get(self):
        t = self._now()
        with self._lock:
            stale = (self._at is None or t - self._at >= self.EVERY_S) and not self._busy
            if stale:
                self._at = t; self._busy = True
            val = self._val
        if stale:
            if self._bg:
                threading.Thread(target=self._look, daemon=True).start()
            else:
                self._look(); val = self._val
        return val


class Helper:
    def __init__(self, dest: str, state_dir: str, floor_gb: float = 20.0, key: str = "", require_mount: bool = False,
                 allow_root: bool = False, mount_ok=None, now=time.time, label: str = "", kind: str = "", archive: bool = False):
        """`require_mount`: the destination must be a real disk of its own (a USB drive), checked on every call, and nothing is ever
        created under a mount point that is not there (an unmounted drive must not fill the SD card)."""
        self.dest, self.state_dir, self.floor = dest, state_dir, floor_gb * 1e9
        self.require_mount, self.now, self.label, self.kind = require_mount, now, label, kind
        self.archive = archive          # dest is the long-term drive (the 2TB): a file verified here may be cleared from the Pi
        self.boot = secrets.token_hex(6)  # this run: a send that sees it change (the 2TB went, another helper took the port) stops clearing
        self._mount_ok = mount_ok or (lambda p: globals()["mount_ok"](p, allow_root))
        os.makedirs(state_dir, exist_ok=True)
        if not require_mount:
            os.makedirs(dest, exist_ok=True)
        self.key = key or self._key()
        self.lock = threading.RLock()
        self.locks = {}                       # token -> writer lock
        self.hashers = {}                     # token -> [bytes hashed, hashlib object]: the file's SHA-256 is built while it arrives
        self.announced = self._load("announced.json")    # token -> {pid,id,name,size,t,seen,sha,ip}
        self.verified = self._load("verified.json")      # token -> {pid,id,name,size,sha,dest,probe,t}  (until the Pi acks it)
        self.done = self._load("done.json")              # token -> {size,sha,t}: kept after the ack so the phone can still hear "verified"
        self.busy_until = 0.0
        self.rx_at = None                      # when the last byte arrived (None: none yet in this run)
        self.rx_bytes = 0                      # every byte received since this run began: the Pi's stall watch reads it (2026-12-12)
        self.ips = IpWatch()                   # every address of this computer, on each answer: the Pi tries them all (2026-12-12)
        self.wifi = None                       # a WifiWatch when run for real (main): this Mac's Wi-Fi network and band, for the Pi's slow-copy hint
        self.log_path = os.path.join(state_dir, "helper.log")
        self.filer = None                     # tools/mac_filer.Filer on the Mac (--file-into): each checked file goes to its final place
        self._file_kick = threading.Event()
        self.landing = set()                  # paths of files that have just been renamed into place and have no record yet (the filer leaves them)

    # --- the filer (2026-11-25): only on the Mac ------------------------------------------------------------------------
    def start_filer(self):
        """One background worker files whatever can be filed, whenever a file is verified (and once at the start)."""
        if self.filer is None:
            return
        def run():
            while True:
                self._file_kick.wait(30.0); self._file_kick.clear()
                try:
                    self.file_now()
                except Exception as e:                                    # never takes the receiver down
                    self.log("filer error", e)
        threading.Thread(target=run, daemon=True, name="filer").start()
        self._file_kick.set()

    def file_now(self) -> int:
        with self.lock:
            recs = {}
            for t, r in self.done.items():
                r = dict(r)
                if not (r.get("pid") and r.get("name")):        # received before the filer (2026-11-24): <dest>/<pid>/<name> says it
                    d = os.path.relpath(r.get("dest") or "", self.dest)
                    parts = d.split(os.sep)
                    if len(parts) != 2 or parts[0] in ("", ".", ".."):
                        continue
                    r["pid"], r["name"] = parts
                recs[t] = r
            known = {os.path.abspath(r.get("dest") or "") for r in recs.values()}
        for pid in self._listdir(self.dest):                       # files here with no record (received by another run): a
            folder = os.path.join(self.dest, pid)                  # show.json may still name them; the filer leaves the rest alone
            if pid.startswith(".") or not os.path.isdir(folder):
                continue
            for name in self._listdir(folder):
                p = os.path.abspath(os.path.join(folder, name))
                if name.startswith(".") or p in known or not os.path.isfile(p):
                    continue
                with self.lock:                                    # a file that landed after the list was made is not a stranger
                    if p in self.landing or any(os.path.abspath(r.get("dest") or "") == p for r in self.done.values()):
                        continue
                recs["file:" + p] = {"pid": pid, "name": name, "dest": p, "size": os.path.getsize(p), "t": os.path.getmtime(p)}
        n = self.filer.file_all(recs)
        if getattr(self.filer, "mac_camera_dir", ""):
            try:
                self.filer.carry_mac_camera()                      # this Mac's own camera recordings go into their shows too (2026-12-11)
            except Exception as e:                                 # never stops the filing
                self.log("mac camera filing error", e)
        try:
            self.filer.hide_show_files()                           # the set notes never show in Finder (2026-12-11); safe to repeat every pass
        except Exception as e:                                     # never stops the filing
            self.log("hide show.json error", e)
        with self.lock:
            for t, r in recs.items():
                if t in self.done:
                    for k in ("dest", "filed", "filed_size", "src", "pid", "name", "waiting"):
                        if k in r:
                            self.done[t][k] = r[k]
                        elif k == "waiting":
                            self.done[t].pop(k, None)
                    if t in self.verified:
                        self.verified[t]["dest"] = r.get("dest", self.verified[t].get("dest"))
            self._save()
        return n

    @staticmethod
    def _listdir(p):
        try:
            return sorted(os.listdir(p))
        except OSError:
            return []

    def is_safe(self, rec: dict) -> bool:
        """May the Pi (or a phone) clear its copy of this file? Only from the archive, with the file really there now; with the
        filer on, only once it is at its final place."""
        if not self.archive or not self.ready():
            return False
        p = rec.get("dest")
        if self.filer is not None:
            if not rec.get("filed"):
                return False
            return bool(p) and os.path.isfile(p) and os.path.getsize(p) == rec.get("filed_size", rec["size"])
        return bool(p) and os.path.isfile(p) and os.path.getsize(p) == rec["size"]

    # --- files that moved onto this drive from the Mac's own disk (2026-11-30) ------------------------------------------------
    def adopt(self, prev_state: str, prev_root: str, root: str) -> int:
        """The Mac helper that ran while the 2TB was away filed files under `prev_root`; the launcher later moved them to the same place under
        `root` (this drive). Take over its record of each one that is really here now at the size it was filed at, so this helper can say
        "verified, on the archive" for it. Nothing is re-hashed: the move was SHA-checked. Returns how many records were taken."""
        try:
            with open(os.path.join(prev_state, "done.json")) as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            return 0
        if not isinstance(old, dict) or not prev_root or not root:
            return 0
        prev_root = os.path.normpath(prev_root)
        n = 0
        with self.lock:
            for t, r in old.items():
                if t in self.done or not isinstance(r, dict) or not r.get("dest"):
                    continue
                rel = os.path.relpath(os.path.normpath(r["dest"]), prev_root)
                if rel.startswith(".."):
                    continue
                new = os.path.join(root, rel)
                try:
                    if not os.path.isfile(new) or os.path.getsize(new) != r.get("filed_size", r.get("size")):
                        continue
                except OSError:
                    continue
                self.done[t] = dict(r, dest=new, filed=True)
                n += 1
            if n:
                self._save()
                self.log("took over", n, "files the Mac moved here from its own disk")
        return n

    VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".ts", ".mkv")

    def have(self, items: list, dry: bool = False) -> list:
        """Per item {pid, name, size[, show, label]}: {"have": bool, "label": str}. True only on the archive, with the file really on this drive at
        its filed size. An item with no record of ours but a `show` and a camera `label` is also looked for in that show's own folder (see
        _look): found there at exactly that size, a record is ADDED (never a file moved, renamed or deleted). `dry`: say what would be added
        ({"would_adopt": path}) and write nothing."""
        out, added = [], 0
        with self.lock:
            ready = self.archive and self.ready()
            idx = {}
            if ready:
                for r in self.done.values():
                    if r.get("pid") and r.get("name"):
                        idx.setdefault((r["pid"], r["name"], r.get("size")), []).append(r)
            for it in items[:500]:
                ok, found = False, ""
                try:
                    for r in idx.get((str(it.get("pid")), str(it.get("name")), it.get("size")), []):
                        p = r.get("dest")
                        if p and os.path.isfile(p) and os.path.getsize(p) == r.get("filed_size", r["size"]):
                            ok = True; break
                    if not ok and ready:
                        found = self._look(it)
                        if found and not dry:
                            self._adopt_found(it, found); added += 1
                            ok, found = True, ""
                except (OSError, AttributeError, TypeError, ValueError):
                    ok = False
                row = {"have": ok, "label": self.label if ok else ""}
                if found:
                    row["would_adopt"] = found
                out.append(row)
            if added:
                self._save()
        return out

    def _look(self, it: dict) -> str:
        """The path of the file the Pi means, found by sight: this show's folder (the filer knows it), its "<folder> Video" folder, the camera's
        name (plus a number for a second take) and the exact byte size. "" when it is not plainly there."""
        show, label, size = str(it.get("show") or ""), str(it.get("label") or ""), it.get("size")
        sets = ((self.filer.state.get("sets") or {}) if self.filer is not None and hasattr(self.filer, "state") else {})
        folder = sets.get(show)
        if not (folder and label and isinstance(size, int)) or "/" in label or "\\" in label or label.startswith(".") or not os.path.isdir(folder):
            return ""
        vdir = os.path.join(folder, os.path.basename(folder) + " Video")
        for name in self._listdir(vdir):
            stem, ext = os.path.splitext(name)
            if ext.lower() not in self.VIDEO_EXTS or name.startswith("."):
                continue
            if stem != label and not (stem.startswith(label + " ") and stem[len(label) + 1:].isdigit()):
                continue
            p = os.path.join(vdir, name)
            try:
                if os.path.isfile(p) and os.path.getsize(p) == size:
                    return p
            except OSError:
                continue
        return ""

    def _adopt_found(self, it: dict, path: str):
        """Add the record that lets have() say yes from now on. Same shape as a received file's, marked `adopted`; nothing is re-hashed."""
        token = "found-" + hashlib.sha1(("%s|%s|%s" % (it.get("pid"), it.get("name"), it.get("size"))).encode()).hexdigest()[:24]
        if token in self.done:
            return
        self.done[token] = {"pid": str(it.get("pid")), "name": str(it.get("name")), "size": int(it["size"]), "t": self.now(), "dest": path,
                            "filed": True, "filed_size": int(it["size"]), "adopted": True}
        self.log("found on the drive", it.get("pid"), it.get("name"), "->", path)

    # --- persistence ----------------------------------------------------------------------------
    def _key(self) -> str:
        p = os.path.join(self.state_dir, "key")
        try:
            return open(p).read().strip()
        except OSError:
            k = secrets.token_urlsafe(12)
            with open(p, "w") as fh:
                fh.write(k)
            os.chmod(p, 0o600)
            return k

    def _load(self, name):
        try:
            d = json.load(open(os.path.join(self.state_dir, name)))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        for name, d in (("announced.json", self.announced), ("verified.json", self.verified), ("done.json", self.done)):
            _write_atomic(os.path.join(self.state_dir, name), json.dumps(d))

    def log(self, *m):
        try:
            with open(self.log_path, "a") as fh:
                fh.write(time.strftime("%F %T ") + " ".join(str(x) for x in m) + "\n")
        except OSError:
            pass

    # --- space ----------------------------------------------------------------------------------
    def ready(self) -> bool:
        """Is the destination there and usable? Creates it (and only it) once the disk it belongs on is mounted."""
        if not self.require_mount:
            try:
                os.makedirs(self.dest, exist_ok=True)         # a receiving folder someone threw away is simply made again
            except OSError:
                return False
            return True
        probe = self.dest
        while probe and not os.path.isdir(probe) and os.path.dirname(probe) != probe:
            probe = os.path.dirname(probe)
        if not self._mount_ok(probe):
            return False
        try:
            os.makedirs(self.dest, exist_ok=True)
        except OSError:
            return False
        return True

    def free(self) -> int:
        """Free bytes on the disk the destination is (or would be) on: a missing folder is measured by its nearest existing parent,
        not as zero (that told the Pi "no room" when the folder had been thrown away)."""
        p = self.dest
        while p and not os.path.exists(p) and os.path.dirname(p) != p:
            p = os.path.dirname(p)
        try:
            return shutil.disk_usage(p).free
        except OSError:
            return 0

    def reap(self):
        """Let go of uploads nobody has touched for a week (their reserved space and part file) and of old receipts."""
        with self.lock:
            t0, gone = self.now(), []
            for t, a in list(self.announced.items()):
                busy = t in self.locks and self.locks[t].locked()                  # a piece is being written right now
                if not busy and t0 - max(a.get("t", t0), a.get("seen", 0)) > EXPIRE_S:
                    gone.append(t); self.announced.pop(t, None); self.hashers.pop(t, None)
                    try:
                        os.remove(self.part_path(t))
                    except OSError:
                        pass
                    self.log("expired", a.get("pid"), a.get("name"))
            for t, d in list(self.done.items()):
                if t0 - d.get("t", t0) > DONE_KEEP_S:
                    self.done.pop(t, None); gone.append(t)
            if gone:
                self._save()

    def reserved(self) -> int:
        with self.lock:
            return sum(max(0, a["size"] - self.part_size(t)) for t, a in self.announced.items())

    def part_path(self, token: str) -> str:
        return os.path.join(self.dest, ".parts", safe_name(token) + ".part")      # on the destination drive: the final rename stays on one disk

    def part_size(self, token: str) -> int:
        try:
            return os.path.getsize(self.part_path(token))
        except OSError:
            return 0

    # --- the Pi's calls ---------------------------------------------------------------------------
    def status(self) -> dict:
        with self.lock:
            self.reap()
            ok = self.ready()
            return {"ok": True, "ready": ok, "mounted": ok, "label": self.label, "kind": self.kind, "archive": bool(self.archive),
                    "free_gb": round(self.free() / 1e9, 1) if ok else 0, "floor_gb": round(self.floor / 1e9, 1), "dest": self.dest,
                    "busy": time.time() < self.busy_until, "wifi": self.wifi.get() if self.wifi is not None else None, "ips": self.ips.get(), "rx_bytes": self.rx_bytes, "rx_idle_s": round(self.now() - self.rx_at, 1) if self.rx_at is not None else None,
                    "active": [{"pid": a["pid"], "name": a["name"], "got": self.part_size(t), "size": a["size"]} for t, a in self.announced.items()],
                    "verified": [dict(v, token=t) for t, v in self.verified.items()],
                    **({"filer": self.filer.status()} if self.filer is not None else {})}

    def announce(self, token: str, pid: str, fid: int, name: str, size: int, sha: str = "", ip: str = "") -> int:
        """The Pi says: this phone will send this file under this token. 200 ok, 503 drive not there, 507 no room, 400 junk.
        `sha` (the file's SHA-256 as the phone reported it) and `ip` (the phone's address) are optional; when given they are enforced,
        so a stranger who got hold of a token cannot slip in a different file."""
        if not re.fullmatch(r"[\w\-]{16,64}", token) or not isinstance(size, int) or size <= 0 or not isinstance(fid, int):
            return 400
        sha = str(sha or "").lower()
        if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
            return 400
        with self.lock:
            self.reap()
            if token in self.announced or token in self.verified or token in self.done:
                return 200                                                   # the Pi asking again is harmless
            if not self.ready():
                return 503
            if self.free() - self.reserved() - size < self.floor:
                self.log("refused (no room)", pid, name, size)
                return 507
            self.announced[token] = {"pid": safe_name(pid, "phone"), "id": fid, "name": safe_name(name, "video.mp4"), "size": size,
                                     "t": self.now(), "sha": sha, "ip": str(ip or "")[:64]}
            self._save()
            self.log("announced", pid, name, size)
            return 200

    def ack(self, tokens) -> None:
        with self.lock:
            for t in tokens:
                self.verified.pop(t, None)
            self._save()

    # --- the phone's calls ------------------------------------------------------------------------
    def writer(self, token: str):
        with self.lock:
            return self.locks.setdefault(token, threading.Lock())

    def hash_into(self, token: str, offset: int, data: bytes):
        """Keep the running SHA-256 in step with what has been written (in order). Dropped if the pieces ever come out of step."""
        st = self.hashers.get(token)
        if st is None or st[0] != offset:
            return
        st[1].update(data); st[0] += len(data)

    def hasher_at(self, token: str, offset: int):
        """The running hash for bytes [0, offset) of this part: reused if we have it, otherwise rebuilt from the part (after a restart)."""
        st = self.hashers.get(token)
        if st is not None and st[0] == offset:
            return st
        h, left = hashlib.sha256(), offset
        try:
            with open(self.part_path(token), "rb") as fh:
                while left > 0:
                    blk = fh.read(min(CHUNK, left))
                    if not blk:
                        break
                    h.update(blk); left -= len(blk)
        except OSError:
            pass
        st = self.hashers[token] = [offset - left, h]
        return st

    def finish_later(self, token: str):
        """Finish a complete part in the background (a phone asked about it and nothing else will). One at a time per token."""
        def run():
            lock = self.writer(token)
            if not lock.acquire(blocking=False):
                return
            try:
                if token in self.announced:
                    self.finish(token, "")
            except OSError:
                pass                                                              # drive vanished: it is tried again at the next ask
            finally:
                lock.release()
        threading.Thread(target=run, daemon=True).start()

    def finish(self, token: str, claimed_sha: str):
        """All bytes are in: check the SHA-256 (already built while the pieces arrived), then move the file into place. Returns (code, message)."""
        a = self.announced[token]
        part = self.part_path(token)
        if not self.ready():
            return 503, "drive not available"                                # the part stays; the phone asks again later
        st = self.hashers.get(token)
        if st is not None and st[0] == a["size"]:
            sha = st[1].hexdigest()
        else:
            sha = self._sha_of(part)
        self.hashers.pop(token, None)
        if (claimed_sha and sha != claimed_sha.lower()) or (a.get("sha") and sha != a["sha"]):
            os.remove(part)                                                  # the phone starts this file again from zero
            self.log("hash mismatch", a["pid"], a["name"])
            return 422, "sha mismatch"
        folder = os.path.join(self.dest, a["pid"]); os.makedirs(folder, exist_ok=True)
        final, n, landed = os.path.join(folder, a["name"]), 1, ""
        stem, ext = os.path.splitext(a["name"])
        while os.path.exists(final):
            if os.path.getsize(final) == a["size"] and self._sha_of(final) == sha:      # already here, identical: no second copy
                os.remove(part); break
            n += 1; final = os.path.join(folder, f"{stem}_{n}{ext}")
        else:
            landed = os.path.abspath(final)
            with self.lock:
                self.landing.add(landed)                                    # 2026-12-13: not a stranger to the filer while its record is being made
            os.rename(part, final)
        try:
            _fsync_dir(folder); _fsync_dir(os.path.dirname(part))               # the new name is on the disk before anyone hears "verified"
            probe = self.probe(final)
            with self.lock:
                self.verified[token] = {"pid": a["pid"], "id": a["id"], "name": a["name"], "size": a["size"], "sha": sha, "dest": final, "probe": probe, "t": self.now()}
                self.done[token] = {"size": a["size"], "sha": sha, "t": self.now(), "dest": final, "pid": a["pid"], "name": a["name"]}
                for t2, a2 in list(self.announced.items()):   # the same file announced under another token (an older try): it is here now
                    if t2 != token and (a2.get("pid"), a2.get("name"), a2.get("size")) == (a["pid"], a["name"], a["size"]) \
                            and not (t2 in self.locks and self.locks[t2].locked()):
                        self.announced.pop(t2, None); self.hashers.pop(t2, None)
                        try:
                            os.remove(self.part_path(t2))
                        except OSError:
                            pass
                self.announced.pop(token, None); self._save()
        finally:
            if landed:
                with self.lock:
                    self.landing.discard(landed)
        self.log("verified", a["pid"], a["name"], sha[:12], probe)
        self._file_kick.set()
        return 200, "verified"

    @staticmethod
    def _sha_of(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for blk in iter(lambda: fh.read(CHUNK), b""):
                h.update(blk)
        return h.hexdigest()

    @staticmethod
    def probe(path: str) -> str:
        """'ok', 'unplayable' (the phone never finished the file: repair with tools/repair_recording.py), or 'unchecked'."""
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                               capture_output=True, timeout=30)
            return "ok" if r.returncode == 0 and r.stdout.strip() not in (b"", b"N/A") else "unplayable"
        except (OSError, subprocess.SubprocessError):
            return "unchecked"


def make_handler(helper: Helper):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, *a):
            pass

        def _send(self, code, obj=None, extra=None):
            body = b"" if obj is None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, str(v))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _key_ok(self):
            return secrets.compare_digest(self.headers.get("X-Helper-Key", ""), helper.key)

        def _json(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0 or n > 65536:
                raise ValueError("bad body")
            d = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(d, dict):
                raise ValueError("bad body")
            return d

        def _refuse(self, code, obj, extra=None):
            """Answer an upload we will not take. Read a modest body first so an honest client sees the answer, not a broken pipe."""
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if 0 < n <= (8 << 20):
                    self.rfile.read(n)
                else:
                    self.close_connection = True
            except (ValueError, OSError):
                self.close_connection = True
            return self._send(code, obj, extra)

        def _token(self):
            m = re.fullmatch(r"/put/([\w\-]{16,64})", urlparse(self.path).path)
            return m.group(1) if m else None

        def do_GET(self):
            if urlparse(self.path).path == "/status" and self._key_ok():
                return self._send(200, helper.status())
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/speedtest" and self._key_ok():                           # 2026-12-12: swallow a body and say how long it took
                try:
                    n = int(self.headers.get("Content-Length") or -1)
                except ValueError:
                    n = -1
                if n < 0 or n > MAX_SPEEDTEST:
                    self.close_connection = True
                    return self._send(400, {"error": "bad size"})
                t0, left = time.monotonic(), n
                while left > 0:
                    blk = self.rfile.read(min(CHUNK, left))
                    if not blk:
                        break
                    left -= len(blk)
                return self._send(200, {"bytes": n - left, "s": round(time.monotonic() - t0, 4)})
            if not self._key_ok() or path not in ("/announce", "/ack", "/have"):
                return self._send(404, {"error": "not found"})
            try:
                b = self._json()
                if path == "/announce":
                    code = helper.announce(str(b.get("token", "")), str(b.get("pid", "")), b.get("id"), str(b.get("name", "")), b.get("size"),
                                           str(b.get("sha") or ""), str(b.get("ip") or ""))
                    return self._send(code, {"ok": code == 200})
                if path == "/have":
                    return self._send(200, {"items": helper.have([x for x in b.get("items", []) if isinstance(x, dict)], dry=bool(b.get("dry")))})
                helper.ack([t for t in b.get("tokens", []) if isinstance(t, str)][:200])
                return self._send(200, {"ok": True})
            except (ValueError, TypeError, AttributeError):
                return self._send(400, {"error": "bad request"})

        def do_HEAD(self):
            t = self._token()
            rec = (helper.verified.get(t) or helper.done.get(t)) if t else None
            if rec:
                # X-Archive: the Pi may clear ITS copy on this answer, so it is "1" only when this helper is the archive (the 2TB) AND the
                # file is on its drive now at the verified size (2026-11-24 review: a different drive at the same path, a moved file).
                full = helper.done.get(t) or rec
                hdr = {"X-Received": rec["size"], "X-State": "verified", "X-Archive": "1" if helper.is_safe(full) else "0",
                       "X-Boot": helper.boot, "X-Label": re.sub(r"[^A-Za-z0-9 ._()-]", "", helper.label or "")[:40]}
                if helper.filer is not None and not full.get("filed") and not full.get("waiting"):
                    hdr["X-Filing"] = "1"                                      # not at its final place yet: ask again in a moment
                return self._send(200, None, hdr)
            if not t or t not in helper.announced:
                return self._send(404)
            if not helper.ready():
                return self._send(503)                                         # the drive is away: wait, do not restart from zero
            got, size = helper.part_size(t), helper.announced[t]["size"]
            if got == size:
                helper.finish_later(t)                                         # every byte is here but nobody finished it: do it now
                return self._send(200, None, {"X-Received": got, "X-Size": size, "X-State": "verifying"})
            return self._send(200, None, {"X-Received": got, "X-Size": size, "X-State": "open"})

        def do_PUT(self):
            t = self._token()
            q = parse_qs(urlparse(self.path).query)
            if not t:
                return self._refuse(404, {"error": "not found"})
            if t in helper.verified or t in helper.done:
                return self._refuse(410, {"error": "already received"})
            if t not in helper.announced:
                return self._refuse(404, {"error": "unknown token"})
            if not helper.ready():
                return self._refuse(503, {"error": "drive not available"})
            want_ip = helper.announced[t].get("ip")
            if want_ip and self.client_address[0] != want_ip:
                return self._refuse(403, {"error": "not the phone this file was announced for"})
            try:
                offset, n = int(q.get("offset", ["0"])[0]), int(self.headers.get("Content-Length") or -1)
            except ValueError:
                return self._refuse(400, {"error": "bad offset"})
            a = helper.announced[t]
            if n < 0 or n > MAX_PUT or offset < 0 or offset + n > a["size"]:
                return self._refuse(400, {"error": "bad range"})
            lock = helper.writer(t)
            if not lock.acquire(blocking=False):
                return self._refuse(409, {"error": "another upload of this file is running"}, {"X-Received": helper.part_size(t)})
            try:
                have = helper.part_size(t)
                if offset > have:
                    return self._refuse(409, {"error": "gap"}, {"X-Received": have})
                helper.busy_until = time.time() + 30
                t_body = time.monotonic()                                    # how long reading the body and writing it takes (2026-12-12)
                os.makedirs(os.path.dirname(helper.part_path(t)), exist_ok=True)
                helper.hasher_at(t, offset)                                  # rebuilt from the part if we were restarted
                try:
                    with open(helper.part_path(t), "r+b" if have else "wb") as fh:
                        fh.truncate(offset); fh.seek(offset)                     # a retry of the same piece starts where it stated
                        left, at = n, offset
                        while left > 0:
                            blk = self.rfile.read(min(CHUNK, left))
                            if not blk:
                                break
                            fh.write(blk); helper.hash_into(t, at, blk); at += len(blk); left -= len(blk); helper.rx_bytes += len(blk); helper.rx_at = helper.now()
                        fh.flush(); os.fsync(fh.fileno())
                except BaseException:
                    helper.hashers.pop(t, None)                              # out of step: rebuilt next time
                    raise
                with helper.lock:
                    a["seen"] = helper.now(); helper._save()                       # the last touch survives a restart
                if left:
                    self.close_connection = True
                    return self._send(400, {"error": "short body"}, {"X-Received": helper.part_size(t)})
                got = helper.part_size(t)
                body_s = round(time.monotonic() - t_body, 4)
                if got == a["size"]:
                    t_check = time.monotonic()
                    code, msg = helper.finish(t, self.headers.get("X-Sha256", ""))
                    return self._send(code, {"state": msg}, {"X-Received": got if code in (200, 503) else 0, "X-Body-S": body_s,
                                                              "X-Verify-S": round(time.monotonic() - t_check, 4)})
                return self._send(200, {"state": "partial"}, {"X-Received": got, "X-Body-S": body_s})
            finally:
                lock.release()
    return H


def serve(helper: Helper, port: int = 9300, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((host, port), make_handler(helper))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=os.path.expanduser("~/Movies/VideoStreamer"))
    ap.add_argument("--state", default=os.path.expanduser("~/.video_streamer_helper"))
    ap.add_argument("--port", type=int, default=9300)
    ap.add_argument("--floor-gb", type=float, default=20.0, help="never fill the disk below this much free space")
    ap.add_argument("--require-mount", action="store_true", help="--dest must be a real mounted disk (a USB drive); nothing is written while it is away")
    ap.add_argument("--allow-root", action="store_true", help="with --require-mount: allow the root filesystem (the SD card: short tests only)")
    ap.add_argument("--label", default="", help="the name the iPad shows, e.g. 'Pi 2TB drive'")
    ap.add_argument("--archive", action="store_true", help="--dest is the long-term drive (the 2TB): the Pi may clear its copy of a file verified here")
    ap.add_argument("--kind", default="", help="pi-drive | pi-sd | mac | other (the iPad adds a warning for pi-sd)")
    ap.add_argument("--file-into", default="", help="the Mac only: put each checked file of a set at its final name under this folder "
                                                    "(the 2TB's root: '<Band> Shows/<date> <Where>/...', tools/mac_filer.py)")
    ap.add_argument("--adopt-from", default="", help="the archive only: the state folder of the helper that received on the Mac's own disk while this drive was away")
    ap.add_argument("--adopt-root", default="", help="with --adopt-from: that helper's filing folder; what moved from it to --file-into is taken over")
    ap.add_argument("--mac-camera-dir", default="", help="with --file-into: where this Mac's own camera recordings are kept; each one made during a show "
                                                         "is copied into that show's Video folder as 'Mac camera.mov' (the original stays)")
    ap.add_argument("--hide-dry-run", action="store_true", help="print which show.json files would get the macOS hidden flag and exit; writes nothing")
    ap.add_argument("--carry-dry-run", action="store_true", help="with --mac-camera-dir: print what would be copied into the shows and exit; writes nothing")
    ap.add_argument("--ffmpeg", default="ffmpeg"); ap.add_argument("--ffprobe", default="ffprobe")
    a = ap.parse_args(argv)
    h = Helper(a.dest, a.state, a.floor_gb, require_mount=a.require_mount, allow_root=a.allow_root, label=a.label, kind=a.kind, archive=a.archive)
    h.wifi = WifiWatch()                   # read in the background, at most once a minute
    if a.file_into:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import mac_filer
        h.filer = mac_filer.Filer(a.file_into, a.state, log=h.log, ffmpeg=a.ffmpeg, ffprobe=a.ffprobe, mac_camera_dir=a.mac_camera_dir)
        if a.hide_dry_run:
            plan = h.filer.hide_show_files(dry=True)
            for p in plan:
                print("would hide " + p)
            if not plan:
                print("nothing to hide")
            return 0
        if a.carry_dry_run:
            plan = h.filer.carry_mac_camera(dry=True)
            for src, dest in plan:
                print(f"would copy {src}\n      -> {dest}")
            if not plan:
                print("nothing to file")
            return 0
        h.start_filer()
    if a.adopt_from and a.file_into:
        def adopting():
            while True:
                try:
                    if h.ready():
                        h.adopt(a.adopt_from, a.adopt_root, a.file_into)
                except Exception as e:                                    # never takes the receiver down
                    h.log("adopt error", e)
                time.sleep(30.0)
        threading.Thread(target=adopting, daemon=True, name="adopt").start()
    srv = serve(h, a.port)
    print(f"mac_helper on port {srv.server_address[1]}  dest={a.dest}\n  key: {h.key}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
