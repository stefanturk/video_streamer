"""vsapp/autosend.py: which show each phone's 4K belongs to, and whether a show still has anything to send (2026-11-24)."""
import os
import tempfile
import time
import unittest

from vsapp.autosend import assign, phone_files, show_start, work_left


def ts(s):
    return time.mktime(time.strptime(s, "%Y%m%d-%H%M%S"))


class PhoneFilesTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        for rel in ("pixel-8a/VS_20261124_212152.mp4", "pixel-7a/VS_20261124_210638.mp4", "pixel-7a/notes.txt", ".parts/x.part",
                    "moto/odd-name.mp4"):
            p = os.path.join(self.d, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(b"x" * 10)
        os.utime(os.path.join(self.d, "moto/odd-name.mp4"), (ts("20261124-215200"), ts("20261124-215200")))

    def test_finds_each_phones_videos_with_the_time_in_their_name_and_skips_the_rest(self):
        got = {(p, n): t for p, n, _path, t in phone_files(self.d)}
        self.assertEqual({("pixel-8a", "VS_20261124_212152.mp4"), ("pixel-7a", "VS_20261124_210638.mp4"), ("moto", "odd-name.mp4")}, set(got))
        self.assertEqual(ts("20261124-212152"), got[("pixel-8a", "VS_20261124_212152.mp4")])
        self.assertEqual(ts("20261124-215200"), got[("moto", "odd-name.mp4")])        # no time in the name: the file's own time

    def test_a_missing_folder_is_no_files(self):
        self.assertEqual([], phone_files(os.path.join(self.d, "nope")))


class AssignTests(unittest.TestCase):
    SHOWS = ["20261124-210637", "20261124-212149", "20261124-220315"]

    def f(self, pid, stamp):
        return (pid, f"VS_{stamp.replace('-', '_')}.mp4", f"/p/{pid}/{stamp}.mp4", ts(stamp))

    def test_each_phone_file_goes_with_the_show_it_was_filmed_in(self):
        got, other = assign(self.SHOWS, [self.f("8a", "20261124-210639"), self.f("7a", "20261124-212150"), self.f("moto", "20261124-220400")])
        self.assertEqual({"Phones/8a/VS_20261124_210639.mp4"}, set(got["20261124-210637"]))
        self.assertEqual({"Phones/7a/VS_20261124_212150.mp4"}, set(got["20261124-212149"]))
        self.assertEqual({"Phones/moto/VS_20261124_220400.mp4"}, set(got["20261124-220315"]))
        self.assertEqual({}, other)

    def test_a_phone_that_started_a_little_before_the_show_still_counts(self):
        got, _ = assign(self.SHOWS, [self.f("8a", "20261124-212100")])                  # 49 s early: phone clocks drift
        self.assertIn("Phones/8a/VS_20261124_212100.mp4", got["20261124-212149"])

    def test_a_file_from_no_show_goes_to_other_by_day(self):
        got, other = assign(self.SHOWS, [self.f("8a", "20261123-120000"), self.f("7a", "20261124-180000")])
        self.assertEqual({"Phones/8a/VS_20261123_120000.mp4"}, set(other["Other 2026-11-23"]))
        self.assertEqual({"Phones/7a/VS_20261124_180000.mp4"}, set(other["Other 2026-11-24"]))

    def test_a_file_long_after_the_last_show_of_its_day_is_other_not_that_show(self):
        got, other = assign(self.SHOWS, [self.f("8a", "20261125-020000")])
        self.assertEqual({}, {k: v for k, v in got.items() if v})
        self.assertIn("Other 2026-11-24", other)       # 02:00 belongs to the night before (Pacific)

    def test_show_start_reads_the_folder_name(self):
        self.assertEqual(ts("20261124-212149"), show_start("20261124-212149"))
        self.assertIsNone(show_start("guest-uploads"))


class WorkLeftTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def put(self, rel, n=5):
        p = os.path.join(self.d, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"y" * n)
        return p

    def test_a_show_with_only_its_own_notes_left_has_nothing_to_send(self):
        self.put("manifest.json"); self.put("vs-manifest.json")
        self.assertFalse(work_left(self.d, {}, {}))

    def test_a_video_or_audio_not_yet_sent_is_work(self):
        self.put("usb.ts")
        self.assertTrue(work_left(self.d, {}, {}))
        p = self.put("Show Audio/Ch01.wav")
        self.assertTrue(work_left(self.d, {}, {"usb.ts": [5, os.path.getmtime(os.path.join(self.d, "usb.ts"))]}))   # the WAV is not sent
        rec = {"usb.ts": [5, os.path.getmtime(os.path.join(self.d, "usb.ts"))], "Show Audio/Ch01.wav": [5, os.path.getmtime(p)]}
        self.assertFalse(work_left(self.d, {}, rec))

    def test_a_phone_file_of_the_show_is_work_until_sent(self):
        p = self.put("../phones/8a/VS_1.mp4")
        self.assertTrue(work_left(self.d, {"Phones/8a/VS_1.mp4": p}, {}))
        self.assertFalse(work_left(self.d, {"Phones/8a/VS_1.mp4": p}, {"Phones/8a/VS_1.mp4": [5, os.path.getmtime(p)]}))

    def test_sent_to_a_non_archive_counts_as_done_only_while_no_archive_is_there(self):
        p = self.put("usb.ts")
        rec = {"usb.ts": [5, os.path.getmtime(p), False]}
        self.assertFalse(work_left(self.d, {}, rec, archive=False))
        self.assertTrue(work_left(self.d, {}, rec, archive=True))
        self.assertFalse(work_left(self.d, {}, {"usb.ts": [5, os.path.getmtime(p), True]}, archive=True))

    def test_a_record_from_before_the_archive_mark_goes_again_when_the_archive_is_there(self):
        p = self.put("usb.ts")
        self.assertTrue(work_left(self.d, {}, {"usb.ts": [5, os.path.getmtime(p)]}, archive=True))
        self.assertFalse(work_left(self.d, {}, {"usb.ts": [5, os.path.getmtime(p)]}, archive=False))

    def test_a_file_that_changed_since_it_was_sent_is_work_again(self):
        p = self.put("usb.ts", 5)
        rec = {"usb.ts": [5, os.path.getmtime(p)]}
        self.put("usb.ts", 9)
        self.assertTrue(work_left(self.d, {}, rec))


if __name__ == "__main__":
    unittest.main()


class RetryDelayTests(unittest.TestCase):
    """2026-11-25: show.json is tiny and the Mac files nothing of a set without it, so it must not wait minutes after one failed try."""

    def test_the_show_file_is_tried_again_in_seconds_however_many_times_it_failed(self):
        from vsapp import autosend
        for tries in (1, 2, 5, 12):
            self.assertLessEqual(autosend.retry_delay("show.json", tries), 10)

    def test_a_big_file_still_waits_longer_each_time_up_to_an_hour(self):
        from vsapp import autosend
        self.assertEqual([60, 120, 240], [autosend.retry_delay("Phones/x/VS_1.mp4", n) for n in (1, 2, 3)])
        self.assertEqual(3600, autosend.retry_delay("Phones/x/VS_1.mp4", 20))
