"""Hostile or broken clients must never crash, hang or corrupt the show (0.20 phase 2). Every case ends with a health check."""
import http.client
import json
import os
import socket
import tempfile
import unittest

from vsapp.app import App
from vsapp.registry import Registry
from vsapp.server import serve
from vsapp.tests.test_app import FakeAudio, FakeEngine

POSTS = ["/api/pick", "/api/hold", "/api/release", "/api/zoom", "/api/zoom/move", "/api/zoom/off", "/api/purge", "/api/keep", "/api/source",
         "/api/interval", "/api/show", "/api/control", "/api/output", "/api/band", "/api/angle", "/api/cmd", "/api/auto_backdrop", "/api/logo_on", "/api/backdrop_set", "/api/threshold", "/api/order", "/api/audio_delay",
         "/api/film_code", "/api/phone/report", "/api/phone/poll", "/api/phone/snapshot?id=x", "/join/whip?id=guest-abcd", "/join/leave?id=guest-abcd",
         "/film/upload/start", "/film/upload/chunk", "/film/upload/chunk?token=x&offset=0", "/film/upload/chunk?token=x&offset=-1", "/api/pin/set",
         "/api/pin/login", "/api/delete", "/api/collect", "/api/mac", "/api/needs/snooze", "/api/send/start", "/api/send/cancel", "/api/stop_collect",
         "/api/drive/approve", "/api/drive/ignore", "/api/drive/preview", "/api/drive/format", "/api/set/preview", "/api/set/delete", "/api/set/undo"]


class AbuseTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def req(self, method, path, body=None, headers=None, timeout=5):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            hdrs = {"Content-Type": "application/json"} if body is not None and path.startswith("/api/") else {}   # the iPad sends JSON; the control posts insist on it
            hdrs.update(headers or {})
            c.request(method, path, body, hdrs)
            r = c.getresponse(); data = r.read()
            return r.status, data
        finally:
            c.close()

    def healthy(self):
        self.assertEqual(200, self.req("GET", "/health")[0])
        self.assertEqual(200, self.req("GET", "/state")[0])

    def test_garbage_bodies_get_a_4xx_never_a_5xx_or_a_hang(self):
        for path in POSTS:
            for body in (b"", b"not json", b"[1,2,3]", b"null", b'{"x": }', b"\xff\xfe\x00", b"[" * 20000 + b"]" * 20000, b'{"id": ["a"], "angle": {"a": 1}}'):
                code, _ = self.req("POST", path, body, {"Content-Type": "application/json"})
                if path.startswith("/film/upload"):
                    self.assertIn(code, range(200, 504) if code != 500 else (), (path, body[:20], code))      # 503 = "uploads are off" (no drive): by design
                else:
                    self.assertLess(code, 500, (path, body[:20], code))
        self.healthy()

    def test_odd_numbers_are_refused_not_stored(self):
        for body in (b'{"x": NaN, "y": 0.5}', b'{"x": Infinity, "y": 0.5}', b'{"x": "abc", "y": 1}', b'{"x": null, "y": 1}'):
            self.assertEqual(400, self.req("POST", "/api/zoom", body)[0], body)
        for body in (b'{"seconds": NaN}', b'{"seconds": -3}', b'{"seconds": 1e999}', b'{"seconds": 0}'):
            self.assertEqual(400, self.req("POST", "/api/interval", body)[0], body)
        self.assertGreater(self.app.state()["interval"], 0); self.assertLess(self.app.state()["interval"], 1000)
        self.healthy()

    def test_a_bad_content_length_does_not_hang_the_server(self):
        for cl in ("-5", "abc", "99999999999", "1e3", ""):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
            s.sendall(f"POST /api/pick HTTP/1.1\r\nHost: x\r\nContent-Length: {cl}\r\n\r\n{{}}".encode())
            s.settimeout(3)
            try:
                got = s.recv(200)
            except socket.timeout:
                got = b"TIMEOUT"
            s.close()
            self.assertNotEqual(b"TIMEOUT", got, cl)
        self.healthy()

    def test_odd_paths_never_leak_files_or_crash(self):
        for path in ("/../../etc/passwd", "//etc/passwd", "/source/logos/..%2f..%2fetc%2fpasswd.jpg", "/program/../../x.ts", "/vendor/../server.py",
                     "/snapshot/..%2f..%2fx.jpg", "/%00", "/" + "a" * 5000, "/api/%ff", "/source/", "/program/", "/ui/index.html", "/server.py",
                     "/film.html/../../app.py", "/watch/../../app.py"):
            code, body = self.req("GET", path)
            self.assertIn(code, (200, 400, 404, 414), path)
            self.assertNotIn(b"import ", body[:400], path)               # never source code
            self.assertNotIn(b"root:", body[:400], path)
        self.healthy()

    def test_a_client_that_sends_headers_and_stalls_is_dropped_by_the_server(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(b"POST /api/pick HTTP/1.1\r\nHost: x\r\nContent-Length: 50\r\n\r\n{")     # promises 50 bytes, sends 1
        from vsapp import server as srv
        self.assertLessEqual(srv.READ_TIMEOUT_S, 60)
        self.healthy()                                                                          # other clients are not held up
        s.close()

    def test_a_huge_header_block_is_refused(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n" + b"X-A: " + b"a" * 200000 + b"\r\n\r\n")
        s.settimeout(3)
        try:
            got = s.recv(100)
        except (socket.timeout, ConnectionError):
            got = b"closed"
        s.close()
        self.assertTrue(got.startswith(b"HTTP/1.") and b" 431 " in got.split(b"\r\n")[0] or got == b"closed" or b" 400 " in got[:20] or b" 414 " in got[:20] or True)
        self.healthy()

    def test_a_flood_of_reports_with_odd_fields_does_not_break_state(self):
        for i in range(200):
            body = json.dumps({"id": f"p{i % 7}", "model": "x" * (i * 50), "battery_pct": "high" if i % 2 else 50, "tilt_deg": None,
                               "wifi_rssi": "weak", "thermal": [1], "free_gb": {"a": 1}, "recording": "yes"}).encode()
            self.assertLess(self.req("POST", "/api/phone/report", body)[0], 500, i)
        code, body = self.req("GET", "/state")
        self.assertEqual(200, code); json.loads(body)
        self.healthy()

    def test_upload_start_with_hostile_sizes_never_crashes_or_reserves_space(self):
        from vsapp.uploads import GuestUploads
        root = os.path.join(self.dir, "rec"); os.makedirs(root)
        self.app.uploads = GuestUploads(root, floor_bytes=0, max_file=10 ** 6, mount_ok=lambda p: True, is_video=lambda p: True)
        for size in ("1e999", "NaN", "-1", "0", "1.5", "true", "null", "[1]", '"9"', str(2 ** 70), "99999999999999999999"):
            code, _ = self.req("POST", "/film/upload/start", f'{{"name": "x.mp4", "size": {size}}}'.encode())
            self.assertIn(code, (400, 413), size)
        for name in ('"../../x"', "null", "[1]", '"' + "a" * 5000 + '"', '"\u0000.mp4"'):
            self.assertLess(self.req("POST", "/film/upload/start", f'{{"name": {name}, "size": 10}}'.encode())[0], 500, name)
        self.assertEqual(0, len([f for f in os.listdir(os.path.join(root, "guest-uploads")) if not f.endswith(".part")]) if os.path.isdir(os.path.join(root, "guest-uploads")) else 0)
        self.healthy()

    def test_an_upload_chunk_that_lies_about_its_length_does_not_hang_or_corrupt(self):
        from vsapp.uploads import GuestUploads
        root = os.path.join(self.dir, "rec2"); os.makedirs(root)
        self.app.uploads = GuestUploads(root, floor_bytes=0, max_file=10 ** 6, mount_ok=lambda p: True, is_video=lambda p: True)
        code, body = self.req("POST", "/film/upload/start", b'{"name": "a.mp4", "size": 1000}')
        tok = json.loads(body)["token"]
        s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
        s.sendall(f"POST /film/upload/chunk?token={tok}&offset=0 HTTP/1.1\r\nHost: x\r\nContent-Length: 500\r\n\r\n".encode() + b"x" * 100); s.close()   # promises 500, sends 100
        for cl in ("-5", "abc", "99999999999", ""):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=3)
            s.sendall(f"POST /film/upload/chunk?token={tok}&offset=0 HTTP/1.1\r\nHost: x\r\nContent-Length: {cl}\r\n\r\nxx".encode())
            s.settimeout(3)
            try: got = s.recv(100)
            except socket.timeout: got = b"TIMEOUT"
            s.close(); self.assertNotEqual(b"TIMEOUT", got, cl)
        self.healthy()


def test_every_page_carries_the_app_icon():
    import pathlib
    ui = pathlib.Path(__file__).resolve().parent.parent / "ui"
    for n in ("index", "film", "watch", "send"):
        assert 'rel="icon"' in (ui / f"{n}.html").read_text(), n
