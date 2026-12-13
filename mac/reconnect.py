"""Lost contact with the Pi: notice it, keep looking for it on every address we know, and come back to the same view by itself.

Plain Python with no window and no network of its own (the probe and the address search are handed in), so Stage Lighting's Mac
app can copy this file as it is. The launcher decides what "lost" looks like on screen (lost_page) and where to go back to (same_view).

    w = Watch(origin, probe, candidates, on_lost, on_back, find=pi_or_mac.find_pi)
    w.run(stop)                      # in a thread

While the Pi answers, it is asked every few seconds. After `fail_after` misses in a row it is "lost": on_lost(origin) once, then every
known address is asked again and again with a gentle back-off (2, 3, 5, 8, 10 s, then every 10 s forever), asking `candidates` afresh
each time (names are looked up again, and an address that was seen on another network is tried). The first address that answers becomes
the Pi, on_back(address) is called, and the back-off starts over. A change of network needs no special handling: the retry is already running.
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import threading
import urllib.parse
from typing import Callable, Iterable, List, Optional

FILE = "pi_seen.json"              # the addresses this Pi has answered on, newest last (a Pi has one on each network it has been on)
KEEP = 12
OK_EVERY_S = 3.0                   # asking a Pi that is fine
FAIL_EVERY_S = 1.5                 # between the misses that come before "lost"
BACKOFF_S = (2.0, 3.0, 5.0, 8.0, 10.0)


class Watch:
    def __init__(self, origin: str, probe: Callable[[str], bool], candidates: Callable[[str], Iterable[str]],
                 on_lost: Callable[[str], None], on_back: Callable[[str], None], find: Callable, fail_after: int = 4):
        self.origin, self.probe, self.candidates, self.find = origin, probe, candidates, find
        self.on_lost, self.on_back, self.fail_after = on_lost, on_back, fail_after
        self.fails, self.lost, self.tries = 0, False, 0
        self.pause = lambda s: s            # tests: the real pause is the one step() returns

    def _ask(self, url: str) -> bool:
        try:
            return bool(self.probe(url))
        except Exception:
            return False                    # a name that does not resolve is "no answer", not a reason to stop watching

    def step(self) -> float:
        """One look. Returns how long to wait before the next."""
        if not self.lost:
            if self._ask(self.origin):
                self.fails = 0
                return OK_EVERY_S
            self.fails += 1
            if self.fails < self.fail_after:
                return FAIL_EVERY_S
            self.lost, self.tries = True, 0
            try:
                self.on_lost(self.origin)
            except Exception as e:
                print("reconnect: on_lost failed:", e, flush=True)
        try:
            found = self.find(list(self.candidates(self.origin)), self._ask)
        except Exception:
            found = None
        if found:
            self.origin, self.lost, self.fails, self.tries = found, False, 0, 0
            try:
                self.on_back(found)
            except Exception as e:
                print("reconnect: on_back failed:", e, flush=True)
            return OK_EVERY_S
        delay = BACKOFF_S[min(self.tries, len(BACKOFF_S) - 1)]
        self.tries += 1
        return delay

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                delay = self.step()
            except Exception as e:           # the watcher must never take the app down
                print("reconnect error:", e, flush=True)
                delay = OK_EVERY_S
            if stop.wait(self.pause(delay)):
                return


# --- the addresses ---------------------------------------------------------------------------------------------------

def seen(data_dir: str) -> List[str]:
    try:
        with open(os.path.join(data_dir, FILE)) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return [x for x in d if isinstance(x, str)] if isinstance(d, list) else []


def remember(data_dir: str, url: str) -> None:
    """The Pi answered on `url`: keep it (once), newest last, at most KEEP."""
    got = [x for x in seen(data_dir) if x != url] + [url]
    try:
        os.makedirs(data_dir, exist_ok=True)
        tmp = os.path.join(data_dir, FILE + ".tmp")
        with open(tmp, "w") as f:
            json.dump(got[-KEEP:], f)
        os.replace(tmp, os.path.join(data_dir, FILE))
    except OSError:
        pass                                 # remembering is a convenience


def candidates(origin: str, data_dir: str, saved: str = "", defaults: Iterable[str] = ()) -> List[str]:
    """Where to look: the address that was working, then the one the start page saved, then every address it has answered on (newest
    first: the network we are probably on), then the usual names, each with and without the port the Pi's dashboard also answers on."""
    out: List[str] = []

    def add(u: str):
        u = (u or "").strip().rstrip("/")
        if u and "://" not in u:
            u = "http://" + u
        if u and u not in out:
            out.append(u)
    add(origin); add(saved)
    for u in reversed(seen(data_dir)):
        add(u)
    for d in defaults:
        add(d)
        base = d if "://" in d else "http://" + d
        if urllib.parse.urlsplit(base).port is None:
            add(base.rstrip("/") + ":9200")
    return out


# --- looking a name up can take seconds -------------------------------------------------------------------------------

RESOLVE_S = 8.0       # a .local name can take 5 s to look up on a Mac: that is slow, not a miss (2026-12-12)
DEADLINE_S = 12.0     # the whole search: the lookup budget plus one probe


def resolve_name(host: str, port: int):
    """The IPv4 address of a name (None if it does not resolve). Can block for seconds: call it from a worker thread."""
    try:
        return socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
    except OSError:
        return None


class Prober:
    """A probe for find_pi that looks names up on their own long budget (the search runs every probe in its own thread, so a slow lookup
    delays only that one), then asks the resulting address with the short probe timeout. Remembers which address a name turned out to be,
    so the page can be opened (and saved) by address: the next start needs no lookup."""

    def __init__(self, ask, resolve=None):
        self.ask, self.resolve, self.ips = ask, resolve or resolve_name, {}

    def __call__(self, url: str) -> bool:
        u = urllib.parse.urlsplit(url)
        host = u.hostname or ""
        try:
            ipaddress.ip_address(host)
            literal = True
        except ValueError:
            literal = host == "localhost"
        if literal:
            return bool(self.ask(url))
        ip = self.resolve(host, u.port or 80)
        if not ip:
            return False
        target = "%s://%s%s" % (u.scheme, ip, ":%d" % u.port if u.port else "")
        if not self.ask(target):
            return False
        self.ips[url] = target
        return True


def find(find_pi, cands, prober: Prober, data: str = ""):
    """find_pi over every candidate at once with room for slow lookups. A Pi found by name comes back as its address page, and that
    address:port is saved too, so the next start (or a network where lookups are slow) goes straight to it."""
    found = find_pi(cands, prober, deadline=DEADLINE_S)
    if not found:
        return None
    ip = prober.ips.get(found)
    if ip:
        if data:
            remember(data, ip)
        return ip
    return found


# --- what the window shows -------------------------------------------------------------------------------------------

def lost_page(app_name: str) -> str:
    return ("<!doctype html><meta charset='utf-8'><title>%s</title>"
            "<body style='margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#14161b;color:#e8eaf0;"
            "font:16px -apple-system,system-ui,sans-serif;text-align:center'><div>"
            "<div style='font-size:22px;font-weight:700;margin-bottom:10px'>Lost contact with the Pi, reconnecting…</div>"
            "<div style='color:#9aa0ad;max-width:420px'>Looking for it on every address it has used. This window comes back by itself "
            "the moment it answers, on the same page.</div></div></body>") % app_name


def same_view(before: str, new_origin: str) -> str:
    """The page we were on, on the Pi's new address: its path and its #hash (the tab) are kept."""
    try:
        u = urllib.parse.urlsplit(before or "")
    except ValueError:
        return new_origin.rstrip("/") + "/"
    path = u.path if u.path.startswith("/") else "/"
    return new_origin.rstrip("/") + path + (("?" + u.query) if u.query else "") + (("#" + u.fragment) if u.fragment else "")
