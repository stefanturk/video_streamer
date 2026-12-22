import os
import shutil
import subprocess
import functools
import tempfile
import time
import os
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
        self.assertEqual(0.6, gsm.clamp(9, gsm.SIM_MIN, gsm.SIM_MAX)); self.assertEqual(0.01, gsm.clamp(-1, gsm.SIM_MIN, gsm.SIM_MAX))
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


def promote(e):
    """Play the new stage's first picture (the real ffmpeg is absent in these tests): it becomes the running stage, as `_stage_out` does."""
    if e._next is not None:
        e._stage_out(e._next, b"")


def close_stages(e):
    return lambda: [s.close() for s in e._stages()]


class EngineTests(unittest.TestCase):
    CFG = {"on": True, "camera": "cam", "bg_source": "bg", "bg_color": "0x203040", "key": "0x00FF00", "similarity": 0.2, "blend": 0.1}

    def test_all_cameras_keys_every_live_camera_but_not_the_backdrop_or_a_screen_share(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_greenscreen(dict(self.CFG, camera="*", bg_source=None)); promote(e)
        self.addCleanup(close_stages(e))
        e.sources.update({"p1": {"kind": "phone"}, "g1": {"kind": "guest"}, "u1": {"kind": "usb"}, "clip1": {"kind": "clip"}, "scr": {"kind": "screen"}})
        for cur, want in (("p1", True), ("g1", True), ("u1", True), ("clip1", False), ("scr", False)):
            e.sw.current = cur; e._gs_follow(); self.assertEqual(want, e.logo.key_on, cur)

    def test_the_first_use_builds_the_stage_with_the_second_input_and_the_key_follows_only_the_green_camera(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_greenscreen(dict(self.CFG)); promote(e)
        self.addCleanup(close_stages(e))
        self.assertIsNotNone(e.logo); self.assertTrue(e.logo.aux); self.assertEqual("bg", e.aux_name)
        for cur, want in (("cam", True), ("other", False), ("bg", False), ("cam", True)):
            e.sw.current = cur; e._gs_follow(); self.assertEqual(want, e.logo.key_on, cur)
        first = e.logo
        e.set_greenscreen(dict(self.CFG, similarity=0.3)); self.assertIs(first, e.logo)           # a slider never restarts
        e.set_greenscreen(dict(self.CFG, bg_source=None)); self.assertIs(first, e.logo)           # a flat colour instead of a source builds a new stage BESIDE it
        self.assertIsNotNone(e._next); self.assertFalse(e._next.aux)
        promote(e); self.assertIsNot(first, e.logo); self.assertFalse(e.logo.aux)                # ... which takes over at its first picture

    def test_fade_builds_the_stage_once_and_a_cut_starts_the_outgoing_camera_on_the_second_input(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        e.set_fade(True); promote(e); self.addCleanup(close_stages(e))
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
        t.app.filters_ok = True
        t.app.set_greenscreen({"on": True}); self.assertTrue(t.app.state()["greenscreen"]["on"])   # no camera to pick: every camera is keyed
        t.app.set_greenscreen({"on": False})
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"key": "green"})
        with self.assertRaises(ValueError):
            t.app.set_greenscreen({"bg": "nobody"})
        t.app.set_greenscreen({"key": "#00ff00", "similarity": 9})   # saved, clamped, off
        g = t.app.state()["greenscreen"]
        self.assertEqual(0.6, g["similarity"]); self.assertFalse(g["on"])


class BackgroundCameraTests(unittest.TestCase):
    """2026-12-08: the camera used as the background leaves the rotation; every other camera is keyed; a lost background turns the effect off."""
    def check(self, a):
        with a.lock:
            a._gs_check_bg()

    def make(self):
        from vsapp.tests.test_app import AppTests as Base, rep
        t = Base("setUp"); t.setUp(); self.addCleanup(t.tearDown)
        t.app.filters_ok = True
        for n in "abc":
            t.app.report(rep(n), server_ip="192.168.8.161")
        return t, rep

    def test_the_background_camera_is_kept_out_of_the_rotation_only_while_green_screen_is_on(self):
        t, _ = self.make(); a = t.app
        self.assertNotIn("a", a._kept_out())
        a.set_greenscreen({"bg": "a", "on": True})
        self.assertIn("a", a._kept_out()); self.assertNotIn("b", a._kept_out()); self.assertNotIn("c", a._kept_out())
        self.assertEqual("*", a.state()["greenscreen"]["camera"])
        a.set_greenscreen({"on": False}); self.assertNotIn("a", a._kept_out())
        a.set_greenscreen({"bg": "color", "on": True}); self.assertNotIn("a", a._kept_out())

    def test_a_background_that_goes_away_turns_the_effect_off_after_a_moment(self):
        t, rep = self.make(); a = t.app
        a.set_greenscreen({"bg": "a", "on": True})
        for n in "abc":
            a.report(rep(n), server_ip="192.168.8.161")
        self.check(a); self.assertTrue(a.state()["greenscreen"]["on"])
        t.t[0] += 60.0; a.report(rep("b"), server_ip="192.168.8.161"); a.report(rep("c"), server_ip="192.168.8.161")   # a falls silent
        self.check(a); self.assertTrue(a.state()["greenscreen"]["on"])        # a blink is forgiven
        t.t[0] += a.GS_LOST_S + 0.5; self.check(a)
        g = a.state()["greenscreen"]
        self.assertFalse(g["on"]); self.assertIn("background is gone", g["notice"])
        self.assertNotIn("a", a._kept_out())
        a.set_greenscreen({"bg": "color", "on": True}); self.assertEqual("", a.state()["greenscreen"]["notice"])
        t.t[0] += 99.0; self.check(a); self.assertTrue(a.state()["greenscreen"]["on"])   # a flat colour is never lost

    def test_the_background_camera_keeps_sending_while_another_camera_is_on_air(self):
        """2026-12-08: a phone only streams while it is on air or next, so a background camera that was not on air sent nothing, the stage's second
        input went empty and the whole stage stalled (the Mac angle glitched with glow + green screen on)."""
        t, _ = self.make(); a = t.app
        a.s["live"] = True
        a.set_greenscreen({"bg": "a", "on": True})
        a._decision = type("D", (), {"streaming": {"b"}})()                   # only b is on air
        self.assertTrue(a._want_stream("b"))
        self.assertTrue(a._want_stream("a"))                                  # the background still sends
        self.assertFalse(a._want_stream("c"))                                 # an unrelated camera does not
        a.set_greenscreen({"on": False})
        self.assertFalse(a._want_stream("a"))                                 # effect off: back to on-air only

    def test_the_background_camera_is_tagged_on_its_tile(self):
        t, _ = self.make(); a = t.app
        tag = lambda n: next(x for x in a.state()["angles"] if x["id"] == n).get("gs_bg")
        a.set_greenscreen({"bg": "a", "on": True})
        self.assertTrue(tag("a")); self.assertFalse(tag("b"))
        a.set_greenscreen({"on": False}); self.assertFalse(tag("a"))
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")) as fh:
            self.assertIn("a.gs_bg", fh.read())

    def test_the_page_has_no_camera_dropdown_and_names_the_background_menu(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")) as fh:
            page = fh.read()
        self.assertNotIn('id="gscam"', page)
        self.assertIn("Green screen background", page)


if __name__ == "__main__":
    unittest.main()


class StageSwapTests(unittest.TestCase):
    """A change of what the stage must do builds a new stage beside the running one; the program is never without picture (2026-12-07)."""
    CFG = EngineTests.CFG

    def make(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        self.addCleanup(close_stages(e))
        return e

    def test_the_old_stage_keeps_the_program_until_the_new_one_gives_picture(self):
        e = self.make()
        e.set_greenscreen(dict(self.CFG, bg_source=None)); promote(e)
        old = e.logo
        e.set_greenscreen(dict(self.CFG))                                 # a picture or camera behind: different graph
        self.assertIs(old, e.logo); self.assertIsNotNone(e._next)
        self.assertFalse(old.stop.is_set())                               # still running, still feeding the program
        got = []; e._emit_mux = got.append
        e._stage_out(old, b"old"); e._stage_out(e._next, b"new")           # the new stage's first picture is the switch
        self.assertEqual([b"old", b"new"], got)
        self.assertIsNot(old, e.logo); self.assertIsNone(e._next)
        e._stage_out(old, b"late"); self.assertEqual([b"old", b"new"], got)   # the old stage's output stops at the switch
        for _ in range(50):
            if old.stop.is_set(): break
            time.sleep(0.05)
        self.assertTrue(old.stop.is_set())

    def test_both_stages_are_fed_while_one_is_being_built(self):
        e = self.make()
        e.set_greenscreen(dict(self.CFG, bg_source=None)); promote(e)
        e.set_greenscreen(dict(self.CFG))
        fed = []
        e.logo.write = lambda d, p=None, k=True: fed.append(("old", d)); e._next.write = lambda d, p=None, k=True: fed.append(("new", d))
        e._emit_mux = lambda d: None
        e._emit(b"frame", True)
        self.assertEqual([("new", b"frame"), ("old", b"frame")], fed)

    def test_a_newer_change_drops_the_one_being_built_and_a_silent_one_is_given_up(self):
        e = self.make()
        e.set_greenscreen(dict(self.CFG, bg_source=None)); promote(e)
        e.set_greenscreen(dict(self.CFG)); first_next = e._next
        e.set_greenscreen(dict(self.CFG, bg_source=None))                 # back to what is running: the pending one is dropped
        self.assertIsNone(e._next); self.assertTrue(first_next.stop.is_set())
        e.set_greenscreen(dict(self.CFG)); pending = e._next
        e._swap_timeout(pending)                                           # no picture came
        self.assertIsNone(e._next); self.assertTrue(pending.stop.is_set())
        self.assertIsNotNone(e.logo)                                       # the running stage is untouched

    def test_the_first_stage_is_also_built_beside_the_plain_copy(self):
        e = self.make()
        e.set_greenscreen(dict(self.CFG))
        self.assertIsNone(e.logo); self.assertIsNotNone(e._next)           # the video goes straight until the stage gives picture
        got = []; e._emit_mux = got.append
        e._emit(b"frame", True)
        self.assertEqual([b"frame"], got)


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class RealSwapTests(unittest.TestCase):
    def test_changing_the_background_kind_never_leaves_the_program_without_picture(self):
        """The stream used to drop whenever the green screen's background changed from a flat colour to a picture/camera (the stage ffmpeg was torn down and rebuilt)."""
        import vsapp.overlay as ov
        from vsapp.engine import Engine
        from vsswitch.core import Splitter
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        def make(name, colour, secs):
            p = os.path.join(d, name)
            subprocess.run(timeout=90, args=[FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color={colour}:s=640x360:r=30,noise=alls=15:allf=t", "-t", str(secs), "-c:v", "libx264", "-g", "15",
                            "-bf", "0", "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", p], check=True, stdin=subprocess.DEVNULL)
            sp = Splitter()
            with open(p, "rb") as fh:
                return [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]
        cam, bg = make("cam.ts", "green", 14), make("bg.ts", "red", 14)
        was = ov.default_encoder; ov.default_encoder = lambda platform=None: "libx264"; self.addCleanup(setattr, ov, "default_encoder", was)
        e = Engine(FFMPEG, hls_ffmpeg=FFMPEG)
        self.addCleanup(close_stages(e))
        stamps = []
        e._emit_mux = lambda c: stamps.append(time.monotonic())
        cfg = {"on": True, "camera": "cam", "bg_color": "0x203040", "key": "0x00FF00", "similarity": 0.3, "blend": 0.1}
        e.sources.update({"cam": {"kind": "phone"}}); e.sw.current = "cam"
        swapped_at = None
        for i, f in enumerate(cam):
            if i == 30:
                e.set_greenscreen(dict(cfg, bg_source=None))                       # the first stage, flat colour behind
            if i == 200:
                e.set_greenscreen(dict(cfg, bg_source="bg")); swapped_at = len(stamps)    # a source behind: a different graph
            e.sw.last_out_pts = f.pts
            for s in e._stages():
                if e.aux_name and i >= 200:
                    s.feed_aux(bg[(i - 200) % len(bg)])
            e._emit(b"".join(f.psi + f.packets), f.key)
            time.sleep(1 / 30)
        time.sleep(1.5)
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertGreater(len(stamps), 200)
        self.assertLess(max(gaps), 0.8, "the program stopped for %.2f s" % max(gaps))
        self.assertTrue(e.logo is not None and e.logo.aux, "the stage with the second input took over")
        self.assertGreater(len(stamps), swapped_at + 30)                           # and it is giving picture after the change


class StageDisarmTests(unittest.TestCase):
    """Only the effects in use are in the stage: when none is left the plain copy takes over (2026-12-07)."""
    def make(self):
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        self.addCleanup(close_stages(e)); self.addCleanup(lambda: e._disarm_timer and e._disarm_timer.cancel())
        return e

    def test_a_green_screen_that_is_off_leaves_the_stage(self):
        e = self.make()
        e.set_greenscreen(dict(EngineTests.CFG)); promote(e); self.assertIsNotNone(e.logo)
        e.set_greenscreen(dict(EngineTests.CFG, on=False)); self.assertIsNotNone(e.logo)    # still there for a while: switching it on again is instant
        e._disarm(); self.assertIsNone(e.logo); self.assertIsNone(e._next)

    def test_a_look_switched_off_leaves_but_a_look_in_use_and_the_logo_stay(self):
        e = self.make()
        e.set_filter("neon"); promote(e); self.assertIsNotNone(e.logo)
        e._disarm(); self.assertIsNotNone(e.logo)                       # neon is on
        e.set_filter("neon")                                              # tapped again: off
        e._disarm(); self.assertIsNone(e.logo)
        e.set_logo("/a/l.png"); promote(e); self.assertIsNotNone(e.logo)
        e._disarm(); self.assertIsNotNone(e.logo)                       # the corner logo needs the stage


class StageProcessCountTests(unittest.TestCase):
    """With every effect off no extra ffmpeg runs; one runs only while an effect is on (2026-12-09, measured with the real ffmpeg)."""

    @staticmethod
    def kids():
        import os, subprocess
        out = subprocess.run(["pgrep", "-P", str(os.getpid()), "-l"], capture_output=True, text=True).stdout.split("\n")
        return [l for l in out if l.strip() and "ffmpeg" in l]

    def waitfor(self, n, secs=6.0):
        import time
        end = time.time() + secs
        while time.time() < end and len(self.kids()) != n:
            time.sleep(0.1)
        return len(self.kids())

    def test_one_ffmpeg_only_while_an_effect_is_on(self):
        import shutil
        if not shutil.which("ffmpeg") or not shutil.which("pgrep"):
            self.skipTest("needs ffmpeg and pgrep")
        from vsapp.engine import Engine
        e = Engine("ffmpeg", hls_ffmpeg="ffmpeg")
        self.addCleanup(close_stages(e)); self.addCleanup(lambda: e._disarm_timer and e._disarm_timer.cancel())
        self.assertEqual(0, len(self.kids()))                                     # nothing on: no stage process
        e.set_filter("neon");                                self.assertEqual(1, self.waitfor(1))
        e.set_filter("neon"); e._disarm();                   self.assertEqual(0, self.waitfor(0))
        cfg = dict(EngineTests.CFG, camera="*", bg_source=None)
        e.set_greenscreen(cfg);                              self.assertEqual(1, self.waitfor(1))
        e.set_greenscreen(dict(cfg, on=False)); e._disarm(); self.assertEqual(0, self.waitfor(0))
        e.set_fade(True);                                    self.assertEqual(1, self.waitfor(1))
        e.set_fade(False); e._disarm();                      self.assertEqual(0, self.waitfor(0))
