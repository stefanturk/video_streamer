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
        self.assertEqual("", textlogo.make("Rourke", self.d, FFMPEG, seconds=2))
        b = os.path.join(self.d, "Rourke")
        png, ts, jpg = os.path.join(b, "corner-logo.png"), os.path.join(b, "logos", "Rourke.ts"), os.path.join(b, "logos", "Rourke.jpg")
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
            textlogo.make("Rourke", d, "ffmpeg", seconds=1)
        card = [a for a in calls if "libx264" in a]
        self.assertEqual(1, len(card))
        i = card[0].index("-bf")
        self.assertEqual("0", card[0][i + 1])


class NoFfmpegTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)

    def test_no_ffmpeg_says_why_and_leaves_nothing_half_made(self):
        self.assertNotEqual("", textlogo.make("Rourke", self.d, "/nonexistent/ffmpeg", seconds=1))
        self.assertFalse(os.path.exists(os.path.join(self.d, "Rourke")))


class ScanTests(unittest.TestCase):
    def test_a_real_bands_own_folder_wins_over_a_made_one(self):
        a, m = tempfile.mkdtemp(), tempfile.mkdtemp()
        for root, band in ((a, "Band A"), (m, "Band A"), (m, "Rourke")):
            os.makedirs(os.path.join(root, band, "logos")); open(os.path.join(root, band, "logos", "x.ts"), "wb").close()
        got = scan_all([a, m])
        self.assertTrue(got["Band A"]["logos"][0].startswith(a)); self.assertTrue(got["Rourke"]["logos"][0].startswith(m))
        self.assertEqual(a, got["Band A"]["dir"]); self.assertEqual(m, got["Rourke"]["dir"])


if __name__ == "__main__":
    unittest.main()
