"""HTTP for the Video Streamer server: phone uplink, iPad API, snapshots, static UI. Stdlib http.server, like stage_lighting."""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import net

UI_DIR = os.path.join(os.path.dirname(__file__), "ui")
MAX_JSON = 64 * 1024
MAX_JPEG = 400 * 1024
MAX_SDP = 32 * 1024
REMOTE_UPLOAD_MAX = 500 * 10 ** 6     # a video sent in through the tunnel (the internet door): small; the Wi-Fi's own limit is bigger
REMOTE_UPLOAD_HOUR = 1500 * 10 ** 6    # and no more than this per address per hour (the Wi-Fi's is far bigger)
WATCH_PATHS = {"/watch", "/watch.html", "/vendor/program.js", "/vendor/hls.min.js"}   # through the tunnel only as the Watching switch allows (2026-11-19)
READ_TIMEOUT_S = 60       # a client that stalls mid-request is dropped; a phone's long-poll is answered long before this
GUEST_ID = re.compile(r"guest-[a-z0-9]{4,16}")
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob: mediastream:; worker-src blob:; connect-src *; frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
# What the guests' https door serves: the guest pages and what they need, nothing of the control room.
TLS_GET = {"/video", "/video.html", "/film", "/film.html", "/share", "/share.html", "/join", "/join.html", "/watch", "/watch.html", "/api/addresses", "/health", "/vendor/hls.min.js", "/vendor/program.js", "/vendor/filmcam.js", "/apple-touch-icon.png", "/film/upload/status", "/film/send", "/film/send.html", "/api/access", "/vendor/qrcode.js", "/vendor/clientlog.js"}
TLS_POST = {"/api/phone/report", "/api/phone/poll", "/api/phone/snapshot", "/join/whip", "/join/leave", "/api/ice", "/film/upload/start", "/film/upload/chunk", "/api/watch/hello", "/api/client_log"}


def make_handler(app):
    hits: dict = {}
    hits_lock = threading.Lock()

    def limited(kind: str, ip: str, per_min: int) -> bool:
        """True when this address already made `per_min` calls of this kind in the last minute (the guests' door only)."""
        now = time.monotonic()
        with hits_lock:
            q = hits.setdefault((kind, ip), [])
            while q and now - q[0] > 60:
                q.pop(0)
            if len(q) >= per_min:
                return True
            q.append(now)
            if len(hits) > 2000:                      # a flood of addresses must not grow this forever
                for k in [k for k, v in hits.items() if not v or now - v[-1] > 60]:
                    hits.pop(k, None)
        return False

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = READ_TIMEOUT_S
        _csp = False

        @staticmethod
        def _code(query: str):
            m = re.search(r"(?:^|&)code=(\w+)", query)
            return m.group(1) if m else None

        @staticmethod
        def _pin_cookie(tok: str, age: int = 31536000) -> str:
            return f"vs_pin={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}"

        def _pin_denied(self, body) -> bool:
            """False when the iPad may delete (its cookie, or the PIN in the request). Otherwise the refusal has been sent: True."""
            if app.pin_locked():
                self._send(429, {"error": "pin_locked"}); return True
            if not app.pin_is_set():
                self._send(403, {"error": "pin_needed", "pin_set": False}); return True
            m = re.search(r"(?:^|;\s*)vs_pin=(\w+)", self.headers.get("Cookie") or "")
            if m and app.token_ok(m.group(1)):
                return False
            if app.pin_ok(body.get("pin")):
                return False
            if app.pin_locked():
                self._send(429, {"error": "pin_locked", "pin_set": True})
            else:
                self._send(403, {"error": "pin_wrong" if body.get("pin") else "pin_needed", "pin_set": True})
            return True

        def _upload(self, path: str, query: str):
            """A guest sends a video they already have. Streams straight to disk in pieces: the 64 KB body cap of the other routes
            does not apply, so every limit lives in GuestUploads (size, quota, space, at most two at once) and the film code is checked first."""
            q = urllib.parse.parse_qs(query)
            up = getattr(app, "uploads", None)
            ip = self._ip()

            def refuse_busy():
                self.close_connection = True
                return self._send(429, {"error": "slow down"}, extra={"Retry-After": "10"})

            if not self._tls() and limited("upload", ip, 600):           # the https door is limited already; the plain one gets a ceiling too
                return refuse_busy()

            def refuse(code, obj):
                self.close_connection = True                      # the body is not read: do not wait for it
                return self._send(code, obj)
            if path == "/film/upload/start":
                b = self._json()
                if not self._code_ok(b.get("code")):
                    return self._send(403, {"error": "code"})
                if up is None:
                    return self._send(503, {"error": "uploads are off: no recording drive is set on the Pi"})
                kw = {"max_file": REMOTE_UPLOAD_MAX, "per_ip": REMOTE_UPLOAD_HOUR} if self._via_tunnel() else {}
                code, obj = up.start(ip, str(b.get("name", ""))[:200], b.get("size"), **kw)
                return self._send(code, obj)
            if not self._code_ok((q.get("code") or [None])[0]):
                return refuse(403, {"error": "code"})
            if up is None:
                return refuse(503, {"error": "uploads are off: no recording drive is set on the Pi"})
            try:
                off, n = int((q.get("offset") or ["x"])[0]), int(self.headers.get("Content-Length") or "x")
            except ValueError:
                return refuse(400, {"error": "bad offset or length"})
            code, obj = up.chunk((q.get("token") or [""])[0], ip, off, self.rfile, n)
            if code != 200:
                self.close_connection = True                      # an unread or half-read body would confuse the next request
            return self._send(code, obj)

        def _tls(self) -> bool:
            return isinstance(self.connection, ssl.SSLSocket)

        def _host(self) -> str:
            """The address this request came in on (its Host header), else this machine's own first real address. Never a made-up name."""
            h = (self.headers.get("Host") or "").split(":")[0]
            if h:
                return h
            return next((ip for ip in net.local_ips() if not ip.startswith("127.")), "localhost")

        def _csrf_refused(self) -> bool:
            """A page on another site, opened on a device on this LAN, must not be able to flip the control room's switches (now including the
            public door). Control posts must be JSON (a cross-site page can't send that without a preflight, which this server never answers),
            and a browser that says the request is cross-site, or from another origin, is refused. The phones' app is not a browser and is exempt."""
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                self._body(MAX_JPEG); self._send(403, {"error": "cross-site"}); return True
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != (self.headers.get("Host") or ""):
                self._body(MAX_JPEG); self._send(403, {"error": "cross-site"}); return True
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                self._body(MAX_JPEG); self._send(415, {"error": "json only"}); return True
            return False

        def _code_ok(self, code, aid=None) -> bool:
            return app.film_code_ok(code, remote=self._via_tunnel(), admitted=bool(aid) and app.guest_admitted(str(aid), self._ip()))

        def _refuse(self, code: int, obj: dict, extra=None) -> bool:
            """Answer a refusal. A small body is read first so the client is not cut off mid-send (it would see a reset, not the answer);
            a big or odd one just closes the connection."""
            try:
                if int(self.headers.get("Content-Length") or 0) > 0:
                    self._body(MAX_JPEG)
            except (ValueError, OSError):
                pass
            self.close_connection = True
            self._send(code, obj, extra={"Connection": "close", **(extra or {})})
            return True

        def _view_cookie(self) -> str:
            c = (app.s.get("view_code") or "").encode()
            return hmac.new(c, b"vs-view", hashlib.sha256).hexdigest()[:32] if c else ""

        def _view_refused(self, path: str) -> bool:
            """The Viewing setting (2026-12-06): Closed / Open with a code / Open. Its own gate, apart from Filming's. It covers the Viewer
            page, its head-count and the program's segments. A control room's own player (its page is "/") is let through, so the iPad's
            preview works while viewing is closed. Through the tunnel only Closed applies here: the Internet control has its own code."""
            if not (path in ("/watch", "/watch.html", "/api/watch/hello") or path.startswith("/program/")):
                return False
            mode = app.s.get("view_access", "open")
            if mode == "open":
                return False
            ref = urllib.parse.urlsplit(self.headers.get("Referer") or "").path
            if path.startswith("/program/") and ref in ("/", "/index.html"):
                return False
            if mode == "code" and self._via_tunnel():
                return False
            if mode == "code":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                given = (q.get("code") or [None])[0]
                if given is not None and app.view_code_ok(given):
                    self._cookie = "vs_view=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=43200" % self._view_cookie() + ("; Secure" if self._tls() else "")
                    return False
                want = self._view_cookie()
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == "vs_view" and want and hmac.compare_digest(v.encode(), want.encode()):
                        return False
            what = "closed" if mode == "closed" else "code"
            if self.command == "GET" and path in ("/watch", "/watch.html"):
                page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>Viewer</title>"
                        "<body style='font:20px system-ui;background:#111;color:#eee;text-align:center;padding:12vh 24px'>"
                        + ("<p><b>Viewing is closed for now.</b></p><p>Keep this page open and reload it when the show opens up.</p>" if what == "closed" else
                           "<p><b>This show needs a code to watch.</b></p><form method=get><input name=code placeholder=code autofocus "
                           "style='font:20px system-ui;padding:8px'> <button style='font:20px system-ui;padding:8px 14px'>Watch</button></form>")
                        + "</body>").encode()
                return self._send(403, page, "text/html; charset=utf-8")
            return self._refuse(403, {"error": "viewing " + what, what: True})

        def _gate(self, path: str) -> bool:
            """True when the request is refused here (and the answer sent). The plain door never serves anything that came through a tunnel
            (if cloudflared were ever pointed at :80 the control room would be public). Through the tunnel: nothing while the public
            switch is off, no watching yet, and no chunked bodies (this server reads a length, so a chunked body would desync the connection)."""
            if not self._tls():
                if self.headers.get("CF-Ray") or self.headers.get("CF-Connecting-IP") is not None:
                    return self._refuse(403, {"error": "not here"})
                return self._view_refused(path)
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                self._send(400, {"error": "chunked bodies are not accepted"}, extra={"Connection": "close"}); return True
            if not self._via_tunnel():
                return self._view_refused(path)
            if not app.public_open():
                return self._refuse(503, {"error": "closed", "closed": True})
            if path in WATCH_PATHS or path.startswith("/program/"):
                if not self._watch_ok():
                    return self._refuse(403, {"error": "not offered here"})
            return self._view_refused(path)

        def _watch_cookie(self) -> str:
            """Proof that this browser gave the show code once (so the player's own requests, which carry no code, get through)."""
            c = (app.s.get("film_code") or "").encode()
            return hmac.new(c, b"vs-watch", hashlib.sha256).hexdigest()[:32] if c else ""

        def _watch_ok(self) -> bool:
            """Watching through the tunnel: as the Watching switch says. With "code" the first page needs ?code=, then a cookie carries it."""
            mode = app.access(remote=True)["watch"]
            if mode == "open":
                return True
            if mode != "code":
                return False
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            if (q.get("code") or [None])[0] is not None:
                if self._code_ok((q.get("code") or [None])[0]):
                    self._cookie = "vs_watch=%s; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=43200" % self._watch_cookie()
                    return True
                return False
            want = self._watch_cookie()
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "vs_watch" and want and hmac.compare_digest(v.encode(), want.encode()):
                    return True
            return False

        def _via_tunnel(self) -> bool:
            """Did this request come in through the tunnel (so the caller is on the internet, not on the show's Wi-Fi)? Yes when the
            connection is from a trusted tunnel address (cloudflared, on this machine) and carries a Cloudflare header, whatever its
            value: a missing or odd address must not turn it into a Wi-Fi request."""
            if self.client_address[0] not in getattr(app, "trusted_proxies", ("127.0.0.1", "::1")):
                return False
            return self.headers.get("CF-Ray") is not None or self.headers.get("CF-Connecting-IP") is not None

        def _ip(self) -> str:
            """Who is really calling. Behind a tunnel (cloudflared on this machine) every guest comes from the tunnel's own address, so
            the real one is read from its CF-Connecting-IP header, but only when the connection is from a trusted tunnel address and
            the value is a real IP: anyone else's header is ignored, so it can't be used to dodge a limit."""
            peer = self.client_address[0]
            fwd = (self.headers.get("CF-Connecting-IP") or "").strip()
            if fwd and peer in (getattr(app, "trusted_proxies", ("127.0.0.1", "::1"))):
                try:
                    return str(ipaddress.ip_address(fwd))
                except ValueError:
                    pass
            return peer

        def log_message(self, *a):
            pass

        # --- helpers
        def _send(self, code, body, ctype="application/json", extra=None):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if self._csp and ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy", CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            if getattr(self, "_cookie", None):
                self.send_header("Set-Cookie", self._cookie); self._cookie = None
            self.end_headers()
            self.wfile.write(body)

        def _body(self, limit):
            n = int(self.headers.get("Content-Length") or 0)
            if n < 0:
                self.close_connection = True
                raise ValueError("bad length")
            if n > limit:
                if n <= 4 * limit:                  # drain so an honest client sees our answer instead of a broken pipe
                    self.connection.settimeout(2)   # ...but a client that lied about the length does not hold the thread
                    left = n
                    try:
                        while left > 0:
                            chunk = self.rfile.read(min(65536, left))
                            if not chunk:
                                break
                            left -= len(chunk)
                    except OSError:
                        pass
                    finally:
                        try:
                            self.connection.settimeout(READ_TIMEOUT_S)
                        except OSError:
                            pass
                self.close_connection = True
                raise ValueError("body too large")
            return self.rfile.read(n)

        def _json(self):
            try:
                obj = json.loads(self._body(MAX_JSON) or b"{}")
            except (ValueError, RecursionError):
                raise ValueError("bad json")
            if not isinstance(obj, dict):
                raise ValueError("bad json")
            return obj

        # --- GET
        def do_GET(self):
            self._cookie = None
            path = self.path.split("?")[0]
            if path == "/" and (self.headers.get("Host") or "").split(":")[0].lower() == "watch.lan":
                path = "/watch"                     # http://watch.lan is the guests' page; the Video Streamer server is the control room
            if self._gate(path):
                return
            if self._tls() and path not in TLS_GET and not re.fullmatch(r"/program/[\w\-]+\.(m3u8|ts)", path):
                return self._send(404, {"error": "not found"})        # the guests' door: no control room, photos or settings
            self._csp = path in ("/video", "/video.html", "/film", "/film.html", "/share", "/share.html", "/join", "/join.html", "/watch", "/watch.html", "/film/send", "/film/send.html")
            if path in ("/", "/index.html"):
                with open(os.path.join(UI_DIR, "index.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path == "/state":
                app.saw_viewer()                    # an open control room: tiles get a photo every second
                return self._send(200, app.state())
            if path in ("/film", "/film.html", "/join", "/join.html"):   # the guests' camera page: https only (the camera needs it)
                if not isinstance(self.connection, ssl.SSLSocket):
                    tls = getattr(app, "tls_port", None)
                    if not tls:
                        return self._send(404, {"error": "guests can't film here"})
                    host = self._host()
                    return self._send(302, b"", "text/plain", {"Location": f"https://{host}{'' if tls == 443 else ':%d' % tls}/film"})
                if path.startswith("/join"):                  # the old name: links and QR codes printed before 0.20 keep working
                    return self._send(302, b"", "text/plain", {"Location": "/film"})
                with open(os.path.join(UI_DIR, "film.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path in ("/share", "/share.html"):     # a computer shares its screen (2026-11-22): https only, like /film (the browser needs it)
                if not isinstance(self.connection, ssl.SSLSocket):
                    tls = getattr(app, "tls_port", None)
                    if not tls:
                        return self._send(404, {"error": "screens can't be shared here"})
                    host = self._host()
                    return self._send(302, b"", "text/plain", {"Location": f"https://{host}{'' if tls == 443 else ':%d' % tls}/share"})
                with open(os.path.join(UI_DIR, "share.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path in ("/video", "/video.html"):                     # the one page a QR code points at: Film or Watch
                with open(os.path.join(UI_DIR, "video.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path in ("/film/send", "/film/send.html"):             # guests send a video they already have (no camera, so plain http works too)
                with open(os.path.join(UI_DIR, "send.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path in ("/watch", "/watch.html"):
                with open(os.path.join(UI_DIR, "watch.html"), "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path in ("/vendor/hls.min.js", "/vendor/qrcode.js"):   # third-party, pinned: cache for a day
                with open(os.path.join(UI_DIR, "vendor", path.rsplit("/", 1)[1]), "rb") as fh:
                    return self._send(200, fh.read(), "application/javascript", {"Cache-Control": "max-age=86400"})
            if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/favicon.ico"):   # iPad/iPhone "Add to Home Screen"
                with open(os.path.join(UI_DIR, "apple-touch-icon.png"), "rb") as fh:
                    return self._send(200, fh.read(), "image/png", {"Cache-Control": "max-age=86400"})
            if path == "/vendor/filmcam.js":             # the guest camera's zoom maths (ours, tested against the phone app's)
                with open(os.path.join(UI_DIR, "vendor", "filmcam.js"), "rb") as fh:
                    return self._send(200, fh.read(), "application/javascript", {"Cache-Control": "no-cache"})
            if path == "/vendor/clientlog.js":          # every guest page loads it first: its errors on screen with ?debug=1, and to the Pi's log
                with open(os.path.join(UI_DIR, "vendor", "clientlog.js"), "rb") as fh:
                    return self._send(200, fh.read(), "application/javascript", {"Cache-Control": "no-cache"})
            if path == "/vendor/program.js":            # the program player shared by the control room and /watch (ours: changes with releases)
                with open(os.path.join(UI_DIR, "vendor", "program.js"), "rb") as fh:
                    return self._send(200, fh.read(), "application/javascript", {"Cache-Control": "no-cache"})
            m = re.fullmatch(r"/program/([\w\-]+\.(m3u8|ts))", path)
            if m or path.startswith("/program/"):
                d = getattr(app.engine, "hls_dir", None)
                fp = os.path.join(d, m.group(1)) if (d and m) else None
                if not fp or not os.path.isfile(fp):
                    return self._send(404, {"error": "no program"})
                with open(fp, "rb") as fh:
                    data = fh.read()
                return self._send(200, data, "application/vnd.apple.mpegurl" if m.group(2) == "m3u8" else "video/mp2t")
            if path == "/film/upload/status":
                if self._tls() and limited("status", self._ip(), 60):
                    return self._send(429, {"error": "slow down"}, extra={"Retry-After": "10"})
                q = urllib.parse.parse_qs(self.path.partition("?")[2])
                if not self._code_ok((q.get("code") or [None])[0]):
                    return self._send(403, {"error": "code"})
                up = getattr(app, "uploads", None)
                if up is None:
                    return self._send(503, {"error": "uploads are off: no recording drive is set on the Pi"})
                code, obj = up.status((q.get("token") or [""])[0], self._ip())
                return self._send(code, obj)
            if path == "/api/files":
                q = urllib.parse.parse_qs(self.path.partition("?")[2])
                return self._send(200, app.files_view(fast=q.get("fast") == ["1"], fresh=q.get("fresh") == ["1"]))
            if path == "/api/shows":
                return self._send(200, {"shows": app.past_shows()})
            if path == "/api/audio_map":              # the Channels screen (group 3 step 4): the shared list, through the lights if they run
                return self._send(200, app.audio_map_view())
            if path == "/api/access":                 # the Film/Watch menu page: what to offer
                return self._send(200, app.access(remote=self._via_tunnel()))
            if path == "/api/addresses":
                if self._via_tunnel():                           # the internet sees paths only: no LAN address, no code, nothing about who is filming
                    return self._send(200, {"networks": [], "watch": [], "video": ["/video"], "join": ["/film"], "webrtc": False})
                port = self.server.server_address[1]
                code = "" if self._tls() else (app.s.get("film_code") or "")      # the code is for the control room, never served to the guests' door
                ips = net.local_ips()                                           # asked now: the Pi may have joined another network since it started
                watch = net.watch_urls(getattr(app, "public_port", None) or port, ips)
                joins = net.join_urls(app.tls_port, ips) if getattr(app, "tls_port", None) else (getattr(app, "join_urls", None) or [])
                web = getattr(app, "public_port", None) or port
                tls = getattr(app, "tls_port", None)
                cq = f"?code={code}" if code else ""
                aq = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                from_room = (urllib.parse.urlsplit(self.headers.get("Referer") or "").path in ("/", "/index.html")
                             or (aq.get("room") or [""])[0] == "1")       # only the control room is shown the viewing code (the Mac app's window sends no Referer, so it says room=1)
                vcode = "" if self._tls() or not from_room or app.s.get("view_access") != "code" else (app.s.get("view_code") or "")   # Viewing "Open with a code": the QR carries it
                vq = (("&" if cq else "?") + f"vcode={vcode}") if vcode else ""
                wq = f"?code={vcode}" if vcode else ""
                gname = app.guest_name() if tls else ""                         # the real name, only while its real certificate is really in use
                nbase = (f"https://{gname}" + ("" if tls == 443 else f":{tls}")) if gname else ""
                named = {"video": f"{nbase}/video{cq}{vq}", "film": f"{nbase}/film{cq}", "watch": f"{nbase}/watch{wq}", "join": f"{nbase}/join{cq}"} if gname else None
                nets = []
                nlist = net.networks()
                nst = app.name_check.status(gname, nlist) if gname else {}      # asked of each network's own DNS in the background; "unknown" until answered
                if gname and "ok" not in nst.values():                          # no network's DNS knows the name yet: phones could not open it, so the IP link goes first
                    named = None
                for n in nlist:                                                 # one entry per network the Pi is on: the iPad shows a QR for each
                    ip = n["ip"]
                    nmd = named if nst.get(ip) == "ok" else None
                    base = f"http://{ip}" + ("" if web == 80 else f":{web}")             # always the real address of that network, never a name
                    nets.append({"name": n["name"], "ip": ip, "video": f"{base}/video{cq}{vq}", "watch": f"{base}/watch{wq}",
                                 "join": (f"https://{ip}" + ("" if tls == 443 else f":{tls}") + f"/film{cq}") if tls else "",
                                 **({"named": nmd} if nmd else {})})            # only on a network whose own DNS gives the name this machine's address: the IP link stays as the second line
                return self._send(200, {"networks": nets, "watch": watch, "video": [u[:-6] + "/video" + (f"?code={code}" if code else "") for u in watch if u.endswith("/watch")],
                                        "join": ([named["film"]] if named else []) + [u + (f"?code={code}" if code else "") for u in joins],
                                        "guest_name": gname, "guest_cert": "" if self._tls() else app.guest_cert_text(), "named": named or {},
                                        "webrtc": "webrtc" in (getattr(app.engine, "sinks", None) or {}),
                                        "filming": app.filming_ip(self._ip())})   # this client is a phone in the show
            m = re.fullmatch(r"/source/(logos|loops|shared)/([\w \-][\w .\-]*)\.jpg", urllib.parse.unquote(path))
            if m or path.startswith("/source/"):
                bd = (app.shared_dir if m.group(1) == "shared" else app.band_dir(app.s["band"])) if m else None
                fp = (os.path.join(bd, m.group(2) + ".jpg") if m.group(1) == "shared" else os.path.join(bd, m.group(1), m.group(2) + ".jpg")) if bd else None
                if not fp or ".." in fp or not os.path.isfile(fp):
                    return self._send(404, {"error": "no photo"})
                with open(fp, "rb") as fh:
                    return self._send(200, fh.read(), "image/jpeg", {"Cache-Control": "max-age=300"})
            m = re.fullmatch(r"/(?:snapshot|api/tile)/([\w.\-]+)\.jpg", path)       # /api/tile/<angle>.jpg is the lights' name for the same picture (calibration)
            if m:
                data, t = app.registry.get_snapshot(m.group(1))
                if data is None:
                    return self._send(404, {"error": "no snapshot yet"})
                tag = '"%d"' % int(t * 1000)
                if self.headers.get("If-None-Match") == tag:
                    return self._send(304, b"", "image/jpeg", {"ETag": tag})
                return self._send(200, data, "image/jpeg", {"ETag": tag})
            if path == "/api/profile":                # which threads of this app use the CPU, and in which functions (2026-12-11): read-only, capped
                from . import profiler
                q = urllib.parse.parse_qs(self.path.partition("?")[2])
                return self._send(200, profiler.sample(secs=profiler.clamp_secs((q.get("secs") or [profiler.DEFAULT_SECS])[0])))
            if path == "/api/places":                 # what the 2TB helper would add a record for, by sight (2026-12-11): read-only, writes nothing
                r = app.places_preview()
                return self._send(200, {"would_adopt": r} if isinstance(r, list) else r)
            if path == "/health":
                return self._send(200, {"ok": True})
            if path == "/api/health":                 # the 48 h health history (2026-11-24): mostly read by Claude; the Health sheet draws it
                hm = getattr(app, "health", None)
                if hm is None:
                    return self._send(503, {"error": "no health monitor"})
                q = urllib.parse.parse_qs(self.path.partition("?")[2])
                if q.get("past"):
                    return self._send(200, {"past": hm.past()})
                try:
                    since = float((q.get("since") or ["0"])[0])
                except ValueError:
                    since = 0.0
                return self._send(200, hm.live(since))
            self._send(404, {"error": "not found"})

        def _kick_old_publisher(self, gid):
            """A newer tab (or a reconnect) of the same guest publishes: drop the old session first, or MediaMTX refuses the new one
            ("someone is already publishing"). Best effort: no control API just means the old session times out by itself."""
            base = urllib.parse.urlsplit(getattr(app, "mtx_api", None) or "http://127.0.0.1:9997")
            try:
                c = http.client.HTTPConnection(base.hostname, base.port or 80, timeout=1.5)
                c.request("GET", "/v3/webrtcsessions/list"); r = c.getresponse()
                items = json.loads(r.read() or b"{}").get("items", []) if r.status == 200 else []
                for it in items:
                    if it.get("path") == gid and it.get("state") == "publish" and re.fullmatch(r"[\w\-]+", str(it.get("id", ""))):
                        c.request("POST", f"/v3/webrtcsessions/kick/{it['id']}"); c.getresponse().read()
                c.close()
            except (OSError, ValueError, http.client.HTTPException):
                pass

        # --- POST
        def do_POST(self):
            path, _, query = self.path.partition("?")
            if self._gate(path):
                return
            if not self._tls() and path.startswith("/api/") and not path.startswith("/api/phone/") and self._csrf_refused():
                return
            try:
                if self._tls():
                    ip = self._ip()
                    if path not in TLS_POST:
                        self._body(MAX_JPEG)                                # read the body first: a refusal is not cut off by it
                        return self._send(404, {"error": "not found"})
                    per = {"/join/whip": getattr(app, "whip_per_min", 10), "/api/ice": getattr(app, "ice_per_min", 6), "/api/phone/snapshot": getattr(app, "snap_per_min", 120)}
                    if limited(path, ip, per.get(path, getattr(app, "guest_per_min", 240))):
                        self._body(MAX_JPEG)
                        return self._send(429, {"error": "slow down"}, extra={"Retry-After": "10"})
                if path in ("/film/upload/start", "/film/upload/chunk"):
                    return self._upload(path, query)
                if path == "/api/phone/report":
                    r = self._json()
                    if not r.get("id"):
                        raise ValueError("id required")
                    if self._tls() and not (GUEST_ID.fullmatch(str(r["id"])) and r.get("guest") is True):
                        return self._send(403, {"error": "guests only"})   # no posing as a real phone from the guests' door
                    if (self._tls() or r.get("guest") is True) and not self._code_ok(r.get("code"), r.get("id")):
                        return self._send(403, {"error": "code"})
                    r.pop("code", None)
                    r["remote"] = self._via_tunnel()                           # decided here, whatever the page says
                    if not str(r["id"]).startswith("mac-"):                    # a Mac's own camera (Mac app) also watches: it is not "a phone that films"
                        app.note_client(str(r["id"]), self._ip())
                    return self._send(200, app.report(r, self.connection.getsockname()[0]))
                if path == "/api/phone/poll":
                    r = self._json()
                    if not r.get("id"):
                        raise ValueError("id required")
                    if self._tls() and not (GUEST_ID.fullmatch(str(r["id"])) and r.get("guest") is True):
                        return self._send(403, {"error": "guests only"})
                    if (self._tls() or r.get("guest") is True) and not self._code_ok(r.get("code"), r.get("id")):
                        return self._send(403, {"error": "code"})
                    r.pop("code", None)
                    r["remote"] = self._via_tunnel()
                    if not str(r["id"]).startswith("mac-"):                    # a Mac's own camera (Mac app) is not "a phone that films"
                        app.note_client(str(r["id"]), self._ip())
                    m = re.search(r"(?:^|&)wait=([\d.]+)", query)
                    return self._send(200, app.poll(r, self.connection.getsockname()[0], float(m.group(1)) if m else 4.0))
                if path == "/api/viewer_stats":        # a program viewer's own numbers (program.js, every 5 s): Wi-Fi pages only
                    b = self._json()
                    hm = getattr(app, "health", None)
                    if hm is not None:
                        hm.viewer(b, self._ip())
                    return self._send(200, {"ok": True, "t": time.time()})
                if path == "/api/watch/hello":         # a watch page is open (every 5 s): the control room counts watchers
                    remote = self._via_tunnel()
                    if remote and app.access(remote=True)["watch"] == "off":
                        self._body(MAX_JSON); return self._send(403, {"error": "watching is off"})
                    b = self._json()
                    app.watcher_hello(str(b.get("id") or ""), str(b.get("name") or ""), remote)
                    return self._send(200, {"ok": True})
                if path == "/join/leave":            # sendBeacon from a closing guest page
                    self._body(MAX_JSON)             # read the body before any refusal: an unread body makes the close reset the answer
                    m = re.search(r"(?:^|&)id=([\w\-]+)", query)
                    if not m or not GUEST_ID.fullmatch(m.group(1)):
                        raise ValueError("bad guest id")
                    if not self._code_ok(self._code(query), m.group(1)):
                        return self._send(403, {"error": "code"})
                    return self._send(200, {"ok": app.guest_leave(m.group(1))})
                if path == "/api/ice":               # relay credentials for one admitted internet guest (never the Cloudflare key itself)
                    self._body(MAX_JSON)
                    m = re.search(r"(?:^|&)id=([\w\-]+)", query)
                    if not m or not GUEST_ID.fullmatch(m.group(1)):
                        raise ValueError("bad guest id")
                    if not self._code_ok(self._code(query), m.group(1)):
                        return self._send(403, {"error": "code"})
                    if not app.guest_ok(m.group(1)) or not app.guest_admitted(m.group(1), self._ip()):
                        return self._send(403, {"error": "not in the show"})
                    return self._send(200, app.guest_ice(m.group(1), self._ip()) or {"iceServers": []})
                if path == "/join/whip":             # a guest's camera offer, passed on to MediaMTX (no second certificate there)
                    offer = self._body(MAX_SDP)      # read first, so a refusal below is not cut off by the unread body
                    m = re.search(r"(?:^|&)id=([\w\-]+)", query)
                    if not m or not GUEST_ID.fullmatch(m.group(1)):
                        raise ValueError("bad guest id")
                    if not self._code_ok(self._code(query), m.group(1)):
                        return self._send(403, {"error": "code"})
                    if not app.guest_ok(m.group(1)):
                        return self._send(403, {"error": "not in the show"})
                    self._kick_old_publisher(m.group(1))
                    base = urllib.parse.urlsplit(getattr(app, "whip_base", None) or "http://127.0.0.1:8889")
                    try:
                        c = http.client.HTTPConnection(base.hostname, base.port or 80, timeout=10)
                        c.request("POST", f"/{m.group(1)}/whip", offer, {"Content-Type": "application/sdp"})
                        r = c.getresponse(); answer = r.read(); c.close()
                    except OSError:
                        return self._send(502, {"error": "camera relay (MediaMTX) is not running"})
                    return self._send(r.status, answer, r.getheader("Content-Type") or "application/sdp")
                if path == "/api/phone/track":                    # 0.22+: the phone's tracker, 5-10 a second: {"id", "track": [{"id", "x", "conf"}]}
                    r = self._json()
                    if not r.get("id"):
                        raise ValueError("id required")
                    return self._send(200, {"ok": True, "n": app.track(str(r["id"]), r.get("track"))})
                if path == "/api/phone/snapshot":
                    m = re.search(r"(?:^|&)id=([\w.\-]+)", query)
                    if not m:
                        raise ValueError("id required")
                    data = self._body(MAX_JPEG)
                    if self._tls() and not GUEST_ID.fullmatch(m.group(1)):
                        return self._send(403, {"error": "guests only"})
                    if (self._tls() or GUEST_ID.fullmatch(m.group(1))) and not self._code_ok(self._code(query), m.group(1)):
                        return self._send(403, {"error": "code"})
                    if not data.startswith(b"\xff\xd8"):
                        raise ValueError("not a jpeg")
                    app.registry.set_snapshot(m.group(1), data)
                    return self._send(200, {"ok": True})
                if path == "/api/client_log":          # a guest page's error (a phone has no console to read): into the show log, a few per phone
                    b = self._json(); ip = self._ip()
                    if limited("clog", ip, 30) or limited("clog", "*", 300):
                        return self._send(429, {"error": "slow down"}, extra={"Retry-After": "60"})
                    app.client_log(b, ip)
                    return self._send(200, {"ok": True})
                body = self._json()
                if path == "/api/pick":
                    app.pick(str(body["angle"]))
                elif path == "/api/back":
                    app.back()
                elif path == "/api/hold":
                    app.hold(str(body["angle"]))
                elif path == "/api/release":
                    app.release(bool(body.get("keep")), angle=(str(body["angle"]) if body.get("angle") else None))
                elif path == "/api/zoom":
                    app.zoom(float(body["x"]), float(body["y"]))
                elif path == "/api/zoom/move":
                    app.zoom_move(float(body["x"]), float(body["y"]))
                elif path == "/api/zoom/off":
                    app.zoom_off()
                elif path == "/api/pin/set":
                    try:
                        app.pin_set(body.get("pin"), body.get("old"))
                    except PermissionError:
                        return self._send(403, {"error": "pin_wrong"})
                    return self._send(200, {"ok": True, "state": app.state()}, extra={"Set-Cookie": self._pin_cookie(app.pin_token())})
                elif path == "/api/pin/login":
                    if app.pin_locked():
                        return self._send(429, {"error": "pin_locked"})
                    if not app.pin_ok(body.get("pin")):
                        return self._send(403, {"error": "pin_wrong"})
                    return self._send(200, {"ok": True}, extra={"Set-Cookie": self._pin_cookie(app.pin_token())})
                elif path == "/api/pin/lock":
                    return self._send(200, {"ok": True}, extra={"Set-Cookie": self._pin_cookie("", 0)})
                elif path == "/api/collect":
                    ids = body.get("ids")
                    if ids is not None and (not isinstance(ids, list) or len(ids) > 200 or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
                        raise ValueError("bad ids")
                    return self._send(200, {"ok": True, "result": app.collect(str(body["id"]), ids), "state": app.state()})
                elif path == "/api/send/start":
                    if body.get("delete_after") is True and self._pin_denied(body):
                        return
                    app.send_show(str(body.get("show") or ""), body.get("delete_after") is True)
                elif path == "/api/send/cancel":
                    app.stop_send()
                elif path == "/api/needs/snooze":
                    app.snooze_need(str(body["id"]), str(body["kind"]))
                elif path == "/api/stop_collect":
                    app.stop_collect()
                elif path == "/api/copy/pause":                        # Pause / Resume all copying (it runs by itself otherwise)
                    app.pause_copy(body.get("on") is True)
                elif path == "/api/copy/speedtest":                    # the Test copy speed button: runs by itself, the answer rides the activity line
                    try:
                        app.copy_speed_test()
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                elif path == "/api/copy/retry":                        # Retry now: files waiting out a back-off are tried at the next look (2026-12-12)
                    app.retry_copy_now()
                elif path == "/api/angle/stop_sharing":                # Stop sharing: a shared screen leaves the show and its page ends the capture
                    try:
                        app.stop_sharing(str(body.get("id", "")))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                elif path == "/api/places/check":                      # Check the 2TB: ask its helper now which files it holds (2026-12-11)
                    return self._send(200, app.check_places())
                elif path == "/api/sync":                              # Start syncing (all) / Prioritize (first = a set id): copying waits for it
                    app.sync(all=body.get("all") is True, first=body.get("first"))
                elif path == "/api/band/delete":                       # Delete band in the Files pickers: no PIN, it can be typed again
                    return self._send(200, dict(app.delete_band(body.get("band")), state=app.state()))
                elif path == "/api/auto_copy":                         # the Auto copy switch: on = sets copy by themselves
                    app.set_auto_copy(body.get("on"))
                elif path == "/api/short_show":                        # how short is an accident (seconds, 0 = off): such a show is deleted after Stop
                    app.set_short_show(body.get("seconds"))
                elif path == "/api/mac":
                    app.set_mac(str(body.get("url", "")), str(body.get("key", "")))
                elif path == "/api/mac/hello":                         # the Mac app says where it is, so the Pi can always find it
                    try:
                        port = int(body.get("port") or 9300)
                    except (TypeError, ValueError):
                        port = 9300
                    ips = body.get("ips") if isinstance(body.get("ips"), list) else []
                    peer = "" if self._via_tunnel() else self.client_address[0]
                    return self._send(200, app.mac_hello(str(body.get("key", "")), ips, port, peer))
                elif path == "/api/target":
                    app.use_target(str(body.get("id", "")))
                elif path == "/api/drive/approve":                       # Use as is: a lent drive may be written
                    if self._pin_denied(body):
                        return
                    app.drive_approve(str(body["uuid"]))
                elif path == "/api/drive/ignore":
                    app.drive_ignore(str(body["uuid"]))
                elif path == "/api/drive/preview":                       # what a reformat would erase (names only) + the phrase to type
                    return self._send(200, dict(app.drive_preview(str(body["uuid"])), ok=True))
                elif path == "/api/drive/format":                        # erases a drive: the PIN, the typed phrase and the owner's tick
                    if self._pin_denied(body):
                        return
                    r = app.drive_format(str(body["uuid"]), body.get("confirm"), body.get("label"), body.get("owner_ok") is True)
                    return self._send(200, {"ok": True, "result": r, "state": app.state()})
                elif path == "/api/collect/cancel":
                    app.collector.cancel(str(body["id"]))
                elif path == "/api/delete":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                        raise ValueError("bad ids")
                    if self._pin_denied(body):
                        return
                    n = app.delete_files(str(body["id"]), ids, body.get("force") is True)
                    return self._send(200, {"ok": True, "queued": n, "state": app.state()})
                elif path == "/api/set/preview":                       # what Delete set would remove (read only, no PIN)
                    return self._send(200, {"ok": True, "preview": app.delete_preview(str(body.get("show", "")))})
                elif path == "/api/set/delete":
                    if self._pin_denied(body):
                        return
                    r = app.delete_set(str(body.get("show", "")))
                    return self._send(200, {"ok": True, "result": r, "state": app.state()})
                elif path == "/api/set/undo":                          # puts the Pi's files back while they are in the trash: never destructive
                    why = app.undo_delete_set(str(body.get("show", "")))
                    if why:
                        return self._send(409, {"error": why})
                elif path == "/api/purge":
                    if self._pin_denied(body):
                        return
                    app.purge_recordings()
                elif path == "/api/keep":
                    if not body["on"]:
                        if self._pin_denied(body):
                            return
                    app.set_keep_recordings(bool(body["on"]))
                elif path == "/api/backdrop_set":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or len(ids) > 200:
                        raise ValueError("bad ids")
                    app.set_backdrop_set(ids)
                elif path == "/api/greenscreen_set":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or len(ids) > 200:
                        raise ValueError("bad ids")
                    app.set_greenscreen_set(ids)
                elif path == "/api/backdrop_add":
                    if self._ip() not in ("127.0.0.1", "::1"):
                        raise ValueError("a video can only be added from the Mac this runs on")      # the path is read on THIS machine: not for a phone or a Pi page
                    app.add_backdrop(str(body.get("path") or ""))
                elif path == "/api/backdrop_undo":
                    if self._ip() not in ("127.0.0.1", "::1"):
                        raise ValueError("backdrop files can only be changed from the Mac app window")
                    app.undo_backdrop()
                elif path in ("/api/backdrop_rename", "/api/backdrop_remove", "/api/backdrop_share", "/api/backdrop_bounce"):
                    if self._ip() not in ("127.0.0.1", "::1"):
                        raise ValueError("backdrop files can only be changed from the Mac app window")
                    bid = str(body.get("id") or "")
                    if path == "/api/backdrop_rename":
                        app.rename_backdrop(bid, str(body.get("name") or ""))
                    elif path == "/api/backdrop_remove":
                        app.remove_backdrop(bid)
                    elif path == "/api/backdrop_share":
                        app.share_backdrop(bid, bool(body.get("shared")))
                    else:
                        app.set_backdrop_bounce(bid, bool(body.get("on")))
                elif path == "/api/test_tvs":
                    app.set_test_tvs(bool(body["on"]))
                elif path == "/api/guests_open":
                    app.set_film_access(bool(body["on"]), no_code=bool(body.get("no_code")))
                elif path == "/api/view_access":
                    app.set_view_access(str(body.get("value")), str(body.get("code") or ""))
                elif path == "/api/watch_access":
                    app.set_watch_access(str(body.get("value")))
                elif path == "/api/internet":
                    mode = str(body.get("mode"))                       # an unknown step: set_internet refuses it (400)
                    if mode != "off" and self._pin_denied(body):       # opening the door (any step) asks for the PIN; closing never does
                        return
                    app.set_internet(mode)
                elif path == "/api/public":
                    if body["on"] and self._pin_denied(body):          # opening the door to the internet asks for the PIN; closing it never does
                        return
                    app.set_public(bool(body["on"]))
                elif path == "/api/film_code":
                    if app.public_open() and body["on"] and self._pin_denied(body):   # changing the code while the door is open is the same decision
                        return
                    app.set_film_code(bool(body["on"]), str(body.get("value") or ""))
                elif path == "/api/quiet_mute":
                    app.set_quiet_mute(bool(body.get("on")))
                elif path == "/api/audio_delay":
                    app.set_audio_delay(body.get("ms"))
                elif path == "/api/audio_map":                         # an edit of the shared list {map, rev}: its own answer (409 = changed meanwhile)
                    code, out = app.save_audio_map(body)
                    return self._send(code, out)
                elif path == "/api/threshold":
                    app.set_threshold(body.get("value"))
                elif path == "/api/hdmi_mode":
                    app.set_hdmi_mode(str(body.get("mode")))
                elif path == "/api/stream_out":                       # a Stream out row: URL, new key, Go live (keys never come back)
                    app.set_stream_out(body)
                elif path == "/api/hdmi_force":
                    app.set_hdmi_force(bool(body["on"]))
                elif path == "/api/auto_backdrop":
                    app.set_auto_backdrop(bool(body["on"]))
                elif path == "/api/logo_on":
                    app.set_logo_on(bool(body["on"]))
                elif path == "/api/fade":
                    app.set_fade(bool(body.get("on")))
                elif path == "/api/greenscreen":
                    app.set_greenscreen(body)
                elif path == "/api/filter":
                    app.set_filter(body.get("id") or None)
                elif path == "/api/filter/set":
                    app.set_filter_params(body)
                elif path == "/api/filter/every":
                    app.set_pulse_every(body.get("every"))
                elif path == "/api/interval":
                    app.set_interval(float(body["seconds"]))
                elif path == "/api/show":
                    ip = self._ip()
                    app.start_show("the Pi itself" if ip in ("127.0.0.1", "::1") else ip) if body.get("on") else app.stop_show()
                elif path == "/api/mode":
                    app.set_mode(str(body.get("mode", "")))
                elif path == "/api/control":
                    app.set_control(str(body["mode"]))
                elif path == "/api/output":
                    app.set_output(str(body["mode"]))
                elif path == "/api/band":
                    app.set_band(body.get("band") or None)
                elif path == "/api/next":                              # 2026-11-25: who plays the next set (and the one recording), where
                    band, where = body.get("band"), body.get("where")
                    if (band is not None and not isinstance(band, str)) or (where is not None and not isinstance(where, str)):
                        raise ValueError("bad name")
                    app.set_next(band=band, where=where)
                elif path == "/api/sets/name":                         # give recent sets a band and/or where, several at once
                    ids, band, where = body.get("ids"), body.get("band"), body.get("where")
                    if not isinstance(ids, list) or not ids or len(ids) > 64 or not all(isinstance(i, str) for i in ids):
                        raise ValueError("bad ids")
                    if (band is not None and not isinstance(band, str)) or (where is not None and not isinstance(where, str)):
                        raise ValueError("bad name")
                    app.name_sets(ids, band=band, where=where)
                elif path == "/api/order":
                    ids = body.get("ids")
                    if not isinstance(ids, list) or len(ids) > 64:
                        raise ValueError("bad ids")
                    app.set_order(ids)
                elif path == "/api/angle":
                    if body.get("forget"):
                        if not app.forget_angle(str(body["id"])):        # only a phone that is gone; an online one stays
                            raise ValueError("that phone is connected (or is a guest or the USB camera)")
                    else:
                        app.set_angle(str(body["id"]), {k: v for k, v in body.items() if k != "id"})
                elif path == "/api/people":                           # tap a person on an angle's picture and say which of its instruments they play
                    if body.get("remove"):
                        return self._send(200, dict(app.untag_person(str(body["id"]), str(body["remove"])), state=app.state()))
                    r = app.tag_person(str(body["id"]), body.get("x"), body.get("y"), body.get("channel"), body.get("person"))
                    return self._send(200, dict(r, state=app.state()))
                elif path == "/api/cmd":
                    app.command(str(body["id"]), {k: v for k, v in body.items() if k != "id"})
                else:
                    return self._send(404, {"error": "not found"})
                return self._send(200, {"ok": True, "state": app.state()})
            except (ValueError, KeyError, TypeError) as e:
                return self._send(400, {"error": str(e) or "bad request"})

    return Handler


class _TLSServer(ThreadingHTTPServer):
    """https for /join. The handshake happens in the request's own thread, so a slow or wary phone holds up nobody."""
    daemon_threads = True

    def finish_request(self, request, client_address):
        request.settimeout(15)
        try:
            request = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return                                  # "not safe" pages: the browser hangs up before the guest taps through
        request.settimeout(None)
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        pass


def serve_tls(app, port: int, certfile: str, keyfile: str, host: str = "0.0.0.0", real=None) -> ThreadingHTTPServer:
    srv = _TLSServer((host, port), make_handler(app))
    srv.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv.ctx.load_cert_chain(certfile, keyfile)
    if real is not None and real.enabled:           # a browser asking for the real name gets the real certificate; everyone else the self-signed one
        srv.ctx.sni_callback = real.sni_callback
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def serve_tls_fallback(app, port: int, fallback: int, certfile: str, keyfile: str, host: str = "0.0.0.0", real=None):
    """serve_tls on `port`; when that port is taken or refused, on `fallback` instead (app.tls_note says so for the health line). Returns (server, port used)."""
    try:
        srv, used = serve_tls(app, port, certfile, keyfile, host=host, real=real), port
        app.tls_note = ""
    except OSError as e:
        if not fallback or fallback == port:
            raise
        srv, used = serve_tls(app, fallback, certfile, keyfile, host=host, real=real), fallback
        app.tls_note = f"the guest page is on port {fallback} because port {port} is not available ({e.strerror or e})"
        print(app.tls_note, flush=True)
    return srv, used


class _QuietServer(ThreadingHTTPServer):
    """A phone walking off the Wi-Fi mid-request is normal life: no traceback for it."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


def serve(app, port: int = 9200, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    srv = _QuietServer((host, port), make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
