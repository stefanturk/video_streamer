"""Collecting 4K files off phones (storage step 3). The Pi is the brain: it picks which file each phone uploads next (one per phone,
two phones at once at most), hands the phone its url + single-use token as reply STATE (so a lost reply costs nothing), remembers
which files the Mac verified (SHA-256), and is the only judge of what a phone may delete. The phone just obeys."""
import json
import os
import secrets
import threading
from typing import Callable, Dict, List, Optional

MAX_ACTIVE = 2


def _key(pid: str, f: dict) -> str:
    return f"{pid}|{f['id']}|{f['name']}|{f['size']}"


class Collector:
    def __init__(self, registry, now: Callable[[], float], log: Callable, mac: Callable, path: Optional[str] = None):
        """`mac()` returns the link to the Mac helper (ready(), base, announce(pid, file, token)) or None."""
        self.registry, self.now, self.log, self.mac, self.path = registry, now, log, mac, path
        self._lock = threading.RLock()
        self._queue: Dict[str, List[int]] = {}        # pid -> file ids still to copy, in order
        self._active: Dict[str, dict] = {}            # pid -> the entry its reply carries now
        self._copied: Dict[str, dict] = self._load()

    # --- what is already safe on the Mac -------------------------------------------------------
    def _load(self) -> dict:
        try:
            with open(self.path) as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self._copied, fh)
        os.replace(tmp, self.path)

    def is_verified(self, pid: str, f: dict) -> bool:
        with self._lock:
            return _key(pid, f) in self._copied

    def verified(self, pid: str, fid: int, name: str, size: int, sha: str, dest: str = ""):
        """The Mac confirmed this file arrived whole with this SHA-256: it counts as copied, and the next one can start."""
        with self._lock:
            self._copied[_key(pid, {"id": fid, "name": name, "size": size})] = {"sha": sha, "t": self.now(), "dest": dest}
            self._save()
            if (self._active.get(pid) or {}).get("id") == fid:
                self._active.pop(pid, None)
            q = self._queue.get(pid, [])
            if fid in q:
                q.remove(fid)
            self.log("copied", angle=pid, file=name)

    # --- asking for files ----------------------------------------------------------------------
    def request(self, pid: str, ids: Optional[List[int]] = None) -> dict:
        """Queue a phone's finished, not-yet-copied files (all of them, or the given ids) from its last report."""
        files = {x["id"]: x for x in self.registry.files_of(pid)}
        if not files and self.registry.age(pid) is None:
            raise ValueError("unknown phone")
        with self._lock:
            q = self._queue.setdefault(pid, [])
            queued, skipped = [], {}
            for fid in (ids if ids is not None else sorted(files)):
                x = files.get(fid)
                if x is None:
                    skipped[fid] = "not on the phone"
                elif x.get("pending"):
                    skipped[fid] = "still being written"
                elif self.is_verified(pid, x):
                    skipped[fid] = "already copied"
                elif fid in q or (self._active.get(pid) or {}).get("id") == fid:
                    skipped[fid] = "already queued"
                else:
                    q.append(fid); queued.append(fid)
            return {"queued": queued, "skipped": skipped}

    def cancel(self, pid: str):
        with self._lock:
            self._queue.pop(pid, None); self._active.pop(pid, None)

    def file_state(self, pid: str, f: dict) -> str:
        """safe (the Mac verified it) | copying | queued | pending (still being written) | todo (nothing asked yet)."""
        with self._lock:
            if self.is_verified(pid, f):
                return "safe"
            if f.get("pending"):
                return "pending"
            if (self._active.get(pid) or {}).get("id") == f["id"]:
                return "copying"
            return "queued" if f["id"] in self._queue.get(pid, []) else "todo"

    def waiting(self, pid: str) -> int:
        with self._lock:
            return len(self._queue.get(pid, [])) + (1 if pid in self._active else 0)

    # --- what a phone's reply carries ------------------------------------------------------------
    def state_for(self, pid: str, in_show: bool) -> List[dict]:
        """`collect` for this phone's reply: [] or one {id,name,size,url,token}. Same entry every time until it is verified."""
        with self._lock:
            link = self.mac()
            if not (self._queue.get(pid) or pid in self._active) or link is None or not link.ready():
                return []
            if in_show and (self.registry.last_of(pid) or {}).get("streaming"):
                return []                                                    # a phone busy streaming for a show never uploads
            if pid not in self._active:
                if len(self._active) >= MAX_ACTIVE:
                    return []
                files = {x["id"]: x for x in self.registry.files_of(pid)}
                q = self._queue[pid]
                while q and (q[0] not in files or self.is_verified(pid, files[q[0]])):
                    q.pop(0)                                                 # gone from the phone, or copied meanwhile
                if not q:
                    return []
                x = files[q[0]]
                token = secrets.token_urlsafe(18)
                if not link.announce(pid, x, token):
                    return []
                self._active[pid] = {"id": x["id"], "name": x["name"], "size": x["size"],
                                     "url": f"{link.base.rstrip('/')}/put/{token}", "token": token}
            return [dict(self._active[pid])]

    # --- deleting ------------------------------------------------------------------------------
    def delete_check(self, pid: str, fid: int, force: bool, in_show: bool) -> dict:
        """The file entry the phone may delete, or ValueError with the reason. Verified copies only, unless forced."""
        last = self.registry.last_of(pid) or {}
        if in_show and (last.get("streaming") or last.get("recording")):
            raise ValueError("the show is on and this phone is filming")
        f = next((x for x in self.registry.files_of(pid) if x["id"] == fid), None)
        if f is None:
            raise ValueError("not on the phone")
        if f.get("pending"):
            raise ValueError("still being written")
        if not force and not self.is_verified(pid, f):
            raise ValueError("not copied to the Mac yet")
        return f
