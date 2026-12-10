import os
import shutil
import subprocess
import time
import unittest

from vsapp import assets

FFMPEG = shutil.which("ffmpeg")


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").write(data)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        from vsapp.tests.test_app import AppTests
        self.t = AppTests("setUp"); self.t.setUp(); self.addCleanup(self.t.tearDown)
        self.app = self.t.app
        self.app.filters_ok = True
        self.app.trash_dir = os.path.join(self.t.dir, "Trash")
        self.loops = os.path.join(self.app.assets_dir, "Band", "loops")
        for n in ("a", "b"):
            touch(os.path.join(self.loops, n + ".ts")); touch(os.path.join(self.loops, n + ".jpg"))
        self.app.reload_assets(); self.app.set_band("Band")
        self.app.set_backdrop_set(["loops/a.ts", "loops/b.ts"])

    def ids(self):
        return [x["id"] for x in self.app._sources()]

    def test_it_only_works_in_the_mac_app_on_a_video(self):
        self.app.filters_ok = False
        with self.assertRaises(ValueError):
            self.app.rename_backdrop("loops/a.ts", "z")
        self.app.filters_ok = True
        with self.assertRaises(ValueError):
            self.app.remove_backdrop("loops/nope.ts")

    def test_rename_moves_the_clip_its_photo_and_every_set_that_lists_it(self):
        self.app.set_greenscreen_set(["loops/a.ts"])
        nid = self.app.rename_backdrop("loops/a.ts", "Stage left")
        self.assertEqual("loops/Stage left.ts", nid)
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "Stage left.ts")))
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "Stage left.jpg")))
        self.assertFalse(os.path.exists(os.path.join(self.loops, "a.ts")))
        self.assertIn("loops/Stage left.ts", self.app._backdrop_set())
        self.assertEqual(["loops/Stage left.ts"], self.app._gs_set())
        self.assertIn("loops/Stage left.ts", self.ids())

    def test_rename_never_overwrites_another_clip(self):
        nid = self.app.rename_backdrop("loops/a.ts", "b")
        self.assertEqual("loops/b 2.ts", nid)
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "b.ts")))
        with self.assertRaises(ValueError):
            self.app.rename_backdrop("loops/b.ts", "  ..  ")

    def test_remove_goes_to_the_trash_and_the_sets_never_end_up_empty(self):
        self.app.remove_backdrop("loops/a.ts")
        self.assertTrue(os.path.isfile(os.path.join(self.t.dir, "Trash", "a.ts")))
        self.assertTrue(os.path.isfile(os.path.join(self.t.dir, "Trash", "a.jpg")))
        self.assertEqual(["loops/b.ts"], self.app._backdrop_set())
        self.app.remove_backdrop("loops/b.ts")
        self.assertEqual([], self.app._backdrop_set())              # nothing left to show: the page says so, nothing breaks
        touch(os.path.join(self.loops, "a.ts")); self.app.reload_assets()
        self.app.remove_backdrop("loops/a.ts")
        self.assertTrue(os.path.isfile(os.path.join(self.t.dir, "Trash", "2 a.ts")))   # a second one with the same name does not overwrite

    def test_removing_the_one_on_the_air_picks_another(self):
        self.app._bd_id = "loops/a.ts"; self.app._bd_on = True
        self.app.remove_backdrop("loops/a.ts")
        self.assertEqual("loops/b.ts", self.app._bd_id)

    def test_sharing_moves_a_video_to_every_band_and_back(self):
        touch(os.path.join(self.app.assets_dir, "Other", "loops", "o.ts"))
        self.app.reload_assets()
        self.app.set_band("Other"); self.app.set_backdrop_set(["loops/o.ts"]); self.app.set_band("Band")
        nid = self.app.share_backdrop("loops/a.ts", True)
        self.assertEqual("shared/a.ts", nid)
        self.assertTrue(os.path.isfile(os.path.join(self.app.shared_dir, "a.ts")))
        self.assertTrue(os.path.isfile(os.path.join(self.app.shared_dir, "a.jpg")))
        self.assertIn("shared/a.ts", self.app._backdrop_set())
        self.app.set_band("Other")
        self.assertIn("shared/a.ts", self.ids())                        # the other band lists it, unticked until picked
        self.assertNotIn("shared/a.ts", self.app._backdrop_set())
        self.app.set_backdrop_set(["shared/a.ts"])
        self.app.set_band("Band")
        back = self.app.share_backdrop("shared/a.ts", False)            # only this band again: the other band loses it
        self.assertEqual("loops/a.ts", back)
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "a.ts")))
        self.app.set_band("Other")
        self.assertNotIn("shared/a.ts", self.ids())
        self.assertEqual(["loops/o.ts"], self.app._backdrop_set())

    def test_a_shared_one_can_be_renamed_and_removed(self):
        self.app.share_backdrop("loops/a.ts", True)
        nid = self.app.rename_backdrop("shared/a.ts", "Venue")
        self.assertEqual("shared/Venue.ts", nid)
        self.assertIn("shared/Venue.ts", self.app._backdrop_set())
        self.app.remove_backdrop("shared/Venue.ts")
        self.assertNotIn("shared/Venue.ts", self.ids())
        self.assertTrue(os.path.isfile(os.path.join(self.t.dir, "Trash", "Venue.ts")))

    def test_state_says_what_each_tile_can_do_and_what_is_happening(self):
        self.app.share_backdrop("loops/a.ts", True)
        st = self.app.state()
        a = next(x for x in st["sources"] if x["id"] == "shared/a.ts")
        self.assertTrue(a["shared"]); self.assertFalse(a["bounce"]); self.assertTrue(a["can_bounce"])
        self.assertEqual("", st["backdrop"]["busy"])

    def test_a_clip_made_forward_and_back_without_its_original_cannot_go_back(self):
        touch(os.path.join(self.loops, "a.ts.bounce"))
        with self.assertRaises(ValueError):
            self.app.set_backdrop_bounce("loops/a.ts", False)
        self.assertFalse(assets.can_bounce(os.path.join(self.loops, "a.ts")))
        a = next(x for x in self.app.state()["sources"] if x["id"] == "loops/a.ts")
        self.assertTrue(a["bounce"]); self.assertFalse(a["can_bounce"])

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_forward_and_back_can_be_switched_on_and_off(self):
        clip = os.path.join(self.loops, "real.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30", "-t", "2", "-c:v", "libx264", "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p", "-f", "mpegts", clip], check=True, stdin=subprocess.DEVNULL)
        self.app.reload_assets()
        self.app.engine.pull_ffmpeg = FFMPEG
        self.app.set_backdrop_bounce("loops/real.ts", True)
        end = time.time() + 60
        while time.time() < end and (self.app._bd_adding or not os.path.exists(clip + ".bounce")):
            time.sleep(0.2)
        self.assertTrue(os.path.exists(clip + ".bounce")); self.assertTrue(os.path.exists(clip + ".fwd"))
        self.assertGreater(assets._probe_seconds(clip, FFMPEG), 3.5)           # 2 s forward + 2 s back
        self.app.set_backdrop_bounce("loops/real.ts", False)
        self.assertFalse(os.path.exists(clip + ".bounce")); self.assertFalse(os.path.exists(clip + ".fwd"))
        self.assertLess(assets._probe_seconds(clip, FFMPEG), 2.5)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_video_longer_than_ten_minutes_is_cut_and_a_shorter_one_kept_whole(self):
        self.app.s["size"] = "720p"; self.app.engine.pull_ffmpeg = FFMPEG
        src = os.path.join(self.t.dir, "long.mov")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=5", "-t", "75", src], check=True, stdin=subprocess.DEVNULL)
        old = assets.MAX_VIDEO_SECONDS
        assets.MAX_VIDEO_SECONDS = 40                                            # stand in for 10 minutes
        self.addCleanup(setattr, assets, "MAX_VIDEO_SECONDS", old)
        self.app.add_backdrop(src)
        end = time.time() + 120
        while time.time() < end and (self.app._bd_adding or "loops/long.ts" not in self.app._backdrop_set()):
            time.sleep(0.3)
        self.assertAlmostEqual(40, assets._probe_seconds(os.path.join(self.loops, "long.ts"), FFMPEG), delta=2)
        assets.MAX_VIDEO_SECONDS = 600
        src2 = os.path.join(self.t.dir, "short.mov")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=5", "-t", "45", src2], check=True, stdin=subprocess.DEVNULL)
        self.app.add_backdrop(src2)
        end = time.time() + 120
        while time.time() < end and (self.app._bd_adding or "loops/short.ts" not in self.app._backdrop_set()):
            time.sleep(0.3)
        self.assertAlmostEqual(45, assets._probe_seconds(os.path.join(self.loops, "short.ts"), FFMPEG), delta=2)   # longer than the old 30 s cut


class LibraryHttpTests(unittest.TestCase):
    """The four file-changing calls work from the Mac's own page only, and the page offers press-and-hold."""

    def setUp(self):
        import http.client
        import json
        import tempfile
        from vsapp.app import App
        from vsapp.registry import Registry
        from vsapp.server import serve
        from vsapp.tests.test_app import FakeAudio, FakeEngine
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"))
        self.app.filters_ok = True; self.app.trash_dir = os.path.join(self.dir, "Trash")
        touch(os.path.join(self.dir, "assets", "Band", "loops", "a.ts"))
        self.app.reload_assets(); self.app.set_band("Band")
        self.srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]
        self.http, self.json = http, json

    def post(self, path, body):
        c = self.http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", path, self.json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse(); data = r.read(); c.close()
        return r.status, data

    def test_rename_share_and_remove_work_over_http_from_this_computer(self):
        self.assertEqual(200, self.post("/api/backdrop_rename", {"id": "loops/a.ts", "name": "Front"})[0])
        self.assertEqual(200, self.post("/api/backdrop_share", {"id": "loops/Front.ts", "shared": True})[0])
        self.assertIn("shared/Front.ts", [x["id"] for x in self.app._sources()])
        self.assertEqual(200, self.post("/api/backdrop_remove", {"id": "shared/Front.ts"})[0])
        self.assertTrue(os.path.isfile(os.path.join(self.dir, "Trash", "Front.ts")))

    def test_a_wrong_move_is_undone_over_http_and_there_is_one_undo_only(self):
        self.assertEqual(200, self.post("/api/backdrop_share", {"id": "loops/a.ts", "shared": True})[0])
        self.assertIn("every band", self.app.state()["backdrop"]["undo"])
        self.assertEqual(200, self.post("/api/backdrop_undo", {})[0])
        self.assertIn("loops/a.ts", [x["id"] for x in self.app._sources()])
        self.assertEqual(400, self.post("/api/backdrop_undo", {})[0])                     # nothing left to undo

    def test_a_bad_id_is_a_plain_400_not_a_crash(self):
        for path, body in (("/api/backdrop_rename", {"id": "../../x", "name": "y"}), ("/api/backdrop_remove", {}), ("/api/backdrop_share", {"id": "nope"}),
                           ("/api/backdrop_bounce", {"id": "logos/x.ts", "on": True})):
            self.assertEqual(400, self.post(path, body)[0], path)

    def test_the_page_offers_press_and_hold_and_refreshes_when_a_video_is_ready(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")).read()
        for needle in ("/api/backdrop_rename", "/api/backdrop_remove", "/api/backdrop_share", "/api/backdrop_bounce", "/api/backdrop_undo", 'data-zone="shared"', 'draggable="true"', "ondrop", "onpointerdown", "oncontextmenu", "bdState() !== bdSig",
                       "up to 10 minutes"):
            self.assertIn(needle, src)
        self.assertNotIn("30 seconds", src.split("function openBackdrops")[1].split("function openBdMenu")[0])



class LibraryUndoTests(unittest.TestCase):
    """Taking back a wrong move, add, rename or removal (2026-12-09)."""
    setUp, ids = LibraryTests.setUp, LibraryTests.ids

    def test_a_move_to_every_band_can_be_taken_back_with_its_ticks(self):
        self.app.set_greenscreen_set(["loops/a.ts"])
        nid = self.app.share_backdrop("loops/a.ts", True)
        self.assertIn("every band", self.app.state()["backdrop"]["undo"])
        self.app.undo_backdrop()
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "a.ts")))
        self.assertFalse(os.path.exists(os.path.join(self.app.shared_dir, "a.ts")))
        self.assertIn("loops/a.ts", self.app._backdrop_set()); self.assertEqual(["loops/a.ts"], self.app._gs_set())
        self.assertEqual("", self.app.state()["backdrop"]["undo"])            # one undo, then nothing
        with self.assertRaises(ValueError):
            self.app.undo_backdrop()

    def test_moving_back_to_this_band_only_can_be_undone_and_the_other_band_keeps_its_tick(self):
        touch(os.path.join(self.app.assets_dir, "Other", "loops", "o.ts")); self.app.reload_assets()
        self.app.share_backdrop("loops/a.ts", True)
        self.app.set_band("Other"); self.app.set_backdrop_set(["shared/a.ts"]); self.app.set_band("Band")
        self.app.share_backdrop("shared/a.ts", False)
        self.app.set_band("Other"); self.assertNotIn("shared/a.ts", self.app._backdrop_set()); self.app.set_band("Band")
        self.app.undo_backdrop()
        self.app.set_band("Other")
        self.assertEqual(["shared/a.ts"], self.app._backdrop_set())

    def test_a_removal_is_taken_back_from_the_trash(self):
        self.app.remove_backdrop("loops/a.ts")
        self.assertEqual("Moved a to the Trash", self.app.state()["backdrop"]["undo"])
        self.app.undo_backdrop()
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "a.ts"))); self.assertTrue(os.path.isfile(os.path.join(self.loops, "a.jpg")))
        self.assertFalse(os.path.exists(os.path.join(self.t.dir, "Trash", "a.ts")))
        self.assertIn("loops/a.ts", self.app._backdrop_set())

    def test_a_rename_is_taken_back(self):
        self.app.rename_backdrop("loops/a.ts", "Stage left")
        self.app.undo_backdrop()
        self.assertTrue(os.path.isfile(os.path.join(self.loops, "a.ts"))); self.assertFalse(os.path.exists(os.path.join(self.loops, "Stage left.ts")))
        self.assertIn("loops/a.ts", self.app._backdrop_set())

    def test_an_added_one_is_taken_back_to_the_trash_and_the_offer_runs_out(self):
        touch(os.path.join(self.loops, "n.ts")); self.app.reload_assets()
        self.app._lib_undo("Added n", kind="add", id="loops/n.ts")
        self.app.undo_backdrop()
        self.assertFalse(os.path.exists(os.path.join(self.loops, "n.ts"))); self.assertTrue(os.path.isfile(os.path.join(self.t.dir, "Trash", "n.ts")))
        self.app.rename_backdrop("loops/b.ts", "z")
        self.app.now = lambda: time.time() + self.app.UNDO_S + 5
        self.assertEqual("", self.app.backdrop_undo_label())
        with self.assertRaises(ValueError):
            self.app.undo_backdrop()


if __name__ == "__main__":
    unittest.main()
