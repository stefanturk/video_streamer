"""Collecting 4K files off phones (storage step 3). The Pi is the brain: it picks which file each phone uploads next (one per phone,
one phone at a time), hands the phone its url + single-use token as reply STATE (so a lost reply costs nothing), remembers
which files the Mac verified (SHA-256), and is the only judge of what a phone may delete. The phone just obeys.

2026-11-24 (the owner): with `auto` on it runs by itself. Every finished, uncopied file is queued as soon as its phone reports it; nothing
moves during a show or while `paused`; the slot goes to the oldest show's next file, whichever phone has it (a phone low on battery or
room first); the phone on air or next (`busy`) neither takes nor holds the slot; `on_copied` tells the app a file is safe, so the
phone can clear it."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
from typing import Callable, Dict, List, Optional

from vsswitch.durable import write_atomic

MAX_ACTIVE = 1          # the Wi-Fi and the Pi's card are shared, so two phones at once finish no sooner in total; one at a time gets the neediest safe first
LOW_BATTERY = 20        # % (not charging): this phone copies before the oldest show
LOW_ROOM_COPY_MIN = 60   # minutes of recording left under which a phone with battery copies by itself, set started or not
LOW_ROOM_MIN = 30       # minutes of recording left on the phone: likewise
STALL_S = 90            # the phone with the slot reports but its upload has not moved this long (too hot, a stuck app): the slot moves on
FRESH_S = 30            # a phone that has not reported for this long cannot take the slot (it may be gone) and does not hold it from one that is there


def _key(pid: str, f: dict) -> str:
    return f"{pid}|{f['id']}|{f['name']}|{f['size']}"


class Collector:
    def __init__(self, registry, now: Callable[[], float], log: Callable, mac: Callable, path: Optional[str] = None,
                 busy: Callable[[str], bool] = lambda pid: False, on_copied: Optional[Callable[[str, dict], None]] = None):
        """`mac()` returns the link to the Mac helper (ready(), base, announce(pid, file, token)) or None. `busy(pid)`: that phone streams
        now (on air or next), so it does not upload. `on_copied(pid, file)`: called once a file is verified."""
        self.registry, self.now, self.log, self.mac, self.path = registry, now, log, mac, path
        self.busy, self.on_copied = busy, on_copied
        self.auto = False                              # queue every finished file by itself (the app turns it on)
        self.paused = False                            # the Pause button: nothing is handed out
        # 2026-11-30 (the owner): copying is NOT automatic. gate(pid, file) -> 0 the file's set waits for a press, 1 it may copy, 2 it is the
        # prioritized set (first). None = everything may copy. An explicit request() bypasses it.
        self.gate: Optional[Callable[[str, dict], int]] = None
        self._lock = threading.RLock()
        self._queue: Dict[str, List[int]] = {}        # pid -> file ids still to copy, in order
        self._active: Dict[str, dict] = {}            # pid -> the entry its reply carries now
        self._asked: Dict[str, int] = {}              # pid -> when its queue was first asked for (a counter): the last tie-break
        self._seq = 0
        self._held: Dict[str, float] = {}             # pid -> until when it does not take the slot (it stalled)
        self._rate: Dict[str, dict] = {}              # pid -> {fid, t, sent, size, bps}: how fast the running upload goes, from the phone's own reports
        self._copied: Dict[str, dict] = self._load()
        self._secret = self._load_secret()

    # --- what is already safe on the Mac -------------------------------------------------------
    def _load(self) -> dict:
        try:
            with open(self.path) as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _load_secret(self) -> bytes:
        """A secret kept beside the copy record: tokens are derived from it, so a restarted Pi hands a phone the SAME token for the same file
        and the helper resumes its part file instead of starting from zero. Not guessable from a file's name."""
        p = (self.path + ".secret") if self.path else None
        try:
            if p:
                return bytes.fromhex(open(p).read().strip())
        except (OSError, ValueError):
            pass
        sec = secrets.token_bytes(32)
        if p:
            try:
                with open(p, "w") as fh:
                    fh.write(sec.hex())
                os.chmod(p, 0o600)
            except OSError:
                pass
        return sec

    def _token(self, pid: str, x: dict, link) -> str:
        # The helper's key, not its address: the same Mac reached as 192.168.8.104 or stefan.local must get the SAME token, or its part
        # file is stranded (2026-11-24: 1.4 GB). Links without a key (tests, old) fall back to the address.
        who = getattr(link, "key", "") or getattr(link, "base", "")
        msg = f"{who}|{_key(pid, x)}".encode()
        return base64.urlsafe_b64encode(hmac.new(self._secret, msg, hashlib.sha256).digest()[:18]).decode()

    def _save(self):
        if not self.path:
            return
        write_atomic(self.path, json.dumps(self._copied))               # synced: the list of what is safe must survive a power cut

    def copied_items(self) -> List[dict]:
        """Every file a helper verified: {pid, name, size, dest, kind, archive} (for the show cards: files that went straight to a Mac)."""
        out = []
        with self._lock:
            for k, r in self._copied.items():
                parts = k.split("|")
                if len(parts) >= 4:
                    out.append({"pid": parts[0], "name": "|".join(parts[2:-1]), "size": int(parts[-1]) if parts[-1].isdigit() else 0,
                                "dest": r.get("dest", ""), "kind": r.get("kind", ""), "archive": bool(r.get("archive"))})
        return out

    def promote(self, pid: str, name: str, size: int, dest: str = "") -> bool:
        """The archive helper says it holds this file now (the Mac moved it onto the 2TB later): the record becomes an archive copy.
        True when something changed. Never the other way round."""
        with self._lock:
            hit = False
            for k, r in self._copied.items():
                parts = k.split("|")
                if len(parts) >= 4 and parts[0] == pid and "|".join(parts[2:-1]) == name and parts[-1] == str(size) and not r.get("archive"):
                    r["archive"] = True
                    if dest:
                        r["dest"] = dest
                    hit = True
            if hit:
                self._save()
        return hit

    def may_clear(self, pid: str, f: dict) -> bool:
        """The phone may delete its own copy by itself: verified on PI RECORD or on the archive (2026-11-24, the owner); a copy on the SD card,
        a lent drive or a Mac's own disk is not enough. Records from before kinds were kept count when they are on PI RECORD's mount."""
        with self._lock:
            r = self._copied.get(_key(pid, f))
        if not r:
            return False
        return bool(r.get("archive")) or r.get("kind") in self.CLEAR_KINDS or (not r.get("kind") and str(r.get("dest", "")).startswith("/mnt/vs/pirecord/"))

    def is_verified(self, pid: str, f: dict) -> bool:
        with self._lock:
            return _key(pid, f) in self._copied

    CLEAR_KINDS = ("pi-record",)       # helpers whose verified copy lets the phone clear its own (plus any archive: the 2TB)

    def verified(self, pid: str, fid: int, name: str, size: int, sha: str, dest: str = "", kind: str = "", archive: bool = False):
        """The Mac confirmed this file arrived whole with this SHA-256: it counts as copied, and the next one can start. `kind` and
        `archive` say which helper holds it (may_clear)."""
        with self._lock:
            self._copied[_key(pid, {"id": fid, "name": name, "size": size})] = {"sha": sha, "t": self.now(), "dest": dest, "kind": kind,
                                                                                 "archive": bool(archive)}
            self._save()
            if (self._active.get(pid) or {}).get("id") == fid:
                self._active.pop(pid, None)
            q = self._queue.get(pid, [])
            if fid in q:
                q.remove(fid)
            self._rate.pop(pid, None)
            self.log("copied", angle=pid, file=name)
        if self.on_copied is not None:
            try:
                self.on_copied(pid, {"id": fid, "name": name, "size": size, "sha": sha})
            except Exception as e:                       # the copy record is saved already; a failing hook must not undo it
                self.log("on_copied_error", angle=pid, error=str(e))

    # --- asking for files ----------------------------------------------------------------------
    def request(self, pid: str, ids: Optional[List[int]] = None) -> dict:
        """Queue a phone's finished, not-yet-copied files (all of them, or the given ids) from its last report."""
        files = {x["id"]: x for x in self.registry.files_of(pid)}
        if not files and self.registry.age(pid) is None:
            raise ValueError("unknown phone")
        with self._lock:
            q = self._queue.setdefault(pid, [])
            if not q and pid not in self._active:
                self._seq += 1; self._asked[pid] = self._seq
            queued, skipped = [], {}
            for fid in (ids if ids is not None else sorted(files, key=lambda i: (files[i].get("t") or 0, i))):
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
            self._queue.pop(pid, None); self._active.pop(pid, None); self._rate.pop(pid, None)

    def cancel_all(self):
        """Stop copying everywhere: every queue and every running upload is dropped (the phones are told to stop on their next reply).
        Nothing is deleted and nothing is marked copied; the files can be asked for again."""
        with self._lock:
            self._queue.clear(); self._active.clear(); self._rate.clear()

    def reset_active(self):
        """The destination changed: every running upload is dropped (the phones are told to stop) but each queue stays, and the next reply
        announces the file to whichever helper is active now."""
        with self._lock:
            self._active.clear(); self._rate.clear()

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

    # --- who goes first, and how long it takes --------------------------------------------------
    def _rank(self, pid: str):
        """Lower goes first. A phone running out (battery under LOW_BATTERY and not charging, or under LOW_ROOM_MIN minutes of room) before
        everyone; then the oldest show: the phone whose next file is the oldest; then (same show) one running down before one charging, the
        lowest battery, the least room; then whoever asked first."""
        last = self.registry.last_of(pid) or {}
        pct, sm = last.get("battery_pct"), last.get("storage_minutes_left")
        low = (pct is not None and pct < LOW_BATTERY and not last.get("charging")) or (sm is not None and sm < LOW_ROOM_MIN)
        files = {x["id"]: x for x in self.registry.files_of(pid)}
        head = next((files[i] for i in self._queue.get(pid, []) if i in files), None)
        first = any(self._level(pid, files[i]) == 2 for i in self._queue.get(pid, []) if i in files)
        return (0 if low else 1, 0 if first else 1, (head or {}).get("t") or 1e18, 1 if last.get("charging") else 0, 101 if pct is None else pct,
                1e9 if sm is None else sm, self._asked.get(pid, 0))

    def _auto_queue(self, pid: str):
        """`auto`: every finished, uncopied file this phone reports is queued (request() skips what is queued or copied already)."""
        if not self.auto or self.registry.age(pid) is None:
            return
        files = [x for x in self.registry.files_of(pid) if not x.get("pending") and not self.is_verified(pid, x) and self._allowed(pid, x)]
        if files:
            self.request(pid, [x["id"] for x in sorted(files, key=lambda x: (x.get("t") or 0, x["id"]))])

    def _level(self, pid: str, x: dict) -> int:
        return 1 if self.gate is None else int(self.gate(pid, x))

    def _roomy_enough(self, pid: str) -> bool:
        """A phone nearly out of room that still has battery copies by itself: its space will be re-used (2026-11-30)."""
        last = self.registry.last_of(pid) or {}
        pct, sm = last.get("battery_pct"), last.get("storage_minutes_left")
        return sm is not None and sm < LOW_ROOM_COPY_MIN and (pct is None or pct >= LOW_BATTERY or bool(last.get("charging")))

    blocked = None            # (pid, file) -> True for a file that must never be copied (a deleted set's), even by a phone short of room

    def _allowed(self, pid: str, x: dict) -> bool:
        if self.blocked is not None and self.blocked(pid, x):
            return False
        return self._level(pid, x) > 0 or self._roomy_enough(pid)

    def _fresh(self, p: str) -> bool:
        a = self.registry.age(p)
        return a is not None and a <= FRESH_S

    def _first_in_line(self, pid: str) -> bool:
        """Is this phone the one that should take a free slot, among the phones that are here and waiting?"""
        fresh = self._fresh
        now = self.now()
        here = [p for p, q in self._queue.items() if q and p not in self._active and fresh(p) and not self.busy(p) and self._held.get(p, 0) <= now]
        if fresh(pid) and pid not in here:
            here.append(pid)
        return not here or min(here, key=self._rank) == pid

    def _sample(self, pid: str):
        """Note how many bytes of the running file the phone says it has sent, to get a speed that smooths over its reports."""
        cur = self._active.get(pid)
        if not cur:
            self._rate.pop(pid, None); return
        up = next((u for u in (self.registry.last_of(pid) or {}).get("uploads", []) if u.get("id") == cur["id"]), None)
        if up is None:
            return
        now, sent = self.now(), up["sent"]
        prev = self._rate.get(pid)
        if prev is None or prev["fid"] != cur["id"] or sent < prev["sent"]:
            self._rate[pid] = {"fid": cur["id"], "t": now, "sent": sent, "size": cur["size"], "bps": None, "moved": now}
        elif now > prev["t"]:
            inst = (sent - prev["sent"]) / (now - prev["t"])
            bps = None if inst <= 0 else (inst if prev["bps"] is None else 0.5 * prev["bps"] + 0.5 * inst)
            self._rate[pid] = {"fid": cur["id"], "t": now, "sent": sent, "size": cur["size"], "bps": bps,
                               "moved": now if sent > prev["sent"] else prev.get("moved", prev["t"])}

    def _stalled(self, pid: str) -> bool:
        r = self._rate.get(pid)
        return bool(r) and pid in self._active and self.now() - r.get("moved", r["t"]) >= STALL_S

    def speed(self, pid: str) -> Optional[float]:
        """Bytes per second of this phone's running upload, or None when it is not moving or there is not enough to tell yet."""
        with self._lock:
            r = self._rate.get(pid)
            return r["bps"] if r else None

    def eta(self, pid: str) -> Optional[float]:
        """Seconds until everything queued for this phone is copied, at the current speed. None when the speed is not known."""
        with self._lock:
            r = self._rate.get(pid)
            if not r or not r["bps"]:
                return None
            have = {x["id"]: x for x in self.registry.files_of(pid)}
            left = max(0, r["size"] - r["sent"]) + sum(have[i]["size"] for i in self._queue.get(pid, []) if i in have and i != r["fid"])
            return left / r["bps"]

    # --- what a phone's reply carries ------------------------------------------------------------
    def state_for(self, pid: str, in_show: bool, host: str = "") -> List[dict]:
        """`collect` for this phone's reply: [] or one {id,name,size,url,token}. Same entry every time until it is verified. `host` is the
        address the phone reached the Pi on, used when the helper runs on the Pi itself."""
        with self._lock:
            self._sample(pid)
            if self.auto and not in_show:
                for p in self.registry.ids():
                    self._auto_queue(p)                                      # every phone: "who is first" must see all that wait
            link = self.mac()
            if not (self._queue.get(pid) or pid in self._active) or link is None or not link.ready():
                return []
            if in_show or self.paused:
                return []                                                    # nothing uploads during a show (the Wi-Fi is for the streams); it resumes after
            if self.busy(pid):
                if self._active.pop(pid, None) is not None:                  # on air (or next): it streams, so it gives the slot up; same token later
                    self._rate.pop(pid, None)
                return []
            if self._stalled(pid):
                self._active.pop(pid, None); self._rate.pop(pid, None)
                self._held[pid] = self.now() + STALL_S                       # its turn comes again after the others had theirs
                self.log("collect_slot_freed", angle=pid, why="no progress")
                return []
            if self._held.get(pid, 0) > self.now() and pid not in self._active:
                return []
            if pid in self._active:
                have = {x["id"]: x for x in self.registry.files_of(pid)}
                cur = self._active[pid]
                if cur["id"] not in have or have[cur["id"]]["size"] != cur["size"] or self.is_verified(pid, have[cur["id"]]):
                    self._active.pop(pid, None)                                  # gone from the phone (deleted, lost) or copied: free the slot
                    q = self._queue.get(pid, [])
                    if cur["id"] in q:
                        q.remove(cur["id"])
                    if not q:
                        return []
            if pid not in self._active:
                for other in [p for p in self._active if p != pid and (not self._fresh(p) or self.busy(p) or self._stalled(p))]:
                    # A phone that stopped reporting mid-file (battery died, app closed, walked off), went on air, or whose upload stopped
                    # moving (too hot) frees the slot for the next one. Its file stays first in its own queue and the token is the same, so
                    # later it carries on from the bytes the helper already has (2026-11-24: the 8a died at 88%, then got too hot at 377 MB).
                    why = "streaming" if self.busy(other) else "no progress" if self._stalled(other) else "not heard from"
                    if why == "no progress":
                        self._held[other] = self.now() + STALL_S
                    self._active.pop(other, None); self._rate.pop(other, None)
                    self.log("collect_slot_freed", angle=other, why=why)
                if len(self._active) >= MAX_ACTIVE or not self._first_in_line(pid):
                    return []
                files = {x["id"]: x for x in self.registry.files_of(pid)}
                q = self._queue[pid]
                while q and (q[0] not in files or self.is_verified(pid, files[q[0]])):
                    q.pop(0)                                                 # gone from the phone, or copied meanwhile
                if not q:
                    return []
                if self.gate is not None:                                    # the prioritized set's files go first (the running file is never cut)
                    q.sort(key=lambda i: 0 if i in files and self._level(pid, files[i]) == 2 else 1)
                x = files[q[0]]
                token = self._token(pid, x, link)
                if not link.announce(pid, x, token):
                    return []
                base = (link.url_for(host) if hasattr(link, "url_for") else link.base).rstrip("/")
                self._active[pid] = {"id": x["id"], "name": x["name"], "size": x["size"], "url": f"{base}/put/{token}", "token": token}
                self._sample(pid)
            return [dict(self._active[pid])]

    # --- deleting ------------------------------------------------------------------------------
    def delete_check(self, pid: str, fid: int, force: bool, in_show: bool) -> dict:
        """The file entry the phone may delete, or ValueError with the reason. Verified copies only, unless forced."""
        last = self.registry.last_of(pid) or {}
        if in_show:
            raise ValueError("a show is on: nothing is deleted until Stop show")
        f = next((x for x in self.registry.files_of(pid) if x["id"] == fid), None)
        if f is None:
            raise ValueError("not on the phone")
        if f.get("pending"):
            raise ValueError("still being written")
        if not force and not self.is_verified(pid, f):
            raise ValueError("not copied yet")
        return f
