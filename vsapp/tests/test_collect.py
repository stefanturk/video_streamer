"""Storage step 3: the Pi decides which 4K file each phone uploads next, and which a phone may delete. The phone only obeys state."""
import os
import tempfile
import unittest

from vsapp.collect import Collector
from vsapp.registry import Registry


class FakeMac:
    base = "http://192.168.68.5:9300"

    def __init__(self):
        self.up, self.told = True, []

    def ready(self):
        return self.up

    def announce(self, pid, f, token):
        self.told.append((pid, f["id"], token, f.get("sha"))); return self.up

    def url_for(self, host):
        return self.base if not host else self.base.replace("192.168.68.5", host)


def f(i, size=7_000_000_000, **kw):
    d = {"id": i, "name": f"VS_2026111{i}_101500.mp4", "size": size, "t": 1}
    d.update(kw); return d


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]
        self.reg = Registry(now=lambda: self.t[0]); self.mac = FakeMac()
        self.path = os.path.join(tempfile.mkdtemp(), "copied.json")
        self.c = Collector(self.reg, lambda: self.t[0], lambda *a, **k: None, lambda: self.mac, self.path)
        self.show = False

    def phone(self, pid, files, **kw):
        self.reg.report({"id": pid, "model": "Pixel", "files": files, "streaming": False, **kw})

    def state(self, pid, host=""):
        return self.c.state_for(pid, self.show, host)

    def test_requesting_hands_the_phone_one_file_with_a_token_and_url(self):
        self.phone("a", [f(1), f(2)])
        r = self.c.request("a")
        self.assertEqual([1, 2], r["queued"])
        st = self.state("a")
        self.assertEqual(1, len(st))                                        # one file at a time per phone
        self.assertEqual({"id", "name", "size", "url", "token"}, set(st[0]))
        self.assertTrue(st[0]["url"].startswith("http://192.168.68.5:9300/") and st[0]["token"] in st[0]["url"])
        self.assertEqual(st, self.state("a"))                               # same state until it is verified: a lost reply costs nothing
        self.assertEqual(1, len(self.mac.told))                             # announced once to the Mac

    def test_verified_moves_to_the_next_file_and_is_remembered(self):
        self.phone("a", [f(1), f(2)]); self.c.request("a")
        first = self.state("a")[0]
        self.c.verified("a", 1, first["name"], first["size"], "b" * 64)
        self.assertEqual(2, self.state("a")[0]["id"])
        self.assertTrue(self.c.is_verified("a", f(1)))
        again = Collector(self.reg, lambda: 0, lambda *a, **k: None, lambda: self.mac, self.path)
        self.assertTrue(again.is_verified("a", f(1)))                       # survives a restart
        self.assertEqual("already copied", self.c.request("a", [1])["skipped"][1])

    def test_the_copied_record_is_synced_to_the_disk_so_a_power_cut_cannot_empty_it(self):
        from unittest import mock
        import vsswitch.durable as durable
        self.phone("a", [f(1)])
        with mock.patch.object(durable.os, "fsync", wraps=os.fsync) as fs:
            self.c.mark_verified("a", f(1), "sd") if hasattr(self.c, "mark_verified") else self.c._save()
        self.assertGreaterEqual(fs.call_count, 2)                         # the file, then its folder

    def test_one_phone_uploads_at_a_time_so_the_neediest_is_safe_first(self):
        for p in "abc":
            self.phone(p, [f(1)]); self.c.request(p)
        got = [bool(self.state(p)) for p in "abc"]
        self.assertEqual([True, False, False], got)                         # a took the slot by polling first; nobody is cut off mid-file
        t = self.state("a")[0]; self.c.verified("a", 1, t["name"], t["size"], "c" * 64)
        self.assertTrue(self.state("b"))                                    # the slot freed: the next waiting phone starts

    def _wait_all(self, specs):
        """Phones that all have a file queued while a slot is busy, then the slot frees: who gets it?"""
        self.phone("busy", [f(1)]); self.c.request("busy"); self.assertTrue(self.state("busy"))
        for pid, kw in specs.items():
            self.phone(pid, [f(1)], **kw); self.c.request(pid)
        t = self.state("busy")[0]; self.c.verified("busy", 1, t["name"], t["size"], "a" * 64)
        return [p for p in specs if self.state(p)]

    def test_lowest_battery_goes_first_whatever_order_the_phones_poll_in(self):
        got = self._wait_all({"hi": {"battery_pct": 80, "charging": False}, "lo": {"battery_pct": 12, "charging": False}, "mid": {"battery_pct": 40, "charging": False}})
        self.assertEqual(["lo"], got)

    def test_a_charging_phone_waits_for_one_that_is_running_down(self):
        got = self._wait_all({"plugged": {"battery_pct": 5, "charging": True}, "drain": {"battery_pct": 60, "charging": False}})
        self.assertEqual(["drain"], got)

    def test_same_battery_the_phone_with_least_room_left_goes_first_then_the_one_waiting_longest(self):
        got = self._wait_all({"roomy": {"battery_pct": 50, "storage_minutes_left": 200}, "full": {"battery_pct": 50, "storage_minutes_left": 15}})
        self.assertEqual(["full"], got)
        self.c.cancel_all()
        self.t[0] += 1; self.phone("x", [f(1)], battery_pct=50); self.c.request("x")
        self.t[0] += 1; self.phone("y", [f(1)], battery_pct=50); self.c.request("y")
        self.phone("x", [f(1)], battery_pct=50); self.phone("y", [f(1)], battery_pct=50)
        self.assertEqual(1, len([p for p in "xy" if self.state(p)])); self.assertTrue(self.state("x"))   # asked first, copied first

    def test_a_phone_that_stopped_reporting_does_not_hold_the_slot_from_one_that_is_there(self):
        self.phone("gone", [f(1)], battery_pct=3); self.c.request("gone")
        self.t[0] += 120                                                  # "gone" has not reported for two minutes (left, app closed)
        self.phone("here", [f(1)], battery_pct=90); self.c.request("here")
        self.assertTrue(self.state("here"))

    def test_a_phone_that_died_mid_upload_gives_the_slot_to_the_next_and_resumes_when_back(self):
        """2026-11-24: the Pixel 8a's battery died at 88% of a file; it kept the only slot, so the 7a and the Moto waited for it."""
        self.phone("dead", [f(1), f(2)], battery_pct=50); self.c.request("dead")
        first = self.state("dead")[0]
        self.phone("next", [f(1)], battery_pct=50); self.c.request("next")
        self.assertEqual([], self.state("next"))                          # one at a time while "dead" is still there
        self.t[0] += 60                                                   # "dead" has not reported for a minute
        self.phone("next", [f(1)], battery_pct=50)
        self.assertTrue(self.state("next"))                               # the slot moved on
        self.c.verified("next", 1, f(1)["name"], f(1)["size"], "c" * 64)
        self.phone("dead", [f(1), f(2)], battery_pct=40)                  # back (charged): the same file again, same token = it resumes
        back = self.state("dead")
        self.assertEqual((first["id"], first["token"]), (back[0]["id"], back[0]["token"]))

    def test_a_running_upload_is_never_pushed_aside_by_a_lower_battery_phone(self):
        self.phone("a", [f(1)], battery_pct=90); self.c.request("a"); self.assertTrue(self.state("a"))
        self.phone("b", [f(1)], battery_pct=2); self.c.request("b")
        self.assertEqual([], self.state("b")); self.assertTrue(self.state("a"))

    def test_speed_and_time_left_come_from_how_fast_the_phone_reports_bytes_sent(self):
        self.phone("a", [f(1, size=1_000_000_000)], uploads=[{"id": 1, "name": f(1)["name"], "sent": 0, "size": 1_000_000_000, "state": "sending"}])
        self.c.request("a"); self.state("a")
        self.assertIsNone(self.c.speed("a"))                                # one sample is not a speed yet
        self.t[0] += 10
        self.phone("a", [f(1, size=1_000_000_000)], uploads=[{"id": 1, "name": f(1)["name"], "sent": 100_000_000, "size": 1_000_000_000, "state": "sending"}])
        self.state("a")
        self.assertAlmostEqual(10_000_000, self.c.speed("a"), delta=1)      # 100 MB in 10 s
        self.assertEqual(90, round(self.c.eta("a")))                        # 900 MB left at 10 MB/s

    def test_time_left_for_a_phone_counts_every_file_still_queued(self):
        self.phone("a", [f(1, size=1_000_000_000), f(2, size=500_000_000)], uploads=[{"id": 1, "name": f(1)["name"], "sent": 0, "size": 1_000_000_000, "state": "sending"}])
        self.c.request("a"); self.state("a"); self.t[0] += 10
        self.phone("a", [f(1, size=1_000_000_000), f(2, size=500_000_000)], uploads=[{"id": 1, "name": f(1)["name"], "sent": 100_000_000, "size": 1_000_000_000, "state": "sending"}])
        self.state("a")
        self.assertEqual(140, round(self.c.eta("a")))                       # 900 MB + the 500 MB behind it, at 10 MB/s

    def test_no_speed_when_nothing_moves_or_the_file_changes(self):
        up = lambda sent, i=1: [{"id": i, "name": f(i)["name"], "sent": sent, "size": 7_000_000_000, "state": "sending"}]
        self.phone("a", [f(1), f(2)], uploads=up(0)); self.c.request("a"); self.state("a")
        self.t[0] += 10; self.phone("a", [f(1), f(2)], uploads=up(0)); self.state("a")
        self.assertIsNone(self.c.speed("a")); self.assertIsNone(self.c.eta("a"))     # stalled: no number rather than a made-up one
        self.t[0] += 10; self.phone("a", [f(1), f(2)], uploads=up(50_000_000)); self.state("a")
        self.assertIsNotNone(self.c.speed("a"))
        self.c.cancel("a"); self.assertIsNone(self.c.speed("a"))            # a new run starts from nothing

    def test_no_mac_means_nothing_is_handed_out_and_the_files_wait(self):
        self.mac.up = False
        self.phone("a", [f(1)]); self.c.request("a")
        self.assertEqual([], self.state("a"))
        self.mac.up = True
        self.assertEqual(1, len(self.state("a")))

    def test_no_upload_runs_during_a_show_and_it_resumes_after(self):
        self.phone("a", [f(1)], streaming=False); self.c.request("a")
        first = self.state("a")
        self.assertEqual(1, len(first))
        self.show = True
        self.assertEqual([], self.state("a"))                               # a show is on: the phone is told to stop sending (and keeps its place)
        self.show = False
        self.assertEqual(first, self.state("a"))

    def test_an_upload_whose_file_is_gone_from_the_phone_is_dropped_so_the_slot_is_free(self):
        self.phone("a", [f(1), f(2)]); self.c.request("a")
        self.assertEqual(1, self.state("a")[0]["id"])
        self.phone("a", [f(2)])                                             # file 1 was deleted (or the phone lost it) mid-upload
        st = self.state("a")
        self.assertEqual(2, st[0]["id"])                                    # on to the next, not stuck on a file that is not there
        self.phone("a", []); self.assertEqual([], self.state("a"))
        self.phone("b", [f(1)]); self.c.request("b"); self.assertEqual(1, len(self.state("b")))   # and no slot stays used by the dead one

    def test_the_token_is_the_same_after_the_pi_restarts_so_the_helper_resumes_the_part(self):
        self.phone("a", [f(1)]); self.c.request("a")
        tok = self.state("a")[0]["token"]
        again = Collector(self.reg, lambda: self.t[0], lambda *a, **k: None, lambda: self.mac, self.path)    # same files, a new process
        again.request("a")
        self.assertEqual(tok, again.state_for("a", False)[0]["token"])
        other = Collector(self.reg, lambda: self.t[0], lambda *a, **k: None, lambda: self.mac, os.path.join(tempfile.mkdtemp(), "copied.json"))
        other.request("a")
        self.assertNotEqual(tok, other.state_for("a", False)[0]["token"])   # but not guessable from the file's name

    def test_the_url_uses_the_address_the_phone_reached_us_on(self):
        self.mac.base = "http://192.168.68.5:9300"; self.phone("a", [f(1)]); self.c.request("a")
        self.assertTrue(self.state("a", "10.1.2.3")[0]["url"].startswith("http://10.1.2.3:9300/put/"))

    def test_the_phones_reported_hash_goes_to_the_helper(self):
        self.phone("a", [f(1, sha="c" * 64)]); self.c.request("a"); self.state("a")
        self.assertEqual("c" * 64, self.mac.told[0][3])

    def test_switching_destination_drops_the_running_upload_but_keeps_the_queue(self):
        self.phone("a", [f(1), f(2)]); self.c.request("a")
        old = self.state("a")[0]
        self.c.reset_active()
        st = self.state("a")
        self.assertEqual(1, len(st)); self.assertEqual(old["id"], st[0]["id"])
        self.assertEqual(2, len(self.mac.told))                             # announced again to whichever helper is active now

    def test_pending_and_unknown_and_junk_requests_are_skipped(self):
        self.phone("a", [f(1, pending=True), f(2)])
        r = self.c.request("a", [1, 2, 99])
        self.assertEqual([2], r["queued"]); self.assertEqual({1, 99}, set(r["skipped"]))
        with self.assertRaises(ValueError): self.c.request("nobody")

    def test_delete_only_what_is_verified_unless_forced(self):
        self.phone("a", [f(1), f(2)])
        self.c.request("a"); t = self.state("a")[0]; self.c.verified("a", 1, t["name"], t["size"], "d" * 64)
        self.assertEqual(1, self.c.delete_check("a", 1, False, self.show)["id"])
        with self.assertRaisesRegex(ValueError, "not copied"): self.c.delete_check("a", 2, False, self.show)
        self.assertEqual(2, self.c.delete_check("a", 2, True, self.show)["id"])
        with self.assertRaisesRegex(ValueError, "not on the phone"): self.c.delete_check("a", 9, True, self.show)

    def test_delete_refused_if_the_file_changed_since_it_was_copied(self):
        self.phone("a", [f(1)]); self.c.request("a"); t = self.state("a")[0]
        self.c.verified("a", 1, t["name"], t["size"], "e" * 64)
        self.phone("a", [f(1, size=t["size"] + 5)])                          # same id, different size: not the file we copied
        with self.assertRaisesRegex(ValueError, "not copied"): self.c.delete_check("a", 1, False, self.show)

    def test_delete_refused_during_a_show_whatever_the_phone_is_doing(self):
        self.show = True
        self.phone("a", [f(1)], streaming=True)
        with self.assertRaisesRegex(ValueError, "show"): self.c.delete_check("a", 1, True, self.show)
        self.phone("a", [f(1)], streaming=False, recording=False)          # it stopped at 1%: still a show, still no deleting
        with self.assertRaisesRegex(ValueError, "show"): self.c.delete_check("a", 1, True, self.show)

    def test_cancel_clears_the_queue(self):
        self.phone("a", [f(1), f(2)]); self.c.request("a"); self.state("a")
        self.c.cancel("a"); self.assertEqual([], self.state("a"))

    def test_cancel_all_stops_every_phone_so_the_replies_list_nothing(self):
        for p in "ab":
            self.phone(p, [f(1), f(2)]); self.c.request(p)
        self.assertTrue(self.state("a")); self.assertEqual(2, self.c.waiting("b"))
        self.c.cancel_all()
        self.assertEqual([], self.state("a")); self.assertEqual([], self.state("b"))
        self.assertEqual(0, self.c.waiting("a") + self.c.waiting("b"))
        self.assertEqual("todo", self.c.file_state("a", f(1)))             # nothing is lost: it can be asked for again


class AutoCollectTests(unittest.TestCase):
    """2026-11-24 (the owner): copying runs by itself whenever nothing records, show by show (oldest first, every phone's file of that show),
    a phone low on battery or room jumps the line, and the phone on air (or next) never takes the slot while it streams."""
    def setUp(self):
        self.t = [1000.0]
        self.reg = Registry(now=lambda: self.t[0]); self.mac = FakeMac()
        self.busy = set(); self.copied = []
        self.c = Collector(self.reg, lambda: self.t[0], lambda *a, **k: None, lambda: self.mac, None,
                           busy=lambda p: p in self.busy, on_copied=lambda pid, f: self.copied.append((pid, f["id"])))
        self.c.auto = True

    def phone(self, pid, files, **kw):
        self.reg.report({"id": pid, "model": "Pixel", "files": files, "streaming": False, **kw})

    def test_a_phone_with_uncopied_files_is_handed_one_without_anyone_pressing_collect(self):
        self.phone("a", [f(1), f(2, pending=True)])
        st = self.c.state_for("a", False)
        self.assertEqual([1], [x["id"] for x in st])

    def test_nothing_moves_while_paused_or_during_a_show(self):
        self.phone("a", [f(1)])
        self.assertEqual([], self.c.state_for("a", True))
        self.c.paused = True
        self.assertEqual([], self.c.state_for("a", False))
        self.c.paused = False
        self.assertTrue(self.c.state_for("a", False))

    def test_the_oldest_show_goes_first_whichever_phone_has_it(self):
        self.phone("late", [f(1, t=5000)], battery_pct=60)               # reports first, lower battery, but its file is from a later show
        self.phone("early", [f(1, t=1000)], battery_pct=90)
        self.assertEqual([], self.c.state_for("late", False))
        self.assertTrue(self.c.state_for("early", False))

    def test_within_a_phone_its_files_go_oldest_first(self):
        self.phone("a", [f(2, t=9000), f(1, t=1000), f(3, t=5000)])
        self.assertEqual(1, self.c.state_for("a", False)[0]["id"])

    def test_a_phone_running_low_jumps_the_line(self):
        self.phone("ok", [f(1, t=1000)], battery_pct=80)
        self.phone("low", [f(1, t=5000)], battery_pct=15, charging=False)
        self.assertEqual([], self.c.state_for("ok", False))
        self.assertTrue(self.c.state_for("low", False))

    def test_a_phone_almost_out_of_room_jumps_the_line(self):
        self.phone("ok", [f(1, t=1000)], battery_pct=80)
        self.phone("full", [f(1, t=5000)], battery_pct=80, storage_minutes_left=12)
        self.assertTrue(self.c.state_for("full", False))

    def test_the_phone_on_air_does_not_take_or_hold_the_slot(self):
        self.phone("air", [f(1, t=1000)]); self.phone("idle", [f(1, t=5000)])
        self.assertTrue(self.c.state_for("air", False))                    # it had the slot
        self.busy.add("air")                                               # then went on air (Stream mode)
        self.assertEqual([], self.c.state_for("air", False))
        self.assertTrue(self.c.state_for("idle", False))                   # the idle phone copies meanwhile
        self.busy.discard("air")
        self.c.verified("idle", 1, f(1)["name"], f(1)["size"], "d" * 64)
        self.assertEqual(1, self.c.state_for("air", False)[0]["id"])       # back off air: it carries on

    def test_only_a_copy_on_pi_record_or_the_archive_lets_the_phone_clear(self):
        """2026-11-24 review: a copy on the SD card or a friend's lent drive is not where the 4K should rest; the phone keeps it."""
        self.phone("a", [f(1), f(2), f(3), f(4)])
        self.c.verified("a", 1, f(1)["name"], f(1)["size"], "1" * 64, "/home/stefan/vs_store/phones/a/x.mp4", kind="pi-sd")
        self.c.verified("a", 2, f(2)["name"], f(2)["size"], "2" * 64, "/mnt/vs/guest/video_streamer/phones/a/x.mp4", kind="pi-guest")
        self.c.verified("a", 3, f(3)["name"], f(3)["size"], "3" * 64, "/mnt/vs/pirecord/video_streamer/phones/a/x.mp4", kind="pi-record")
        self.c.verified("a", 4, f(4)["name"], f(4)["size"], "4" * 64, "/Volumes/2TB Storage/x.mp4", kind="mac", archive=True)
        self.assertEqual([False, False, True, True], [self.c.may_clear("a", f(i)) for i in (1, 2, 3, 4)])
        self.assertTrue(all(self.c.is_verified("a", f(i)) for i in (1, 2, 3, 4)))     # all still count as copied

    def test_an_older_record_on_pi_record_still_lets_the_phone_clear(self):
        self.phone("a", [f(1)])
        self.c.verified("a", 1, f(1)["name"], f(1)["size"], "1" * 64, "/mnt/vs/pirecord/video_streamer/phones/a/x.mp4")
        self.assertTrue(self.c.may_clear("a", f(1)))

    def test_a_phone_that_stops_making_progress_hands_the_slot_on(self):
        """2026-11-24: the 8a got too hot while charging and its upload sat at 377 MB; the Moto (63%) waited behind it."""
        up = lambda sent: [{"id": 1, "name": f(1)["name"], "sent": sent, "size": f(1)["size"], "state": "waiting"}]
        self.phone("hot", [f(1, t=1000)], uploads=up(0)); self.phone("ok", [f(1, t=5000)])
        self.assertTrue(self.c.state_for("hot", False))
        self.phone("hot", [f(1, t=1000)], uploads=up(377)); self.c.state_for("hot", False)
        for _ in range(10):                                                # 100 s, still at 377, still reporting
            self.t[0] += 10; self.phone("hot", [f(1, t=1000)], uploads=up(377)); self.phone("ok", [f(1, t=5000)])
            self.c.state_for("hot", False)
        self.assertTrue(self.c.state_for("ok", False))                       # the slot moved on
        self.assertEqual([], self.c.state_for("hot", False))                 # and it waits its turn again

    def test_the_token_for_a_file_does_not_change_when_the_helpers_address_is_written_differently(self):
        """2026-11-24: the Mac went from 192.168.8.104 to stefan.local; new tokens stranded a 1.4 GB part file."""
        self.phone("a", [f(1)])
        t1 = self.c._token("a", f(1), type("L", (), {"base": "http://192.168.8.104:9300", "key": "K"})())
        t2 = self.c._token("a", f(1), type("L", (), {"base": "http://stefan.local:9300", "key": "K"})())
        t3 = self.c._token("a", f(1), type("L", (), {"base": "http://stefan.local:9300", "key": "OTHER"})())
        self.assertEqual(t1, t2); self.assertNotEqual(t1, t3)

    def test_a_verified_file_is_reported_so_the_phone_can_clear_it(self):
        self.phone("a", [f(1)])
        self.c.state_for("a", False)
        self.c.verified("a", 1, f(1)["name"], f(1)["size"], "e" * 64)
        self.assertEqual([("a", 1)], self.copied)


class SyncGateTests(unittest.TestCase):
    """2026-11-30 (the owner): copying does not run by itself any more. `gate(pid, file)` says 0 = this file's set waits, 1 = it may copy,
    2 = it is the set he prioritized (goes first). A phone nearly out of room that still has battery copies anyway (it will be re-used)."""
    def setUp(self):
        self.t = [1000.0]
        self.reg = Registry(now=lambda: self.t[0]); self.mac = FakeMac()
        self.c = Collector(self.reg, lambda: self.t[0], lambda *a, **k: None, lambda: self.mac, None)
        self.c.auto = True
        self.rule = {}                                                     # file t -> 0/1/2
        self.c.gate = lambda pid, x: self.rule.get(x["t"], 0)

    def phone(self, pid, files, **kw):
        self.reg.report({"id": pid, "model": "Pixel", "files": files, "streaming": False, **kw})

    def test_a_set_that_was_not_started_copies_nothing(self):
        self.phone("a", [f(1, t=1000)])
        self.assertEqual([], self.c.state_for("a", False))
        self.assertEqual(0, self.c.waiting("a"))

    def test_an_allowed_set_copies(self):
        self.rule[1000] = 1
        self.phone("a", [f(1, t=1000), f(2, t=9000)])
        self.assertEqual([1], [x["id"] for x in self.c.state_for("a", False)])

    def test_the_prioritized_set_goes_before_an_older_one(self):
        self.rule.update({1000: 1, 9000: 2})
        self.phone("a", [f(1, t=1000), f(2, t=9000)])
        self.assertEqual(2, self.c.state_for("a", False)[0]["id"])

    def test_the_prioritized_set_of_another_phone_goes_first(self):
        self.rule.update({1000: 1, 9000: 2})
        self.phone("old", [f(1, t=1000)], battery_pct=90); self.phone("new", [f(1, t=9000)], battery_pct=90)
        self.assertEqual([], self.c.state_for("old", False))
        self.assertTrue(self.c.state_for("new", False))

    def test_the_file_already_moving_is_not_cut_off_by_a_prioritize(self):
        self.rule[1000] = 1
        self.phone("a", [f(1, t=1000), f(2, t=9000)])
        self.assertEqual(1, self.c.state_for("a", False)[0]["id"])
        self.rule[9000] = 2
        self.assertEqual(1, self.c.state_for("a", False)[0]["id"])         # finishes first
        self.c.verified("a", 1, f(1)["name"], f(1)["size"], "a" * 64)
        self.assertEqual(2, self.c.state_for("a", False)[0]["id"])

    def test_a_phone_low_on_room_with_battery_copies_by_itself(self):
        self.phone("a", [f(1, t=1000)], battery_pct=70, storage_minutes_left=20)
        self.assertEqual([1], [x["id"] for x in self.c.state_for("a", False)])

    def test_a_phone_with_plenty_of_room_waits_for_the_press(self):
        self.phone("a", [f(1, t=1000)], battery_pct=70, storage_minutes_left=300)
        self.assertEqual([], self.c.state_for("a", False))                 # plenty of room: waits

    def test_an_explicit_request_bypasses_the_gate(self):
        self.phone("a", [f(1, t=1000)])
        self.c.request("a", [1])
        self.assertEqual([1], [x["id"] for x in self.c.state_for("a", False)])

    def test_without_a_gate_everything_copies_as_before(self):
        self.c.gate = None
        self.phone("a", [f(1, t=1000)])
        self.assertTrue(self.c.state_for("a", False))
