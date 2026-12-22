import os
import shutil
import subprocess
import tempfile
import time
import unittest

from vsapp import filters
from vsapp.engine import Engine
from vsapp.overlay import LogoStage, logo_cmd

FFMPEG = shutil.which("ffmpeg")


class FiltersTextTests(unittest.TestCase):
    def test_the_envelope_builds_to_one_in_the_middle_and_is_zero_outside(self):
        self.assertEqual(0.0, filters.bump(0)); self.assertEqual(0.0, filters.bump(-3)); self.assertEqual(0.0, filters.bump(filters.CURVE_S))
        self.assertEqual(0.0, filters.bump(filters.CURVE_S + 5)); self.assertAlmostEqual(1.0, filters.bump(filters.CURVE_S / 2))
        self.assertLess(filters.bump(2), filters.bump(4))

    def test_every_filter_has_a_slider_and_steady_ones_are_always_held_and_saved_values_are_made_safe(self):
        for f in filters.FILTERS:
            p = filters.params(f["id"])
            self.assertTrue(0 <= p["strength"] <= 1)
            if f["kind"] == "steady":
                self.assertTrue(p["hold"])
        self.assertTrue(filters.params("neon", {"hold": False})["hold"])                       # steady: cannot be a pulse
        self.assertTrue(filters.params("melt")["hold"]); self.assertFalse(filters.params("melt", {"bounce": True})["hold"])
        self.assertEqual(1.0, filters.params("melt", {"strength": 7})["strength"]); self.assertEqual(0.0, filters.params("melt", {"strength": -1})["strength"])
        self.assertEqual(filters.params("melt")["strength"], filters.params("melt", {"strength": "x"})["strength"])
        self.assertNotIn("color", filters.params("melt"))

    def test_border_and_echo_trails_are_gone_and_an_old_neon_dim_keeps_its_amount_the_right_way_round(self):
        self.assertEqual(["neon", "cycle", "warp", "rgb", "melt", "softglow", "ripple", "ring", "aura", "bloom", "sparks"], [f["id"] for f in filters.FILTERS])
        for gone in ("border", "echo"):
            self.assertNotIn(gone, filters.BY_ID)
        self.assertEqual(0.35, filters.params("neon", {"dim": -0.35})["dim"])             # saved before 2026-12-21, when the slider ran the other way
        self.assertEqual(0.35, filters.params("neon", {"dim": 0.35})["dim"]); self.assertEqual(0.0, filters.params("neon", {"dim": 0})["dim"])
        self.assertGreater(filters.params("neon")["strength"], 0.8)                        # neon starts strong

    def test_every_slider_has_words_at_both_ends_and_no_effect_has_more_than_three_without_the_pulse_length(self):
        for f in filters.public():
            self.assertTrue(f["strength_lo"] and f["strength_hi"], f["id"])
            sliders = [o for o in f["options"] if o["kind"] != "color" and o["key"] != "seconds"]
            self.assertLessEqual(len(sliders) + 1, 3, f["id"])                             # + the Strength slider every effect has
            for o in sliders:
                self.assertTrue(o["lo"] and o["hi"], (f["id"], o["key"]))

    def test_steady_filters_switch_on_and_off_with_enable_and_the_thing_that_shows_them_goes_last_on_and_first_off(self):
        on, off = filters.on_commands("cycle"), filters.off_commands("cycle")
        self.assertEqual(b"cblend@wash -1 enable 1\n", on[-1]); self.assertEqual([b"cblend@wash -1 enable 0\n"], off)
        on, off = filters.on_commands("neon"), filters.off_commands("neon")
        self.assertEqual(b"cblend@neon -1 enable 1\n", on[-1]); self.assertEqual(b"cblend@neon -1 enable 0\n", off[0])

    def test_the_slider_sets_how_much_of_the_effect_shows_and_never_asks_for_exactly_one(self):
        self.assertIn(b"cblend@neon -1 all_opacity 0.999\n", filters.on_commands("neon", {"strength": 1.0, "hold": True}))
        self.assertIn(b"cblend@wash -1 all_opacity 0.000\n", filters.on_commands("cycle", {"strength": 0.0, "hold": True}))
        self.assertIn(b"cblend@wash -1 all_opacity 0.500\n", filters.param_commands("cycle", {"strength": 0.5, "hold": True}))                # (for softlight and lighten the opacity is the effect, the reverse of the crossfade)

    def test_neon_strength_is_the_glow_and_its_gain_in_one_and_dim_runs_from_clear_to_dim(self):
        lo = b"".join(filters.param_commands("neon", {"strength": 0.0, "hold": True, "dim": 0.0}))
        hi = b"".join(filters.param_commands("neon", {"strength": 1.0, "hold": True, "dim": 0.8}))
        self.assertIn(b"ceq@neon_d -1 brightness 0.000\n", lo); self.assertIn(b"ceq@neon_d -1 brightness -0.800\n", hi)       # left: the picture as it is; right: dimmed
        self.assertIn(b"ccolorchannelmixer@neon_g -1 rr 0.700\n", lo); self.assertIn(b"ccolorchannelmixer@neon_g -1 rr 2.000\n", hi)   # the edges' gain rises with strength
        self.assertIn(b"cblend@neon -1 all_opacity 0.300\n", lo); self.assertIn(b"cblend@neon -1 all_opacity 0.999\n", hi)
        self.assertNotIn("saturation=0", filters.filters_graph("0:v", "lk", only="neon"))                                       # nothing goes grey any more

    def test_a_pulsing_filter_is_stepped_by_opacity_scaled_by_strength_and_a_held_one_is_not_stepped(self):
        full = {"strength": 1.0, "hold": False}
        self.assertEqual(b"cblend@melt_x -1 all_opacity 0.999\n", filters.step_command("melt", 0, full))            # plain picture at the start
        self.assertEqual(b"cblend@melt_x -1 all_opacity 0.000\n", filters.step_command("melt", filters.CURVE_S / 2, full))   # the effect in full at the middle
        self.assertEqual(b"cblend@melt_x -1 all_opacity 0.600\n", filters.step_command("melt", filters.CURVE_S / 2, {"strength": 0.4, "hold": False}))   # a weaker peak
        self.assertIsNone(filters.step_command("melt", 3, {"strength": 1.0, "hold": True}))
        self.assertIn(b"cblend@melt_x -1 all_opacity 0.250\n", filters.on_commands("melt", {"strength": 0.75, "hold": True}))   # held: sits at the strength
        self.assertIsNone(filters.step_command("cycle", 1)); self.assertIsNone(filters.step_command("warp", 1))      # steady / formula-driven

    def test_warp_bends_the_picture_with_a_lens_a_lot_swells_with_the_slider_and_keeps_moving_when_held(self):
        c = [x.decode() for x in filters.anim_commands("warp", {"strength": 0.7, "hold": True}, 3.0)]
        self.assertEqual(4, len(c)); self.assertEqual(["k1", "k2", "cx", "cy"], [x.split(" ")[2] for x in c], c)      # the bend AND where the lens is
        peak = lambda strength: max(abs(filters.warp_k({"strength": strength, "hold": True}, t / 10.0)[0]) for t in range(0, 400))
        self.assertLess(peak(0.2), peak(1.0)); self.assertGreater(peak(1.0), 0.3)                  # it still bends a lot at the top ...
        self.assertLessEqual(peak(1.0), filters.WARP_MAX)                                          # ... but no more than WARP_MAX (it was about 1.0 before 2026-12-22)
        held = {filters.warp_k({"strength": 1.0, "hold": True}, t / 3.0) for t in range(30)}
        self.assertGreater(len(held), 10)                                                          # held: it keeps moving
        self.assertEqual((0.0, 0.0), filters.warp_k({"strength": 1.0, "hold": False}, 5.0, 0.0))    # a pulse begins flat ...
        mid = filters.warp_k({"strength": 1.0, "hold": False}, 5.0, filters.CURVE_S / 2)
        self.assertNotEqual((0.0, 0.0), mid)                                                       # ... bends in the middle ...
        self.assertEqual((0.0, 0.0), filters.warp_k({"strength": 1.0, "hold": False}, 5.0, filters.CURVE_S))   # ... and is flat again at the end
        self.assertIn(b"clenscorrection@warp -1 enable 1\n", filters.on_commands("warp")); self.assertEqual([], filters.anim_commands("rgb", None, 1.0)); self.assertEqual([], filters.anim_commands("neon", None, 1.0))

    def test_each_step_types_the_crossfade_for_a_pulse_and_the_bend_for_warp_and_nothing_for_a_held_crossfade(self):
        pulse, held = {"strength": 1.0, "hold": False}, {"strength": 1.0, "hold": True}
        self.assertEqual(1, len(filters.step_commands("rgb", 2.0, pulse, 5.0))); self.assertIn(b"cblend@rgb_x", filters.step_commands("rgb", 2.0, pulse, 5.0)[0])
        self.assertEqual([], filters.step_commands("rgb", 2.0, held, 5.0))
        self.assertEqual(4, len(filters.step_commands("warp", 2.0, pulse, 5.0))); self.assertEqual(4, len(filters.step_commands("warp", 2.0, held, 5.0)))
        self.assertEqual([], filters.step_commands("melt", 2.0, held, 5.0))

    def test_every_filter_has_a_name_a_kind_and_known_gates_in_the_graph_and_one_alone_has_only_its_own(self):
        g = filters.filters_graph("0:v", "lk", look_in="1:v")                   # the looks are only built when they have the input their light comes from
        for l in filters.FILTERS:
            self.assertIn(l["kind"], ("steady", "curve"))
            for name in l["gates"] + ([l["show"]] if l["show"] else []):
                self.assertIn(name, g)
        self.assertEqual(11, len(filters.public())); self.assertNotIn("artsy", [f["id"] for f in filters.public()])
        for l in filters.FILTERS:
            one = filters.filters_graph("0:v", "lk", only=l["id"], look_in="1:v")
            for o in filters.FILTERS:
                if o["id"] != l["id"] and o.get("look") and l.get("look"):
                    continue                                                          # the two looks share their gate names
                if o["id"] != l["id"]:
                    for name in o["gates"] + ([o["show"]] if o["show"] else []):
                        self.assertNotIn(name, one, (l["id"], name))                   # nothing is computed for a filter that is not there

    def test_the_command_line_has_no_logo_input_when_there_is_no_logo_and_listens_faster_with_filters(self):
        c = logo_cmd("ffmpeg", 7, None, encoder="libx264", filters_size=(1920, 1080))
        self.assertEqual(1, c.count("-i")); self.assertIn("-stats_period", c); self.assertNotIn("overlay@lg", " ".join(c))
        c2 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264")
        self.assertEqual(2, c2.count("-i")); self.assertNotIn("-stats_period", c2)      # the Pi's older ffmpeg never sees the flag
        c3 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264", filters_size=(1920, 1080))
        self.assertEqual(2, c3.count("-i")); self.assertIn("overlay@lg", " ".join(c3)); self.assertIn("blend@rgb_x", " ".join(c3))
        c4 = logo_cmd("ffmpeg", 7, None, encoder="libx264", filters_size=(1920, 1080), filter_only="neon")
        self.assertIn("blend@neon", " ".join(c4)); self.assertNotIn("blend@rgb_x", " ".join(c4))


class LookGraphTests(unittest.TestCase):
    """Soft glow and Sparks (2026-12-21): the graph, the typed commands and the ffmpeg command line that carries their second input and small-picture output."""

    def test_the_two_looks_are_steady_always_held_effects_that_the_page_can_tell_apart(self):
        self.assertEqual(("softglow", "ripple", "ring", "aura", "bloom", "sparks"), filters.LOOK_IDS)
        for fid in filters.LOOK_IDS:
            self.assertEqual("steady", filters.BY_ID[fid]["kind"]); self.assertTrue(filters.params(fid)["hold"])
        pub = {f["id"]: f for f in filters.public()}
        self.assertTrue(pub["softglow"]["look"] and pub["sparks"]["look"]); self.assertFalse(pub["neon"]["look"])
        self.assertEqual("Faint", pub["softglow"]["strength_lo"]); self.assertEqual("Bright", pub["softglow"]["strength_hi"])
        self.assertEqual(["amount"], [o["key"] for o in pub["sparks"]["options"]]); self.assertEqual([], pub["softglow"]["options"])
        self.assertEqual((), filters.graph_sig("sparks")); self.assertEqual((), filters.graph_sig("softglow"))     # no setting rebuilds the stage

    def test_a_look_is_only_built_when_it_is_given_the_input_its_light_comes_from(self):
        self.assertNotIn("lk_tap", filters.filters_graph("0:v", "lk", only="softglow"))
        g = filters.filters_graph("0:v", "lk", only="softglow", look_in="2:v")
        for part in ("setpts=PTS-STARTPTS", "split=3", f"[{filters.LOOK_TAP}]", "[2:v]format=rgba", "alphaextract", "eq@lk_dim", "blend@lk_add=all_mode=addition:enable=0",
                     "alphamerge", "overlay=format=yuv420[lk"):
            self.assertIn(part, g)
        self.assertIn(f"fps={filters.LOOK_FPS},scale={filters.LOOK_W}:{filters.LOOK_H}", g)
        self.assertNotIn("neon", g)                                      # only the one in use

    def test_a_look_dims_the_picture_by_its_strength_and_switching_it_off_restores_it(self):
        on = b"".join(filters.on_commands("softglow", filters.params("softglow", {"strength": 1.0}))).decode()
        self.assertIn("eq@lk_dim -1 contrast 0.350", on); self.assertIn("eq@lk_dim -1 brightness -0.325", on); self.assertIn("blend@lk_add -1 enable 1", on)
        self.assertNotIn("colorchannelmixer", on)                                   # one brightness multiply: three colour commands left a cyan frame
        faint = b"".join(filters.param_commands("sparks", filters.params("sparks", {"strength": 0.0}))).decode()
        self.assertIn("contrast 0.850", faint)
        off = b"".join(filters.off_commands("sparks")).decode()
        self.assertIn("blend@lk_add -1 enable 0", off); self.assertIn("eq@lk_dim -1 contrast 1", off); self.assertIn("eq@lk_dim -1 brightness 0", off)
        self.assertEqual([], filters.step_commands("softglow", 3.0, None, 0.0))        # nothing is stepped: the layer carries the beat

    def test_the_command_line_gets_a_raw_second_input_and_a_second_output_for_the_small_picture_and_the_logo_input_moves_after_it(self):
        argv = logo_cmd("ffmpeg", 5, "/tmp/logo.png", filters_size=(1920, 1080), filter_only="softglow", look_fds=(8, 9))
        i = argv.index("/dev/fd/9")
        self.assertEqual(["-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{filters.LOOK_W}x{filters.LOOK_H}", "-framerate", str(filters.LOOK_FPS), "-i"], argv[i - 9:i])
        g = argv[argv.index("-filter_complex") + 1]
        self.assertIn("[1:v]format=rgba", g); self.assertIn("[2:v]scale=", g)                      # the layer is input 1, the logo input 2
        self.assertEqual(["-map", f"[{filters.LOOK_TAP}]", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-flush_packets", "1", "pipe:8"], argv[-12:])
        self.assertEqual("pipe:1", argv[-13])                                                       # the program is still the first output
        plain = logo_cmd("ffmpeg", 5, None, filters_size=(1920, 1080), filter_only="neon", look_fds=(8, 9))
        self.assertNotIn("/dev/fd/9", plain); self.assertNotIn("rawvideo", plain)                  # another effect never gets the extra input

    def test_the_second_input_comes_after_the_background_picture_when_there_is_one(self):
        argv = logo_cmd("ffmpeg", 5, None, filters_size=(1920, 1080), filter_only="sparks", fade=True, aux_fd=6, look_fds=(8, 9))
        self.assertIn("[2:v]format=rgba", argv[argv.index("-filter_complex") + 1])


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class FiltersFfmpegTests(unittest.TestCase):
    def test_the_whole_graph_and_each_filter_alone_run_at_two_stream_sizes_on_a_real_stream_format(self):
        graphs = [filters.filters_graph("0:v", "lk")] + [filters.filters_graph("0:v", "lk", only=f["id"]) for f in filters.FILTERS]
        for g in graphs:
            for size in ("1280x720", "640x360"):
                r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30,format=yuv420p", "-t", "1", "-filter_complex", g + ";[lk]null[o]", "-map", "[o]",
                                    "-f", "null", "-"], capture_output=True, text=True)
                self.assertEqual(0, r.returncode, (g[:80], r.stderr[:500]))

    def test_the_colour_wash_tints_the_picture_when_on_and_leaves_it_alone_when_off(self):
        def mean_rgb(opacity, enable):
            g = filters.filters_graph("0:v", "lk", only="cycle").replace("all_opacity=0.6:enable=0", f"all_opacity={opacity}:enable={enable}") + ";[lk]format=rgb24,scale=1:1[o]"
            r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=0x405060:s=320x180:r=30,format=yuv420p", "-t", "1", "-filter_complex", g, "-map", "[o]", "-frames:v", "1",
                                "-f", "rawvideo", "-"], capture_output=True, check=True)
            return list(r.stdout[:3])
        self.assertLess(max(abs(a - b) for a, b in zip(mean_rgb(0.9, 0), [64, 80, 96])), 3)       # off: the picture as it was (to a rounding)
        self.assertGreater(max(abs(a - b) for a, b in zip(mean_rgb(0.9, 1), [64, 80, 96])), 8)      # on: tinted

    def test_a_stage_with_no_logo_and_a_filter_passes_the_picture_and_a_filter_changes_it_without_a_restart(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "in.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=0x203040:s=640x360:r=30,noise=alls=30:allf=t", "-t", "6", "-c:v", "libx264", "-g", "15", "-bf", "0",
                        "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", src], check=True)
        from vsswitch.core import Splitter
        sp = Splitter()
        with open(src, "rb") as fh:
            fr = [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]
        got = []
        st = LogoStage(FFMPEG, None, got.append, encoder="libx264", filters_size=(640, 360), filter_only="cycle"); st.start(); self.addCleanup(st.close)
        for i, f in enumerate(fr):
            if i == 60:
                st.set_filter("cycle")                            # the wash tints the picture from here
            if i == 120:
                st.set_filter(None)                               # off
            st.write(b"".join(f.psi + f.packets), f.pts, f.key)
            time.sleep(1 / 30)
        time.sleep(2.0)
        out = os.path.join(d, "out.ts")
        with open(out, "wb") as fh:
            fh.write(b"".join(got))
        r = subprocess.run([FFMPEG, "-v", "error", "-i", out, "-vf", "format=rgb24,scale=1:1", "-f", "rawvideo", "-"], capture_output=True, check=True)
        px = [r.stdout[i:i + 3] for i in range(0, len(r.stdout), 3)]
        self.assertGreater(len(px), 150)
        mean = lambda part: [sum(p[c] for p in part) / len(part) for c in range(3)]
        before, during = mean(px[5:45]), mean(px[70:105])
        self.assertGreater(max(abs(a - b) for a, b in zip(before, during)), 6)      # tinted while on (the first frames are lost to ffmpeg's start: ~6 frames earlier than the input's)
        self.assertEqual(0, st.restarts)                                # one ffmpeg the whole time: the stream never broke

    def test_a_look_dims_the_world_and_leaves_the_people_alone_with_one_ffmpeg_and_a_steady_stream(self):
        """Soft glow on the real stage. Vision is replaced by a mask that says the left half of the picture is a person: that half must stay as bright as it was, the right half must go dark."""
        from unittest import mock
        import numpy as np
        from vsapp import looks
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "in.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "color=0x808080:s=640x360:r=30,noise=alls=20:allf=t", "-t", "6", "-c:v", "libx264", "-g", "15", "-bf", "0",
                        "-b:v", "3M", "-pix_fmt", "yuv420p", "-f", "mpegts", src], check=True)
        from vsswitch.core import Splitter
        sp = Splitter()
        with open(src, "rb") as fh:
            fr = [f for f in sp.feed(fh.read()) + sp.flush() if f.pts is not None]
        def left_half(rgb):
            m = np.zeros((looks.LOOK_H, looks.LOOK_W), np.float32); m[:, : looks.LOOK_W // 2] = 1.0
            return m
        got = []
        with mock.patch("vsapp.people.mask", left_half):
            st = LogoStage(FFMPEG, None, got.append, encoder="libx264", filters_size=(640, 360), filter_only="softglow", look_beat=lambda: (None, 0.5)); st.start(); self.addCleanup(st.close)
            for i, f in enumerate(fr[:150]):
                if i == 30:
                    st.set_filter("softglow", filters.params("softglow", {"strength": 1.0}))
                st.write(b"".join(f.psi + f.packets), f.pts, f.key)
                time.sleep(1 / 30)
            time.sleep(2.0)
            fed = st.status().get("look", {}).get("frames", 0)
        out = os.path.join(d, "out.ts")
        with open(out, "wb") as fh:
            fh.write(b"".join(got))
        def half_means(t):
            r = subprocess.run([FFMPEG, "-v", "error", "-ss", str(t), "-i", out, "-frames:v", "1", "-vf", "format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
            a = np.frombuffer(r.stdout, np.uint8).reshape(360, 640)
            return a[:, 20:140].mean(), a[:, 500:620].mean()
        l1, r1 = half_means(3.5)                                          # while it is on (ffmpeg starts a second behind the input, so the moment it went on cannot be told from the file)
        self.assertGreater(l1 - r1, 30)                                   # the world dimmed ...
        self.assertGreater(l1, 110)                                       # ... the person did not (the grey of the source is about 130)
        self.assertGreater(fed, 30)                                       # the feeder answered the small pictures, one for one
        self.assertEqual(0, st.restarts)                                  # one ffmpeg the whole time: the stream never broke
        n = subprocess.run([FFMPEG, "-v", "error", "-i", out, "-f", "null", "-"], capture_output=True)
        self.assertEqual(0, n.returncode)

    def test_a_pulse_ends_by_itself_and_is_off_again_but_a_held_filter_never_does(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []
        st.cmds.put = sent.append                                      # no ffmpeg here: only what would be typed
        filters.seconds, was = (lambda fid, p=None: 0.3), filters.seconds         # a pulse that runs for 0.3 s (the setting itself cannot be below 3 s)
        self.addCleanup(setattr, filters, "seconds", was)
        ended = []; st.on_filter_end = lambda: ended.append(1)
        st.set_filter("rgb", {"bounce": True}); self.assertEqual("rgb", st.status()["filter"])
        st.stop.clear(); import threading
        threading.Thread(target=st._curve_loop, daemon=True).start(); self.addCleanup(st.stop.set)
        time.sleep(0.8)
        self.assertIsNone(st.status()["filter"])                        # over: plain picture again
        self.assertEqual([1], ended)
        self.assertIn(b"cblend@rgb_x -1 enable 0\n", sent)
        self.assertTrue(any(b"all_opacity" in s for s in sent))
        st.set_filter("rgb", {"strength": 1.0, "hold": True}); time.sleep(0.8)
        self.assertEqual("rgb", st.status()["filter"]); self.assertEqual([1], ended)       # held: still on, nothing ended

    def test_a_filter_chosen_while_another_is_on_replaces_it_and_a_stage_built_for_one_filter_leaves_another_alone(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("cycle"); st.set_filter("warp")
        self.assertIn(b"cblend@wash -1 enable 0\n", sent); self.assertEqual("warp", st.status()["filter"])
        st.set_filter(None); self.assertIsNone(st.status()["filter"])
        with self.assertRaises(ValueError):
            st.set_filter("nope")
        plain = LogoStage("/no/such/ffmpeg", "/a/l.png", lambda b: None)
        with self.assertRaises(ValueError):
            plain.set_filter("cycle")                                      # a stage built without filters (the Pi) refuses
        one = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360), filter_only="neon")
        one.cmds.put = sent.append; n = len(sent)
        one.set_filter("rgb"); self.assertIsNone(one.status()["filter"]); self.assertEqual(n, len(sent))   # the engine is replacing this stage

    def test_a_slider_moved_while_a_filter_is_on_reaches_the_running_ffmpeg_and_a_hold_made_a_pulse_pulses_once_more(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("cycle"); sent.clear()
        st.set_filter_params("cycle", {"strength": 0.25, "hold": True})
        self.assertEqual([b"cblend@wash -1 all_opacity 0.250\n"], sent)
        sent.clear(); st.set_filter_params("neon", {"strength": 0.5, "hold": True}); self.assertEqual([], sent)    # not the filter that is on
        st.set_filter("melt", {"strength": 1.0, "hold": True}); t0 = st._filter_t0; time.sleep(0.05)
        st.set_filter_params("melt", {"strength": 1.0, "hold": False})
        self.assertGreater(st._filter_t0, t0)                                                                       # its pulse begins now


class EngineFiltersTests(unittest.TestCase):
    def test_unusual_settings_still_make_graphs_ffmpeg_accepts_and_the_live_commands_are_understood(self):
        odd = {"neon": {"dim": 0.9, "strength": 1.0}, "cycle": {"speed": 4, "blur": 12, "c1": "#000000", "c4": "#FFFFFF"}, "warp": {"speed": 3}, "rgb": {"amount": 100, "spin": 1.0},
               "melt": {"drip": 0.008}}
        for fid, saved in odd.items():
            g = filters.filters_graph("0:v", "lk", only=fid, saved=saved)
            r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30,format=yuv420p", "-t", "1", "-filter_complex", g + ";[lk]null[o]", "-map", "[o]",
                                "-f", "null", "-"], capture_output=True, text=True)
            self.assertEqual(0, r.returncode, (fid, r.stderr[:400]))

    def test_neon_dim_changes_the_running_picture_without_a_restart(self):
        cmd = logo_cmd(FFMPEG, 0, None, filters_size=(640, 360), filter_only="neon")
        self.assertTrue(any("eq@neon_d" in a for a in cmd))
        # eq takes `brightness` at run time: ffmpeg answers a command to it with Success, not "Command not found"
        r = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=30", "-t", "1", "-vf", "eq@x=brightness=0:enable=1,sendcmd=c='0.2 eq@x brightness -0.5'", "-f", "null", "-"],
                           capture_output=True, text=True)
        self.assertEqual(0, r.returncode, r.stderr[:300]); self.assertEqual("", r.stderr.strip())

    def _engine(self):
        e = Engine("ffmpeg", hls_ffmpeg="/no/such/ffmpeg")
        self.addCleanup(lambda: [s.close() for s in e._stages()])
        return e

    def _promote(self, e):
        if e._next is not None:
            e._stage_out(e._next, b"")

    def test_the_engine_passes_a_beat_to_a_swelling_effect_and_not_when_bounce_is_off(self):
        e = self._engine()
        e.set_filter("neon", filters.params("neon", {"bounce": True}), beat=True); self._promote(e)
        self.assertTrue(e.swell_on()); self.assertFalse(e.look_on()); self.assertIsNone(e.beat_filter)
        e.pulse_filter(1.0); self.assertIsNotNone(e.logo._swell_t0)                                 # the beat reaches the stage that carries it
        e.set_filter_params("neon", filters.params("neon", {"bounce": False})); self.assertFalse(e.swell_on())
        e.logo._swell_t0 = None; e.pulse_filter(1.0); self.assertIsNone(e.logo._swell_t0)           # bounce off: just on, no swell
        e.set_filter("softglow", filters.params("softglow", {"bounce": False})); self.assertFalse(e.look_on())     # a look without bounce does not ask for the beat
        e.set_filter_params("softglow", filters.params("softglow", {"bounce": True})); self.assertTrue(e.look_on())                    # ticked again

    def test_beat_bounce_turned_on_and_off_on_a_pulsing_effect_waits_for_the_beat_or_just_stays_on(self):
        e = self._engine()
        e.set_filter("rgb", filters.params("rgb", {"bounce": True}), beat=True); self._promote(e)
        self.assertEqual("rgb", e.beat_filter); self.assertFalse(e.logo.filter_on)                  # waiting for a beat
        e.set_filter_params("rgb", filters.params("rgb", {"bounce": False}))
        self.assertIsNone(e.beat_filter); self.assertTrue(e.logo.filter_on)                         # Beat Bounce off: just on, now
        e.set_filter_params("rgb", filters.params("rgb", {"bounce": True})); self.assertEqual("rgb", e.beat_filter)

    def test_the_first_filter_puts_the_stage_in_the_path_and_it_stays_when_the_logo_goes(self):
        e = self._engine()
        self.assertIsNone(e.logo)
        e.set_filter("neon"); self._promote(e)
        self.assertIsNotNone(e.logo); self.assertEqual("neon", e.filter_status()); self.assertEqual("neon", e.logo.filter_only)
        first = e.logo
        e.set_logo(None); self.assertIs(first, e.logo)                 # no logo, but a filter is in use: same stage

    def test_a_look_gets_a_stage_with_its_feeder_and_the_apps_beat_and_is_a_steady_effect_not_a_beat_pulse(self):
        e = self._engine()
        e.set_filter("softglow", beat=True); self._promote(e)
        st = e.logo
        self.assertEqual("softglow", st.look_fid); self.assertTrue(e.look_on()); self.assertIsNone(e.beat_filter)        # steady: no pulses to wait for
        self.assertEqual((None, 0.0), st.look_beat())                                                                       # until the app gives the detector's beat
        e.look_beat = lambda: (0.25, 0.7)
        self.assertEqual((0.25, 0.7), st.look_beat())                                                                       # the stage asks the engine each time (the app sets it later)
        self.assertIsNone(e.logo.status().get("look") and None)
        e.set_filter("sparks"); self.assertEqual("sparks", e._next.look_fid); self.assertIs(st, e.logo)                      # another look: a new stage beside the running one
        self._promote(e)
        e.set_filter("sparks"); self.assertFalse(e.look_on())                                                              # tapping the one that is on turns it off (steady)
        e.set_filter("neon"); self.assertIsNone(e._next.look_fid)                                                          # another effect has no feeder

    def test_choosing_another_filter_builds_a_stage_with_only_that_filter_beside_the_running_one(self):
        e = self._engine()
        e.set_filter("neon"); self._promote(e); first = e.logo
        e.set_filter("melt")
        self.assertIs(first, e.logo); self.assertEqual("melt", e._next.filter_only)       # the old one keeps the picture until the new one has one
        self.assertEqual("melt", e._next.filter); self.assertTrue(e._next.filter_on)      # ... and the new one is built with the filter already on
        self._promote(e)
        self.assertEqual("melt", e.logo.filter_only); self.assertEqual("melt", e.filter_status())

    def test_an_option_in_the_graph_builds_a_new_stage_beside_the_running_one_and_a_live_option_does_not(self):
        e = self._engine()
        e.set_filter("rgb", filters.params("rgb")); self._promote(e); first = e.logo
        e.set_filter_params("rgb", filters.params("rgb", {"strength": 0.5, "seconds": 20}))          # slider and pulse length: typed commands
        self.assertIs(first, e.logo); self.assertIsNone(e._next)
        e.set_filter_params("rgb", filters.params("rgb", {"amount": 60}))                            # how far apart is in the graph
        self.assertIs(first, e.logo); self.assertIsNotNone(e._next); self.assertEqual(60, e._next.filter_saved["amount"])
        self.assertTrue(e._next.filter_on)
        self._promote(e); self.assertIsNot(first, e.logo)

    def test_tapping_a_steady_or_held_filter_again_turns_it_off_but_a_pulse_begins_again(self):
        e = self._engine()
        e.set_filter("neon"); self._promote(e)
        e.set_filter("neon"); self.assertIsNone(e.filter_status()); self.assertIsNone(e.logo.filter)         # tapped again: off
        e.set_filter("neon"); self.assertEqual("neon", e.filter_status())
        e.set_filter("melt", {"strength": 1.0, "hold": False}); self._promote(e)
        t0 = e.logo._filter_t0; time.sleep(0.02)
        e.set_filter("melt", {"strength": 1.0, "hold": False}); self.assertEqual("melt", e.filter_status()); self.assertGreater(e.logo._filter_t0, t0)   # a pulse restarts
        e.set_filter_params("melt", {"strength": 1.0, "hold": True}); self.assertEqual("melt", e.filter_status())      # made "Always on" while it runs: on and staying
        e.set_filter("melt", {"strength": 1.0, "hold": True}); self.assertIsNone(e.filter_status())              # tapped again: off

    def test_a_finished_pulse_leaves_the_stage_after_the_wait_but_a_held_filter_stays(self):
        e = self._engine()
        e.set_filter("rgb", {"strength": 1.0, "hold": False}); self._promote(e)
        e._filter_ended(); e._disarm_timer.cancel(); self.assertIsNone(e.filter_status())
        e._disarm(); self.assertIsNone(e.filter_armed); self.assertIsNone(e.logo)          # nothing in use: the plain copy takes over
        e.set_filter("rgb", {"strength": 1.0, "hold": True}); self._promote(e); e._disarm_timer.cancel()
        e._disarm(); self.assertEqual("rgb", e.filter_armed); self.assertIsNotNone(e.logo)

    def test_on_the_beat_a_pulsing_filter_waits_pulses_when_told_stays_chosen_after_and_a_tap_turns_it_off(self):
        e = self._engine()
        p = {"strength": 1.0, "hold": False}
        e.set_filter("rgb", p, beat=True); self._promote(e)
        self.assertEqual("rgb", e.filter_status()); self.assertEqual("rgb", e.beat_filter)
        self.assertEqual("rgb", e.logo.filter); self.assertFalse(e.logo.filter_on)                              # chosen, not pulsing
        e.pulse_filter(1.0); self.assertTrue(e.logo.filter_on)
        e._filter_ended(); self.assertEqual("rgb", e.filter_status())                                           # between pulses it stays chosen...
        e._disarm_timer.cancel(); e._disarm(); self.assertEqual("rgb", e.filter_armed); self.assertIsNotNone(e.logo)   # ...and in the stage, after the wait too
        e.set_filter("rgb", p, beat=True); self.assertIsNone(e.filter_status()); self.assertIsNone(e.beat_filter)   # tapped again: off

    def test_beat_mode_does_not_touch_steady_or_held_filters_and_a_beat_with_nothing_chosen_does_nothing(self):
        e = self._engine()
        e.pulse_filter(1.0)                                                                                       # nothing chosen: nothing happens
        e.set_filter("neon", {"strength": 0.8}, beat=True); self._promote(e)
        self.assertIsNone(e.beat_filter); self.assertTrue(e.logo.filter_on)                                       # steady: on at once as ever
        e.set_filter("melt", {"strength": 1.0, "hold": True}, beat=True); self._promote(e)
        self.assertIsNone(e.beat_filter); self.assertTrue(e.logo.filter_on)                                       # "Always on": on at once
        e.set_filter("rgb", {"strength": 1.0, "hold": False}); self.assertIsNone(e.beat_filter)                    # without `beat`: the old tap-to-pulse

    def test_nothing_in_the_stage_touches_the_recordings(self):
        import vsapp.overlay as ov, vsapp.filters as lk
        for mod in (ov, lk):
            with open(mod.__file__) as fh:
                self.assertNotIn("recorder", fh.read().replace("recordings", ""))


class AppFiltersTests(unittest.TestCase):
    def _app(self):
        from vsapp.tests.test_app import AppTests
        t = AppTests("setUp"); t.setUp(); self.addCleanup(t.tearDown)
        return t.app

    def test_filters_are_off_the_menu_and_refused_unless_the_machine_allows_them(self):
        app = self._app()
        self.assertFalse(app.state()["filters"]["available"]); self.assertNotIn("looks", app.state())
        with self.assertRaises(ValueError):
            app.set_filter("cycle")
        with self.assertRaises(ValueError):
            app.set_filter_params({"id": "cycle", "strength": 0.2})
        app.filters_ok = True
        self.assertTrue(app.state()["filters"]["available"]); self.assertEqual(11, len(app.state()["filters"]["items"]))
        with self.assertRaises(ValueError):
            app.set_filter("nope")
        with self.assertRaises(ValueError):
            app.set_filter_params({"id": "nope"})

    def test_on_the_beat_needs_the_machine_the_show_sound_and_numpy_and_otherwise_pulses_stay_by_tap(self):
        from vsapp.showaudio import Relay
        app = self._app()
        self.assertFalse(app.start_beat()); self.assertIsNone(app.beat_listener)                       # not the Mac (filters off here)
        app.filters_ok = True
        self.assertFalse(app.start_beat())                                                    # no show sound on this engine
        self.assertIsNone(app.state()["filters"]["beat"])
        told = []
        app.engine.set_filter = lambda fid, p=None, **kw: told.append((fid, kw))
        app.set_filter("rgb"); self.assertEqual([("rgb", {})], told)                          # by tap, as before
        app.engine.show_audio = Relay()
        self.assertTrue(app.start_beat()); self.addCleanup(app.beat_listener.stop)
        self.assertIs(app.beat_listener, app.engine.show_audio.beat_tap)
        self.assertTrue(app.start_beat())                                                     # again: the same one, not a second listener
        st = app.state()["filters"]["beat"]
        self.assertEqual({"locked": False, "bpm": None, "source": None, "problem": None}, st)
        app.set_filter("rgb"); self.assertEqual(("rgb", {"beat": True}), told[-1])             # now it waits for the beat
        sent = []
        app.engine.pulse_filter = sent.append
        app.beat_listener.on_pulse(1.0); self.assertEqual([1.0], sent)                                  # a pulse from the detector reaches the engine

    def test_a_look_wants_the_beat_like_a_pulsing_effect_and_the_apps_detector_feeds_it(self):
        from vsapp.showaudio import Relay
        app = self._app()
        app.filters_ok = True
        app.engine.show_audio = Relay()
        self.assertFalse(app.beat_wanted())
        self.assertTrue(app.start_beat()); self.addCleanup(app.beat_listener.stop)
        self.assertEqual(app._look_beat, app.engine.look_beat)                       # the engine's stages ask the app for the beat
        self.assertEqual((None, 0.0), app._look_beat())                                 # no lock, no sound yet
        app.beat_listener.det.level = 0.6
        self.assertEqual((None, 0.6), app._look_beat())
        app.engine.look_on = lambda: True
        self.assertTrue(app.beat_wanted())                                              # so the Mac's own sound input opens when no lights sound arrives
        app.beat_listener = None
        self.assertEqual((None, 0.0), app._look_beat())                                 # never raises

    def test_without_the_lights_sound_the_pulses_listen_to_the_macs_own_input_only_while_an_effect_waits_for_the_beat(self):
        import time as _t
        from vsapp.showaudio import Relay
        from vsapp import beatinput
        opened = []
        class FakeInput:
            def __init__(self, on_block): self.on_block, self.name, self.error = on_block, "Fake mic", None
            def start(self): opened.append(self); return True
            def stop(self): opened.remove(self)
        was = beatinput.MacInput; beatinput.MacInput = FakeInput; self.addCleanup(setattr, beatinput, "MacInput", was)
        app = self._app(); app.filters_ok = True; app.engine.show_audio = Relay()
        app.engine.beat_filter = None
        self.assertTrue(app.start_beat()); self.addCleanup(app.beat_listener.stop)
        app._beat_input_sync(); _t.sleep(0.1); self.assertEqual([], opened)                  # nothing is waiting for a beat: nothing listens, no permission asked
        app.engine.beat_filter = "warp"
        app._beat_input_sync()
        for _ in range(50):
            if opened: break
            _t.sleep(0.02)
        self.assertEqual(1, len(opened)); self.assertIs(app.beat_input, opened[0])
        self.assertEqual("Fake mic", app.state()["filters"]["beat"]["source"])
        opened[0].on_block(bytes(3840)); self.assertEqual(1, app.beat_listener.q.qsize())    # its sound goes to the detector
        r = app.engine.show_audio; r.packets, r.last_packet = 5, r.clock()                   # the lights' sound arrives: the Mac's input is let go
        self.assertEqual("lights", app.state()["filters"]["beat"]["source"])
        app._beat_input_sync(); self.assertEqual([], opened); self.assertIsNone(app.beat_input)

    def test_a_mac_with_no_input_or_no_permission_says_so_on_the_row_and_nothing_breaks(self):
        import time as _t
        from vsapp.showaudio import Relay
        from vsapp import beatinput
        class Deaf:
            def __init__(self, on_block): self.name, self.error = None, "permission denied"
            def start(self): return False
            def stop(self): pass
        was = beatinput.MacInput; beatinput.MacInput = Deaf; self.addCleanup(setattr, beatinput, "MacInput", was)
        app = self._app(); app.filters_ok = True; app.engine.show_audio = Relay(); app.engine.beat_filter = "melt"
        self.assertTrue(app.start_beat()); self.addCleanup(app.beat_listener.stop)
        app._beat_input_sync()
        for _ in range(50):
            if not app._mic_opening: break
            _t.sleep(0.02)
        self.assertIsNone(app.beat_input)
        self.assertEqual("permission denied", app.state()["filters"]["beat"]["problem"])

    def test_a_saved_always_on_is_kept_because_the_box_is_back(self):
        import json
        app = self._app()
        with open(app.path, "w") as fh:
            json.dump({"filters": {"melt": {"hold": True}, "neon": {}, "warp": {"bounce": True}, "border": {"strength": 0.2}, "echo": {"hold": True}}}, fh)
        s = app._load()["filters"]
        self.assertNotIn("border", s); self.assertNotIn("echo", s)                                  # effects that were removed are dropped from the file
        self.assertTrue(s["melt"]["hold"]); self.assertTrue(s["neon"]["hold"]); self.assertFalse(s["warp"]["hold"])

    def test_the_relay_gives_the_beat_detector_a_copy_of_the_sound_it_receives(self):
        import struct
        from vsapp.showaudio import Relay, HEADER
        r = Relay(); got = []
        r.beat_tap = type("T", (), {"feed": lambda self, b: got.append(len(b))})()
        pcm = bytes(960 * 4)
        r.feed(HEADER.pack(b"VST1", 1, 48000, 2, 1) + pcm)
        self.assertEqual([len(pcm)], got)

    def test_a_filters_settings_are_saved_under_filters_in_the_settings_and_reach_the_engine(self):
        app = self._app(); app.filters_ok = True
        told = []
        app.engine.set_filter_params = lambda fid, p: told.append((fid, p))
        app.engine.set_filter = lambda fid, p=None: told.append(("on", fid, p))
        app.set_filter_params({"id": "neon", "strength": 0.9, "dim": 0.5})
        app.set_filter_params({"id": "melt", "hold": True})
        saved = app.s["filters"]
        self.assertEqual({"strength": 0.9, "hold": True, "dim": 0.5}, {k: saved["neon"][k] for k in ("strength", "hold", "dim")})
        self.assertEqual({"strength": 0.85, "hold": True}, {k: saved["melt"][k] for k in ("strength", "hold")})
        self.assertEqual(("neon", saved["neon"]), told[0])
        items = {i["id"]: i for i in app.state()["filters"]["items"]}
        self.assertEqual(0.9, items["neon"]["strength"]); self.assertTrue(items["melt"]["hold"]); self.assertFalse(items["rgb"]["bounce"])
        self.assertTrue(items["neon"]["strength_lo"] and items["neon"]["strength_hi"])                  # the words at the ends of the slider reach the page
        app.set_filter("melt"); self.assertEqual(("on", "melt", saved["melt"]), told[-1])          # tapping it uses what was saved
        app.set_filter_params({"id": "melt", "strength": 7}); self.assertEqual(1.0, app.s["filters"]["melt"]["strength"])    # clamped

    def test_settings_survive_a_restart_but_the_filter_itself_is_not_saved_as_on(self):
        app = self._app(); app.filters_ok = True
        app.engine.set_filter = lambda fid, p=None: None
        app.set_filter_params({"id": "warp", "strength": 0.3}); app.set_filter("warp")
        self.assertEqual(0.3, app.s["filters"]["warp"]["strength"])
        self.assertNotIn("on", app.s["filters"]["warp"])

    def test_every_option_of_every_filter_is_in_the_settings_file_and_an_edited_file_is_made_safe_on_load(self):
        app = self._app()
        for l in filters.FILTERS:
            self.assertEqual(set(filters.option_keys(l["id"])), set(app.s["filters"][l["id"]]), l["id"])
        self.assertEqual(40, app.s["filters"]["rgb"]["amount"]); self.assertEqual(9.0, app.s["filters"]["warp"]["seconds"]); self.assertEqual("#FF2060", app.s["filters"]["cycle"]["c1"])
        import json
        with open(app.path, "w") as fh:
            json.dump({"filters": {"rgb": {"amount": 500, "seconds": "x"}, "melt": {"drip": 9}, "neon": {"dim": -5}}}, fh)
        s = app._load()["filters"]
        self.assertEqual(100, s["rgb"]["amount"]); self.assertEqual(9.0, s["rgb"]["seconds"]); self.assertEqual(0.008, s["melt"]["drip"]); self.assertEqual(0.9, s["neon"]["dim"])

    def test_an_option_is_saved_clamped_and_reaches_the_engine_and_a_filter_ignores_another_filters_keys(self):
        app = self._app(); app.filters_ok = True
        told = []
        app.engine.set_filter_params = lambda fid, p: told.append((fid, p))
        app.set_filter_params({"id": "rgb", "amount": 80, "dim": 0.4, "seconds": 99})
        e = app.s["filters"]["rgb"]
        self.assertEqual(80, e["amount"]); self.assertEqual(30.0, e["seconds"]); self.assertNotIn("dim", e)
        self.assertEqual(80, told[-1][1]["amount"])
        opts = {o["key"]: o for o in {i["id"]: i for i in app.state()["filters"]["items"]}["rgb"]["options"]}
        self.assertEqual(80, opts["amount"]["value"]); self.assertEqual("How far apart", opts["amount"]["label"]); self.assertEqual(30.0, opts["seconds"]["value"])
        self.assertEqual(("Close", "Wide"), (opts["amount"]["lo"], opts["amount"]["hi"]))


class FilterOptionsTextTests(unittest.TestCase):
    def test_options_reach_the_graph_or_the_commands_as_they_say(self):
        g = filters.filters_graph("0:v", "o", only="rgb", saved={"amount": 20, "spin": 0.25})
        self.assertIn("x='20*cos(1.5708*t)'", g); self.assertIn("y='-20*sin(1.5708*t)'", g)       # the push turns once every 4 s (the slowest setting is 4 times slower than before 2026-12-22), red one way and blue the other
        self.assertIn("scroll=v=0.008", filters.filters_graph("0:v", "o", only="melt", saved={"drip": 0.008}))
        w = filters.filters_graph("0:v", "o", only="cycle", saved={"c1": "#112233", "c4": "#FEDCBA", "speed": 2, "blur": 7})
        for want in ("0x112233", "0xFEDCBA", "speed=0.01000", "sigma=7", "hardlight"):
            self.assertIn(want, w)
        self.assertEqual(filters.graph_sig("rgb", filters.params("rgb")), filters.graph_sig("rgb", {"amount": 40}))
        self.assertNotEqual(filters.graph_sig("rgb", filters.params("rgb")), filters.graph_sig("rgb", {"amount": 90}))
        self.assertEqual((), filters.graph_sig("neon", filters.params("neon")))                 # neon and warp options are all live

    def test_the_rgb_split_turns_round_all_the_time_so_each_direction_takes_its_turn(self):
        g = filters.filters_graph("0:v", "o", only="rgb")
        self.assertIn("cos(", g); self.assertIn("sin(", g); self.assertIn("eval=frame", g)         # worked out per frame from the picture's time, not typed in
        self.assertNotIn("rgbashift", g)
        for gate in ("overlay@rgb_r", "overlay@rgb_b"):
            self.assertIn(gate, g)

    def test_live_options_are_typed_commands(self):
        self.assertIn(b"brightness -0.500", b"".join(filters.param_commands("neon", filters.params("neon", {"dim": 0.5}))))
        a = filters.warp_k(filters.params("warp", {"hold": True, "speed": 2, "strength": 1.0}), 1.0)
        b = filters.warp_k(filters.params("warp", {"hold": True, "speed": 1, "strength": 1.0}), 1.0)
        self.assertNotEqual(a, b)                                                                # speed changes where the wobble is
        pulse = filters.warp_k(filters.params("warp", {"bounce": True, "seconds": 20}), 7.0, 10.0)             # the middle of a 20 s pulse is at its fullest
        short = filters.warp_k(filters.params("warp", {"bounce": True, "seconds": 9}), 7.0, 10.0)               # 10 s into a 9 s pulse: already over
        self.assertNotEqual((0.0, 0.0), pulse); self.assertEqual((0.0, 0.0), short)

    def test_a_pulse_follows_its_own_length(self):
        p = filters.params("melt", {"seconds": 20})
        self.assertEqual(20.0, filters.seconds("melt", p)); self.assertEqual(filters.CURVE_S, filters.seconds("neon", filters.params("neon")))
        mid = lambda s: filters.step_command("melt", s, p)
        self.assertEqual(mid(10.0), filters.step_command("melt", 4.5, filters.params("melt")))   # the middle of 20 s equals the middle of 9 s

    def test_a_stage_can_choose_a_pulse_without_starting_it_and_a_beat_pulse_runs_for_the_length_it_is_given(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("melt", filters.params("melt", {"hold": False}), idle=True)
        self.assertEqual("melt", st.filter); self.assertFalse(st.filter_on); self.assertEqual([], sent)        # chosen, nothing shown, nothing typed
        st.pulse(1.2)
        self.assertTrue(st.filter_on); self.assertEqual(1.2, st._pulse_params()["seconds"]); self.assertIn(b"cblend@melt_x -1 enable 1\n", sent)
        self.assertEqual(filters.CURVE_S, st.filter_params["seconds"])                                          # the saved setting is not changed
        st.set_filter("melt", {"strength": 1.0, "hold": False}); self.assertIsNone(st._pulse_s)               # a tap pulses at the setting's own length again

    def test_a_beat_pulse_is_refused_when_nothing_pulsing_is_chosen_or_it_is_always_on(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.pulse(1.0); self.assertEqual([], sent)                                                                # no filter
        st.set_filter("neon", None, idle=True); st.pulse(1.0); self.assertFalse(st.filter_on)                    # a steady one does not pulse
        st.set_filter("melt", {"strength": 1.0, "hold": True}); sent.clear(); st.pulse(1.0); self.assertEqual([], sent)   # held: "Always on"


class BeatBounceTests(unittest.TestCase):
    """2026-12-21: "Always on" became Beat Bounce (2026-12-22: off by default, for every effect): on = the effect follows the music's beat, off = just on at its strength."""
    def test_no_effect_bounces_by_default_and_the_old_always_on_is_its_opposite(self):
        for l in filters.FILTERS:
            self.assertFalse(filters.params(l["id"])["bounce"], l["id"])
            self.assertTrue(filters.params(l["id"], {"bounce": True})["bounce"], l["id"])
        self.assertTrue(filters.params("melt")["hold"]); self.assertFalse(filters.params("melt", {"bounce": True})["hold"])
        self.assertFalse(filters.params("melt", {"hold": True})["bounce"]); self.assertTrue(filters.params("melt", {"hold": False})["bounce"])      # settings saved before the rename
        self.assertTrue(filters.params("neon", {"bounce": False})["hold"]); self.assertFalse(filters.params("neon", {"bounce": False})["bounce"])  # steady: always held, bounce is its own choice
        self.assertIn("bounce", filters.option_keys("neon")); self.assertEqual(["Cartoon", "Wash"], [filters.BY_ID[i]["name"] for i in ("neon", "cycle")])
        self.assertTrue(all(len(l["name"]) <= 7 for l in filters.FILTERS))                        # short names, so all twelve buttons fit on one line

    def test_a_swell_runs_from_the_floor_up_to_full_and_back(self):
        self.assertAlmostEqual(filters.SWELL_FLOOR, filters.swell(0.0, 2.0)); self.assertAlmostEqual(1.0, filters.swell(1.0, 2.0)); self.assertAlmostEqual(filters.SWELL_FLOOR, filters.swell(5.0, 2.0))
        lo, hi = b"".join(filters.swell_commands("cycle", {"strength": 0.8}, filters.SWELL_FLOOR)), b"".join(filters.swell_commands("cycle", {"strength": 0.8}, 1.0))
        self.assertNotEqual(lo, hi); self.assertIn(b"cblend@wash -1 all_opacity 0.800\n", hi); self.assertIn(b"cblend@wash -1 all_opacity 0.280\n", lo)

    def test_a_stage_swells_a_steady_effect_on_each_beat_pulse_and_only_with_beat_bounce(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("cycle", filters.params("cycle", {"strength": 0.8, "bounce": True}))
        sent.clear(); st._swell_step(); self.assertEqual([], sent)                                 # no beat yet: it just stays at its strength
        st.pulse(1.0); self.assertIsNotNone(st._swell_t0); self.assertEqual([], sent)               # the pulse only starts the swell; the step types it
        st._swell_t0 = time.monotonic() - 0.5; st._swell_step()
        self.assertIn(b"cblend@wash -1 all_opacity 0.800\n", sent)                                 # the middle of a 1 s pulse: full strength
        sent.clear(); st._swell_step(); self.assertEqual([], sent)                                  # nothing moved: nothing typed again
        st._swell_t0 = time.monotonic() - 3.0; st._swell_step(); self.assertIn(b"cblend@wash -1 all_opacity 0.280\n", sent)   # between beats: the floor
        st._swell_t0 = time.monotonic() - 30.0; sent.clear(); st._swell_step(); self.assertIn(b"cblend@wash -1 all_opacity 0.800\n", sent)   # beat lost: full again
        st.set_filter_params("cycle", filters.params("cycle", {"strength": 0.8, "bounce": False}))
        self.assertIsNone(st._swell_t0); sent.clear(); st.pulse(1.0); st._swell_step(); self.assertEqual([], [c for c in sent if b"all_opacity" in c and b"0.280" in c])


class WarpWiggleTests(unittest.TestCase):
    """2026-12-22: Warp never lets black in at the edges, wanders off centre and is gentler at the top."""
    def test_the_picture_always_fills_the_screen_at_every_moment_speed_and_strength(self):
        for strength in (0.2, 0.7, 1.0):
            for speed in (0.2, 1.0, 3.0):
                for t in range(0, 900):
                    st = filters.warp_state({"strength": strength, "speed": speed, "bounce": False}, t / 10.0)
                    self.assertFalse(filters.warp_black(*st), (strength, speed, t, st))

    def test_the_black_check_agrees_with_what_the_lens_does(self):
        self.assertTrue(filters.warp_black(0.3, 0.0, 0.5, 0.5))                  # measured on the real filter: 24% of the picture was black
        self.assertTrue(filters.warp_black(-0.6, -0.4, 0.9, 0.1))                # 37% black
        self.assertFalse(filters.warp_black(-0.3, 0.2, 0.5, 0.5)); self.assertFalse(filters.warp_black(-0.8, 0.5, 0.5, 0.5))

    def test_the_lens_wanders_and_ripples_instead_of_sitting_in_the_middle(self):
        states = [filters.warp_state({"strength": 1.0, "speed": 1.0, "bounce": False}, t / 5.0) for t in range(300)]
        self.assertGreater(max(s[2] for s in states) - min(s[2] for s in states), 0.2)        # the centre moves across the picture ...
        self.assertGreater(max(s[3] for s in states) - min(s[3] for s in states), 0.2)
        self.assertTrue(any(s[1] > 0.05 for s in states) and any(s[1] < -0.05 for s in states))    # ... and the second bend changes sign (a ripple, not just a bulge)
        self.assertLessEqual(max(abs(s[0]) for s in states), filters.WARP_MAX)


if __name__ == "__main__":
    unittest.main()
