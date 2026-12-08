import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

from vsapp.overlay import LogoStage, corner_logo_path, default_encoder, enable_command, logo_cmd

FFMPEG = shutil.which("ffmpeg")


class CommandTests(unittest.TestCase):
    def test_the_picture_comes_in_on_its_own_fd_and_stdin_is_left_for_commands(self):
        c = logo_cmd("ffmpeg", 7, "/a/corner-logo.png", encoder="libx264")
        self.assertIn("/dev/fd/7", c); self.assertNotIn("pipe:7", c)      # ffmpeg stops listening for typed commands when an input is called pipe:
        self.assertNotIn("-nostdin", c)                       # ffmpeg only listens for typed commands without it

    def test_the_overlay_starts_hidden_and_is_named_so_it_can_be_told(self):
        graph = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264")[logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264").index("-filter_complex") + 1]
        self.assertIn("overlay@lg=", graph); self.assertIn("enable=0", graph)

    def test_logo_is_scaled_and_converted_once_not_per_frame(self):
        s = " ".join(logo_cmd("ffmpeg", 7, "/a/l.png", width=330, encoder="libx264"))
        self.assertIn("scale=330:-1", s); self.assertIn("loop=loop=-1:size=1", s); self.assertIn("format=yuva420p", s)

    def test_the_logo_sits_tight_in_the_bottom_left_corner(self):
        s = " ".join(logo_cmd("ffmpeg", 7, "/a/l.png", width=330, encoder="libx264"))
        self.assertIn("overlay@lg=x=20:y=H-h-20:", s)               # 2026-11-25 (the owner): fully in the corner, not 99 px in

    def test_the_encoder_is_hardware_on_both_machines(self):
        self.assertEqual("h264_videotoolbox", default_encoder("darwin"))
        self.assertEqual("h264_v4l2m2m", default_encoder("linux"))
        self.assertIn("h264_v4l2m2m", logo_cmd("ffmpeg", 7, "/a/l.png", encoder=default_encoder("linux")))

    def test_the_encoder_is_told_the_frame_rate_not_left_to_guess(self):
        """2026-11-24 on the Pi: with a 32 KB probe ffmpeg often can't guess the rate, the Pi's encoder is then started with none and
        refuses ("output set status ON failed: err=No such process", dmesg "Failed enabling i/p port, ret -3"), so Logo never showed.
        Saying 30 fps fixed it 3 of 3 (90 frames in, 90 out)."""
        for enc in ("h264_v4l2m2m", "h264_videotoolbox", "libx264"):
            c = logo_cmd("ffmpeg", 7, "/a/l.png", encoder=enc)
            self.assertEqual("30", c[c.index("-r") + 1], enc)
            self.assertLess(c.index("-map"), c.index("-r"), "an output option, after the inputs")

    def test_the_typed_command_is_the_key_then_one_line(self):
        self.assertEqual(b"coverlay@lg -1 enable 1\n", enable_command(True))
        self.assertEqual(b"coverlay@lg -1 enable 0\n", enable_command(False))
        self.assertEqual(b"Coverlay@lg 2.500 enable 1\n", enable_command(True, 2.5))        # held until the picture reaches 2.5 s

    def test_a_band_without_a_corner_logo_file_has_none(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        os.makedirs(os.path.join(d, "The Band"))
        self.assertIsNone(corner_logo_path(d, "The Band")); self.assertIsNone(corner_logo_path(d, None))
        open(os.path.join(d, "The Band", "corner-logo.png"), "wb").close()
        self.assertEqual(os.path.join(d, "The Band", "corner-logo.png"), corner_logo_path(d, "The Band"))


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class StageTests(unittest.TestCase):
    """The real ffmpeg: a dark noisy picture (a busy stream, like a camera, so ffmpeg's probe fills at once) goes in for 6 s; the logo (a white block) is on for the middle 2 s, and only then."""

    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.logo = os.path.join(self.d, "l.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=white:s=100x60,format=rgba", "-frames:v", "1", self.logo], check=True)
        self.src = os.path.join(self.d, "in.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=640x360:r=30,noise=alls=40:allf=t", "-t", "6", "-c:v", "libx264", "-g", "15",
                        "-bf", "0", "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", self.src], check=True)

    def bright_at(self, path, t):
        r = subprocess.run([FFMPEG, "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-vf", "crop=60:30:30:300,format=gray", "-f", "rawvideo", "-"],
                           capture_output=True, check=True)
        return sum(r.stdout) / max(1, len(r.stdout))

    def frames(self):
        from vsswitch.core import Splitter
        sp = Splitter(); fr = sp.feed(open(self.src, "rb").read()) + sp.flush()
        return [f for f in fr if f.pts is not None]

    def test_the_logo_comes_and_goes_on_the_frame_of_the_cut_without_a_break_in_the_stream(self):
        got = []
        st = LogoStage(FFMPEG, self.logo, got.append, width=100, encoder="libx264")
        st.start(); self.addCleanup(st.close)
        fr = self.frames()
        self.assertGreater(len(fr), 150)
        pts0 = fr[0].pts
        for i, f in enumerate(fr):
            # the cut is announced when the frame is handed over, like the engine does; ffmpeg is allowed to be far behind
            if i == 60:
                st.set_visible(True, f.pts)
            if i == 120:
                st.set_visible(False, f.pts)
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            time.sleep(1 / 30)                                   # real time, as a live program arrives
        time.sleep(2.0)
        out = os.path.join(self.d, "out.ts"); open(out, "wb").write(b"".join(got))
        r = subprocess.run([FFMPEG, "-v", "error", "-i", out, "-vf", "crop=60:30:30:300,format=gray,scale=1:1", "-f", "rawvideo", "-"], capture_output=True, check=True)
        v = list(r.stdout)
        self.assertGreater(len(v), 150)
        self.assertEqual(0, st.restarts)                          # one ffmpeg the whole time: the stream never broke
        on = [x > 200 for x in v]
        self.assertFalse(any(on[:55])); self.assertTrue(all(on[65:115])); self.assertFalse(any(on[125:]))      # exact to a few frames at each cut

    def test_the_stages_ffmpeg_errors_are_kept_not_thrown_away(self):
        st = LogoStage(FFMPEG, os.path.join(self.d, "missing.png"), lambda b: None, encoder="libx264"); st.start(); self.addCleanup(st.close)
        for f in self.frames()[:90]:
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            if st.last_error():
                break
            time.sleep(1 / 30)
        end = time.time() + 5
        while time.time() < end and not st.last_error():
            time.sleep(0.1)
        self.assertIn("No such file", st.last_error() or "")
        self.assertEqual(st.last_error(), st.status()["last_error"])

    def test_a_fresh_stage_waits_for_a_keyframe(self):
        st = LogoStage("/no/such/ffmpeg", self.logo, lambda b: None)
        st.write(b"x" * 10, 1000, False)
        self.assertEqual(0, st._in)
        st.write(b"x" * 10, 2000, True)
        self.assertEqual((10, 2000), (st._in, st._base))

    def test_a_stage_that_gives_nothing_out_gets_bypassed(self):
        st = LogoStage("/no/such/ffmpeg", self.logo, lambda b: None, window_s=0.0, min_in_bytes=10)
        st.write(b"x" * 100); st.write(b"x" * 100)
        self.assertTrue(st.bypassed)

    def test_a_stage_that_stays_silent_for_three_windows_is_killed_so_a_fresh_one_starts(self):
        class P:
            killed = 0
            def poll(self): return None
            def kill(self): P.killed += 1
        st = LogoStage("/no/such/ffmpeg", self.logo, lambda b: None, window_s=0.0, min_in_bytes=10)
        st.proc = P()
        for _ in range(2):
            st.write(b"x" * 100)
        self.assertEqual(0, P.killed)
        st.write(b"x" * 100); st.write(b"x" * 100)
        self.assertGreaterEqual(P.killed, 1)


if __name__ == "__main__":
    unittest.main()

