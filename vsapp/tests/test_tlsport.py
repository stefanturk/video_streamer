"""The guests' https page asks for port 443 (no port in the link); if that is taken it uses the fallback port and the health line says so."""
import json
import os
import socket
import tempfile
import unittest
import urllib.request

from vsapp.app import App
from vsapp.net import ensure_cert, join_urls
from vsapp.registry import Registry
from vsapp.server import serve, serve_tls_fallback
from vsapp.tests.test_app import FakeAudio, FakeEngine


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class FallbackTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cert, self.key = ensure_cert(self.dir, ["127.0.0.1"])
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.opened = []

    def bind(self, want, fallback):
        srv, port = serve_tls_fallback(self.app, want, fallback, self.cert, self.key, host="127.0.0.1")
        self.addCleanup(srv.shutdown); self.addCleanup(srv.server_close)
        return port

    def test_the_wanted_port_is_used_when_free(self):
        want, fb = free_port(), free_port()
        self.assertEqual(want, self.bind(want, fb))
        self.assertEqual("", self.app.tls_note)

    def test_a_busy_port_falls_back_and_the_note_says_so(self):
        busy = socket.socket(); busy.bind(("127.0.0.1", 0)); busy.listen(1); self.addCleanup(busy.close)
        want, fb = busy.getsockname()[1], free_port()
        self.assertEqual(fb, self.bind(want, fb))
        self.assertIn(str(fb), self.app.tls_note); self.assertIn(str(want), self.app.tls_note)

    def test_the_note_is_a_health_warning_and_gone_when_not_needed(self):
        self.app.tls_note = "the guest page is on port 9443 because 443 is busy"
        self.assertIn(self.app.tls_note, self.app.rig_health()["warn"])
        self.app.tls_note = ""
        self.assertNotIn("the guest page is on port 9443 because 443 is busy", self.app.rig_health()["warn"])

    def test_both_busy_raises_so_the_show_runs_without_the_guest_page(self):
        a, b = socket.socket(), socket.socket()
        for s in (a, b): s.bind(("127.0.0.1", 0)); s.listen(1); self.addCleanup(s.close)
        with self.assertRaises(OSError):
            serve_tls_fallback(self.app, a.getsockname()[1], b.getsockname()[1], self.cert, self.key, host="127.0.0.1")


class LinksTests(unittest.TestCase):
    def test_443_shows_no_port_and_any_other_port_is_shown(self):
        self.assertEqual(["https://10.0.0.5/film"], join_urls(443, ["10.0.0.5"]))
        self.assertEqual(["https://10.0.0.5:9443/film"], join_urls(9443, ["10.0.0.5"]))

    def _addr(self, port):
        import vsapp.net as net
        d = tempfile.mkdtemp()
        app = App(os.path.join(d, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=d)
        app.tls_port = port; app.public_port = 80
        srv = serve(app, port=0, host="127.0.0.1"); self.addCleanup(srv.shutdown)
        old = net.networks, net.local_ips
        net.networks = lambda: [{"iface": "en0", "ip": "10.0.0.5", "name": "n"}]
        net.local_ips = lambda: ["10.0.0.5"]
        self.addCleanup(lambda: (setattr(net, "networks", old[0]), setattr(net, "local_ips", old[1])))
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/addresses?room=1", timeout=5) as r:
            return json.loads(r.read())

    def test_the_address_list_drops_443_and_keeps_other_ports(self):
        a = self._addr(443)
        self.assertEqual(["https://10.0.0.5/film"], a["join"]); self.assertEqual("https://10.0.0.5/film", a["networks"][0]["join"])
        b = self._addr(9443)
        self.assertEqual(["https://10.0.0.5:9443/film"], b["join"]); self.assertEqual("https://10.0.0.5:9443/film", b["networks"][0]["join"])


if __name__ == "__main__":
    unittest.main()
