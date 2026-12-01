import unittest

from vsapp.lagprobe import ArrivalBacklog, GapCounter, FrameCounter, parse_progress, pts_hold_s, stage_lag_s

PKT = 188


def video_start(pid=0x100):
    """A TS packet that starts a video PES (PUSI, payload 00 00 01 E0)."""
    p = bytearray(PKT); p[0] = 0x47; p[1] = 0x40 | (pid >> 8); p[2] = pid & 0xFF; p[3] = 0x10
    p[4:8] = b"\x00\x00\x01\xe0"
    return bytes(p)


def cont(pid=0x100):
    p = bytearray(PKT); p[0] = 0x47; p[1] = pid >> 8; p[2] = pid & 0xFF; p[3] = 0x10
    return bytes(p)


def audio_start(pid=0x101):
    p = bytearray(PKT); p[0] = 0x47; p[1] = 0x40 | (pid >> 8); p[2] = pid & 0xFF; p[3] = 0x10
    p[4:8] = b"\x00\x00\x01\xc0"
    return bytes(p)


class FrameCounterTests(unittest.TestCase):
    def test_counts_video_frames_not_audio_or_continuation_packets(self):
        c = FrameCounter()
        c.feed((video_start() + cont() + cont() + audio_start()) * 5)
        self.assertEqual(5, c.frames)

    def test_chunks_cut_anywhere_count_the_same(self):
        data = (video_start() + cont() + audio_start()) * 7
        c = FrameCounter()
        for i in range(0, len(data), 1000):           # 1000 is not a multiple of 188
            c.feed(data[i:i + 1000])
        self.assertEqual(7, c.frames)

    def test_reads_each_frames_pts(self):
        def with_pts(pts):
            p = bytearray(video_start())
            p[8:13] = b"\x00\x00\x80\x80\x05"                      # PES length 0, flags 0x80, PTS only, header length 5
            p[13] = 0x21 | ((pts >> 29) & 0x0E); p[14] = (pts >> 22) & 0xFF; p[15] = ((pts >> 14) & 0xFE) | 1
            p[16] = (pts >> 7) & 0xFF; p[17] = ((pts << 1) & 0xFE) | 1
            return bytes(p)
        c = FrameCounter()
        self.assertIsNone(c.last_pts)
        c.feed(with_pts(90000) + cont() + with_pts(8589934000))   # one second in, then near the 33-bit wrap
        self.assertEqual(8589934000, c.last_pts)
        c.feed(with_pts(3003))
        self.assertEqual(3003, c.last_pts)

    def test_finds_its_place_again_after_junk(self):
        c = FrameCounter()
        c.feed(b"\x00\x12\x34" + video_start() + video_start())
        self.assertEqual(2, c.frames)


class StageLagTests(unittest.TestCase):
    def test_frames_held_inside_a_stage_are_its_delay(self):
        self.assertAlmostEqual(2.0, stage_lag_s(frames_in=160, frames_out=100, fps=30))

    def test_never_negative_and_none_without_numbers(self):
        self.assertEqual(0.0, stage_lag_s(10, 12, 30))
        self.assertIsNone(stage_lag_s(None, 3, 30))


class ProgressTests(unittest.TestCase):
    def test_reads_the_frame_count_from_ffmpeg_progress_lines(self):
        self.assertEqual(1234, parse_progress(b"frame=1234\n"))
        self.assertIsNone(parse_progress(b"fps=30.0\n"))
        self.assertIsNone(parse_progress(b"frame=N/A\n"))


class ArrivalBacklogTests(unittest.TestCase):
    def test_a_steady_source_has_no_backlog(self):
        b = ArrivalBacklog()
        for i in range(90):
            b.add(wall=100 + i / 30, pts=i * 3000)
        self.assertAlmostEqual(0.0, b.backlog_s(), places=3)

    def test_frames_arriving_late_against_their_own_clock_show_the_delay(self):
        b = ArrivalBacklog()
        for i in range(90):
            b.add(wall=100 + i / 30, pts=i * 3000)
        for i in range(90, 120):                       # the same picture times, each arriving 1.5 s later than its pace
            b.add(wall=100 + i / 30 + 1.5, pts=i * 3000)
        self.assertAlmostEqual(1.5, b.backlog_s(), places=3)

    def test_a_jump_in_the_source_clock_starts_over(self):
        b = ArrivalBacklog()
        for i in range(30):
            b.add(wall=100 + i / 30, pts=i * 3000)
        b.add(wall=101.1, pts=50 * 90000)              # reconnect: a new clock
        self.assertAlmostEqual(0.0, b.backlog_s(), places=3)

    def test_rate_is_the_picture_clock_against_the_wall_clock(self):
        b = ArrivalBacklog()
        for i in range(30 * 70):                       # 70 s of a source whose picture clock runs 1.2% fast
            b.add(wall=100 + i / 30, pts=int(i * 3000 * 1.012))
        self.assertAlmostEqual(1.012, b.rate(), places=3)

    def test_rate_of_a_steady_source_is_one(self):
        b = ArrivalBacklog()
        for i in range(30 * 70):
            b.add(wall=100 + i / 30, pts=i * 3000)
        self.assertAlmostEqual(1.0, b.rate(), places=3)

    def test_rate_needs_a_few_seconds_before_it_says_anything(self):
        b = ArrivalBacklog()
        for i in range(30 * 3):
            b.add(wall=100 + i / 30, pts=i * 3000)
        self.assertIsNone(b.rate())

    def test_a_clock_jump_does_not_poison_the_rate(self):
        b = ArrivalBacklog()
        for i in range(30 * 40):
            b.add(wall=100 + i / 30, pts=i * 3000)
        for i in range(30 * 40):                       # reconnect: a new clock far away, then steady again
            b.add(wall=100 + 40 + i / 30, pts=5_000_000 + i * 3000)
        self.assertAlmostEqual(1.0, b.rate(), places=2)

    def test_bursty_arrival_does_not_change_the_rate(self):
        b = ArrivalBacklog()
        for i in range(30 * 70):                       # frames arrive in lumps of 15 but the clock is right
            b.add(wall=100 + (i // 15) * 0.5, pts=i * 3000)
        self.assertAlmostEqual(1.0, b.rate(), places=2)



class PtsHoldTests(unittest.TestCase):
    """2026-11-30 lab on the Pi: the mux (ffmpeg 5.1) throws away the frames it reads while starting (~1 s), so frames in minus frames
    out counted them as held for the rest of the run (lag_mux_s read 0.6/1.1/1.6 s). Its output picture time is the input's minus the
    process's first input frame's, plus 1920 (the AAC priming). The picture still inside = newest in - newest out, on that clock."""

    def test_the_hold_comes_from_the_timestamps_not_the_frame_count(self):
        first, last_in = 90000, 90000 + 30 * 3000                  # 1 s of picture written
        last_out = last_in - first + 1920 - 2 * 3000                # the last 2 frames still inside
        self.assertAlmostEqual(0.067, pts_hold_s(first, last_in, last_out), places=3)

    def test_unknown_until_both_sides_have_a_timestamp(self):
        self.assertIsNone(pts_hold_s(None, 1, 1)); self.assertIsNone(pts_hold_s(1, None, 1)); self.assertIsNone(pts_hold_s(1, 1, None))

    def test_never_negative_and_survives_the_33_bit_wrap(self):
        self.assertEqual(0.0, pts_hold_s(90000, 90000, 9000))                 # out a little past in (the priming shift): 0, not -
        first = (1 << 33) - 3000
        self.assertAlmostEqual(0.1, pts_hold_s(first, (first + 9 * 3000) & ((1 << 33) - 1), 9 * 3000 + 1920 - 3 * 3000), places=3)


if __name__ == "__main__":
    unittest.main()


class GapCounterTests(unittest.TestCase):
    def feed(self, g, t0, gaps):
        t = t0
        for d in gaps:
            t += d; g.add(t)
        return t

    def test_a_steady_source_is_not_stuttering(self):
        g = GapCounter(); t = self.feed(g, 100, [0.033] * 300)
        self.assertFalse(g.stuttering(t))

    def test_three_long_gaps_in_ten_seconds_is_stuttering_and_it_clears(self):
        g = GapCounter(); t = self.feed(g, 100, [0.033] * 30 + [0.6] + [0.033] * 30 + [0.7] + [0.033] * 30 + [0.5] + [0.033] * 10)
        self.assertTrue(g.stuttering(t))
        self.assertFalse(g.stuttering(t + 15))

    def test_a_restart_gap_is_not_a_stutter(self):
        g = GapCounter(); t = self.feed(g, 100, [0.033] * 10 + [5.0, 6.0, 7.0] + [0.033] * 10)
        self.assertFalse(g.stuttering(t))
