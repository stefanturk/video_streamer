"""MediaMTX's config: only this machine may publish or use the API (tested against the real binary on the Mac), and the relay
servers are filled in at start without ever failing it."""
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
MTX = os.path.join(ROOT, "tools", "mediamtx")
BIN = os.path.join(MTX, "bin-mac", "mediamtx")


def load_render():
    spec = importlib.util.spec_from_file_location("render_conf", os.path.join(MTX, "render_conf.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("192.0.2.1", 9)); ip = s.getsockname()[0]; s.close()
        return None if ip.startswith("127.") else ip
    except OSError:
        return None


class RenderTests(unittest.TestCase):
    BASE = "a: 1\nwebrtcICEServers2: []\nauthInternalUsers:\n- user: any\n"
    S = [{"url": "turn:turn.cloudflare.com:3478?transport=udp", "username": "u", "password": 'p"w'}]

    def test_servers_replace_the_empty_list_and_nothing_else(self):
        out = load_render().render(self.BASE, self.S)
        self.assertIn('- url: "turn:turn.cloudflare.com:3478?transport=udp"', out)
        self.assertIn('password: "p\\"w"', out)
        self.assertTrue(out.startswith("a: 1\nwebrtcICEServers2:\n- url")); self.assertTrue(out.endswith("authInternalUsers:\n- user: any\n"))

    LIST = "x: 1\nwebrtcIPsFromInterfacesList: [eth0, wlan0]\ny: 2\n"

    def test_with_a_cable_up_the_picture_goes_over_the_cable_only(self):
        # 2026-12-03: a viewer whose browser has a second address on the Wi-Fi network was routed over the Pi's own Wi-Fi radio, which
        # could not carry ~10 Mbps per viewer ("reader is too slow, discarding 80 frames" every second, choppy picture and sound)
        r = load_render()
        self.assertEqual("x: 1\nwebrtcIPsFromInterfacesList: [eth0]\ny: 2\n", r.prefer_cable(self.LIST, True))

    def test_without_a_cable_the_wifi_stays_offered(self):
        r = load_render()                                                   # a Pi on Wi-Fi alone has no other way to be reached
        self.assertEqual(self.LIST, r.prefer_cable(self.LIST, False))
        self.assertEqual("nothing here\n", r.prefer_cable("nothing here\n", True))

    def test_the_cable_check_never_raises(self):
        r = load_render()
        self.assertIn(r.cable_up("no-such-interface"), (False,))

    def test_no_servers_leaves_the_file_alone(self):
        self.assertEqual(self.BASE, load_render().render(self.BASE, []))

    def test_main_never_fails_and_writes_the_file_private(self):
        r = load_render()
        for name in ("load_credentials", "TurnClient"):                     # r.turn is the shared vsapp.turn module: put it back afterwards
            self.addCleanup(setattr, r.turn, name, getattr(r.turn, name))
        with tempfile.TemporaryDirectory() as d:
            base, out = os.path.join(d, "b.yml"), os.path.join(d, "o.yml")
            open(base, "w").write(self.BASE)
            r.turn.load_credentials = lambda path=None: ("k", "t")
            class Boom:
                def __init__(self, *a): pass
                def mint(self, ttl): raise r.turn.TurnError("down")
            r.turn.TurnClient = Boom
            self.assertEqual(0, r.main(["x", base, out]))
            self.assertEqual(self.BASE, open(out).read())
            self.assertEqual(0o600, os.stat(out).st_mode & 0o777)
            class Fine:
                def __init__(self, *a): pass
                def mint(self, ttl): return {"iceServers": [{"urls": ["turn:t:1"], "username": "u", "credential": "c"}]}
            r.turn.TurnClient = Fine
            r.main(["x", base, out]); self.assertIn('username: "u"', open(out).read())

    def test_both_repo_configs_have_the_publish_rule_and_an_empty_relay_list(self):
        for f in ("mediamtx.yml", "mediamtx-mac.yml"):
            t = open(os.path.join(MTX, f)).read()
            self.assertIn("webrtcICEServers2: []", t)
            self.assertRegex(t, r"ips: \['127\.0\.0\.1', '::1'\]\n  permissions:\n  - action: publish\n  - action: api")
            self.assertRegex(t, r"ips: \[\]\n  permissions:\n  - action: read\n")
            self.assertNotRegex(t, r"ips: \[\]\n  permissions:\n(  - action: \w+\n)*  - action: publish")


@unittest.skipUnless(os.path.isfile(BIN) and sys.platform == "darwin" and lan_ip(), "needs the Mac's MediaMTX binary and a network address")
class RealBinaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        t = open(os.path.join(MTX, "mediamtx-mac.yml")).read()
        for a, b in (("apiAddress: 127.0.0.1:9997", "apiAddress: 127.0.0.1:19997"), ("rtspAddress: 127.0.0.1:8554", "rtspAddress: 127.0.0.1:18554"),
                     ("webrtcAddress: :8889", "webrtcAddress: :18889"), ("webrtcLocalUDPAddress: :8189", "webrtcLocalUDPAddress: :18189"),
                     ("127.0.0.1:8891", "127.0.0.1:18891")):
            assert a in t, a
            t = t.replace(a, b)
        cls.conf = os.path.join(cls.dir, "m.yml"); open(cls.conf, "w").write(t)
        cls.p = subprocess.Popen([BIN, cls.conf], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                socket.create_connection(("127.0.0.1", 18889), 0.3).close(); break
            except OSError:
                time.sleep(0.2)
        cls.lan = lan_ip()

    @classmethod
    def tearDownClass(cls):
        cls.p.terminate(); cls.p.wait(5); shutil.rmtree(cls.dir, ignore_errors=True)

    def post(self, host, path):
        req = urllib.request.Request(f"http://{host}:18889{path}", data=b"v=0\r\n", method="POST", headers={"Content-Type": "application/sdp"})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    def test_only_this_machine_may_publish(self):
        self.assertEqual(401, self.post(self.lan, "/guest-test/whip"))          # a phone on the Wi-Fi going straight at MediaMTX
        self.assertNotEqual(401, self.post("127.0.0.1", "/guest-test/whip"))    # vsapp's own proxy (the SDP is junk: 400, not 401)

    def test_anyone_may_still_watch(self):
        self.assertNotEqual(401, self.post(self.lan, "/program/whep"))


if __name__ == "__main__":
    unittest.main()
