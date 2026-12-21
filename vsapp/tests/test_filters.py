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
        self.assertFalse(filters.params("echo")["hold"]); self.assertTrue(filters.params("echo", {"hold": True})["hold"])
        self.assertEqual(1.0, filters.params("echo", {"strength": 7})["strength"]); self.assertEqual(0.0, filters.params("echo", {"strength": -1})["strength"])
        self.assertEqual(filters.params("echo")["strength"], filters.params("echo", {"strength": "x"})["strength"])
        self.assertEqual("#00FF00", filters.params("border", {"color": "00ff00"})["color"]); self.assertEqual("#FF2D95", filters.params("border", {"color": "nope"})["color"])
        self.assertNotIn("color", filters.params("echo"))

    def test_steady_filters_switch_on_and_off_with_enable_and_the_thing_that_shows_them_goes_last_on_and_first_off(self):
        on, off = filters.on_commands("cycle"), filters.off_commands("cycle")
        self.assertEqual(b"cblend@wash -1 enable 1\n", on[-1]); self.assertEqual([b"cblend@wash -1 enable 0\n"], off)
        on, off = filters.on_commands("neon"), filters.off_commands("neon")
        self.assertEqual(b"cblend@neon -1 enable 1\n", on[-1]); self.assertEqual(b"cblend@neon -1 enable 0\n", off[0])

    def test_the_slider_sets_how_much_of_the_effect_shows_and_never_asks_for_exactly_one(self):
        self.assertIn(b"cblend@neon -1 all_opacity 0.999\n", filters.on_commands("neon", {"strength": 1.0, "hold": True}))
        self.assertIn(b"cblend@wash -1 all_opacity 0.000\n", filters.on_commands("cycle", {"strength": 0.0, "hold": True}))
        self.assertIn(b"cblend@wash -1 all_opacity 0.500\n", filters.param_commands("cycle", {"strength": 0.5, "hold": True}))                # (for softlight and lighten the opacity is the effect, the reverse of the crossfade)

    def test_border_has_its_own_colour_and_the_slider_is_its_thickness(self):
        thin = b"".join(filters.param_commands("border", {"strength": 0.0, "hold": True, "color": "#00FF00"}))
        thick = b"".join(filters.param_commands("border", {"strength": 1.0, "hold": True, "color": "#00FF00"}))
        self.assertIn(b"cdrawbox@bd -1 color 0x00FF00@0.90\n", thin); self.assertIn(b"cdrawbox@bd -1 t ih*0.0120\n", thin); self.assertIn(b"t ih*0.1120\n", thick)

    def test_a_pulsing_filter_is_stepped_by_opacity_scaled_by_strength_and_a_held_one_is_not_stepped(self):
        full = {"strength": 1.0, "hold": False}
        self.assertEqual(b"cblend@echo_x -1 all_opacity 0.999\n", filters.step_command("echo", 0, full))            # plain picture at the start
        self.assertEqual(b"cblend@echo_x -1 all_opacity 0.000\n", filters.step_command("echo", filters.CURVE_S / 2, full))   # the effect in full at the middle
        self.assertEqual(b"cblend@echo_x -1 all_opacity 0.600\n", filters.step_command("echo", filters.CURVE_S / 2, {"strength": 0.4, "hold": False}))   # a weaker peak
        self.assertIsNone(filters.step_command("echo", 3, {"strength": 1.0, "hold": True}))
        self.assertIn(b"cblend@echo_x -1 all_opacity 0.250\n", filters.on_commands("echo", {"strength": 0.75, "hold": True}))   # held: sits at the strength
        self.assertIsNone(filters.step_command("cycle", 1)); self.assertIsNone(filters.step_command("warp", 1))      # steady / formula-driven

    def test_warp_is_told_when_its_curve_began_swells_with_the_slider_and_varies_when_held(self):
        c = filters.on_commands("warp", {"strength": 0.7, "hold": False}, 12.5)[0].decode()
        self.assertTrue(c.startswith("crotate@warp -1 a ") and "12.500" in c and "pow(sin(PI*" in c, c)
        weak, strong = filters.warp_angle(0, {"strength": 0.2, "hold": False}), filters.warp_angle(0, {"strength": 1.0, "hold": False})
        self.assertLess(float(weak.split("*")[0]), float(strong.split("*")[0]))
        held = filters.warp_angle(0, {"strength": 1.0, "hold": True})
        self.assertNotIn("pow(sin(PI*", held); self.assertIn("sin(0.900*", held)          # no envelope: it keeps going, its size drifting

    def test_every_filter_has_a_name_a_kind_and_known_gates_in_the_graph_and_one_alone_has_only_its_own(self):
        g = filters.filters_graph("0:v", "lk")
        for l in filters.FILTERS:
            self.assertIn(l["kind"], ("steady", "curve"))
            for name in l["gates"] + ([l["show"]] if l["show"] else []):
                self.assertIn(name, g)
        self.assertEqual(7, len(filters.public())); self.assertNotIn("artsy", [f["id"] for f in filters.public()])
        for l in filters.FILTERS:
            one = filters.filters_graph("0:v", "lk", only=l["id"])
            for o in filters.FILTERS:
                if o["id"] != l["id"]:
                    for name in o["gates"] + ([o["show"]] if o["show"] else []):
                        self.assertNotIn(name, one, (l["id"], name))                   # nothing is computed for a filter that is not there

    def test_the_command_line_has_no_logo_input_when_there_is_no_logo_and_listens_faster_with_filters(self):
        c = logo_cmd("ffmpeg", 7, None, encoder="libx264", filters_size=(1920, 1080))
        self.assertEqual(1, c.count("-i")); self.assertIn("-stats_period", c); self.assertNotIn("overlay@lg", " ".join(c))
        c2 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264")
        self.assertEqual(2, c2.count("-i")); self.assertNotIn("-stats_period", c2)      # the Pi's older ffmpeg never sees the flag
        c3 = logo_cmd("ffmpeg", 7, "/a/l.png", encoder="libx264", filters_size=(1920, 1080))
        self.assertEqual(2, c3.count("-i")); self.assertIn("overlay@lg", " ".join(c3)); self.assertIn("blend@echo_x", " ".join(c3))
        c4 = logo_cmd("ffmpeg", 7, None, encoder="libx264", filters_size=(1920, 1080), filter_only="neon")
        self.assertIn("blend@neon", " ".join(c4)); self.assertNotIn("blend@echo_x", " ".join(c4))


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
        st = LogoStage(FFMPEG, None, got.append, encoder="libx264", filters_size=(640, 360), filter_only="border"); st.start(); self.addCleanup(st.close)
        for i, f in enumerate(fr):
            if i == 60:
                st.set_filter("border")                           # a pink frame round the picture from here
            if i == 120:
                st.set_filter(None)                               # off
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
        self.assertFalse(any(pink[:45])); self.assertTrue(sum(pink[70:105]) > 30)       # the first frames are lost to ffmpeg's start: ~6 frames earlier than the input's
        self.assertEqual(0, st.restarts)                                # one ffmpeg the whole time: the stream never broke

    def test_a_pulse_ends_by_itself_and_is_off_again_but_a_held_filter_never_does(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []
        st.cmds.put = sent.append                                      # no ffmpeg here: only what would be typed
        filters.seconds, was = (lambda fid, p=None: 0.3), filters.seconds         # a pulse that runs for 0.3 s (the setting itself cannot be below 3 s)
        self.addCleanup(setattr, filters, "seconds", was)
        ended = []; st.on_filter_end = lambda: ended.append(1)
        st.set_filter("rgb"); self.assertEqual("rgb", st.status()["filter"])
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
        st.set_filter("cycle"); st.set_filter("border")
        self.assertIn(b"cblend@wash -1 enable 0\n", sent); self.assertEqual("border", st.status()["filter"])
        st.set_filter(None); self.assertIsNone(st.status()["filter"])
        with self.assertRaises(ValueError):
            st.set_filter("nope")
        plain = LogoStage("/no/such/ffmpeg", "/a/l.png", lambda b: None)
        with self.assertRaises(ValueError):
            plain.set_filter("cycle")                                      # a stage built without filters (the Pi) refuses
        one = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360), filter_only="neon")
        one.cmds.put = sent.append; n = len(sent)
        one.set_filter("echo"); self.assertIsNone(one.status()["filter"]); self.assertEqual(n, len(sent))   # the engine is replacing this stage

    def test_a_slider_moved_while_a_filter_is_on_reaches_the_running_ffmpeg_and_a_hold_made_a_pulse_pulses_once_more(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("cycle"); sent.clear()
        st.set_filter_params("cycle", {"strength": 0.25, "hold": True})
        self.assertEqual([b"cblend@wash -1 all_opacity 0.250\n"], sent)
        sent.clear(); st.set_filter_params("neon", {"strength": 0.5, "hold": True}); self.assertEqual([], sent)    # not the filter that is on
        st.set_filter("echo", {"strength": 1.0, "hold": True}); t0 = st._filter_t0; time.sleep(0.05)
        st.set_filter_params("echo", {"strength": 1.0, "hold": False})
        self.assertGreater(st._filter_t0, t0)                                                                       # its pulse begins now


class EngineFiltersTests(unittest.TestCase):
    def test_unusual_settings_still_make_graphs_ffmpeg_accepts_and_the_live_commands_are_understood(self):
        odd = {"neon": {"edge": 0.5, "dim": -0.9}, "cycle": {"speed": 4, "blur": 12, "c1": "#000000", "c4": "#FFFFFF"}, "echo": {"decay": 0.9}, "rgb": {"shift_x": 100, "shift_y": 30},
               "melt": {"frames": 16}}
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

    def test_the_first_filter_puts_the_stage_in_the_path_and_it_stays_when_the_logo_goes(self):
        e = self._engine()
        self.assertIsNone(e.logo)
        e.set_filter("neon"); self._promote(e)
        self.assertIsNotNone(e.logo); self.assertEqual("neon", e.filter_status()); self.assertEqual("neon", e.logo.filter_only)
        first = e.logo
        e.set_logo(None); self.assertIs(first, e.logo)                 # no logo, but a filter is in use: same stage

    def test_choosing_another_filter_builds_a_stage_with_only_that_filter_beside_the_running_one(self):
        e = self._engine()
        e.set_filter("neon"); self._promote(e); first = e.logo
        e.set_filter("echo")
        self.assertIs(first, e.logo); self.assertEqual("echo", e._next.filter_only)       # the old one keeps the picture until the new one has one
        self.assertEqual("echo", e._next.filter); self.assertTrue(e._next.filter_on)      # ... and the new one is built with the filter already on
        self._promote(e)
        self.assertEqual("echo", e.logo.filter_only); self.assertEqual("echo", e.filter_status())

    def test_an_option_in_the_graph_builds_a_new_stage_beside_the_running_one_and_a_live_option_does_not(self):
        e = self._engine()
        e.set_filter("echo", filters.params("echo")); self._promote(e); first = e.logo
        e.set_filter_params("echo", filters.params("echo", {"strength": 0.5, "seconds": 20}))        # slider and pulse length: typed commands
        self.assertIs(first, e.logo); self.assertIsNone(e._next)
        e.set_filter_params("echo", filters.params("echo", {"decay": 0.95}))                         # trail length is in the graph
        self.assertIs(first, e.logo); self.assertIsNotNone(e._next); self.assertEqual(0.95, e._next.filter_saved["decay"])
        self.assertTrue(e._next.filter_on)
        self._promote(e); self.assertIsNot(first, e.logo)

    def test_tapping_a_steady_or_held_filter_again_turns_it_off_but_a_pulse_begins_again(self):
        e = self._engine()
        e.set_filter("neon"); self._promote(e)
        e.set_filter("neon"); self.assertIsNone(e.filter_status()); self.assertIsNone(e.logo.filter)         # tapped again: off
        e.set_filter("neon"); self.assertEqual("neon", e.filter_status())
        e.set_filter("echo", {"strength": 1.0, "hold": False}); self._promote(e)
        t0 = e.logo._filter_t0; time.sleep(0.02)
        e.set_filter("echo", {"strength": 1.0, "hold": False}); self.assertEqual("echo", e.filter_status()); self.assertGreater(e.logo._filter_t0, t0)   # a pulse restarts
        e.set_filter_params("echo", {"strength": 1.0, "hold": True}); self.assertEqual("echo", e.filter_status())      # made "Always on" while it runs: on and staying
        e.set_filter("echo", {"strength": 1.0, "hold": True}); self.assertIsNone(e.filter_status())              # tapped again: off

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
        e.set_filter("echo", {"strength": 1.0, "hold": True}, beat=True); self._promote(e)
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
        self.assertTrue(app.state()["filters"]["available"]); self.assertEqual(7, len(app.state()["filters"]["items"]))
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
        app = self._app(); app.filters_ok = True; app.engine.show_audio = Relay(); app.engine.beat_filter = "echo"
        self.assertTrue(app.start_beat()); self.addCleanup(app.beat_listener.stop)
        app._beat_input_sync()
        for _ in range(50):
            if not app._mic_opening: break
            _t.sleep(0.02)
        self.assertIsNone(app.beat_input)
        self.assertEqual("permission denied", app.state()["filters"]["beat"]["problem"])

    def test_an_old_saved_always_on_does_not_leave_a_pulsing_effect_stuck_on_but_steady_ones_stay_held(self):
        import json
        app = self._app()
        with open(app.path, "w") as fh:
            json.dump({"filters": {"echo": {"hold": True}, "warp": {"hold": True}, "neon": {}}}, fh)
        s = app._load()["filters"]
        self.assertFalse(s["echo"]["hold"]); self.assertFalse(s["warp"]["hold"]); self.assertTrue(s["neon"]["hold"])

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
        app.set_filter_params({"id": "border", "strength": 0.9, "color": "00ff00"})
        app.set_filter_params({"id": "echo", "hold": True})
        saved = app.s["filters"]
        self.assertEqual({"strength": 0.9, "hold": True, "color": "#00FF00"}, {k: saved["border"][k] for k in ("strength", "hold", "color")})
        self.assertEqual({"strength": 1.0, "hold": True}, {k: saved["echo"][k] for k in ("strength", "hold")})
        self.assertEqual(("border", saved["border"]), told[0])
        items = {i["id"]: i for i in app.state()["filters"]["items"]}
        self.assertEqual(0.9, items["border"]["strength"]); self.assertTrue(items["echo"]["hold"]); self.assertFalse(items["rgb"]["hold"])
        app.set_filter("echo"); self.assertEqual(("on", "echo", saved["echo"]), told[-1])          # tapping it uses what was saved
        self.assertEqual("on", [k for k in ("on",) if k == told[-1][0]][0])
        app.set_filter_params({"id": "echo", "strength": 7}); self.assertEqual(1.0, app.s["filters"]["echo"]["strength"])    # clamped

    def test_settings_survive_a_restart_but_the_filter_itself_is_not_saved_as_on(self):
        app = self._app(); app.filters_ok = True
        app.engine.set_filter = lambda fid, p=None: None
        app.set_filter_params({"id": "warp", "strength": 0.3}); app.set_filter("warp")
        self.assertEqual(0.3, app.s["filters"]["warp"]["strength"])
        self.assertNotIn("on", app.s["filters"]["warp"])

    def test_every_option_of_every_filter_is_in_the_settings_file_and_an_edited_file_is_made_safe_on_load(self):
        app = self._app()
        for l in filters.FILTERS:
            self.assertEqual(set(filters.option_keys(l["id"])) - ({"color"} if "color" not in l else set()), set(app.s["filters"][l["id"]]), l["id"])
        self.assertEqual(0.985, app.s["filters"]["echo"]["decay"]); self.assertEqual(9.0, app.s["filters"]["warp"]["seconds"]); self.assertEqual("#FF2060", app.s["filters"]["cycle"]["c1"])
        import json
        with open(app.path, "w") as fh:
            json.dump({"filters": {"echo": {"decay": 5, "seconds": "x"}, "melt": {"frames": 99}, "border": {"thick_min": 0.2, "thick_max": 0.05}}}, fh)
        app2 = type(app)(app.path) if False else app
        s = app._load()["filters"]
        self.assertEqual(0.999, s["echo"]["decay"]); self.assertEqual(9.0, s["echo"]["seconds"]); self.assertEqual(16, s["melt"]["frames"])
        self.assertGreaterEqual(s["border"]["thick_max"], s["border"]["thick_min"])

    def test_an_option_is_saved_clamped_and_reaches_the_engine_and_a_filter_ignores_another_filters_keys(self):
        app = self._app(); app.filters_ok = True
        told = []
        app.engine.set_filter_params = lambda fid, p: told.append((fid, p))
        app.set_filter_params({"id": "echo", "decay": 0.95, "shift_x": 80, "seconds": 99})
        e = app.s["filters"]["echo"]
        self.assertEqual(0.95, e["decay"]); self.assertEqual(30.0, e["seconds"]); self.assertNotIn("shift_x", e)
        self.assertEqual(0.95, told[-1][1]["decay"])
        opts = {o["key"]: o for o in {i["id"]: i for i in app.state()["filters"]["items"]}["echo"]["options"]}
        self.assertEqual(0.95, opts["decay"]["value"]); self.assertEqual("Trail length", opts["decay"]["label"]); self.assertEqual(30.0, opts["seconds"]["value"])


class FilterOptionsTextTests(unittest.TestCase):
    def test_options_reach_the_graph_or_the_commands_as_they_say(self):
        g = filters.filters_graph("0:v", "o", only="echo", saved={"decay": 0.95}); self.assertIn("decay=0.95", g)
        g = filters.filters_graph("0:v", "o", only="rgb", saved={"shift_x": 20, "shift_y": 3}); self.assertIn("rh=-20:rv=-3:bh=20:bv=3", g)
        self.assertIn("frames=10", filters.filters_graph("0:v", "o", only="melt", saved={"frames": 10}))
        w = filters.filters_graph("0:v", "o", only="cycle", saved={"c1": "#112233", "c4": "#FEDCBA", "speed": 2, "blur": 7})
        for want in ("0x112233", "0xFEDCBA", "speed=0.01000", "sigma=7"):
            self.assertIn(want, w)
        self.assertIn("high=0.3", filters.filters_graph("0:v", "o", only="neon", saved={"edge": 0.3}))
        self.assertEqual(filters.graph_sig("echo", filters.params("echo")), filters.graph_sig("echo", {"decay": 0.985}))
        self.assertNotEqual(filters.graph_sig("echo", filters.params("echo")), filters.graph_sig("echo", {"decay": 0.9}))
        self.assertEqual((), filters.graph_sig("border", filters.params("border")))             # border and warp options are all live

    def test_live_options_are_typed_commands(self):
        b = b"".join(filters.param_commands("border", filters.params("border", {"strength": 1.0, "thick_min": 0.01, "thick_max": 0.2, "opacity": 0.5, "color": "#00FF00"})))
        self.assertIn(b"ih*0.2000", b); self.assertIn(b"0x00FF00@0.50", b)
        self.assertIn(b"brightness -0.500", b"".join(filters.param_commands("neon", filters.params("neon", {"dim": -0.5}))))
        a = filters.warp_angle(0.0, filters.params("warp", {"hold": True, "amount": 0.4, "speed": 2, "strength": 1.0}))
        self.assertTrue(a.startswith("0.4000*1*")); self.assertIn("4.800*", a)
        pulse = filters.warp_angle(0.0, filters.params("warp", {"seconds": 20}))
        self.assertIn("/20,0,1", pulse)

    def test_a_pulse_follows_its_own_length(self):
        p = filters.params("echo", {"seconds": 20})
        self.assertEqual(20.0, filters.seconds("echo", p)); self.assertEqual(filters.CURVE_S, filters.seconds("neon", filters.params("neon")))
        mid = lambda s: filters.step_command("echo", s, p)
        self.assertEqual(mid(10.0), filters.step_command("echo", 4.5, filters.params("echo")))   # the middle of 20 s equals the middle of 9 s

    def test_a_stage_can_choose_a_pulse_without_starting_it_and_a_beat_pulse_runs_for_the_length_it_is_given(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.set_filter("echo", filters.params("echo", {"hold": False}), idle=True)
        self.assertEqual("echo", st.filter); self.assertFalse(st.filter_on); self.assertEqual([], sent)        # chosen, nothing shown, nothing typed
        st.pulse(1.2)
        self.assertTrue(st.filter_on); self.assertEqual(1.2, st._pulse_params()["seconds"]); self.assertIn(b"cblend@echo_x -1 enable 1\n", sent)
        self.assertEqual(filters.CURVE_S, st.filter_params["seconds"])                                          # the saved setting is not changed
        st.set_filter("echo", {"strength": 1.0, "hold": False}); self.assertIsNone(st._pulse_s)               # a tap pulses at the setting's own length again

    def test_a_beat_pulse_is_refused_when_nothing_pulsing_is_chosen_or_it_is_always_on(self):
        st = LogoStage("/no/such/ffmpeg", None, lambda b: None, filters_size=(640, 360))
        sent = []; st.cmds.put = sent.append
        st.pulse(1.0); self.assertEqual([], sent)                                                                # no filter
        st.set_filter("neon", None, idle=True); st.pulse(1.0); self.assertFalse(st.filter_on)                    # a steady one does not pulse
        st.set_filter("echo", {"strength": 1.0, "hold": True}); sent.clear(); st.pulse(1.0); self.assertEqual([], sent)   # held: "Always on"


if __name__ == "__main__":
    unittest.main()
