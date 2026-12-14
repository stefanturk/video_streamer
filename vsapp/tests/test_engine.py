import os
import shutil
import tempfile
import time
import unittest

from vsapp.engine import Engine
from vsswitch.tests.test_core import FFMPEG, FFPROBE, make_source


def wait_for(cond, timeout=10.0):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.p = {}
        for c in ("red", "blue", "green"):
            cls.p[c] = os.path.join(cls.dir, c + ".ts"); make_source(cls.p[c], c, seconds=6)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def make(self):
        e = Engine(hold=1.0)
        e.define("red", "clip", path=self.p["red"]); e.define("blue", "clip", path=self.p["blue"])
        # clips are "kind clip" and would never rotate; for these tests treat them as phones
        e.sw.set_kind("red", "phone"); e.sw.set_kind("blue", "phone")
        e.start(); self.addCleanup(e.stop)
        return e

    def test_redefining_a_running_clip_plays_the_new_file(self):
        """the owner, 2026-11-16: tapping the The Band video tile showed the logo. The logo source was re-defined with the
        video's path while its reader kept looping the old logo file."""
        import vsapp.engine as eng
        started = []
        real = eng.file_reader
        def spy(name, path, q, stop, *a, **k):
            started.append((name, path, stop))
            return real(name, path, q, stop, *a, **k)
        eng.file_reader = spy; self.addCleanup(setattr, eng, "file_reader", real)
        e = self.make(); e.set_output("hdmi")
        e.define("logo", "clip", path=self.p["red"])
        self.assertTrue(wait_for(lambda: any(n == "logo" for n, _, _ in started)))
        e.define("logo", "clip", path=self.p["green"])
        self.assertTrue(wait_for(lambda: any(n == "logo" and p == self.p["green"] for n, p, _ in started)))
        old = [ev for n, p, ev in started if n == "logo" and p == self.p["red"]]
        self.assertTrue(all(ev.is_set() for ev in old))     # the old logo reader was told to stop
        e.define("logo", "clip", path=self.p["green"])       # same file again: no restart
        time.sleep(0.2)
        self.assertEqual(1, sum(1 for n, p, _ in started if n == "logo" and p == self.p["green"]))

    def test_neither_receives_nothing(self):
        e = self.make()
        time.sleep(1.0)
        self.assertEqual(e.frames_in, 0)
        self.assertEqual(e.status()["current"], None)

    def test_hdmi_mode_cuts_between_angles_and_feeds_the_sink(self):
        e = self.make(); e.set_output("hdmi")
        self.assertTrue(wait_for(lambda: e.status()["current"] is not None))
        seen = set()
        self.assertTrue(wait_for(lambda: seen.add(e.status()["current"]) or len(seen) == 2, 15))
        self.assertTrue(wait_for(lambda: e.status()["sinks"]["hdmi"]["bytes"] > 3000))
        self.assertFalse(e.status()["sinks"]["stream"]["on"])

    def test_going_back_to_neither_stops_receiving(self):
        e = self.make(); e.set_output("hdmi")
        wait_for(lambda: e.frames_in > 30)
        e.set_output("neither")
        time.sleep(0.3); n = e.frames_in; time.sleep(0.6)
        self.assertEqual(e.frames_in, n)

    def test_manual_pick_through_the_engine(self):
        e = self.make(); e.set_output("hdmi"); e.set_control("manual")
        wait_for(lambda: e.status()["current"] is not None)
        e.pick("blue")
        self.assertTrue(wait_for(lambda: e.status()["current"] == "blue", 8))

    def test_undefine_removes_an_angle(self):
        e = self.make(); e.set_output("hdmi")
        wait_for(lambda: e.frames_in > 10)
        e.undefine("red"); e.undefine("blue")
        time.sleep(0.4); n = e.frames_in; time.sleep(0.5)
        self.assertEqual(e.frames_in, n)


    def test_hls_output_writes_a_live_playlist_while_receiving(self):
        hls = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, hls, True)
        e = Engine(hold=1.0, hls_dir=hls)
        e.define("red", "clip", path=self.p["red"]); e.sw.set_kind("red", "phone")
        e.start(); self.addCleanup(e.stop); e.set_output("hdmi")
        idx = os.path.join(hls, "index.m3u8")
        self.assertTrue(wait_for(lambda: os.path.exists(idx) and ".ts" in open(idx).read(), 15))
        self.assertTrue(e.status()["sinks"]["hls"]["on"])
        e.set_output("neither")
        self.assertFalse(e.status()["sinks"]["hls"]["on"])

    def sim_engine(self):
        e = Engine(sim_files={"red": self.p["red"], "blue": self.p["blue"]}, sim_start_delay=0.3)
        e.define("red", "phone", port=1); e.define("blue", "phone", port=2)
        e.start(); self.addCleanup(e.stop); e.set_output("hdmi"); e.set_control("manual")
        return e

    def test_sim_phone_sends_nothing_until_told_to_stream(self):
        e = self.sim_engine()
        time.sleep(0.8)
        self.assertEqual(e.frames_in, 0)
        e.set_streaming({"red"}); e.pick("red")
        self.assertTrue(wait_for(lambda: e.status()["current"] == "red", 5))
        self.assertEqual(e.status()["live"], ["red"])

    def test_sim_phone_stops_when_no_longer_wanted(self):
        e = self.sim_engine()
        e.set_streaming({"red"}); e.pick("red")
        wait_for(lambda: e.status()["current"] == "red", 5)
        e.set_streaming({"blue"}); e.pick("blue")
        self.assertTrue(wait_for(lambda: e.status()["current"] == "blue", 5))
        self.assertTrue(wait_for(lambda: e.status()["live"] == ["blue"], 5))
        self.assertEqual(e.status()["streaming"], ["blue"])


if __name__ == "__main__":
    unittest.main()


class SourceRateTests(unittest.TestCase):
    def test_status_and_health_say_how_fast_each_picture_clock_runs(self):
        from vsapp.lagprobe import ArrivalBacklog
        e = Engine(ffmpeg_cmd="ffmpeg")
        fast, steady = ArrivalBacklog(), ArrivalBacklog()
        for i in range(30 * 40):
            fast.add(wall=100 + i / 30, pts=int(i * 3000 * 1.012)); steady.add(wall=100 + i / 30, pts=i * 3000)
        e.arrival = {"usb": fast, "pixel": steady, "new": ArrivalBacklog()}
        self.assertEqual({"usb": 1.012, "pixel": 1.0}, e.status()["rates"])        # a source with no history yet says nothing
        self.assertEqual({"usb": 1.012, "pixel": 1.0}, e.health()["src_rate"])


class MuxLeadTests(unittest.TestCase):
    class FakeMux:
        def __init__(self, n, bypassed=False, hold=None):
            self.q = type("Q", (), {"qsize": lambda _s, n=n: n})()
            self.bypassed, self.hold = bypassed, hold

        def lag_s(self):
            return self.hold

    def test_the_switcher_is_told_how_much_picture_waits_in_front_of_the_mux(self):
        e = Engine(ffmpeg_cmd="ffmpeg")
        self.assertIsNone(e._mux_lead_s())                                        # no show sound: no mux, nothing to lock to
        e.mux = self.FakeMux(45)
        e.sw.dur = 3000
        self.assertAlmostEqual(1.5, e._mux_lead_s())                              # 45 frames of 1/30 s
        e.mux = self.FakeMux(45, bypassed=True)
        self.assertIsNone(e._mux_lead_s())                                        # the picture goes round the mux: nothing waits

    def test_picture_held_inside_the_mux_past_its_floor_counts_too(self):
        """2026-11-30 lab: the mux holds the picture until the sound's timestamps catch up with it (up to ~0.55 s), so a sound clock that
        starts behind the picture's makes the picture late for the whole run. Its own floor (aligned: ~0.08 s) is not a lead."""
        from vsapp.engine import MUX_FLOOR_S
        e = Engine(ffmpeg_cmd="ffmpeg"); e.sw.dur = 3000
        e.mux = self.FakeMux(3, hold=0.55)
        self.assertAlmostEqual(0.1 + 0.55 - MUX_FLOOR_S, e._mux_lead_s())
        e.mux = self.FakeMux(3, hold=0.05)
        self.assertAlmostEqual(0.1, e._mux_lead_s())                              # under the floor: only the queue
        e.mux = self.FakeMux(3, hold=None)
        self.assertAlmostEqual(0.1, e._mux_lead_s())                              # not known yet: only the queue

    def test_the_mux_hold_is_read_from_its_timestamps_not_its_frame_count(self):
        from vsapp.engine import AudioMux
        m = AudioMux(None, "ffmpeg", lambda b: None)
        m.proc = object()
        m.frames_in.frames, m.frames_out.frames = 1000, 950        # 50 frames "missing": ~30 were thrown away at its start
        self.assertAlmostEqual(50 / 30, m.lag_s(), places=2)        # no timestamps yet: the count is all there is
        m._first_in_pts, m.frames_in.last_pts = 90000, 90000 + 999 * 3000
        m.frames_out.last_pts = 999 * 3000 + 1920 - 20 * 3000      # 20 frames really inside
        self.assertAlmostEqual(20 / 30, m.lag_s(), places=2)

    def test_status_shows_the_lock_and_a_catch_up_is_logged(self):
        said = []
        e = Engine(ffmpeg_cmd="ffmpeg", log=lambda *a: said.append(" ".join(str(x) for x in a)))
        e.sw.on_catchup(1.7)
        self.assertTrue(any("catch" in x and "1.7" in x for x in said))
        st = e.status()
        self.assertEqual(0.0, st["stretch"]); self.assertEqual(0, st["catchups"])


class _SpyRecorder:
    def __init__(self): self.closed = []
    def close(self, name): self.closed.append(name)


class RecordingClipTests(unittest.TestCase):
    def test_a_guest_leaving_ends_its_clip_but_a_phone_leaving_does_not(self):
        spy = _SpyRecorder(); e = Engine(hold=1.0, recorder=spy)
        e.define("guest-ab12", "guest", path="rtsp://127.0.0.1:8554/guest-ab12"); e.define("pixel", "phone", port=9101)
        e.undefine("guest-ab12"); e.undefine("pixel"); e.undefine("nobody")
        self.assertEqual(["guest-ab12"], spy.closed)

    def test_the_recorder_is_told_which_sources_are_plugged_in_usb_cameras(self):
        """2026-12-13: a USB camera is known by being one (its engine kind), whatever its angle is called."""
        spy = _SpyRecorder(); e = Engine(hold=1.0, recorder=spy)
        e.define("fisheye", "usb", path="/dev/video2"); e.define("pixel", "phone", port=9101); e.define("guest-ab12", "guest", path="rtsp://x/y")
        self.assertTrue(spy.is_usb("fisheye"))
        self.assertFalse(spy.is_usb("pixel")); self.assertFalse(spy.is_usb("guest-ab12")); self.assertFalse(spy.is_usb("nobody"))

    def test_only_a_guests_stream_is_tapped_for_recording_never_a_phones(self):
        """the owner: the 4K on the phone is the copy; the Pi records guests only."""
        from unittest import mock
        import vsapp.engine as eng
        spy = _SpyRecorder(); spy.tap = lambda name, data: None
        e = Engine(hold=1.0, recorder=spy)
        e.define("guest-ab12", "guest", path="rtsp://127.0.0.1:8554/guest-ab12"); e.define("pixel", "phone", port=9101)
        seen = {}
        with mock.patch.object(eng, "pull_reader", lambda *a: seen.__setitem__("guest", a[-1])), \
             mock.patch.object(eng, "srt_reader", lambda *a: seen.__setitem__("phone", a[-1])):
            e._start_source("guest-ab12"); e._start_source("pixel")
            wait_for(lambda: len(seen) == 2, 3)
        self.assertEqual(spy.tap, seen["guest"])
        self.assertIsNone(seen["phone"])


class UsbCameraSourceTests(unittest.TestCase):
    def test_a_usb_angle_is_read_by_the_webcam_reader_at_its_size_and_tapped_for_recording(self):
        from unittest import mock
        import vsapp.engine as eng
        spy = _SpyRecorder(); spy.tap = lambda name, data: None; spy.note_lost = lambda name, n, gap: None
        e = Engine(hold=1.0, recorder=spy)
        dev = "/dev/v4l/by-id/usb-X-video-index0"
        e.define("usb", "usb", path=dev, size=(3840, 2160))
        seen = {}
        e.usb_controls = {"default": {"zoom_absolute": 25}}
        with mock.patch.object(eng, "webcam_reader", lambda *a, **kw: seen.update(args=a, kw=kw)):
            e._start_source("usb")
            wait_for(lambda: "args" in seen, 3)
        a = seen["args"]
        self.assertEqual(("usb", dev, (3840, 2160)), a[:3])
        self.assertTrue(callable(a[7]))                                  # a gate in front of the recorder's tap (see the tests below)
        self.assertEqual(spy.note_lost, a[8])                            # frames lost before the recorder get counted too
        self.assertEqual({"default": {"zoom_absolute": 25}}, seen["kw"]["controls"]())     # the camera's saved settings, read fresh at each start

    def _usb_tap(self):
        """The tap the engine hands the camera reader, and the chunks that reached the recorder through it."""
        from unittest import mock
        import vsapp.engine as eng
        got = []
        spy = _SpyRecorder(); spy.tap = lambda name, data: got.append(data); spy.note_lost = lambda name, n, gap: None
        e = Engine(hold=1.0, recorder=spy)
        e.define("usb", "usb", path="/dev/x", size=(1920, 1080))
        seen = {}
        with mock.patch.object(eng, "webcam_reader", lambda *a, **kw: seen.update(args=a)):
            e._start_source("usb")
            wait_for(lambda: "args" in seen, 3)
        return e, seen["args"][7], got

    def test_the_recorder_only_hears_a_camera_reader_that_is_still_running(self):
        # 2026-12-11: a 4K recording began with 5 frames of 1080p because the old reader was still tapping while it was being replaced
        e, tap, got = self._usb_tap()
        tap("usb", b"a"); self.assertEqual([b"a"], got)
        e._stop_source("usb")
        tap("usb", b"b"); self.assertEqual([b"a"], got)                  # the reader that was stopped is not heard any more

    def test_a_camera_can_be_held_back_from_the_recorder_until_its_new_size_is_settled(self):
        e, tap, got = self._usb_tap()
        e.hold_usb_taps()
        tap("usb", b"old size"); self.assertEqual([], got)
        e.release_usb_taps()
        tap("usb", b"new size"); self.assertEqual([b"new size"], got)

    def test_a_reader_started_after_the_restart_is_heard_even_while_the_hold_is_released_later(self):
        from unittest import mock
        import vsapp.engine as eng
        e, old_tap, got = self._usb_tap()
        e.hold_usb_taps()
        e.define("usb", "usb", path="/dev/x", size=(3840, 2160))         # the size change: the old reader stops, a new one starts
        seen = {}
        with mock.patch.object(eng, "webcam_reader", lambda *a, **kw: seen.update(args=a)):
            e._start_source("usb"); wait_for(lambda: "args" in seen, 3)
        e.release_usb_taps()
        old_tap("usb", b"1080p")
        seen["args"][7]("usb", b"4k")
        self.assertEqual([b"4k"], got)

    def test_a_new_size_restarts_the_camera_so_the_picture_changes(self):
        e = Engine(hold=1.0)
        e.define("usb", "usb", path="/dev/x", size=(1920, 1080))
        e._stops["usb"] = __import__("threading").Event()
        old = e._stops["usb"]
        e.define("usb", "usb", path="/dev/x", size=(3840, 2160))
        self.assertTrue(old.is_set())

    def test_it_is_in_the_rotation_like_a_phone(self):
        e = Engine(hold=1.0)
        e.define("usb", "usb", path="/dev/x", size=(1920, 1080))
        self.assertEqual("phone", e.sw.kinds.get("usb", "phone"))


class ScreenShareSourceTests(unittest.TestCase):
    def test_a_screen_share_is_read_like_a_guest_but_never_recorded(self):
        """the owner, 2026-11-22: screen shares are just for streaming fun, we don't record them."""
        from unittest import mock
        import vsapp.engine as eng
        spy = _SpyRecorder(); spy.tap = lambda name, data: None
        e = Engine(hold=1.0, recorder=spy)
        e.define("guest-s1", "screen", path="rtsp://127.0.0.1:8554/guest-s1")
        seen = {}
        with mock.patch.object(eng, "pull_reader", lambda *a: seen.update(args=a)):
            e._start_source("guest-s1")
            wait_for(lambda: "args" in seen, 3)
        self.assertEqual(("guest-s1", "rtsp://127.0.0.1:8554/guest-s1"), seen["args"][:2])
        self.assertIsNone(seen["args"][-1])
        e.undefine("guest-s1")
        self.assertEqual([], spy.closed)


class _FakeStage:
    def __init__(self):
        self.told, self.written, self.visible, self.bypassed = [], [], False, False

    def set_visible(self, on, at_pts=None):
        self.told.append((on, at_pts)); self.visible = on

    def write(self, data, pts=None, key=True):
        self.written.append((data, pts, key))

    def close(self):
        self.closed = True


class CornerLogoTests(unittest.TestCase):
    """2026-11-23: the band's corner logo shows over live cameras only: never over the backdrop or a screen share."""

    def engine(self):
        e = Engine(hold=1.0)
        e.sources = {"cam": {"kind": "phone"}, "guest": {"kind": "guest"}, "usb": {"kind": "usb"}, "logo": {"kind": "clip"}, "share": {"kind": "screen"}}
        e.logo = _FakeStage()
        return e

    def test_on_over_every_live_camera(self):
        e = self.engine()
        for n in ("cam", "guest", "usb"):
            e.sw.current = n; e._logo_follow()
            self.assertTrue(e.logo.visible, n)

    def test_off_over_the_backdrop_and_over_a_screen_share(self):
        e = self.engine()
        for n in ("cam", "logo", "cam", "share"):
            e.sw.current = n; e._logo_follow()
        self.assertEqual([True, False, True, False], [t[0] for t in e.logo.told])

    def test_it_is_told_the_time_of_the_cuts_first_frame(self):
        e = self.engine(); e.sw.current = "cam"; e.sw.last_out_pts = 123456
        e._logo_follow()
        self.assertEqual((True, 123456), e.logo.told[-1])

    def test_nothing_on_air_means_no_logo(self):
        e = self.engine(); e.sw.current = None; e._logo_follow()
        self.assertFalse(e.logo.visible)

    def test_the_picture_goes_through_the_stage_not_around_it(self):
        e = self.engine(); got = []; e._emit_mux = got.append
        e.sw.last_out_pts = 900
        e._emit(b"frame", True)
        self.assertEqual([(b"frame", 900, True)], e.logo.written); self.assertEqual([], got)

    def test_a_stage_that_fails_is_skipped_so_the_picture_never_stops(self):
        e = self.engine(); got = []; e._emit_mux = got.append; e.logo.bypassed = True
        e._emit(b"frame", True)
        self.assertEqual([b"frame"], got); self.assertEqual(1, len(e.logo.written))       # still measured, so it can come back

    def test_without_a_logo_the_video_is_copied_as_before(self):
        e = Engine(hold=1.0); got = []; e._emit_mux = got.append
        e._emit(b"frame", True)
        self.assertEqual([b"frame"], got); self.assertFalse(e.status()["logo"]["on"])

    def test_set_logo_creates_one_stage_replaces_it_and_clears_it(self):
        e = Engine(hold=1.0); self.addCleanup(lambda: [s.close() for s in e._stages()])
        def promote():                                               # the new stage's first picture makes it the running one (no real ffmpeg here)
            if e._next is not None:
                e._stage_out(e._next, b"")
        e.set_logo("/nope/a.png"); self.assertIsNone(e.logo); promote(); first = e.logo
        self.assertIsNotNone(first)                                  # (built beside the plain copy, which carries the video until then)
        e.set_logo("/nope/a.png"); self.assertIs(first, e.logo); self.assertIsNone(e._next)     # same logo, same width: untouched
        e.set_logo("/nope/b.png"); self.assertIs(first, e.logo); promote(); self.assertIsNot(first, e.logo)
        e.set_logo(None); self.assertIsNone(e.logo)
