"""vsapp/textlogo.py: a band typed in Files with no logo of its own gets its name as one (2026-11-25, the owner: "text version of that
name, in a relatively cool font (but cheap)"): the corner logo and a full-screen title card, like a real band's."""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from vsapp import textlogo
from vsapp.assets import scan_all

FFMPEG = shutil.which("ffmpeg")
DRAWTEXT = bool(FFMPEG) and b" drawtext " in subprocess.run([FFMPEG, "-hide_banner", "-filters"], capture_output=True).stdout


@unittest.skipUnless(DRAWTEXT, "needs an ffmpeg with drawtext (the Pi's has it; Homebrew's is built without)")
class MakeTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)

    def probe(self, p, what):
        return subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", what, "-of", "csv=p=0", p],
                              capture_output=True, text=True).stdout.strip()

    def test_a_band_gets_a_transparent_corner_logo_and_a_title_card_like_the_others(self):
        self.assertEqual("", textlogo.make("Other Band", self.d, FFMPEG, seconds=2))
        b = os.path.join(self.d, "Other Band")
        png, ts, jpg = os.path.join(b, "corner-logo.png"), os.path.join(b, "logos", "Other Band.ts"), os.path.join(b, "logos", "Other Band.jpg")
        self.assertTrue(all(os.path.isfile(p) for p in (png, ts, jpg)))
        self.assertIn("rgba", self.probe(png, "stream=pix_fmt"))                         # see-through around the letters
        self.assertEqual("h264,1920,1080,30/1", self.probe(ts, "stream=codec_name,width,height,r_frame_rate"))
        w = int(self.probe(png, "stream=width")); self.assertTrue(200 <= w <= 2400, w)    # fits its name, not a fixed wide canvas

    def test_names_with_quotes_colons_and_long_ones_still_work(self):
        self.assertEqual("", textlogo.make("Guns N' Roses: Live", self.d, FFMPEG, seconds=1))
        self.assertEqual("", textlogo.make("The Extraordinarily Long Named Band Of Tonight", self.d, FFMPEG, seconds=1))
        self.assertEqual(2, len(scan_all([self.d])))



class NoBFramesTests(unittest.TestCase):
    """2026-12-01: a made title card with B-frames made the iPad's program preview say "Program Connecting" (MediaMTX's WebRTC
    refuses B-frames) for as long as the card was on air. Every card must be made with -bf 0."""

    def test_the_title_card_is_encoded_without_b_frames(self):
        calls = []
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        with mock.patch.object(textlogo, "_run", lambda argv, cwd: calls.append(argv) or ""):
            textlogo.make("Other Band", d, "ffmpeg", seconds=1)
        card = [a for a in calls if "libx264" in a]
        self.assertEqual(1, len(card))
        i = card[0].index("-bf")
        self.assertEqual("0", card[0][i + 1])


class RemakeTests(unittest.TestCase):
    """Block 4 (2026-12-03): cards made before the -bf 0 fix still have B-frames (the iPad said "Program Connecting" while one was on air)
    and were never remade because the folder existed. A card with B-frames, or not the show's size, is remade; a good one is left alone."""

    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.calls = []

    def _made(self, band="Other Band"):
        b = os.path.join(self.d, band); os.makedirs(os.path.join(b, "logos"))
        open(os.path.join(b, "corner-logo.png"), "wb").close(); open(os.path.join(b, "logos", band + ".ts"), "wb").close()
        return b

    def make(self, probe, **kw):
        with mock.patch.object(textlogo, "_run", lambda argv, cwd: self.calls.append(argv) or ""), \
             mock.patch.object(textlogo, "_probe_card", lambda ts, ffmpeg: probe):
            return textlogo.make("Other Band", self.d, "ffmpeg", seconds=1, **kw)

    def test_a_good_card_of_the_right_size_is_left_alone(self):
        self._made(); self.assertEqual("", self.make((1920, 1080, 0)))
        self.assertEqual([], self.calls)

    def test_a_card_with_b_frames_is_made_again(self):
        self._made(); self.assertEqual("", self.make((1920, 1080, 2)))
        self.assertTrue([a for a in self.calls if "libx264" in a])

    def test_a_card_of_another_size_is_made_again_at_the_show_size(self):
        self._made(); self.assertEqual("", self.make((1920, 1080, 0), size="720p"))
        card = [a for a in self.calls if "libx264" in a][0]
        self.assertTrue(any("s=1280x720" in x for x in card), card)

    def test_a_card_that_cannot_be_probed_is_made_again(self):
        self._made(); self.assertEqual("", self.make(None))
        self.assertTrue([a for a in self.calls if "libx264" in a])

    def test_the_title_card_is_made_at_the_show_size(self):
        self.assertEqual("", self.make(None, size="720p"))
        card = [a for a in self.calls if "libx264" in a][0]
        self.assertTrue(any("s=1280x720" in x for x in card), card)
        self.assertEqual("", self.make(None)); card = [a for a in self.calls if "libx264" in a][-1]
        self.assertTrue(any("s=1920x1080" in x for x in card), card)


@unittest.skipUnless(FFMPEG and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
class RealProbeTests(unittest.TestCase):
    def test_card_ok_tells_b_frames_and_size_apart_on_real_files(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        def card(name, bf, size):
            out = os.path.join(d, name)
            r = subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=1", "-c:v", "libx264", "-g", "30",
                                "-bf", str(bf), "-pix_fmt", "yuv420p", "-f", "mpegts", out], capture_output=True)
            if r.returncode:
                self.skipTest("this ffmpeg has no libx264")
            return out
        self.assertTrue(textlogo.card_ok(card("a.ts", 0, "1280x720"), FFMPEG, "720p"))
        self.assertFalse(textlogo.card_ok(card("b.ts", 2, "1280x720"), FFMPEG, "720p"))
        self.assertFalse(textlogo.card_ok(card("c.ts", 0, "1280x720"), FFMPEG, "1080p"))
        self.assertFalse(textlogo.card_ok(os.path.join(d, "missing.ts"), FFMPEG, "1080p"))


class NoFfmpegTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)

    def test_no_ffmpeg_says_why_and_leaves_nothing_half_made(self):
        self.assertNotEqual("", textlogo.make("Other Band", self.d, "/nonexistent/ffmpeg", seconds=1))
        self.assertFalse(os.path.exists(os.path.join(self.d, "Other Band")))


class ScanTests(unittest.TestCase):
    def test_a_real_bands_own_folder_wins_over_a_made_one(self):
        a, m = tempfile.mkdtemp(), tempfile.mkdtemp()
        for root, band in ((a, "The Band"), (m, "The Band"), (m, "Other Band")):
            os.makedirs(os.path.join(root, band, "logos")); open(os.path.join(root, band, "logos", "x.ts"), "wb").close()
        got = scan_all([a, m])
        self.assertTrue(got["The Band"]["logos"][0].startswith(a)); self.assertTrue(got["Other Band"]["logos"][0].startswith(m))
        self.assertEqual(a, got["The Band"]["dir"]); self.assertEqual(m, got["Other Band"]["dir"])


if __name__ == "__main__":
    unittest.main()
