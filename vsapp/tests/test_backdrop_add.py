import os
import shutil
import subprocess
import time
import unittest

from vsapp import assets

FFMPEG = shutil.which("ffmpeg")


class BackdropTests(unittest.TestCase):
    def setUp(self):
        from vsapp.tests.test_app import AppTests
        self.t = AppTests("setUp"); self.t.setUp(); self.addCleanup(self.t.tearDown)
        self.app = self.t.app
        os.makedirs(os.path.join(self.app.assets_dir, "Band", "loops"))
        self.app.reload_assets(); self.app.set_band("Band")

    def wait(self, cond, secs=60):
        end = time.time() + secs
        while time.time() < end and not cond():
            time.sleep(0.2)
        return cond()

    def test_it_only_works_in_the_mac_app_on_a_real_video_for_a_band(self):
        with self.assertRaises(ValueError):
            self.app.add_backdrop("/nope.mov")                    # not the Mac app (filters_ok False)
        self.app.filters_ok = True
        with self.assertRaises(ValueError):
            self.app.add_backdrop("/nope.mov")
        self.app.s["band"] = None
        with self.assertRaises(ValueError):
            self.app.add_backdrop("/nope.mov")

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_the_bundled_backdrop_plays_forward_then_backward(self):
        out = os.path.join(self.t.dir, "Moving backdrop.ts")
        self.app.s["size"] = "720p"
        assets.make_default_loop(out, FFMPEG, "720p")
        self.assertTrue(os.path.exists(out + ".bounce"))
        self.assertGreater(assets._probe_seconds(out, FFMPEG), 15)          # 10 s forward + 10 s back

    def test_the_green_screen_has_its_own_set_apart_from_the_backdrop(self):
        self.app.filters_ok = True
        for n in ("a", "b"):
            open(os.path.join(self.app.assets_dir, "Band", "loops", n + ".ts"), "wb").write(b"x")
        self.app.reload_assets()
        ids = [x["id"] for x in assets.sources(self.app.assets, "Band")]
        self.assertGreaterEqual(len(ids), 2)
        self.app.set_backdrop_set([ids[0]])
        self.assertEqual([ids[0]], self.app._gs_set())                    # nothing chosen for the green screen: it follows the backdrop
        self.app.set_greenscreen_set([ids[1]])
        self.assertEqual([ids[1]], self.app._gs_set())
        self.assertEqual([ids[0]], self.app._backdrop_set())              # choosing one does not move the other
        self.assertEqual([ids[1]], self.app.greenscreen_state()["set"])
        with self.assertRaises(ValueError):
            self.app.set_greenscreen_set(["nope.ts"])
        with self.assertRaises(ValueError):
            self.app.set_greenscreen_set([])

    def test_an_old_saved_backdrop_choice_reads_as_picture_or_video(self):
        self.app.s["greenscreen"] = {"bg": "logo"}
        self.assertEqual("clip", self.app.greenscreen_state()["bg"])

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_dropped_video_becomes_a_loop_with_a_photo_and_joins_the_set(self):
        self.app.filters_ok = True
        self.app.s["size"] = "720p"
        src = os.path.join(self.t.dir, "my clip.mov")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30", "-t", "2", src], check=True, stdin=subprocess.DEVNULL)
        self.app.add_backdrop(src)
        self.assertTrue(self.wait(lambda: not self.app._bd_adding and "loops/my clip.ts" in self.app._backdrop_set()))
        d = os.path.join(self.app.assets_dir, "Band", "loops")
        self.assertTrue(os.path.isfile(os.path.join(d, "my clip.ts"))); self.assertTrue(os.path.isfile(os.path.join(d, "my clip.jpg")))
        self.assertIn("loops/my clip.ts", self.app.state()["backdrop"]["set"])
        self.assertTrue(os.path.isfile(src))                      # the user's own file is only read

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_odd_files_a_picture_a_gif_and_a_tall_59_94_fps_video_all_become_stage_size_loops(self):
        self.app.filters_ok = True
        self.app.s["size"] = "720p"
        made = {}
        for name, args in (("pic.png", ["-f", "lavfi", "-i", "testsrc=s=500x300", "-frames:v", "1"]),
                           ("anim.gif", ["-f", "lavfi", "-i", "testsrc=s=200x200:r=10", "-t", "1"]),
                           ("tall.mp4", ["-f", "lavfi", "-i", "testsrc=s=720x1280:r=60000/1001", "-t", "2", "-c:v", "mpeg4"])):
            made[name] = os.path.join(self.t.dir, name)
            subprocess.run([FFMPEG, "-v", "error", "-y"] + args + [made[name]], check=True, stdin=subprocess.DEVNULL)
        for name in made:
            self.app.add_backdrop(made[name])
            self.assertTrue(self.wait(lambda: not self.app._bd_adding), name)
        ids = self.app._backdrop_set()
        for stem in ("pic", "anim", "tall"):
            self.assertIn(f"loops/{stem}.ts", ids)
            out = os.path.join(self.app.assets_dir, "Band", "loops", stem + ".ts")
            r = subprocess.run([os.path.join(os.path.dirname(FFMPEG), "ffprobe") if os.path.exists(os.path.join(os.path.dirname(FFMPEG), "ffprobe")) else "ffprobe", "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=width,height,r_frame_rate", "-of", "csv=p=0", out], capture_output=True, text=True)
            self.assertEqual({"1280,720,30/1"}, set(r.stdout.split()), stem)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_band_with_no_video_gets_the_generic_moving_backdrop_once(self):
        self.app.filters_ok = True
        self.app.s["size"] = "720p"
        self.app.seed_default_backdrop()
        self.assertTrue(self.wait(lambda: "loops/Moving backdrop.ts" in self.app._backdrop_set(), 90))
        self.assertTrue(self.app.s["backdrop_seeded"]["Band"])
        out = os.path.join(self.app.assets_dir, "Band", "loops", "Moving backdrop.ts")
        self.assertTrue(os.path.getsize(out) > 10_000)
        self.assertLess(os.path.getsize(out), 12_000_000)
        os.remove(out); self.app.reload_assets()
        self.app.seed_default_backdrop(); time.sleep(0.5)
        self.assertFalse(os.path.exists(out))                      # a removed one stays removed

    def test_the_command_for_the_generic_loop_has_no_words_or_logo(self):
        c = " ".join(assets.default_loop_cmd("/x/out.ts", "ffmpeg", "1080p"))
        self.assertIn("gradients=s=1920x1080", c); self.assertNotIn("drawtext", c)


if __name__ == "__main__":
    unittest.main()
