#!/usr/bin/env python3
"""The Mac side of collecting 4K files (storage step 4). Standard library only. Every connection goes TOWARD this Mac:
the Pi polls GET /status and announces files; phones PUT chunks. Nothing here reaches out.

    python3 tools/mac_helper.py --dest ~/Movies/VideoStreamer [--port 9300] [--state ~/.video_streamer_helper]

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
MAX_PUT = 256 << 20           # one PUT carries at most this much (the phone sends 16-64 MB pieces)
SAFE = re.compile(r"[^A-Za-z0-9._-]")


def safe_name(s: str, fallback: str = "file") -> str:
    s = SAFE.sub("_", os.path.basename(str(s).replace("\\", "/")))[:96].lstrip(".")
    return s or fallback


class Helper:
    def __init__(self, dest: str, state_dir: str, floor_gb: float = 20.0, key: str = ""):
        self.dest, self.state_dir, self.floor = dest, state_dir, floor_gb * 1e9
        os.makedirs(dest, exist_ok=True); os.makedirs(os.path.join(state_dir, "parts"), exist_ok=True)
        self.key = key or self._key()
        self.lock = threading.RLock()
        self.locks = {}                       # token -> writer lock
        self.announced = self._load("announced.json")    # token -> {pid,id,name,size}
        self.verified = self._load("verified.json")      # token -> {pid,id,name,size,sha,dest,probe,t}  (until the Pi acks it)
        self.busy_until = 0.0
        self.log_path = os.path.join(state_dir, "helper.log")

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
        for name, d in (("announced.json", self.announced), ("verified.json", self.verified)):
            p = os.path.join(self.state_dir, name)
            with open(p + ".tmp", "w") as fh:
                json.dump(d, fh)
            os.replace(p + ".tmp", p)

    def log(self, *m):
        try:
            with open(self.log_path, "a") as fh:
                fh.write(time.strftime("%F %T ") + " ".join(str(x) for x in m) + "\n")
        except OSError:
            pass

    # --- space ----------------------------------------------------------------------------------
    def free(self) -> int:
        return shutil.disk_usage(self.dest).free

    def reserved(self) -> int:
        with self.lock:
            return sum(max(0, a["size"] - self.part_size(t)) for t, a in self.announced.items())

    def part_path(self, token: str) -> str:
        return os.path.join(self.state_dir, "parts", safe_name(token) + ".part")

    def part_size(self, token: str) -> int:
        try:
            return os.path.getsize(self.part_path(token))
        except OSError:
            return 0

    # --- the Pi's calls ---------------------------------------------------------------------------
    def status(self) -> dict:
        with self.lock:
            return {"ok": True, "free_gb": round(self.free() / 1e9, 1), "floor_gb": round(self.floor / 1e9, 1), "dest": self.dest,
                    "busy": time.time() < self.busy_until,
                    "active": [{"pid": a["pid"], "name": a["name"], "got": self.part_size(t), "size": a["size"]} for t, a in self.announced.items()],
                    "verified": [dict(v, token=t) for t, v in self.verified.items()]}

    def announce(self, token: str, pid: str, fid: int, name: str, size: int) -> int:
        """The Pi says: this phone will send this file under this token. 200 ok, 507 no room, 400 junk."""
        if not re.fullmatch(r"[\w\-]{16,64}", token) or not isinstance(size, int) or size <= 0 or not isinstance(fid, int):
            return 400
        with self.lock:
            if token in self.announced or token in self.verified:
                return 200                                                   # the Pi asking again is harmless
            if self.free() - self.reserved() - size < self.floor:
                self.log("refused (no room)", pid, name, size)
                return 507
            self.announced[token] = {"pid": safe_name(pid, "phone"), "id": fid, "name": safe_name(name, "video.mp4"), "size": size}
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

    def finish(self, token: str, claimed_sha: str):
        """All bytes are in: check the SHA-256, then move the file into place. Returns (code, message)."""
        a = self.announced[token]
        part = self.part_path(token)
        h = hashlib.sha256()
        with open(part, "rb") as fh:
            for blk in iter(lambda: fh.read(CHUNK), b""):
                h.update(blk)
        sha = h.hexdigest()
        if claimed_sha and sha != claimed_sha.lower():
            os.remove(part)                                                  # the phone starts this file again from zero
            self.log("hash mismatch", a["pid"], a["name"])
            return 422, "sha mismatch"
        folder = os.path.join(self.dest, a["pid"]); os.makedirs(folder, exist_ok=True)
        final, n = os.path.join(folder, a["name"]), 1
        stem, ext = os.path.splitext(a["name"])
        while os.path.exists(final):
            if self._sha_of(final) == sha:                                   # already here, identical: no second copy
                os.remove(part); break
            n += 1; final = os.path.join(folder, f"{stem}_{n}{ext}")
        else:
            os.rename(part, final)
        probe = self.probe(final)
        with self.lock:
            self.verified[token] = {"pid": a["pid"], "id": a["id"], "name": a["name"], "size": a["size"], "sha": sha, "dest": final, "probe": probe, "t": time.time()}
            self.announced.pop(token, None); self._save()
        self.log("verified", a["pid"], a["name"], sha[:12], probe)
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
            if not self._key_ok() or path not in ("/announce", "/ack"):
                return self._send(404, {"error": "not found"})
            try:
                b = self._json()
                if path == "/announce":
                    code = helper.announce(str(b.get("token", "")), str(b.get("pid", "")), b.get("id"), str(b.get("name", "")), b.get("size"))
                    return self._send(code, {"ok": code == 200})
                helper.ack([t for t in b.get("tokens", []) if isinstance(t, str)][:200])
                return self._send(200, {"ok": True})
            except (ValueError, TypeError, AttributeError):
                return self._send(400, {"error": "bad request"})

        def do_HEAD(self):
            t = self._token()
            if t and t in helper.verified:
                return self._send(200, None, {"X-Received": helper.verified[t]["size"], "X-State": "verified"})
            if not t or t not in helper.announced:
                return self._send(404)
            return self._send(200, None, {"X-Received": helper.part_size(t), "X-Size": helper.announced[t]["size"], "X-State": "open"})

        def do_PUT(self):
            t = self._token()
            q = parse_qs(urlparse(self.path).query)
            if not t:
                return self._refuse(404, {"error": "not found"})
            if t in helper.verified:
                return self._refuse(410, {"error": "already received"})
            if t not in helper.announced:
                return self._refuse(404, {"error": "unknown token"})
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
                with open(helper.part_path(t), "r+b" if have else "wb") as fh:
                    fh.truncate(offset); fh.seek(offset)                     # a retry of the same piece starts where it stated
                    left = n
                    while left > 0:
                        blk = self.rfile.read(min(CHUNK, left))
                        if not blk:
                            break
                        fh.write(blk); left -= len(blk)
                    fh.flush(); os.fsync(fh.fileno())
                if left:
                    self.close_connection = True
                    return self._send(400, {"error": "short body"}, {"X-Received": helper.part_size(t)})
                got = helper.part_size(t)
                if got == a["size"]:
                    code, msg = helper.finish(t, self.headers.get("X-Sha256", ""))
                    return self._send(code, {"state": msg}, {"X-Received": got if code == 200 else 0})
                return self._send(200, {"state": "partial"}, {"X-Received": got})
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
    a = ap.parse_args(argv)
    h = Helper(a.dest, a.state, a.floor_gb)
    srv = serve(h, a.port)
    print(f"mac_helper on port {srv.server_address[1]}  dest={a.dest}\n  key: {h.key}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
