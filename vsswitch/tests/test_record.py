import json
import os
import re
import tempfile
import threading
import time
import unittest

from vsswitch.record import Recorder, mount_ok as real_mount_ok


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.clock = Clock()
        self.free = 10 ** 12
        self.made = []

    def rec(self, **kw):
        kw.setdefault("floor_bytes", 10 ** 9); kw.setdefault("mount_ok", lambda p: True)
        r = Recorder(self.root, free=lambda p: self.free, now=self.clock, **kw); self.made.append(r); return r

    def tearDown(self):
        for r in self.made: r.stop()

    def manifest(self, show="s1"):
        return json.load(open(os.path.join(self.root, show, "manifest.json")))

    def test_bytes_land_in_a_file_per_source_in_order_and_the_manifest_says_so(self):
        r = self.rec(); self.assertEqual("", r.start("s1"))
        for i in range(5): r.tap("horns", bytes([i]) * 188); r.tap("ana", b"z" * 188)
        r.stop()
        self.assertEqual(b"".join(bytes([i]) * 188 for i in range(5)), open(os.path.join(self.root, "s1", "horns.ts"), "rb").read())
        m = self.manifest()
        self.assertEqual((940, 940), (m["sources"]["horns"]["bytes"], m["sources"]["ana"]["bytes"]))
        self.assertEqual("horns.ts", m["sources"]["horns"]["file"]); self.assertIsNone(m.get("stopped"))

    def test_what_is_written_is_pushed_to_the_disk_every_few_seconds_not_left_in_the_os_cache(self):
        from unittest import mock
        import vsswitch.record as rec
        calls = []
        with mock.patch.object(rec.os, "fsync", lambda fd: calls.append(fd)):
            r = self.rec(); r.start("s1")
            r.tap("ana", b"a" * 188); time.sleep(0.3)
            self.clock.t += 6; r.tap("ana", b"b" * 188); time.sleep(0.3)
            before_stop = len(calls)
            r.stop()
        self.assertGreaterEqual(before_stop, 1)                          # synced while still recording

    def test_nothing_is_written_when_no_show_is_recording(self):
        r = self.rec(); r.tap("a", b"x" * 188); r.start("s1"); r.stop(); r.tap("a", b"x" * 188)
        self.assertFalse(os.path.exists(os.path.join(self.root, "s1", "a.ts")))

    def test_a_slow_disk_drops_and_counts_but_never_blocks_the_feed(self):
        gate = threading.Event()
        class Slow:
            def write(self, b): gate.wait(5); return len(b)
            def flush(self): pass
            def close(self): pass
        r = self.rec(max_chunks=4, opener=lambda p: Slow()); r.start("s1")
        t0 = time.time()
        for _ in range(500): r.tap("a", b"x" * 188)
        self.assertLess(time.time() - t0, 1.0)                                           # the live feed was never held up
        self.assertGreater(r.status()["sources"]["a"]["drops"], 400)
        gate.set(); r.stop()
        self.assertGreater(self.manifest()["sources"]["a"]["drops"], 400)

    def test_a_failing_file_stops_that_source_only(self):
        class Bad:
            def write(self, b): raise OSError("disk gone")
            def flush(self): pass
            def close(self): pass
        r = self.rec(opener=lambda p: Bad() if "bad" in p else open(p, "ab")); r.start("s1")
        for _ in range(10): r.tap("bad", b"x" * 188); r.tap("good", b"y" * 188)
        r.stop()
        m = self.manifest()
        self.assertEqual("failed", m["sources"]["bad"]["state"]); self.assertEqual(1880, m["sources"]["good"]["bytes"])

    def test_the_disk_floor_stops_everything_and_says_why(self):
        r = self.rec(); r.start("s1"); r.tap("a", b"x" * 188)
        time.sleep(0.2)
        self.free = 5 * 10 ** 8; self.clock.t += 10                                      # below the floor, and time for the periodic check
        r.tap("a", b"x" * 188); time.sleep(0.4); r.tap("a", b"x" * 188); time.sleep(0.4)
        st = r.status(); self.assertEqual("disk floor", st["stopped"])
        r.stop(); self.assertEqual("disk floor", self.manifest()["stopped"])

    def test_not_a_mounted_drive_means_no_recording_and_a_reason(self):
        r = self.rec(mount_ok=lambda p: False)
        why = r.start("s1"); self.assertIn("drive", why)
        r.tap("a", b"x" * 188); self.assertFalse(os.path.exists(os.path.join(self.root, "s1")))
        self.assertFalse(r.status()["recording"])

    def test_not_enough_space_to_begin_refuses(self):
        self.free = 10 ** 8
        self.assertIn("space", self.rec().start("s1"))

    def test_a_pause_in_the_feed_counts_as_a_gap(self):
        r = self.rec(); r.start("s1"); r.tap("a", b"x" * 188); time.sleep(0.2)
        self.clock.t += 5; r.tap("a", b"x" * 188); time.sleep(0.2); r.stop()
        self.assertEqual(1, self.manifest()["sources"]["a"]["gaps"])

    def test_names_cannot_leave_the_show_folder(self):
        r = self.rec(); r.start("s1"); r.tap("../../evil", b"x" * 188); r.tap("a/b", b"x" * 188); r.stop()
        files = sorted(os.listdir(os.path.join(self.root, "s1")))
        self.assertEqual(["_.._evil.ts", "a_b.ts", "manifest.json"], files)                  # plain names, nothing outside the show folder
        self.assertEqual(["s1"], os.listdir(self.root))

    def test_starting_again_closes_the_previous_show_and_show_ids_are_sanitised(self):
        r = self.rec(); r.start("s1"); r.tap("a", b"x" * 188); r.start("../s2"); r.tap("a", b"y" * 188); r.stop()
        self.assertEqual(188, os.path.getsize(os.path.join(self.root, "s1", "a.ts")))
        self.assertEqual(["_s2", "s1"], sorted(os.listdir(self.root)))

    def test_a_restarted_source_appends_to_its_file(self):
        r = self.rec(); r.start("s1"); r.tap("a", b"1" * 188); time.sleep(0.2); r.tap("a", b"2" * 188); r.stop()
        self.assertEqual(376, os.path.getsize(os.path.join(self.root, "s1", "a.ts")))

    def test_close_ends_a_clip_and_the_next_bytes_from_that_name_start_a_new_file(self):
        r = self.rec(); r.start("s1"); r.tap("guest-ab12", b"1" * 188); r.close("guest-ab12"); self.clock.t += 5; r.tap("guest-ab12", b"2" * 188)
        r.close("guest-ab12"); self.clock.t += 5; r.tap("guest-ab12", b"3" * 188); r.stop()
        d = os.path.join(self.root, "s1")
        self.assertEqual(["guest-ab12-2.ts", "guest-ab12-3.ts", "guest-ab12.ts", "manifest.json"], sorted(os.listdir(d)))
        self.assertEqual(b"1" * 188, open(os.path.join(d, "guest-ab12.ts"), "rb").read())
        self.assertEqual(b"2" * 188, open(os.path.join(d, "guest-ab12-2.ts"), "rb").read())
        src = self.manifest()["sources"]
        self.assertEqual(["guest-ab12", "guest-ab12-2", "guest-ab12-3"], sorted(src))
        self.assertEqual((188, "guest-ab12-2.ts"), (src["guest-ab12-2"]["bytes"], src["guest-ab12-2"]["file"]))

    def test_a_last_stray_chunk_from_the_old_reader_does_not_start_a_phantom_clip(self):
        r = self.rec(); r.start("s1"); r.tap("g", b"1" * 188); r.close("g"); self.clock.t += 0.5; r.tap("g", b"x" * 188); r.stop()
        self.assertEqual(["g.ts", "manifest.json"], sorted(os.listdir(os.path.join(self.root, "s1"))))

    def test_closing_a_name_that_has_no_clip_does_nothing_and_a_name_never_closed_keeps_one_file(self):
        r = self.rec(); r.close("nobody"); r.start("s1"); r.close("nobody"); r.tap("horns", b"1" * 188); r.tap("horns", b"2" * 188); r.stop()
        self.assertEqual(["horns.ts", "manifest.json"], sorted(os.listdir(os.path.join(self.root, "s1"))))

    def test_status_counts_the_clips_of_one_name_together_under_their_own_keys(self):
        r = self.rec(); r.start("s1"); r.tap("g", b"1" * 188); r.close("g"); self.clock.t += 5; r.tap("g", b"2" * 188); time.sleep(0.3)
        self.assertEqual({"g", "g-2"}, set(r.status()["sources"])); r.stop()

    def test_mount_check_rejects_the_root_filesystem_and_missing_paths(self):
        self.assertFalse(real_mount_ok("/"))
        self.assertFalse(real_mount_ok("/definitely/not/here"))
        self.assertFalse(real_mount_ok(self.root))                 # a temp dir lives on the system disk, not on its own mount


if __name__ == "__main__":
    unittest.main()

