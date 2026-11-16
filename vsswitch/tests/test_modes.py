"""Switcher control modes: manual pick, hold, override (silence logo), fallback, and clip sources staying out of auto."""
import os
import random
import shutil
import tempfile
import unittest

from vsswitch.core import Switcher
from vsswitch.tests.test_core import FFMPEG, FFPROBE, frames_of, make_source


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class ModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.frames = {}
        for c in ("red", "blue", "green"):
            p = os.path.join(cls.dir, c + ".ts"); make_source(p, c, seconds=20)
            with open(p, "rb") as fh:
                cls.frames[c] = frames_of(fh.read())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def drive(self, sw, clock, seconds, names, start=0, per_tick=None):
        """Feed `names` round-robin at 30 fps for `seconds`; returns list of (time, current) samples every second."""
        samples = []
        n = int(seconds * 30)
        for i in range(start, start + n):
            if per_tick:
                per_tick(clock[0])
            for name in names:
                sw.on_frame(name, self.frames[name][i % 600])
            clock[0] += 1 / 30
            if (i - start) % 30 == 29:
                samples.append(sw.current)
        return samples

    def make(self, **kw):
        clock = [0.0]
        sw = Switcher(hold=kw.pop("hold", 2.0), now=lambda: clock[0], rng=random.Random(1), **kw)
        return sw, clock

    def test_manual_pick_cuts_to_that_angle_and_stays(self):
        sw, clock = self.make()
        sw.set_mode("manual")
        self.drive(sw, clock, 3, ["red", "blue", "green"])
        sw.pick("green")
        s = self.drive(sw, clock, 10, ["red", "blue", "green"], start=90)
        self.assertEqual(set(s[2:]), {"green"})          # at most one GOP (1 s) after the pick, then never leaves

    def test_hold_never_rotates(self):
        sw, clock = self.make()
        self.drive(sw, clock, 1, ["red", "blue"])
        first = sw.current
        sw.set_mode("hold")
        s = self.drive(sw, clock, 15, ["red", "blue"], start=30)
        self.assertEqual(set(s), {first})

    def test_hold_still_leaves_a_dead_source(self):
        sw, clock = self.make()
        self.drive(sw, clock, 1, ["red", "blue"])
        first = sw.current; other = "blue" if first == "red" else "red"
        sw.set_mode("hold")
        s = self.drive(sw, clock, 5, [other], start=30)   # `first` stops sending
        self.assertEqual(s[-1], other)

    def test_manual_pick_of_dead_angle_keeps_current(self):
        sw, clock = self.make()
        sw.set_mode("manual")
        self.drive(sw, clock, 2, ["red", "blue"])
        cur = sw.current
        sw.pick("green")                                   # green never sends
        s = self.drive(sw, clock, 6, ["red", "blue"], start=60)
        self.assertEqual(s[-1], cur)

    def test_override_wins_over_manual_and_releases(self):
        sw, clock = self.make()
        sw.set_mode("manual")
        self.drive(sw, clock, 2, ["red", "blue", "green"])
        sw.pick("red")
        self.drive(sw, clock, 3, ["red", "blue", "green"], start=60)
        sw.set_override("green")                           # silence logo
        s = self.drive(sw, clock, 4, ["red", "blue", "green"], start=150)
        self.assertEqual(s[-1], "green")
        sw.set_override(None)
        s = self.drive(sw, clock, 4, ["red", "blue", "green"], start=270)
        self.assertEqual(s[-1], "red")                     # back to the manual pick

    def test_override_that_is_not_live_is_ignored(self):
        sw, clock = self.make()
        self.drive(sw, clock, 2, ["red", "blue"])
        sw.set_override("green")
        s = self.drive(sw, clock, 3, ["red", "blue"], start=60)
        self.assertIn(s[-1], ("red", "blue"))

    def test_auto_rotation_skips_clip_sources(self):
        sw, clock = self.make(hold=1.0)
        sw.set_kind("green", "clip")
        s = self.drive(sw, clock, 20, ["red", "blue", "green"])
        self.assertNotIn("green", s[1:])

    def test_fallback_shown_when_no_phone_is_live(self):
        sw, clock = self.make()
        sw.set_kind("green", "clip"); sw.set_fallback("green")
        self.drive(sw, clock, 2, ["red", "green"])
        s = self.drive(sw, clock, 5, ["green"], start=60)  # red (the only phone) went away
        self.assertEqual(s[-1], "green")
        s = self.drive(sw, clock, 4, ["red", "green"], start=210)
        self.assertEqual(s[-1], "red")                     # phone is back: leave the fallback

    def test_status_reports_mode_and_kinds(self):
        sw, clock = self.make()
        sw.set_kind("green", "clip"); sw.set_mode("manual"); sw.set_override("green")
        st = sw.status()
        self.assertEqual((st["mode"], st["override"], st["kinds"]["green"]), ("manual", "green", "clip"))


if __name__ == "__main__":
    unittest.main()
