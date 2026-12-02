"""FrameWatch: counts camera frames that never arrived, from the gaps between their timestamps (2026-12-01).
The recorder's own drop counter only sees what happened AFTER bytes reached it; on a busy Pi frames were lost before that (the camera's
buffers overflowed) and the manifest still said 0 drops."""
import unittest

from vsswitch.core import FrameWatch

T30 = 3000          # 90 kHz ticks between frames at 30 fps


class FrameWatchTests(unittest.TestCase):
    def feed(self, fw, pts):
        return [fw.feed(p) for p in pts]

    def test_a_steady_30_fps_stream_loses_nothing(self):
        fw = FrameWatch()
        self.assertEqual(0, sum(self.feed(fw, [i * T30 for i in range(300)])))

    def test_a_missing_stretch_is_counted_by_its_length(self):
        fw = FrameWatch()
        self.feed(fw, [i * T30 for i in range(60)])
        self.assertEqual(5, fw.feed(60 * T30 + 5 * T30))        # 0.17 s: five frames never came
        self.assertEqual(5, fw.lost)

    def test_normal_timing_jitter_is_not_loss(self):
        fw = FrameWatch()
        t, out = 0, 0
        for i in range(300):
            t += T30 + (600 if i % 2 else -600)                  # +-20%
            out += fw.feed(t)
        self.assertEqual(0, out)

    def test_it_learns_the_cameras_own_frame_rate(self):
        fw = FrameWatch()
        self.assertEqual(0, sum(self.feed(fw, [i * 6000 for i in range(200)])))      # a 15 fps camera is not "losing" 15 fps
        self.assertEqual(3, fw.feed(199 * 6000 + 4 * 6000))

    def test_the_33_bit_timestamp_wrap_is_not_a_gap(self):
        fw = FrameWatch(); wrap = 1 << 33
        pts = [(wrap - 30 * T30 + i * T30) % wrap for i in range(60)]
        self.assertEqual(0, sum(self.feed(fw, pts)))

    def test_a_restart_or_a_long_silence_is_not_counted_as_frames(self):
        fw = FrameWatch()
        self.feed(fw, [i * T30 for i in range(60)])
        self.assertEqual(0, fw.feed(60 * T30 + 20 * 90000))      # 20 s: the camera went away (the recorder counts that as a gap)
        self.assertEqual(0, fw.feed(5 * T30))                    # the clock jumped back: start over
        self.assertEqual(0, fw.lost)

    def test_worst_gap_is_kept_in_seconds(self):
        fw = FrameWatch()
        self.feed(fw, [i * T30 for i in range(60)])
        fw.feed(59 * T30 + 15 * T30)                             # 0.5 s hole
        fw.feed(59 * T30 + 15 * T30 + 3 * T30)                   # a smaller one (2 lost)
        self.assertAlmostEqual(0.5, fw.worst_gap_s, places=2)
        self.assertEqual(14 + 2, fw.lost)

    def test_frames_without_a_timestamp_are_ignored(self):
        fw = FrameWatch()
        self.assertEqual(0, fw.feed(None))


if __name__ == "__main__":
    unittest.main()
