import hashlib
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import mac_helper as mh

from vsapp.collect import Collector
from vsapp.maclink import MacLink
from vsapp.registry import Registry
import http.client

DATA = bytes(range(256)) * 2000


class MacLinkTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.h = mh.Helper(os.path.join(self.root, "d"), os.path.join(self.root, "s"), floor_gb=0)
        self.srv = mh.serve(self.h, 0, "127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]
        self.reg = Registry()
        self.link = None
        self.c = Collector(self.reg, time.time, lambda *a, **k: None, lambda: self.link, os.path.join(self.root, "copied.json"))
        self.link = MacLink(f"http://127.0.0.1:{self.port}", self.h.key, self.c, time.time)
        self.reg.report({"id": "a", "model": "Pixel", "streaming": False, "files": [{"id": 3, "name": "VS_3.mp4", "size": len(DATA), "t": 1}]})

    def phone_put(self, url, data, sha):
        u = url.split(f":{self.port}", 1)[1]
        c = http.client.HTTPConnection("127.0.0.1", self.port); c.request("PUT", u + "?offset=0", data, {"X-Sha256": sha}); r = c.getresponse(); r.read(); return r.status

    def test_not_ready_until_the_first_answer_and_after_it_goes_quiet(self):
        self.assertFalse(self.link.ready())
        self.assertTrue(self.link.poll_once()); self.assertTrue(self.link.ready()); self.assertGreater(self.link.public()["free_gb"], 0)
        self.link.now = lambda: time.time() + 60
        self.assertFalse(self.link.ready())

    def test_a_wrong_key_or_dead_helper_is_just_not_ready(self):
        bad = MacLink(f"http://127.0.0.1:{self.port}", "wrong", self.c, time.time); self.assertFalse(bad.poll_once())
        dead = MacLink("http://127.0.0.1:9", self.h.key, self.c, time.time, timeout=0.5); self.assertFalse(dead.poll_once()); self.assertFalse(dead.ready())

    def test_collect_end_to_end_marks_the_file_copied_and_acks(self):
        self.link.poll_once()
        self.c.request("a")
        e = self.c.state_for("a", False)[0]
        self.assertEqual(200, self.phone_put(e["url"], DATA, hashlib.sha256(DATA).hexdigest()))
        self.assertFalse(self.c.is_verified("a", {"id": 3, "name": "VS_3.mp4", "size": len(DATA)}))     # not until the Pi has asked
        self.link.poll_once()
        self.assertTrue(self.c.is_verified("a", {"id": 3, "name": "VS_3.mp4", "size": len(DATA)}))
        self.assertEqual([], self.link.poll_once() and self.h.status()["verified"])                       # acked: the helper forgot it
        self.assertEqual([], self.c.state_for("a", False))

    def test_the_helper_refusing_for_room_leaves_the_file_waiting(self):
        self.h.floor = 10 ** 15
        self.link.poll_once(); self.c.request("a")
        self.assertEqual([], self.c.state_for("a", False))
        self.h.floor = 0
        self.assertEqual(1, len(self.c.state_for("a", False)))


if __name__ == "__main__":
    unittest.main()
