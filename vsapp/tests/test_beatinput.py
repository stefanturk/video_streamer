import os
import stat
import struct
import tempfile
import time
import unittest

from vsapp import beatinput as bi


class RankTests(unittest.TestCase):
    def devs(self):
        return [{"index": 0, "name": "MacBook Pro Microphone", "channels": 1}, {"index": 1, "name": "BlackHole 2ch", "channels": 2},
                {"index": 2, "name": "USB Audio Device", "channels": 2}, {"index": 3, "name": "Behringer X32", "channels": 32},
                {"index": 4, "name": "MacBook Pro Speakers", "channels": 0}, {"index": 5, "name": "Something", "channels": 2}]

    def test_the_mixer_beats_an_aux_card_beats_a_loopback_beats_the_mac_mic(self):
        r = bi.rank(self.devs())
        self.assertEqual([3, 2, 1, 0, 5], [d["index"] for d in r])
        self.assertEqual(["mixer", "aux", "mac-output", "mac-mic", "other"], [d["kind"] for d in r])

    def test_outputs_without_an_input_are_left_out_and_no_inputs_is_an_empty_list(self):
        self.assertNotIn(4, [d["index"] for d in bi.rank(self.devs())])
        self.assertEqual([], bi.rank([{"index": 0, "name": "Speakers", "channels": 0}]))

    def test_an_input_that_cannot_be_opened_is_a_message_not_a_crash(self):
        m = bi.MacInput(lambda b: None)
        was = bi.list_inputs; bi.list_inputs = lambda: (_ for _ in ()).throw(RuntimeError("no permission"))
        self.addCleanup(setattr, bi, "list_inputs", was)
        self.assertFalse(m.start()); self.assertEqual("no permission", m.error); m.stop()
        bi.list_inputs = lambda: []
        self.assertFalse(m.start()); self.assertIn("no sound input", m.error)


class TapInputTests(unittest.TestCase):
    """The app's Computer output helper (what this Mac plays): float32 stereo after a header line. A fake helper stands in for it."""

    def helper(self, body_python: str) -> str:
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = os.path.join(d, "steezy-tap")
        with open(p, "w") as f:
            f.write("#!/usr/bin/env python3\nimport sys, struct, time\nsys.stdout.write('STEEZYTAP rate=48000 ch=2 fmt=f32le\\n'); sys.stdout.flush()\n" + body_python)
        os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
        return p

    def test_blocks_come_out_as_48k_stereo_int16_and_heard_is_true(self):
        p = self.helper("w = sys.stdout.buffer\nfor _ in range(40):\n    w.write(struct.pack('<1920f', *([0.5] * 1920))); w.flush(); time.sleep(0.005)\n")
        got = []
        t = bi.TapInput(got.append, path=p)
        self.assertTrue(t.start()); self.addCleanup(t.stop)
        deadline = time.time() + 5
        while len(got) < 3 and time.time() < deadline:
            time.sleep(0.02)
        self.assertGreaterEqual(len(got), 3)
        self.assertEqual(960 * 4, len(got[0]))                                          # 960 frames x 2 channels x int16
        self.assertEqual(16383, struct.unpack("<h", got[0][:2])[0])
        self.assertTrue(t.heard); self.assertEqual(bi.TAP_NAME, t.name)

    def test_a_helper_that_only_delivers_silence_is_reported_as_refused_after_a_while(self):
        p = self.helper("w = sys.stdout.buffer\nfor _ in range(400):\n    w.write(bytes(7680)); w.flush(); time.sleep(0.005)\n")
        t = bi.TapInput(lambda b: None, path=p)
        self.assertTrue(t.start()); self.addCleanup(t.stop)
        time.sleep(0.5)
        self.assertFalse(t.heard)
        self.assertFalse(t.silent_for_good(after_s=30)); self.assertTrue(t.silent_for_good(after_s=0.1))

    def test_no_helper_or_a_helper_that_fails_is_a_message_not_a_crash(self):
        self.assertFalse(bi.TapInput(lambda b: None, path=None).start())
        p = self.helper("sys.exit(3)\n")
        t = bi.TapInput(lambda b: None, path=p)
        self.assertTrue(t.start())                                                       # it did print its header, then ended
        t.stop()
        p2 = os.path.join(os.path.dirname(p), "broken")
        with open(p2, "w") as f:
            f.write("#!/bin/sh\necho nonsense\n")
        os.chmod(p2, 0o755)
        t2 = bi.TapInput(lambda b: None, path=p2)
        self.assertFalse(t2.start()); self.assertTrue(t2.error)


if __name__ == "__main__":
    unittest.main()
