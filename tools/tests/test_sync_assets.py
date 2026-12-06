import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import sync_assets as sa


def touch(p, t=None):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "wb").write(b"x")
    if t:
        os.utime(p, (t, t))
    return p


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.src, self.dst = tempfile.mkdtemp(), tempfile.mkdtemp()

    def test_images_become_logos_and_videos_become_loops(self):
        touch(os.path.join(self.src, "LogoNeon.png")); touch(os.path.join(self.src, "sub", "Backdrop Video.mov"))
        touch(os.path.join(self.src, "notes.pdf")); touch(os.path.join(self.src, ".DS_Store"))
        plan = sa.plan([self.src], self.dst)
        self.assertEqual([("logos", "LogoNeon.ts"), ("loops", "Backdrop Video.ts")],
                         [(os.path.basename(os.path.dirname(o)), os.path.basename(o)) for _, o in plan])

    def test_a_single_file_works_too(self):
        f = touch(os.path.join(self.src, "LogoNeon.png"))
        self.assertEqual(1, len(sa.plan([f], self.dst)))

    def test_already_converted_and_unchanged_is_skipped(self):
        f = touch(os.path.join(self.src, "LogoNeon.png"), t=time.time() - 100)
        touch(os.path.join(self.dst, "logos", "LogoNeon.ts"))
        self.assertEqual([], sa.plan([f], self.dst))
        os.utime(f, None)                                   # source changed after the clip was made
        os.utime(os.path.join(self.dst, "logos", "LogoNeon.ts"), (time.time() - 50, time.time() - 50))
        self.assertEqual(1, len(sa.plan([f], self.dst)))

    def test_video_command_is_short_and_small(self):
        cmd = sa.video_cmd("in.mov", "out.ts", seconds=60)
        self.assertIn("60", cmd); self.assertIn("4M", cmd); self.assertEqual("out.ts", cmd[-1])


if __name__ == "__main__":
    unittest.main()


class BounceIsOptInTests(unittest.TestCase):
    """2026-11-19: only the loops named get forward-then-backward (The Band first); the rest play as they are."""
    def test_only_named_loops_are_bounced(self):
        import tempfile
        d = tempfile.mkdtemp(); loops = os.path.join(d, "loops"); os.makedirs(loops)
        for n in ("The Band Video Backdrop.ts", "Other.ts"):
            open(os.path.join(loops, n), "wb").write(b"x")
        done = []
        orig = sa.A.boomerang
        sa.A.boomerang = lambda p, ffmpeg="ffmpeg": done.append(os.path.basename(p)) or True
        try:
            sa.bounce_loops(d, ["The Band"])
            sa.bounce_loops(d, [])
        finally:
            sa.A.boomerang = orig
        self.assertEqual(["The Band Video Backdrop.ts"], done)
