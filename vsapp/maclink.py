"""The Pi's link to the Mac helper (storage step 4). The Mac can't be asked to call in, and the Pi can't be called, so the Pi polls the
Mac: GET /status tells it what the Mac has verified, POST /announce readies a file for a phone, POST /ack clears what it has noted."""
import json
import re
import socket
import threading
import urllib.error
import urllib.request
from typing import Callable, Optional

FRESH_S = 20.0           # the helper counts as ready while its last answer is this young


class MacLink:
    def __init__(self, base: str, key: str, collector, now: Callable[[], float], log: Callable = lambda *a, **k: None, timeout: float = 4.0):
        self.base, self.key, self.collector, self.now, self.log, self.timeout = base.rstrip("/"), key, collector, now, log, timeout
        self.info: Optional[dict] = None
        self.ok_at = -1e9
        self.fails = 0
        self.recovered = 0                       # how many times it answered again after not answering (a Wi-Fi switch, a lid shut)
        self._stop = threading.Event()

    def _call(self, method: str, path: str, obj=None):
        req = urllib.request.Request(self.base + path, data=None if obj is None else json.dumps(obj).encode(), method=method,
                                     headers={"X-Helper-Key": self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.status, json.loads(r.read() or b"{}")

    @property
    def label(self) -> str:
        return str((self.info or {}).get("label") or "")

    @property
    def kind(self) -> str:
        return str((self.info or {}).get("kind") or "")

    def reachable(self) -> bool:
        return self.info is not None and self.now() - self.ok_at <= FRESH_S

    def ready(self) -> bool:
        """Answering AND able to take files (a helper whose drive is unplugged answers but is not ready)."""
        return self.reachable() and bool(self.info.get("ready", True))

    def url_for(self, host: str = "") -> str:
        """The address a phone should upload to. A helper running on the Pi is polled on 127.0.0.1, which a phone cannot reach: use the
        address the phone itself reached the Pi on."""
        m = re.fullmatch(r"(https?://)(127\.0\.0\.1|localhost)(:\d+)?", self.base)
        if m and host:
            return f"{m.group(1)}{host}{m.group(3) or ''}"
        m = re.fullmatch(r"(https?://)([A-Za-z0-9-]+\.local)(:\d+)?", self.base)
        if m:                                           # the Mac by its Bonjour name: phones get its address (Android may not resolve .local)
            try:
                return f"{m.group(1)}{socket.gethostbyname(m.group(2))}{m.group(3) or ''}"
            except OSError:
                pass
        return self.base

    def announce(self, pid: str, f: dict, token: str) -> bool:
        try:
            code, _ = self._call("POST", "/announce", {"token": token, "pid": pid, "id": f["id"], "name": f["name"], "size": f["size"], "sha": f.get("sha") or ""})
            return code == 200
        except (urllib.error.URLError, OSError, ValueError):
            return False                                  # 507 (no room) lands here too: the file simply waits

    def have(self, items: list, dry: bool = False) -> list:
        """Ask the helper which of these files {pid, name, size[, show, label]} it holds on its archive drive now: [{have, label}], same order.
        [] if it can't say. `dry`: it only says what it would add a record for ("would_adopt") and writes nothing."""
        out: list = []
        try:
            for i in range(0, len(items), 200):
                _, r = self._call("POST", "/have", dict({"items": items[i:i + 200]}, **({"dry": True} if dry else {})))
                part = r.get("items")
                if not isinstance(part, list) or len(part) != len(items[i:i + 200]):
                    return []
                out.extend(x if isinstance(x, dict) else {} for x in part)
        except (urllib.error.URLError, OSError, ValueError):
            return []
        return out

    def poll_once(self) -> bool:
        """Ask the helper how it is, take its verified files into the collector, tell it we noted them. False if it can't be reached."""
        try:
            _, st = self._call("GET", "/status")
        except (urllib.error.URLError, OSError, ValueError):
            self.fails += 1
            return False
        if self.fails > 0:
            self.recovered += 1
        self.info, self.ok_at, self.fails = st, self.now(), 0
        done = []
        for v in st.get("verified", []):
            try:
                self.collector.verified(str(v["pid"]), int(v["id"]), str(v["name"]), int(v["size"]), str(v["sha"]), str(v.get("dest", "")),
                                        kind=str(st.get("kind") or ""), archive=bool(st.get("archive")))
                done.append(v["token"])
            except (KeyError, TypeError, ValueError):
                continue
        if done:
            try:
                self._call("POST", "/ack", {"tokens": done})
            except (urllib.error.URLError, OSError, ValueError):
                pass                                      # noted already; the helper offers them again and that is harmless
        return True

    def public(self) -> dict:
        i = self.info or {}
        return {"url": self.base, "ready": self.ready(), "reachable": self.reachable(), "free_gb": i.get("free_gb"), "busy": bool(i.get("busy")),
                "active": i.get("active", []), "dest": i.get("dest"), "label": self.label, "kind": self.kind}

    def run(self, on_change: Callable = lambda: None):
        """Poll every 3 s while it answers, backing off to a minute while the Mac is away (lid shut, other Wi-Fi)."""
        while not self._stop.is_set():
            before = self.ok_at
            self.poll_once()
            on_change()
            self._stop.wait(3.0 if self.fails == 0 else min(60.0, 3.0 * 2 ** min(self.fails, 5)))

    def stop(self):
        self._stop.set()
