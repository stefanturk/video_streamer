import hashlib
import ipaddress
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import mac_helper as mh

from vsapp.collect import Collector
from vsapp import maclink as ml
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

    def test_coming_back_after_a_gap_is_counted_so_the_copy_can_start_again_at_once(self):
        """2026-12-12: the Mac changed Wi-Fi mid-copy; a file that failed then waited 1, 2, 4 minutes even after the Mac was back."""
        self.assertEqual(0, self.link.recovered)
        self.assertTrue(self.link.poll_once()); self.assertEqual(0, self.link.recovered)           # the first answer is not a recovery
        self.link.base = "http://127.0.0.1:9"; self.link.timeout = 0.5
        self.assertFalse(self.link.poll_once()); self.assertFalse(self.link.poll_once()); self.assertEqual(0, self.link.recovered)
        self.link.base = f"http://127.0.0.1:{self.port}"
        self.assertTrue(self.link.poll_once()); self.assertEqual(1, self.link.recovered)
        self.assertTrue(self.link.poll_once()); self.assertEqual(1, self.link.recovered)           # staying up is not another one

    # --- 2026-12-12: the name pointed at the Mac's old address after it changed network; keep every address it has told us ---------------
    NETS = [("wlan0", ipaddress.ip_interface("192.168.68.53/22")), ("eth0", ipaddress.ip_interface("192.168.8.161/24"))]

    def test_the_addresses_are_tried_wired_first_then_the_rest_and_the_old_name_last(self):
        order = ml.order_candidates(["192.168.68.51", "192.168.8.130", "10.0.0.9"], self.NETS, "showmac.local")
        self.assertEqual(["192.168.8.130", "192.168.68.51", "10.0.0.9", "showmac.local"], order)
        self.assertEqual(["192.168.68.51", "showmac.local"], ml.order_candidates(["192.168.68.51"], [], "showmac.local"))     # no idea of our own nets: as told
        self.assertEqual(["192.168.8.130"], ml.order_candidates(["192.168.8.130"], self.NETS, "192.168.8.130"))             # never twice

    def test_a_name_that_points_at_a_dead_address_falls_over_to_an_address_the_helper_gave_before(self):
        self.link.poll_once(); self.link.ips = ["127.0.0.1"]                                      # told by the helper on an earlier answer
        self.link.base = f"http://stale-name.invalid:{self.port}"; self.link.timeout = 1.0
        self.assertFalse(self.link.poll_once())
        self.assertTrue(self.link.failover(probe_timeout=1.0))
        self.assertEqual(f"http://127.0.0.1:{self.port}", self.link.base)
        self.assertTrue(self.link.poll_once())

    def test_with_nothing_else_to_try_the_failover_says_no_and_changes_nothing(self):
        lone = MacLink(f"http://stale-name.invalid:{self.port}", self.h.key, self.c, time.time, timeout=0.5)
        self.assertFalse(lone.failover(probe_timeout=0.5)); self.assertEqual(f"http://stale-name.invalid:{self.port}", lone.base)

    def test_the_addresses_the_helper_reports_are_kept_and_a_wired_one_is_preferred_even_when_the_wireless_one_still_answers(self):
        self.link.nets = lambda: self.NETS
        probed = []
        self.link._probe = lambda base, timeout=2.5: probed.append(base) or {"ok": True}
        self.link.base = f"http://192.168.68.51:{self.port}"
        self.link.ips = ["192.168.68.51", "192.168.8.130"]
        self.assertTrue(self.link.prefer_wired())
        self.assertEqual(f"http://192.168.8.130:{self.port}", self.link.base)
        self.assertFalse(self.link.prefer_wired())                                          # already on it: nothing to do
        self.assertEqual([f"http://192.168.8.130:{self.port}"], probed)

    def test_the_time_a_status_takes_is_kept_as_the_links_round_trip(self):
        self.assertIsNone(self.link.rtt_s)
        self.link.poll_once(); self.assertIsNotNone(self.link.rtt_s); self.assertLess(self.link.rtt_s, 2.0)
        self.assertEqual(list(self.link.ips), self.h.status()["ips"])                          # and the list the helper gave

    def test_the_polling_step_moves_to_another_address_on_the_second_miss_by_itself(self):
        self.link.poll_once(); self.link.ips = ["127.0.0.1"]
        self.link.base = f"http://stale-name.invalid:{self.port}"; self.link.timeout = 0.5
        self.link.step(); self.assertEqual(1, self.link.fails)                              # one miss is only a miss
        self.link.step()                                                                    # the second: look at every other address
        self.assertEqual(f"http://127.0.0.1:{self.port}", self.link.base); self.assertEqual(0, self.link.fails)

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

    def test_a_helper_whose_drive_is_away_is_reachable_but_not_ready(self):
        h2 = mh.Helper(os.path.join(self.root, "nodrive", "d"), os.path.join(self.root, "s2"), floor_gb=0, require_mount=True,
                       mount_ok=lambda p: False, label="Pi 2TB drive", kind="pi-drive")
        srv = mh.serve(h2, 0, "127.0.0.1"); self.addCleanup(srv.shutdown)
        link = MacLink(f"http://127.0.0.1:{srv.server_address[1]}", h2.key, self.c, time.time)
        self.assertTrue(link.poll_once()); self.assertFalse(link.ready())
        pub = link.public(); self.assertEqual(("Pi 2TB drive", "pi-drive", False), (pub["label"], pub["kind"], pub["ready"]))

    def test_url_for_swaps_a_loopback_helper_for_the_address_the_phone_used(self):
        self.assertEqual("http://10.1.2.3:%d" % self.port, self.link.url_for("10.1.2.3"))
        far = MacLink("http://192.168.68.5:9300", "k", self.c, time.time)
        self.assertEqual("http://192.168.68.5:9300", far.url_for("10.1.2.3"))       # a real address stays as typed
        self.assertEqual(f"http://127.0.0.1:{self.port}", self.link.url_for(""))

    def test_the_announce_carries_the_phones_hash(self):
        self.link.poll_once(); sha = hashlib.sha256(DATA).hexdigest()
        self.reg.report({"id": "a", "model": "Pixel", "streaming": False, "files": [{"id": 4, "name": "VS_4.mp4", "size": len(DATA), "t": 1, "sha": sha}]})
        self.c.request("a", [4]); e = self.c.state_for("a", False)[0]
        self.assertEqual(422, self.phone_put(e["url"], bytes(reversed(DATA)), hashlib.sha256(bytes(reversed(DATA))).hexdigest()))   # the wrong bytes
        self.assertEqual(200, self.phone_put(e["url"], DATA, sha))


class PhoneAddressTests(unittest.TestCase):
    def test_a_mac_known_by_its_local_name_is_handed_to_phones_as_its_address(self):
        """2026-11-24: the Pi knows the Mac as showmac.local (its address changes); Android phones may not resolve .local names."""
        from unittest import mock
        from vsapp.maclink import MacLink
        link = MacLink("http://showmac.local:9300", "k", None, lambda: 0.0)
        with mock.patch("vsapp.maclink.socket.gethostbyname", return_value="192.168.68.70"):
            self.assertEqual("http://192.168.68.70:9300", link.url_for("192.168.68.53"))
        with mock.patch("vsapp.maclink.socket.gethostbyname", side_effect=OSError):
            self.assertEqual("http://showmac.local:9300", link.url_for("192.168.68.53"))   # cannot resolve: the name as it is


if __name__ == "__main__":
    unittest.main()


class MacHelloTests(unittest.TestCase):
    """2026-12-20: the Pi kept a stale name and a stale address and never found a running Mac. The Mac app now says where it is."""
    def test_hint_addresses_go_first_and_junk_is_ignored(self):
        link = MacLink("http://showmac.local:9300", "k", None, time.time, ips=["192.168.68.54"])
        self.assertTrue(link.add_hint(["192.168.8.207", "127.0.0.1", "169.254.1.2", "8.8.8.8", "nonsense", "192.168.68.51"]))
        self.assertEqual(link.ips, ["192.168.8.207", "192.168.68.51", "192.168.68.54"])
        self.assertFalse(link.add_hint(["192.168.8.207"]))
        self.assertFalse(link.add_hint(["8.8.8.8"]))

    def test_a_stale_name_and_address_still_find_the_mac_after_hello(self):
        link = MacLink("http://showmac.local:9300", "k", None, time.time, ips=["192.168.68.54"])
        link.nets = lambda: []
        tried = []
        def probe(base, timeout=2.5):
            tried.append(base)
            return {"ok": True} if base == "http://192.168.8.207:9300" else None
        link._probe = probe
        self.assertFalse(link.failover(0.1))                    # before hello: only the stale ones, nothing answers
        link.add_hint(["192.168.8.207"])
        self.assertTrue(link.failover(0.1))
        self.assertEqual(link.base, "http://192.168.8.207:9300")

    def test_the_reason_is_plain_and_names_where_it_looked(self):
        link = MacLink("http://showmac.local:9300", "k", None, time.time, ips=["192.168.8.207"])
        link.nets = lambda: []
        self.assertIn("Looking for the Mac at showmac.local", link.why())
        link.fails = 3
        self.assertIn("does not answer at showmac.local", link.why()); self.assertIn("2 addresses", link.why())
        link.info, link.ok_at = {"ready": False}, link.now()
        self.assertIn("disk is not ready", link.why())
        link.info = {"ready": False, "free_gb": 12.4, "floor_gb": 20.0}
        self.assertIn("nearly full (12 GB free", link.why())
        link.info = {"ready": True}
        self.assertEqual("", link.why())
