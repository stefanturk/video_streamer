import json
import os
import shutil
import subprocess
import tempfile
import unittest

from vsapp import assets
from vsswitch.tests.test_core import FFMPEG, FFPROBE, frames_of


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class AssetTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)

    def png(self, w, h):
        p = os.path.join(self.dir, f"logo{w}x{h}.png")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=orange:s={w}x{h}", "-frames:v", "1", p], check=True)
        return p

    def probe(self, path):
        r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate,codec_name",
                            "-of", "json", path], capture_output=True, text=True, check=True)
        return json.loads(r.stdout)["streams"][0]

    def test_square_logo_becomes_1080p30_on_black_by_default(self):
        out = assets.make_clip(self.png(400, 400), os.path.join(self.dir, "assets", "Band", "logos", "logo.ts"), seconds=3)
        s = self.probe(out)
        self.assertEqual((s["width"], s["height"], s["r_frame_rate"], s["codec_name"]), (1920, 1080, "30/1", "h264"))

    def test_clip_can_be_made_at_720p_to_match_720p_phones(self):
        s = self.probe(assets.make_clip(self.png(400, 400), os.path.join(self.dir, "l720.ts"), seconds=1, size="720p"))
        self.assertEqual((s["width"], s["height"]), (1280, 720))

    def test_clip_has_a_keyframe_every_second(self):
        out = assets.make_clip(self.png(1920, 1080), os.path.join(self.dir, "c.ts"), seconds=4)
        with open(out, "rb") as fh:
            fr = frames_of(fh.read())
        self.assertEqual(len(fr), 120)
        self.assertEqual(sum(f.key for f in fr), 4)

    def test_scan_and_logo_for(self):
        out = assets.make_clip(self.png(200, 200), os.path.join(self.dir, "assets", "The Band", "logos", "a.ts"), seconds=1)
        os.makedirs(os.path.join(self.dir, "assets", "Other"))
        a = assets.scan(os.path.join(self.dir, "assets"))
        self.assertEqual(sorted(a), sorted(["The Band", "Other"]))
        self.assertEqual(assets.logo_for(a, "The Band"), out)
        self.assertIsNone(assets.logo_for(a, "Other"))
        self.assertIsNone(assets.logo_for(a, None))
        self.assertEqual(assets.scan(os.path.join(self.dir, "missing")), {})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class BoomerangTests(unittest.TestCase):
    """2026-11-19: loop videos play forward then backward, so the loop never visibly jumps back to the start."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        self.clip = os.path.join(self.dir, "loop.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30", "-t", "3", "-c:v", "libx264", "-g", "30",
                        "-bf", "0", "-pix_fmt", "yuv420p", "-f", "mpegts", self.clip], check=True)

    def dur(self, p):
        r = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries", "stream=nb_read_frames",
                            "-of", "csv=p=0", p], capture_output=True, text=True, check=True)
        return int(r.stdout.split()[0])

    def test_the_loop_becomes_forward_then_backward_about_twice_as_long(self):
        n = self.dur(self.clip)
        assets.boomerang(self.clip, seg_s=1.0)
        m = self.dur(self.clip)
        self.assertGreaterEqual(m, 2 * n - 3); self.assertLessEqual(m, 2 * n)

    def test_doing_it_twice_does_not_double_it_again(self):
        assets.boomerang(self.clip, seg_s=1.0); m = self.dur(self.clip)
        self.assertFalse(assets.boomerang(self.clip, seg_s=1.0))
        self.assertEqual(m, self.dur(self.clip))
