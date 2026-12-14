"""vsapp/namecheck.py: does the guest name work for OTHER devices on this network?

A phone cannot use https://<name>/... unless the network's own DNS server knows the name. This machine may resolve it anyway (a hosts line, its resolver
cache), so the question goes straight to the network's DNS server (the DHCP DNS and the gateway of that interface) as one UDP packet, from this machine's address
on that network. The answer is kept ~30 s and refreshed off the request thread, so /api/addresses never waits for it."""
import random
import socket
import struct
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional

TTL_S = 30.0
TIMEOUT_S = 1.0


def build_query(name: str, qid: int) -> bytes:
    """A DNS question for the A record of `name`."""
    q = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.strip(".").split(".") if p) + b"\x00"
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", 1, 1)


def _skip_name(pkt: bytes, i: int) -> int:
    while True:
        n = pkt[i]
        if n == 0:
            return i + 1
        if n & 0xC0 == 0xC0:
            return i + 2
        i += 1 + n


def parse_a(pkt: bytes, qid: int) -> Optional[List[str]]:
    """The IPv4 addresses in a DNS answer to build_query(qid); [] for an answer with none (or an error code); None when it is not an answer to ours."""
    try:
        rid, flags, qd, an = struct.unpack(">HHHH", pkt[:8])
        if rid != qid or not flags & 0x8000:
            return None
        if flags & 0xF:
            return []
        i = 12
        for _ in range(qd):
            i = _skip_name(pkt, i) + 4
        out = []
        for _ in range(an):
            i = _skip_name(pkt, i)
            typ, _cls, _ttl, ln = struct.unpack(">HHIH", pkt[i:i + 10])
            i += 10
            if typ == 1 and ln == 4:
                out.append(".".join(str(b) for b in pkt[i:i + 4]))
            i += ln
        return out
    except (struct.error, IndexError):
        return None


def ask(name: str, server: str, src_ip: Optional[str] = None, port: int = 53, timeout: float = TIMEOUT_S) -> Optional[List[str]]:
    """Ask one DNS server for `name`: its addresses, [] when it has none, None when it did not answer."""
    qid = random.randrange(1, 65535)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(timeout)
        if src_ip:
            s.bind((src_ip, 0))                      # leave on that network, whatever the default route is
        s.sendto(build_query(name, qid), (server, port))
        while True:
            pkt, frm = s.recvfrom(1500)
            got = parse_a(pkt, qid)
            if got is not None:
                return got
    except OSError:
        return None
    finally:
        s.close()


def dns_servers(iface: str, ip: str) -> List[str]:
    """The DNS servers to ask for one network: what DHCP gave this interface, then its gateway (a router answers for its own names)."""
    found: List[str] = []

    def add(text):
        for tok in (text or "").replace(",", " ").split():
            if tok.count(".") == 3 and not tok.startswith("127.") and tok not in found:
                found.append(tok)
    try:
        r = subprocess.run(["ip", "-4", "route", "show", "default", "dev", iface], capture_output=True, text=True, timeout=2).stdout
        toks = r.split()
        if "via" in toks:
            add(toks[toks.index("via") + 1])
        try:
            with open("/etc/resolv.conf") as fh:
                add(" ".join(ln.split()[1] for ln in fh if ln.startswith("nameserver") and len(ln.split()) > 1))
        except OSError:
            pass
    except (OSError, subprocess.SubprocessError):
        for opt in ("domain_name_server", "router"):         # the Mac
            try:
                add(subprocess.run(["ipconfig", "getoption", iface, opt], capture_output=True, text=True, timeout=2).stdout)
            except (OSError, subprocess.SubprocessError):
                pass
    return found


def lookup(name: str, ip: str, iface: str) -> Optional[List[str]]:
    for srv in dns_servers(iface, ip):
        got = ask(name, srv, src_ip=ip)
        if got is not None:
            return got
    return None


class NameCheck:
    """Per network (by its address): "ok" (the network's DNS gives this machine's address), "wrong" (another address), "none" (no answer / no such name),
    or "unknown" (not asked yet: callers use the IP link meanwhile)."""

    def __init__(self, resolver: Callable[[str, str, str], Optional[List[str]]] = lookup, clock: Callable[[], float] = time.time, sync: bool = False):
        self.resolver, self.clock, self.sync = resolver, clock, sync
        self.lock = threading.Lock()
        self.busy = False
        self.name = ""
        self.res: Dict[str, dict] = {}

    def _stale(self, name: str, nets: List[dict]) -> bool:
        if name != self.name:
            return True
        now = self.clock()
        return any(n["ip"] not in self.res or now - self.res[n["ip"]]["at"] > TTL_S for n in nets)

    def status(self, name: str, nets: List[dict]) -> Dict[str, str]:
        """ip -> status for these networks, from what is known now; asks again in the background when it is old."""
        if not name:
            return {}
        with self.lock:
            stale = self._stale(name, nets)
            known = {n["ip"]: (self.res[n["ip"]]["status"] if name == self.name and n["ip"] in self.res else "unknown") for n in nets}
            start = stale and not self.busy
            if start:
                self.busy = True
        if start:
            if self.sync:
                self._run(name, nets)
                return self.status(name, nets)
            threading.Thread(target=self._run, args=(name, nets), daemon=True, name="namecheck").start()
        return known

    def _run(self, name: str, nets: List[dict]):
        try:
            out = {}
            for n in nets:
                try:
                    got = self.resolver(name, n["ip"], n.get("iface") or "")
                except Exception:
                    got = None
                out[n["ip"]] = {"status": "none" if not got else ("ok" if n["ip"] in got else "wrong"), "at": self.clock()}
            with self.lock:
                if name != self.name:
                    self.res = {}
                self.name = name
                self.res.update(out)
        finally:
            with self.lock:
                self.busy = False

    def hint(self, name: str, nets: List[dict]) -> str:
        """The health line when the name works on none of the networks (and every one has been asked); "" otherwise."""
        st = self.status(name, nets) if name and nets else {}
        if not st or "unknown" in st.values() or "ok" in st.values():
            return ""
        wrong = "wrong" in st.values()
        return (f"{name} points at the wrong address on this network (the router needs the name): using the IP link" if wrong
                else f"{name} is not set up on this network (the router needs the name): using the IP link")
