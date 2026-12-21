"""The Pi's link to the Mac helper (storage step 4). The Mac can't be asked to call in, and the Pi can't be called, so the Pi polls the
Mac: GET /status tells it what the Mac has verified, POST /announce readies a file for a phone, POST /ack clears what it has noted."""
import ipaddress
import json
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

FRESH_S = 20.0           # the helper counts as ready while its last answer is this young
WIRED = ("eth", "en")    # this computer's wired interfaces (the Pi's is eth0): the Mac is reached over them first, they are the fast path


def local_nets() -> list:
    """This computer's own IPv4 networks [(interface, IPv4Interface)] from `ip -4 -o addr`; [] when it cannot say."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    nets = []
    for ln in out.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+/\d+)", ln)
        if m and not m.group(1).startswith("lo"):
            nets.append((m.group(1), ipaddress.ip_interface(m.group(2))))
    return nets


def order_candidates(ips: list, nets: list, name: str) -> list:
    """Where to look for the Mac, best first: an address on one of OUR wired networks, then the other addresses it has told us, then the
    name it was set up with (a name can point at an address from the network the Mac has just left: 2026-12-12). Never a repeat."""
    def wired(ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        return any(i.startswith(WIRED) and a in n.network for i, n in nets)
    first = [ip for ip in ips if wired(ip)]
    out = first + [ip for ip in ips if ip not in first] + [name]
    seen = []
    for x in out:
        if x and x not in seen:
            seen.append(x)
    return seen


class MacLink:
    def __init__(self, base: str, key: str, collector, now: Callable[[], float], log: Callable = lambda *a, **k: None, timeout: float = 8.0, ips: Optional[list] = None):
        self.base, self.key, self.collector, self.now, self.log, self.timeout = base.rstrip("/"), key, collector, now, log, timeout
        self.info: Optional[dict] = None
        self.ok_at = -1e9
        self.fails = 0
        self.ips: list = list(ips or [])         # every address the helper has told us it has, newest answer first (kept across restarts)
        self.rtt_s: Optional[float] = None       # how long its status takes to answer (a slow, lossy Wi-Fi shows here before anything fails)
        self.nets = local_nets                   # our own networks, to prefer the wired path
        self.name = self._host_port()[1]         # the host the link was set up with (a name like showmac.local): always tried last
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
        t0 = time.monotonic()
        try:
            _, st = self._call("GET", "/status")
        except (urllib.error.URLError, OSError, ValueError):
            self.fails += 1
            return False
        took = time.monotonic() - t0
        self.rtt_s = took if self.rtt_s is None else 0.6 * self.rtt_s + 0.4 * took
        if isinstance(st.get("ips"), list) and st["ips"]:
            self.ips = [str(x) for x in st["ips"]][:12]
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

    def _on_wired(self) -> bool:
        _, host, _ = self._host_port()
        try:
            a = ipaddress.ip_address(host)
        except ValueError:
            return False
        return any(i.startswith(WIRED) and a in n.network for i, n in self.nets())

    def add_hint(self, ips: list) -> bool:
        """Addresses the Mac itself has just told us (or that its request came from) go first in the list the look-out tries, so a stale saved
        name or address can no longer hide it. True when the list changed."""
        new = []
        for x in ips or []:
            try:
                a = ipaddress.ip_address(str(x))
            except ValueError:
                continue
            if a.version == 4 and a.is_private and not a.is_loopback and not a.is_link_local and str(a) not in new:
                new.append(str(a))
        if not new:
            return False
        merged = (new + [x for x in self.ips if x not in new])[:12]
        changed = merged != self.ips
        self.ips = merged
        return changed

    def _host_port(self):
        m = re.fullmatch(r"(https?://)([^/:]+)(?::(\d+))?", self.base)
        return (m.group(1), m.group(2), m.group(3) or "80") if m else ("http://", "", "80")

    def _at(self, host: str) -> str:
        scheme, _, port = self._host_port()
        return f"{scheme}{host}:{port}"

    def _probe(self, base: str, timeout: float = 2.5):
        """The helper's status from this address, or None. The key must match, so it is OUR helper and not another thing on that address."""
        try:
            req = urllib.request.Request(base + "/status", headers={"X-Helper-Key": self.key})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                st = json.loads(r.read() or b"{}")
                return st if r.status == 200 and st.get("ok") else None
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def failover(self, probe_timeout: float = 2.5) -> bool:
        """The address it was using does not answer: try every other one (wired first). True, with `base` changed, when one does."""
        _, host, _ = self._host_port()
        for h in order_candidates(self.ips, self.nets(), self.name or host):
            if h == host:
                continue
            st = self._probe(self._at(h), probe_timeout)
            if st is not None:
                self.log("mac_link", moved_to=h, was=host)
                self.base = self._at(h)
                return True
        return False

    def prefer_wired(self) -> bool:
        """It answers, but on a wireless address while it has a wired one: move to the wired one (same Mac, far faster). True when moved."""
        _, host, _ = self._host_port()
        best = order_candidates(self.ips, self.nets(), self.name or host)
        if not best or best[0] == host:
            return False
        nets = self.nets()
        try:
            a = ipaddress.ip_address(best[0])
        except ValueError:
            return False
        if not any(i.startswith(WIRED) and a in n.network for i, n in nets):
            return False                                           # the best one is not wired either: nothing gained
        if self._probe(self._at(best[0])) is None:
            return False
        self.log("mac_link", moved_to=best[0], was=host, why="wired")
        self.base = self._at(best[0])
        return True

    def why(self) -> str:
        """In plain words, why this helper cannot take files now ("" when it can). Never says "no helper" without saying where it looked."""
        if self.ready():
            return ""
        _, host, _ = self._host_port()
        if self.info is not None and self.reachable():
            free, floor = self.info.get("free_gb"), self.info.get("floor_gb")
            if isinstance(free, (int, float)) and isinstance(floor, (int, float)) and free < floor:
                return f"The Mac's disk is nearly full ({free:.0f} GB free, it keeps {floor:.0f} GB spare): free some space, copying waits."
            return "The Mac's receiver is there, but its disk is not ready."
        if self.info is None and self.fails == 0:
            return f"Looking for the Mac at {host}…"
        n = len(order_candidates(self.ips, self.nets(), self.name or host))
        return (f"The Mac does not answer at {host} (tried {n} address{'es' if n != 1 else ''}). "
                "Open Video Streamer on the Mac and keep it on this network; the Pi finds it again by itself.")

    def public(self) -> dict:
        i = self.info or {}
        return {"why": self.why(), "at": self._host_port()[1], "wired": self._on_wired(), "url": self.base, "ready": self.ready(), "reachable": self.reachable(), "free_gb": i.get("free_gb"), "busy": bool(i.get("busy")),
                "active": i.get("active", []), "dest": i.get("dest"), "label": self.label, "kind": self.kind}

    def step(self) -> bool:
        """One look at the helper. A second miss in a row tries every other address it has (wired first); an answer on a wireless address
        moves to its wired one when it has one. Returns whether it answered."""
        ok = self.poll_once()
        if not ok and self.fails >= 2:
            try:
                if self.failover():
                    ok = self.poll_once()
            except Exception as e:                       # the look-out must never die
                self.log("mac_link_error", err=str(e)[:120])
        elif ok:
            try:
                self.prefer_wired()
            except Exception as e:
                self.log("mac_link_error", err=str(e)[:120])
        return ok

    def run(self, on_change: Callable = lambda: None):
        """Poll every 3 s while it answers, backing off to a minute while the Mac is away (lid shut, other Wi-Fi)."""
        while not self._stop.is_set():
            self.step()
            on_change()
            self._stop.wait(3.0 if self.fails == 0 else min(20.0, 3.0 * 2 ** min(self.fails, 3)))

    def stop(self):
        self._stop.set()
