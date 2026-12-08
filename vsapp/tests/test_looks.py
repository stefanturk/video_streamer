import os
import shutil
import subprocess
import tempfile
import time
import unittest

from vsapp import looks
from vsapp.engine import Engine
from vsapp.overlay import LogoStage, logo_cmd

FFMPEG = shutil.which("ffmpeg")


class LooksTextTests(unittest.TestCase):
    def test_the_envelope_builds_to_one_in_the_middle_and_is_zero_outside(self):
        self.assertEqual(0.0, looks.bump(0)); self.assertEqual(0.0, looks.bump(-3)); self.assertEqual(0.0, looks.bump(looks.CURVE_S))
        self.assertEqual(0.0, looks.bump(looks.CURVE_S + 5)); self.assertAlmostEqual(1.0, looks.bump(looks.CURVE_S / 2))
        self.assertLess(looks.bump(2), looks.bump(4))

    def test_steady_looks_switch_on_and_off_with_enable_and_the_thing_that_shows_them_goes_last_on_and_first_off(self):
        self.assertEqual([b"chue@cyc -1 enable 1\n"], looks.on_commands("cycle"))
        self.assertEqual([b"chue@cyc -1 enable 0\n"], looks.off_commands("cycle"))
        on, off = looks.on_commands("neon"), looks.off_commands("neon")
        self.assertEqual(b"cblend@neon -1 enable 1\n", on[-1]); self.assertEqual(b"cblend@neon -1 enable 0\n", off[0])

    def test_a_crossfade_look_is_stepped_by_opacity_and_never_asks_for_exactly_one(self):
        self.assertEqual(b"cblend@echo_x -1 all_opacity 0.999\n", looks.step_command("echo", 0))            # plain picture at the start
        self.assertEqual(b"cblend@echo_x -1 all_opacity 0.000\n", looks.step_command("echo", looks.CURVE_S / 2))   # the effect at full strength in the middle
        self.assertIsNone(looks.step_command("cycle", 1)); self.assertIsNone(looks.step_command("warp", 1))      # steady / formula-driven

    def test_warp_is_told_when_its_curve_began(self):
        c = looks.on_commands("warp", 12.5)[0].decode()
        self.assertTrue(c.startswith("crotate@warp -1 a ") and "12.500" in c, c)

    def test_every_look_has_a_name_a_kind_and_known_gates_in_the_graph(self):
        g = looks.looks_graph("0:v", "lk")
        for l in looks.LOOKS:
            self.assertIn(l["kind"], ("steady", "curve"))
            for name in l["gates"] + ([l["show"]] if l["show"] else []):
                self.assertIn(name, g)
        self.assertEqual(8, len(looks.public()))

    def test_the_command_line_has_no_logo_input_when_there_is_no_logo_and_listens_faster_with_looks(self):
        c = logo_cmd("ffmpeg", 7, None, encoder="libx264", looks_size=(1920, 1080))
        self.assertEqual(1, c.count("-i")); self.assertIn("-stats_period", c); self.assertNotIn("overlay@lg", " ".join(c))
        c2 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264")
        self.assertEqual(2, c2.count("-i")); self.assertNotIn("-stats_period", c2)      # the Pi's older ffmpeg never sees the flag
        c3 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264", looks_size=(1920, 1080))
        self.assertEqual(2, c3.count("-i")); self.assertIn("overlay@lg", " ".join(c3)); self.assertIn("blend@echo_x", " ".join(c3))


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class LooksFfmpegTests(unittest.TestCase):
    def test_the_whole_graph_with_every_look_runs_at_two_stream_sizes(self):
        g = looks.looks_graph("0:v", "lk") + ";[lk]null[o]"
        for size in ("1280x720", "640x360"):
            r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30", "-t", "1", "-filter_complex", g, "-map", "[o]",
                                "-f", "null", "-"], capture_output=True, text=True)
            self.assertEqual(0, r.returncode, r.stderr[:500])

    def test_a_stage_with_no_logo_and_looks_passes_the_picture_and_a_look_changes_it_without_a_restart(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "in.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=0x203040:s=640x360:r=30,noise=alls=30:allf=t", "-t", "6", "-c:v", "libx264", "-g", "15", "-bf", "0",
                        "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", src], check=True)
        from vsswitch.core import Splitter
        sp = Splitter()
        with open(src, "rb") as fh:
            fr = [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]
        got = []
        st = LogoStage(FFMPEG, None, got.append, encoder="libx264", looks_size=(640, 360)); st.start(); self.addCleanup(st.close)
        for i, f in enumerate(fr):
            if i == 60:
                st.set_look("border")                           # a pink frame round the picture from here
            if i == 120:
                st.set_look("border")                           # tapped again: off
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            time.sleep(1 / 30)
        time.sleep(2.0)
        out = os.path.join(d, "out.ts")
        with open(out, "wb") as fh:
            fh.write(b"".join(got))
        r = subprocess.run([FFMPEG, "-v", "error", "-i", out, "-vf", "crop=20:20:0:170,format=rgb24,scale=1:1", "-f", "rawvideo", "-"], capture_output=True, check=True)
        px = [r.stdout[i:i + 3] for i in range(0, len(r.stdout), 3)]
        self.assertGreater(len(px), 150)
        pink = [p[0] > 200 and p[1] < 120 for p in px]                  # the border's colour on the left edge
        self.assertFalse(any(pink[:45])); self.assertTrue(sum(pink[70:105]) > 30)       # the first frames are lost to ffmpeg's start: ~6 frames earlier than the input's; self.assertFalse(any(pink[130:]))
        self.assertEqual(0, st.restarts)                                # one ffmpeg the whole time: the stream never broke

    def test_a_curve_look_ends_by_itself_and_is_off_again(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, looks_size=(640, 360))
        sent = []
        st.cmds.put = sent.append                                      # no ffmpeg here: only what would be typed
        looks.CURVE_S, was = 0.3, looks.CURVE_S
        self.addCleanup(setattr, looks, "CURVE_S", was)
        st.set_look("rgb"); self.assertEqual("rgb", st.status()["look"])
        st.stop.clear(); import threading
        threading.Thread(target=st._curve_loop, daemon=True).start(); self.addCleanup(st.stop.set)
        time.sleep(0.8)
        self.assertIsNone(st.status()["look"])                          # over: plain picture again
        self.assertIn(b"cblend@rgb_x -1 enable 0\n", sent)
        self.assertTrue(any(b"all_opacity" in s for s in sent))
        st.set_look("rgb"); self.assertEqual("rgb", st.status()["look"])   # tapped again after it ended: begins again

    def test_a_look_chosen_while_another_is_on_replaces_it_and_a_steady_look_tapped_twice_is_off(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, looks_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_look("cycle"); st.set_look("border")
        self.assertIn(b"chue@cyc -1 enable 0\n", sent); self.assertEqual("border", st.status()["look"])
        st.set_look("border"); self.assertIsNone(st.status()["look"])
        with self.assertRaises(ValueError):
            st.set_look("nope")
        plain = LogoStage("/no/such/ffmpeg", "/a/l.png", lambda b: None)
        with self.assertRaises(ValueError):
            plain.set_look("cycle")                                      # a stage built without looks (the Pi) refuses


class EngineLooksTests(unittest.TestCase):
    def test_the_first_look_puts_the_stage_in_the_path_and_it_stays_when_the_logo_goes(self):
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        self.assertIsNone(e.logo)
        e.set_look("neon")
        if e._next is not None: e._stage_out(e._next, b"")
        self.addCleanup(lambda: [s.close() for s in e._stages()])
        self.assertIsNotNone(e.logo); self.assertEqual("neon", e.look_status())
        first = e.logo
        e.set_logo(None); self.assertIs(first, e.logo)                 # no logo, but looks have been used: same stage
        e.set_look("cycle"); self.assertIs(first, e.logo)               # changing look never makes a new ffmpeg

    def test_nothing_in_the_stage_touches_the_recordings(self):
        import vsapp.overlay as ov, vsapp.looks as lk
        for mod in (ov, lk):
            with open(mod.__file__) as fh:
                self.assertNotIn("recorder", fh.read().replace("recordings", ""))


class AppLooksTests(unittest.TestCase):
    def test_looks_are_off_the_menu_and_refused_unless_the_machine_allows_them(self):
        from vsapp.tests.test_app import AppTests
        t = AppTests("setUp"); t.setUp(); self.addCleanup(t.tearDown)
        self.assertFalse(t.app.state()["looks"]["available"])
        with self.assertRaises(ValueError):
            t.app.set_look("cycle")
        t.app.looks_ok = True
        self.assertTrue(t.app.state()["looks"]["available"]); self.assertEqual(8, len(t.app.state()["looks"]["items"]))
        with self.assertRaises(ValueError):
            t.app.set_look("nope")


if __name__ == "__main__":
    unittest.main()
