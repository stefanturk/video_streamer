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

    def test_the_manifest_says_which_sources_were_plugged_in_usb_cameras_whatever_they_are_called(self):
        """2026-12-13: a USB camera is known by what it is (asked of the engine as its clip begins), not by its name."""
        r = self.rec(); r.is_usb = lambda n: n in ("fisheye", "usb2")
        self.assertEqual("", r.start("s1"))
        for n in ("fisheye", "usb2", "usb9", "horns"):
            r.tap(n, b"z" * 188)
        r.stop()
        src = self.manifest()["sources"]
        self.assertEqual({"fisheye": True, "usb2": True, "usb9": False, "horns": False}, {n: src[n]["usb"] for n in src})

    def test_without_an_engine_nothing_is_called_a_usb_camera(self):
        r = self.rec(); self.assertEqual("", r.start("s1")); r.tap("usb", b"z" * 188); r.stop()
        self.assertIs(False, self.manifest()["sources"]["usb"]["usb"])

    def test_frames_lost_before_the_recorder_are_counted_per_source_and_written_in_the_manifest(self):
        """2026-12-01: when the camera's own buffer overflows, nothing reaches tap() so gaps/drops stay 0; the reader reports it instead."""
        r = self.rec(); r.start("s1")
        r.tap("usb", b"a" * 188)
        r.note_lost("usb", 4, 0.17); r.note_lost("usb", 30, 1.0); r.note_lost("usb", 2, 0.07)
        r.note_lost("nobody", 5, 9.0)                                    # a source that is not recording: ignored
        st = r.status()["sources"]["usb"]
        self.assertEqual((36, 1.0), (st["lost"], st["worst_gap_s"]))
        r.stop()
        m = self.manifest()["sources"]["usb"]
        self.assertEqual((36, 1.0), (m["lost"], m["worst_gap_s"]))
        self.assertEqual((0, 0), (m["gaps"], m["drops"]))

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

    # --- 2026-11-21: the owner's method. A drive that goes away is an alarm, never silence; it is picked up again when it returns -------
    def wait(self, cond, s=2.0):
        t0 = time.time()
        while time.time() - t0 < s:
            if cond():
                return True
            time.sleep(0.02)
        return cond()

    def test_a_clip_is_written_as_part_and_becomes_ts_when_it_ends(self):
        r = self.rec(); r.start("s1"); r.tap("g", b"1" * 188)
        d = os.path.join(self.root, "s1")
        self.assertTrue(self.wait(lambda: os.path.exists(os.path.join(d, "g.ts.part"))))
        self.assertFalse(os.path.exists(os.path.join(d, "g.ts")))
        r.close("g"); self.assertTrue(self.wait(lambda: os.path.exists(os.path.join(d, "g.ts"))))
        self.assertFalse(os.path.exists(os.path.join(d, "g.ts.part")))
        r.tap("h", b"2" * 188); r.stop()
        self.assertEqual(["g.ts", "h.ts", "manifest.json"], sorted(os.listdir(d)))

    def test_a_part_file_left_by_a_crash_is_renamed_on_start_and_never_overwrites(self):
        old = os.path.join(self.root, "s0"); os.makedirs(old)
        open(os.path.join(old, "g.ts.part"), "wb").write(b"a" * 188)
        open(os.path.join(old, "h.ts"), "wb").write(b"keep")
        open(os.path.join(old, "h.ts.part"), "wb").write(b"b" * 188)
        r = self.rec(); self.assertEqual("", r.start("s1"))
        self.assertEqual(b"a" * 188, open(os.path.join(old, "g.ts"), "rb").read())
        self.assertEqual(b"keep", open(os.path.join(old, "h.ts"), "rb").read())
        self.assertEqual(b"b" * 188, open(os.path.join(old, "h-recovered.ts"), "rb").read())
        self.assertFalse([f for f in os.listdir(old) if f.endswith(".part")])

    def test_a_failed_source_is_an_alarm_in_status_not_silence(self):
        class Bad:
            def write(self, b): raise OSError("disk gone")
            def flush(self): pass
            def close(self): pass
        r = self.rec(opener=lambda p: Bad() if "bad" in p else open(p, "ab")); r.start("s1")
        r.tap("bad", b"x" * 188); r.tap("good", b"y" * 188)
        self.assertTrue(self.wait(lambda: "bad" in r.status()["failed"]))
        self.assertEqual(["bad"], r.status()["failed"])

    def test_a_read_only_drive_is_refused_at_start_and_caught_during_the_show(self):
        ro = [True]
        r = self.rec(writable=lambda p: not ro[0])
        self.assertIn("read-only", r.start("s1"))
        ro[0] = False; self.assertEqual("", r.start("s1"))
        r.tap("g", b"1" * 188); time.sleep(0.2)
        ro[0] = True
        self.assertIn("read-only", r.check())
        st = r.status(); self.assertIn("read-only", st["problem"]); self.assertIn("g", st["failed"])
        r.tap("g", b"2" * 188)                                                         # dropped, never blocks
        self.assertFalse(st["recording"] and not st["problem"])

    def test_the_drive_coming_back_reopens_a_new_numbered_file_and_keeps_the_old_one(self):
        there = [True]
        r = self.rec(mount_ok=lambda p: there[0]); r.start("s1")
        d = os.path.join(self.root, "s1")
        r.tap("g", b"1" * 188); time.sleep(0.2)
        there[0] = False
        self.assertIn("missing", r.check())
        r.tap("g", b"x" * 188)                                                         # lost: nowhere to put it
        there[0] = True; self.assertEqual("", r.check())
        self.assertEqual([], r.status()["failed"]); self.assertEqual("", r.status()["problem"])
        self.clock.t += 5; r.tap("g", b"2" * 188); r.stop()
        self.assertEqual(b"1" * 188, open(os.path.join(d, "g.ts"), "rb").read())
        self.assertEqual(b"2" * 188, open(os.path.join(d, "g-2.ts"), "rb").read())

    def test_moving_to_another_drive_mid_show_starts_new_numbered_files_there(self):
        other = tempfile.mkdtemp()
        r = self.rec(); r.start("s1"); r.tap("g", b"1" * 188); time.sleep(0.2)
        self.assertEqual("", r.set_root(other))
        r.tap("g", b"2" * 188); r.stop()
        self.assertEqual(b"1" * 188, open(os.path.join(self.root, "s1", "g.ts"), "rb").read())
        self.assertEqual(b"2" * 188, open(os.path.join(other, "s1", "g-2.ts"), "rb").read())
        self.assertTrue(os.path.exists(os.path.join(other, "s1", "manifest.json")))

    def test_on_fat32_a_clip_is_split_into_pieces_below_4gb(self):
        r = self.rec(fstype=lambda p: "vfat", split_bytes=400); r.start("s1")
        for i in range(5): r.tap("g", bytes([65 + i]) * 188)
        r.stop()
        d = os.path.join(self.root, "s1")
        self.assertEqual(["g-p2.ts", "g-p3.ts", "g.ts", "manifest.json"], sorted(os.listdir(d)))
        self.assertEqual(376, os.path.getsize(os.path.join(d, "g.ts")))                # never past the limit
        joined = b"".join(open(os.path.join(d, n), "rb").read() for n in ("g.ts", "g-p2.ts", "g-p3.ts"))
        self.assertEqual(b"ABCDE", joined[::188])                                      # every byte, in order, across the pieces
        self.assertEqual(["g.ts", "g-p2.ts", "g-p3.ts"], self.manifest()["sources"]["g"]["pieces"])

    def test_on_exfat_a_clip_is_never_split(self):
        r = self.rec(fstype=lambda p: "exfat", split_bytes=400); r.start("s1")
        for i in range(5): r.tap("g", b"x" * 188)
        r.stop()
        self.assertEqual(["g.ts", "manifest.json"], sorted(os.listdir(os.path.join(self.root, "s1"))))

    def test_the_default_split_is_3_9_gb(self):
        import vsswitch.record as rec
        self.assertEqual(int(3.9e9), rec.FAT32_SPLIT)
        self.assertEqual(5.0, rec.SYNC_S)


if __name__ == "__main__":
    unittest.main()

