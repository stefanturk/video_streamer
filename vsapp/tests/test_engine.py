import os
import shutil
import tempfile
import time
import unittest

from vsapp.engine import Engine
from vsswitch.tests.test_core import FFMPEG, FFPROBE, make_source


def wait_for(cond, timeout=10.0):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.p = {}
        for c in ("red", "blue", "green"):
            cls.p[c] = os.path.join(cls.dir, c + ".ts"); make_source(cls.p[c], c, seconds=6)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def make(self):
        e = Engine(hold=1.0)
        e.define("red", "clip", path=self.p["red"]); e.define("blue", "clip", path=self.p["blue"])
        # clips are "kind clip" and would never rotate; for these tests treat them as phones
        e.sw.set_kind("red", "phone"); e.sw.set_kind("blue", "phone")
        e.start(); self.addCleanup(e.stop)
        return e

    def test_neither_receives_nothing(self):
        e = self.make()
        time.sleep(1.0)
        self.assertEqual(e.frames_in, 0)
        self.assertEqual(e.status()["current"], None)

    def test_hdmi_mode_cuts_between_angles_and_feeds_the_sink(self):
        e = self.make(); e.set_output("hdmi")
        self.assertTrue(wait_for(lambda: e.status()["current"] is not None))
        seen = set()
        self.assertTrue(wait_for(lambda: seen.add(e.status()["current"]) or len(seen) == 2, 15))
        self.assertTrue(wait_for(lambda: e.status()["sinks"]["hdmi"]["bytes"] > 3000))
        self.assertFalse(e.status()["sinks"]["stream"]["on"])

    def test_going_back_to_neither_stops_receiving(self):
        e = self.make(); e.set_output("hdmi")
        wait_for(lambda: e.frames_in > 30)
        e.set_output("neither")
        time.sleep(0.3); n = e.frames_in; time.sleep(0.6)
        self.assertEqual(e.frames_in, n)

    def test_manual_pick_through_the_engine(self):
        e = self.make(); e.set_output("hdmi"); e.set_control("manual")
        wait_for(lambda: e.status()["current"] is not None)
        e.pick("blue")
        self.assertTrue(wait_for(lambda: e.status()["current"] == "blue", 8))

    def test_undefine_removes_an_angle(self):
        e = self.make(); e.set_output("hdmi")
        wait_for(lambda: e.frames_in > 10)
        e.undefine("red"); e.undefine("blue")
        time.sleep(0.4); n = e.frames_in; time.sleep(0.5)
        self.assertEqual(e.frames_in, n)


if __name__ == "__main__":
    unittest.main()
