import os
import shutil
import subprocess
import functools
import tempfile
import time
import unittest

from vsapp import greenscreen as gsm
from vsapp.overlay import LogoStage, logo_cmd, make_black_key

FFMPEG = shutil.which("ffmpeg")


class TextTests(unittest.TestCase):
    def test_colours_are_six_hex_digits_and_become_ffmpeg_colours(self):
        self.assertEqual("0x00FF00", gsm.clean_hex("#00ff00")); self.assertEqual("0xAABBCC", gsm.clean_hex("aabbcc"))
        for bad in ("", "green", "#12345", "0xAABBCC", None):
            with self.assertRaises(ValueError):
                gsm.clean_hex(bad)

    def test_sliders_are_clamped_and_numbers_are_required(self):
        self.assertEqual(0.5, gsm.clamp(9, gsm.SIM_MIN, gsm.SIM_MAX)); self.assertEqual(0.01, gsm.clamp(-1, gsm.SIM_MIN, gsm.SIM_MAX))
        for bad in ("x", None, float("nan")):
            with self.assertRaises(ValueError):
                gsm.clamp(bad, 0, 1)

    def test_only_the_key_is_switched_and_params_change_live(self):
        self.assertEqual(b"cchromakey@gs -1 enable 1\n", gsm.enable_command(True)); self.assertEqual(b"cchromakey@gs -1 enable 0\n", gsm.enable_command(False))
        self.assertEqual([b"cchromakey@gs -1 color 0x00FF00\n", b"cchromakey@gs -1 similarity 0.250\n", b"cchromakey@gs -1 blend 0.100\n"],
                         gsm.param_commands("0x00FF00", 0.25, 0.1))

    def test_the_command_line_has_a_second_picture_input_with_its_own_probe_and_copyts_only_for_a_source_background(self):
        c = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264", gs={"bg": "aux"}, aux_fd=9)
        self.assertEqual(3, c.count("-i")); self.assertIn("-copyts", c); self.assertIn("/dev/fd/9", c); self.assertEqual(2, c.count("-probesize"))
        self.assertIn("[2:v]scale=", " ".join(c))                               # the logo is the third input now
        c2 = logo_cmd("ffmpeg", 7, None, encoder="libx264", gs={"bg": "0x203040"})
        self.assertEqual(1, c2.count("-i")); self.assertNotIn("-copyts", c2); self.assertIn("color=c=0x203040", " ".join(c2))
        self.assertIn("-stats_period", c2)


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class FfmpegTests(unittest.TestCase):
    def test_both_graphs_run_at_two_sizes(self):
        for bg, extra in (("aux", ["-f", "lavfi", "-i", "color=red:s=320x180:r=30"]), ("0x203040", [])):
            g = gsm.gs_graph("0:v", "o", bg) if bg != "aux" else gsm.gs_graph("0:v", "o", "aux")
            for size in ("1280x720", "640x360"):
                r = subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-t", "1", "-f", "lavfi", "-i", f"color=0x00ff00:s={size}:r=30"] + (["-t", "1"] + extra if extra else []) + ["-t", "1", "-filter_complex", g,
                                    "-map", "[o]", "-f", "null", "-"], capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(0, r.returncode, r.stderr[:600])

    def test_a_black_key_only_removes_black_not_greys_whites_or_skin(self):
        """A black backdrop (2026-12-07): chromakey ignores brightness, so a black key made every grey, white and dark pixel match and nearly the whole frame was replaced."""
        g = gsm.gs_graph("0:v", "o", "0x203040", "0x000000", 0.12, 0.05)
        self.assertIn("colorkey@gs", g); self.assertNotIn("chromakey@gs", g)
        self.assertEqual("chroma", gsm.key_kind("0x00FF00")); self.assertEqual("colour", gsm.key_kind("0x000000")); self.assertEqual("colour", gsm.key_kind("0xFFFFFF"))
        want = {"0a0a0a": True, "808080": False, "C8977A": False, "F0F0F0": False, "2b2b30": False}      # True = keyed away (the new background shows)
        for col, keyed in want.items():
            r = subprocess.run([FFMPEG, "-v", "error", "-t", "1", "-f", "lavfi", "-i", f"color=0x{col}:s=320x180:r=30", "-filter_complex",
                                "[0:v]" + gsm._key_filter("0x000000", 0.12, 0.05).replace(":enable=0", "") + ",scale=1:1[o]", "-map", "[o]", "-frames:v", "1", "-f", "rawvideo", "-"],
                               capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual(0, r.returncode, r.stderr[:300])
            self.assertEqual(keyed, r.stdout[0] < 64, f"{col}: alpha {r.stdout[0]}")

    def test_a_green_key_still_uses_the_colour_only_filter(self):
        self.assertIn("chromakey@gs", gsm.gs_graph("0:v", "o", "0x203040", "0x00FF00"))
        self.assertIn(b"chromakey@gs", gsm.enable_command(True, "0x00FF00")); self.assertIn(b"colorkey@gs", gsm.enable_command(True, "0x101010"))

    def test_the_matte_is_hardened_so_the_subject_is_solid_even_with_a_wide_soft_edge(self):
        """Settings of Match 0.01 / Soft edge 0.50: the ramp was so wide nothing was fully solid and the picture looked like a see-through filter."""
        def alpha(col, hard):
            f = gsm._key_filter("0x000000", 0.01, 0.5).replace(":enable=0", "")
            if not hard:
                f = f.replace("," + gsm.HARDEN, "")
            r = subprocess.run([FFMPEG, "-v", "error", "-t", "1", "-f", "lavfi", "-i", f"color=0x{col}:s=320x180:r=30", "-filter_complex", f"[0:v]{f},scale=1:1[o]",
                                "-map", "[o]", "-frames:v", "1", "-f", "rawvideo", "-"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            return r.stdout[0]
        for col in ("C8977A", "F0F0F0", "808080"):
            print("matte", col, "before", alpha(col, False), "after", alpha(col, True))
            self.assertGreaterEqual(alpha(col, True), 250, col)
        self.assertLessEqual(alpha("0a0a0a", True), 5)

    def make(self, d, name, spec, secs=6):
        p = os.path.join(d, name)
        subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", spec, "-t", str(secs), "-c:v", "libx264", "-g", "15", "-bf", "0", "-b:v", "3M",
                        "-pix_fmt", "yuv420p", "-f", "mpegts", p], check=True, stdin=subprocess.DEVNULL)
        return p

    def frames(self, path):
        from vsswitch.core import Splitter
        sp = Splitter()
        with open(path, "rb") as fh:
            return [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]

    def test_the_key_shows_the_background_in_place_of_the_green_without_a_restart_and_a_silent_background_does_not_freeze_the_program(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        subj = self.make(d, "subj.ts", "color=0x00ff00:s=640x360:r=30,drawbox=x=400:y=100:w=150:h=150:color=white:t=fill")
        back = self.make(d, "back.ts", "color=red:s=640x360:r=30,noise=alls=20:allf=t")
        sf, bf = self.frames(subj), self.frames(back)
        got = []
        st = LogoStage(FFMPEG, None, got.append, encoder="libx264", gs={"bg": "aux", "key": "0x00FF00", "similarity": 0.3, "blend": 0.1},
                       black_key=lambda: make_black_key(FFMPEG, "libx264"))
        st.start(); self.addCleanup(st.close)
        for i, f in enumerate(sf):
            if i == 60:
                st.set_key(True)
            if i == 120:
                st.set_key(False)
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            if i < 150 or i > 170:                                   # the background goes silent for ~0.7 s in the middle of the last stretch
                st.feed_aux(bf[i % len(bf)])
            time.sleep(1 / 30)
        time.sleep(2.0)
        out = os.path.join(d, "out.ts")
        with open(out, "wb") as fh:
            fh.write(b"".join(got))
        r = subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-i", out, "-vf", "crop=40:40:20:20,format=rgb24,scale=1:1", "-f", "rawvideo", "-"], capture_output=True, check=True, stdin=subprocess.DEVNULL)
        px = [r.stdout[i:i + 3] for i in range(0, len(r.stdout), 3)]
        self.assertGreater(len(px), 120)
        green = [p[1] > 150 and p[0] < 100 for p in px]; red = [p[0] > 150 and p[1] < 100 for p in px]
        n = len(px)
        first, last = red.index(True), n - 1 - red[::-1].index(True)         # (the start varies by a second: ffmpeg's first frames come when both inputs have theirs)
        self.assertGreaterEqual(sum(green[:first]), 2, "before the key the green shows (how many frames depends on when ffmpeg first answers)")
        self.assertGreaterEqual(sum(red[first:last + 1]), 1, "with the key the background shows where the green was")
        self.assertGreaterEqual(sum(green[last + 1:]), 2, "and with the key off the green is back")
        self.assertEqual(0, st.restarts)
        self.assertGreater(st.a_filled, 0)                          # the silent stretch was filled, not frozen


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class FadeTests(unittest.TestCase):
    def test_a_fade_starts_on_the_outgoing_camera_and_ends_on_the_new_one_without_a_restart(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        def make(name, colour):
            p = os.path.join(d, name)
            subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color={colour}:s=640x360:r=30,noise=alls=15:allf=t", "-t", "7", "-c:v", "libx264", "-g", "15",
                            "-bf", "0", "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", p], check=True, stdin=subprocess.DEVNULL)
            from vsswitch.core import Splitter
            sp = Splitter()
            with open(p, "rb") as fh:
                return [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]
        new, old = make("new.ts", "blue"), make("old.ts", "red")
        got = []
        st = LogoStage(FFMPEG, None, got.append, encoder="libx264", fade=True, black_key=lambda: make_black_key(FFMPEG, "libx264"))
        st.start(); self.addCleanup(st.close)
        for i, f in enumerate(new):
            if i == 90:
                st.aux_changed()
                for fr in old[60:90]:                                   # the outgoing camera's last frames, from a keyframe (every 15th)
                    st.feed_aux(fr)
                st.start_fade(1.0)
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            if i >= 90:
                st.feed_aux(old[(i - 90 + 90) % len(old)])
            time.sleep(1 / 30)
        time.sleep(2.0)
        out = os.path.join(d, "out.ts")
        with open(out, "wb") as fh:
            fh.write(b"".join(got))
        r = subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-i", out, "-vf", "crop=40:40:20:20,format=rgb24,scale=1:1", "-f", "rawvideo", "-"], capture_output=True, check=True, stdin=subprocess.DEVNULL)
        px = [r.stdout[i:i + 3] for i in range(0, len(r.stdout), 3)]
        redness = [p[0] - p[2] for p in px]                              # red minus blue: +big = outgoing, -big = new
        self.assertGreater(len(px), 150)
        self.assertLess(max(redness[:40]), -60)                         # before the cut: the new (blue) camera
        self.assertGreater(max(redness), -20)                           # during the fade the outgoing red shows through
        self.assertLess(max(redness[-30:]), -60)                        # afterwards the new camera alone
        self.assertEqual(0, st.restarts)


class EngineTests(unittest.TestCase):
    CFG = {"on": True, "camera": "cam", "bg_source": "bg", "bg_color": "0x203040", "key": "0x00FF00", "similarity": 0.2, "blend": 0.1}

    def test_all_cameras_keys_every_live_camera_but_not_the_backdrop_or_a_screen_share(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_greenscreen(dict(self.CFG, camera="*", bg_source=None))
        self.addCleanup(lambda: e.logo and e.logo.close())
        e.sources.update({"p1": {"kind": "phone"}, "g1": {"kind": "guest"}, "u1": {"kind": "usb"}, "clip1": {"kind": "clip"}, "scr": {"kind": "screen"}})
        for cur, want in (("p1", True), ("g1", True), ("u1", True), ("clip1", False), ("scr", False)):
            e.sw.current = cur; e._gs_follow(); self.assertEqual(want, e.logo.key_on, cur)

    def test_the_first_use_builds_the_stage_with_the_second_input_and_the_key_follows_only_the_green_camera(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_greenscreen(dict(self.CFG))
        self.addCleanup(lambda: e.logo and e.logo.close())
        self.assertIsNotNone(e.logo); self.assertTrue(e.logo.aux); self.assertEqual("bg", e.aux_name)
        for cur, want in (("cam", True), ("other", False), ("bg", False), ("cam", True)):
            e.sw.current = cur; e._gs_follow(); self.assertEqual(want, e.logo.key_on, cur)
        first = e.logo
        e.set_greenscreen(dict(self.CFG, similarity=0.3)); self.assertIs(first, e.logo)           # a slider never restarts
        e.set_greenscreen(dict(self.CFG, bg_source=None)); self.assertIsNot(first, e.logo)         # a flat colour instead of a source does (the graph differs)
        self.assertFalse(e.logo.aux)

    def test_fade_builds_the_stage_once_and_a_cut_starts_the_outgoing_camera_on_the_second_input(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_fade(True); self.addCleanup(lambda: e.logo and e.logo.close())
        self.assertTrue(e.logo.fade); self.assertTrue(e.logo.aux)
        first = e.logo
        e.set_fade(False); e.set_fade(True); self.assertIs(first, e.logo)
        got = []
        first.start_fade = lambda s=1.0: got.append(s)
        class F:                                                         # a keyframe-started group of frames of the camera being left
            def __init__(self, key): self.key, self.pts, self.packets, self.psi = key, 1, [], []
        e._gop["cam"] = [F(True), F(False)]
        e._fade_from("cam")
        self.assertEqual([1.0], got); self.assertEqual("cam", e._aux_override)
        e._gop["cam2"] = [F(False)]; got.clear(); e._fade_from("cam2")      # no keyframe to start from: no fade, a plain cut
        self.assertEqual([], got)

    def test_nothing_is_built_until_it_is_switched_on(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_greenscreen(dict(self.CFG, on=False)); self.assertIsNone(e.logo)

    def test_the_aux_feed_does_not_touch_the_recordings(self):
        import vsapp.greenscreen as g, vsapp.overlay as o
        for mod in (g, o):
            with open(mod.__file__) as fh:
                self.assertNotIn("recorder", fh.read().replace("recordings", ""))


class AppTests(unittest.TestCase):
    def test_green_screen_is_refused_off_the_mac_and_checks_its_input(self):
        from vsapp.tests.test_app import AppTests as Base
        t = Base("setUp"); t.setUp(); self.addCleanup(t.tearDown)
        self.assertFalse(t.app.state()["greenscreen"]["available"])
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"on": True})
        t.app.looks_ok = True
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"on": True})                       # no camera picked
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"key": "green"})
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"camera": "nobody"})
        t.app.set_greenscreen({"key": "#00ff00", "similarity": 9})   # saved, clamped, off
        g = t.app.state()["greenscreen"]
        self.assertEqual(0.5, g["similarity"]); self.assertFalse(g["on"])


if __name__ == "__main__":
    unittest.main()
