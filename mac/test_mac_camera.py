import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mac_camera as mc
import launcher

mc.MacCamera.LOG_PATH = os.path.join(tempfile.mkdtemp(), "camera.log")     # never the real log in ~/Library/Logs


class FakeProc:
    n = 4000
    def __init__(self, cmd):
        self.cmd, self.alive, self.ended = cmd, True, False
        FakeProc.n += 1; self.pid = FakeProc.n
    def poll(self): return None if self.alive else 0
    def terminate(self): self.alive = False; self.ended = True
    def wait(self, timeout=None): self.alive = False; return 0
    def kill(self): self.alive = False


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.procs, self.watchers, self.posts, self.reply = [], [], [], {"ok": True, "stream": False, "record": False, "snapshot_every": 0, "stream_to": "192.168.8.161:9003"}
        self.origin = "http://pi"
        def post(url, body, ctype="application/json", timeout=5.0):
            self.posts.append((url, body, ctype))
            if url.endswith("/api/phone/report") or "/api/phone/poll" in url:
                if isinstance(self.reply, Exception): raise self.reply
                return dict(self.reply)
            return {"ok": True}
        def spawn(cmd, **kw):
            p = FakeProc(cmd)
            (self.procs if "h264_videotoolbox" in cmd else self.watchers).append(p); return p
        self.reaped = []
        self.cam = mc.MacCamera(lambda: self.origin, "ffmpeg", os.path.join(self.dir, "rec"), post=post, spawn=spawn, now=lambda: self.t[0],
                                host="Stefans-MacBook-Pro.local", battery=lambda: 77, reaper=lambda pid: self.reaped.append(pid))
        self.cam.snap = os.path.join(self.dir, "snap.jpg")

    def test_the_id_is_stable_and_marks_a_mac(self):
        self.assertEqual("mac-stefans-macbook-pro", self.cam.id)
        self.assertEqual("mac-this-mac", mc.camera_id("..."))

    def test_it_reports_like_a_phone_and_asks_for_nothing_when_idle(self):
        self.cam.tick()
        url, body, _ = self.posts[0]
        r = json.loads(body)
        self.assertEqual("http://pi/api/phone/poll?wait=2", url)           # a long-poll, like a phone: a cut reaches this Mac at once
        self.assertEqual((r["id"], r["battery_pct"], r["recording"], r["streaming"], r["follows_record"], r["files"]),
                         ("mac-stefans-macbook-pro", 77, False, False, True, []))
        self.assertEqual([], self.procs)

    def test_stream_sends_srt_to_the_port_it_was_given_and_stops_when_told(self):
        self.reply.update(stream=True)
        self.cam.tick()
        cmd = self.procs[0].cmd
        self.assertIn("avfoundation", cmd); self.assertIn("h264_videotoolbox", cmd)
        self.assertTrue(any(c.startswith("srt://192.168.8.161:9003?mode=caller") for c in cmd))
        self.cam.tick(); self.assertEqual(1, len(self.procs))                      # already running: not started twice
        self.assertTrue(json.loads(self.posts[-1][1])["streaming"])
        self.reply.update(stream=False); self.cam.tick()
        self.assertFalse(self.procs[0].ended)                                       # a short gap is ridden out (GraceTests)
        self.t[0] += 4; self.cam.tick()
        self.assertTrue(self.procs[0].ended); self.assertFalse(self.cam.report()["streaming"])

    def test_a_new_port_restarts_the_stream_and_a_dead_ffmpeg_is_restarted(self):
        self.reply.update(stream=True); self.cam.tick()
        self.reply.update(stream_to="192.168.8.161:9004"); self.cam.tick()
        self.assertEqual(2, len(self.procs)); self.assertTrue(self.procs[0].ended)
        self.procs[1].alive = False; self.cam.tick()
        self.assertEqual(3, len(self.procs))

    def test_recording_goes_to_a_file_on_this_mac_whatever_the_stream_does(self):
        self.reply.update(record=True); self.cam.tick()
        cmd = self.procs[0].cmd
        self.assertTrue(cmd[cmd.index("-movflags") + 2].startswith(os.path.join(self.dir, "rec", "Mac camera ")))
        self.assertTrue(os.path.isdir(os.path.join(self.dir, "rec")))
        self.assertFalse(any("srt://" in c for c in cmd))
        self.assertTrue(json.loads(self.posts[-1][1])["recording"] is False)       # the report precedes the start
        self.cam.tick(); self.assertTrue(json.loads(self.posts[-1][1])["recording"])
        self.reply.update(record=False); self.cam.tick(); self.assertTrue(self.procs[0].ended)

    def test_losing_the_show_stops_the_stream_but_not_the_recording(self):
        self.reply.update(stream=True, record=True); self.cam.tick()
        self.reply = OSError("unreachable")
        self.t[0] += 10; self.assertIsNone(self.cam.tick()); self.assertTrue(self.cam.report()["streaming"])
        self.t[0] += 20; self.cam.tick()
        self.assertFalse(self.cam.report()["streaming"]); self.assertTrue(self.cam.report()["recording"])

    def test_no_control_room_open_stops_everything(self):
        self.reply.update(stream=True, record=True); self.cam.tick()
        self.origin = ""; self.assertIsNone(self.cam.tick())
        self.assertTrue(all(p.ended for p in self.procs))

    def test_a_show_with_no_room_for_us_stops_everything(self):
        self.reply.update(stream=True, record=True); self.cam.tick()
        self.reply = {"ok": False, "full": True}; self.cam.tick()
        self.assertTrue(all(p.ended for p in self.procs))

    def test_the_tiles_picture_is_posted_once_per_new_picture(self):
        open(self.cam.snap, "wb").write(b"\xff\xd8jpeg")
        self.cam.tick(); self.cam.tick()
        snaps = [p for p in self.posts if "/snapshot" in p[0]]
        self.assertEqual(1, len(snaps)); self.assertEqual("http://pi/api/phone/snapshot?id=mac-stefans-macbook-pro", snaps[0][0])

    def test_the_camera_is_held_open_the_whole_time_so_its_light_does_not_blink(self):
        """2026-12-08: a picture-per-open and a stream that came and went made the Mac's camera light flicker."""
        self.reply.update(snapshot_every=10); self.cam.tick()
        self.assertEqual(1, len(self.watchers)); self.assertNotIn("-frames:v", self.watchers[0].cmd)
        self.assertIn("-update", self.watchers[0].cmd)
        self.cam.tick(); self.assertEqual(1, len(self.watchers))                   # one holder, not one per round
        for want in (True, False, True, False):                                    # on air, off air, on air, off air
            self.reply.update(stream=want); self.cam.tick()
        self.assertEqual(1, len(self.watchers)); self.assertTrue(self.watchers[0].alive)
        self.reply.update(ok=False); self.cam.tick()                               # the show is gone: now it lets go
        self.assertFalse(self.watchers[0].alive)

    def test_the_commands_name_this_cameras_input_and_use_the_hardware_encoder(self):
        c = mc.stream_cmd("ffmpeg", "0", "h:1", "/tmp/s.jpg")
        self.assertEqual(c[c.index("-i") + 1], "0"); self.assertIn("1920x1080", c)


class TargetTests(CameraTests):
    def test_a_loopback_target_from_a_proxied_show_becomes_the_address_the_pi_was_reached_on(self):
        res = lambda n: {"pi.example": "192.168.8.161"}[n]
        self.assertEqual("192.168.8.161:9100", mc.reachable_target("127.0.0.1:9100", "http://pi.example", res))
        self.assertEqual("192.168.8.161:9100", mc.reachable_target("localhost:9100", "http://pi.example:80/x", res))
        self.assertEqual("192.168.8.161:9100", mc.reachable_target("192.168.8.161:9100", "http://pi.example", res))      # already right
        self.assertEqual("127.0.0.1:9100", mc.reachable_target("127.0.0.1:9100", "http://localhost:9200", res))         # the show is on this Mac
        self.assertEqual("pi.example:9100", mc.reachable_target("127.0.0.1:9100", "http://pi.example", lambda n: (_ for _ in ()).throw(OSError())))
        self.assertEqual("", mc.reachable_target("", "http://pi.example", res))

    def test_the_stream_is_started_towards_the_fixed_address(self):
        self.origin = "http://192.168.8.161"
        self.reply = {"ok": True, "stream": True, "record": False, "snapshot_every": 0, "stream_to": "127.0.0.1:9100"}
        self.cam.tick()
        self.assertIn("srt://192.168.8.161:9100", " ".join(self.procs[0].cmd))


class GraceTests(CameraTests):
    def test_a_short_gap_in_the_shows_stream_request_does_not_restart_the_camera(self):
        self.reply = {"ok": True, "stream": True, "record": False, "snapshot_every": 0, "stream_to": "192.168.8.161:9100"}
        self.cam.tick(); first = self.cam.stream_p
        self.reply = dict(self.reply, stream=False); self.t[0] += 0.5; self.cam.tick()
        self.assertIs(first, self.cam.stream_p)                                  # still running
        self.reply = dict(self.reply, stream=True); self.t[0] += 0.5; self.cam.tick()
        self.assertIs(first, self.cam.stream_p); self.assertEqual(1, len(self.procs))

    def test_it_stops_once_the_request_has_stayed_off(self):
        self.reply = {"ok": True, "stream": True, "record": False, "snapshot_every": 0, "stream_to": "192.168.8.161:9100"}
        self.cam.tick()
        self.reply = dict(self.reply, stream=False)
        self.cam.tick(); self.t[0] += 4; self.cam.tick()
        self.assertIsNone(self.cam.stream_p)


class PollTests(CameraTests):
    def test_an_older_show_without_the_long_poll_is_asked_the_plain_way(self):
        import urllib.error
        calls = []
        def post(url, body, ctype="application/json", timeout=5.0):
            calls.append(url)
            if "/api/phone/poll" in url:
                raise urllib.error.HTTPError(url, 404, "no", {}, None)
            return {"ok": True, "stream": False, "record": False, "snapshot_every": 0, "stream_to": "x:1"}
        self.cam.post = post
        self.assertIsNone(self.cam.tick())                                          # the 404: no answer this round
        self.assertFalse(self.cam.use_poll)
        self.assertIsNotNone(self.cam.tick())
        self.assertTrue(calls[-1].endswith("/api/phone/report"))

    def test_the_wait_between_rounds_is_short_while_the_show_holds_the_poll(self):
        import threading
        waits = []
        stop = threading.Event()
        stop.wait = lambda t=None: (waits.append(t), stop.set())[0]
        self.cam.run(stop)
        self.assertEqual([0.2], waits)


class CameraLogTests(CameraTests):
    def test_each_process_start_is_written_to_the_camera_log_and_its_errors_go_there(self):
        import subprocess
        errs = []
        orig = self.cam.spawn
        def spawn(cmd, **kw):
            errs.append(kw.get("stderr")); return orig(cmd, **kw)
        self.cam.spawn = spawn
        self.cam._start(["ffmpeg", "-i", "x", "srt://1.2.3.4:9100?mode=caller"])
        self.assertIsNotNone(errs[0]); self.assertNotEqual(subprocess.DEVNULL, errs[0])
        self.assertIn("stream starts", open(mc.MacCamera.LOG_PATH).read())

    def test_an_unwritable_log_never_stops_the_camera(self):
        import subprocess
        old = mc.MacCamera.LOG_PATH
        mc.MacCamera.LOG_PATH = "/nonexistent-root/x/camera.log"
        self.addCleanup(setattr, mc.MacCamera, "LOG_PATH", old)
        seen = []
        orig = self.cam.spawn
        self.cam.spawn = lambda cmd, **kw: (seen.append(kw["stderr"]), orig(cmd, **kw))[1]
        self.assertIsNotNone(self.cam._start(["ffmpeg", "x.mov"]))
        self.assertEqual(subprocess.DEVNULL, seen[0])


class AudioTests(CameraTests):
    """2026-12-11 (the owner): the Mac's own recording carries the Mac's sound too, to line it up with the other cameras later."""
    def test_the_recording_has_a_sound_track_and_the_picture_to_the_show_does_not(self):
        self.reply.update(record=True, stream=True); self.cam.tick()
        rec = [p.cmd for p in self.procs if "mov" in p.cmd][0]; stream = [p.cmd for p in self.procs if "mpegts" in p.cmd][0]
        self.assertEqual("0:default", rec[rec.index("-i") + 1]); self.assertIn("aac", rec)
        self.assertEqual("0", stream[stream.index("-i") + 1]); self.assertNotIn("aac", stream)
        self.assertIn("0:a", rec)                                                    # mapped, not dropped

    def test_a_recording_that_dies_at_once_with_sound_is_started_again_without_sound_so_the_picture_is_never_lost(self):
        self.reply.update(record=True); self.cam.tick()
        first = self.procs[0]; self.assertIn("aac", first.cmd)
        first.alive = False; self.t[0] += 2                                          # the microphone was refused: it ended in 2 s
        self.cam.tick()
        second = self.procs[1]
        self.assertNotIn("aac", second.cmd); self.assertEqual("0", second.cmd[second.cmd.index("-i") + 1])
        self.assertFalse(self.cam.report().get("audio", True))

    def test_a_recording_that_ran_a_while_is_restarted_with_sound_again(self):
        self.reply.update(record=True); self.cam.tick()
        self.procs[0].alive = False; self.t[0] += 60                                 # a long take that ended for another reason
        self.cam.tick()
        self.assertIn("aac", self.procs[1].cmd)


class LeftoverTests(unittest.TestCase):
    """2026-12-08: the Mac's camera light stayed on after the app was closed: a snapshot-watcher ffmpeg outlived its parent (1.5 h)."""
    def test_every_camera_process_gets_a_reaper_that_ends_it_when_this_app_is_gone(self):
        t = CameraTests("test_the_id_is_stable_and_marks_a_mac"); t.setUp()
        t.cam._hold()                                            # the idle watcher
        t.reply.update(stream=True, record=True); t.cam.tick()
        self.assertEqual(sorted(p.pid for p in t.procs + t.watchers), sorted(t.reaped))
        self.assertEqual(3, len(t.reaped))

    def test_the_reaper_waits_for_the_parent_or_the_camera_to_end_then_stops_the_camera(self):
        cmd = mc.reaper_cmd(111, 222)
        self.assertEqual(["/bin/sh", "-c"], cmd[:2]); self.assertEqual(["111", "222"], cmd[3:])
        self.assertIn("kill -0 $0", cmd[2]); self.assertIn("kill -0 $1", cmd[2]); self.assertIn("kill $1", cmd[2])

    def test_leftover_cameras_from_a_closed_app_are_found_and_nothing_else(self):
        ps = ("  501     1 /Users/s/Library/Application Support/Steezy Studio/engine/bin/ffmpeg -f avfoundation -i 0 -update 1 /tmp/x.jpg\n"
              "  502     1 /Users/s/Library/Application Support/Steezy Studio/engine/bin/ffmpeg -f srt -i srt://x -c copy out.ts\n"      # a show's own ffmpeg: not ours
              "  503   900 /Users/s/Library/Application Support/Steezy Studio/engine/bin/ffmpeg -f avfoundation -i 0 -an out.mov\n"    # a live parent: leave it
              "  504     1 /usr/bin/grep avfoundation\n")
        self.assertEqual([501], mc.leftover_cameras(ps))

    def test_the_window_closing_switches_the_camera_off_even_if_stopping_the_show_fails(self):
        order = []
        class Cam:
            def off(self): order.append("camera")
        class Local:
            def stop(self): order.append("show"); raise OSError("boom")
        with self.assertRaises(OSError):
            launcher.shutdown(Local(), Cam())
        self.assertEqual(["camera", "show"], order)
        launcher.shutdown(type("L", (), {"stop": lambda s: order.append("again")})(), None)       # no camera ever made: fine


class SwitchTests(unittest.TestCase):
    def test_the_camera_switch_starts_and_stops_a_thread_and_is_never_remembered(self):
        d = tempfile.mkdtemp()
        class Win:
            def get_current_url(self): return "http://pi/"
        ran = []
        class Cam:
            def run(self, stop): ran.append("start"); stop.wait(); ran.append("stop")
        sw = launcher.CameraSwitch(Win(), d, make=lambda: Cam())
        sw.on(); sw.on()
        sw.off(); self.assertEqual(["start", "stop"], ran)
        self.assertFalse(hasattr(sw, "start_if_wanted"))                          # reopening the app never turns the camera back on by itself
        self.assertEqual([], os.listdir(d))

    def test_the_page_function_reports_and_switches_without_a_menu(self):
        d = tempfile.mkdtemp()
        class Cam:
            def run(self, stop): stop.wait()
        class Win:
            def get_current_url(self): return "http://pi/"
        sw = launcher.CameraSwitch(Win(), d, make=lambda: Cam()); f = sw.page_function()
        self.assertEqual("mac_camera", f.__name__); self.assertFalse(f())
        self.assertTrue(f(True)); self.assertTrue(f()); self.assertFalse(f(False))

    def test_window_origin_is_the_control_room_not_the_start_page(self):
        class W:
            def __init__(s, u): s.u = u
            def get_current_url(s): return s.u
        self.assertEqual("http://192.168.8.161", launcher.window_origin(W("http://192.168.8.161/")))
        self.assertEqual("http://127.0.0.1:9300", launcher.window_origin(W("http://127.0.0.1:9300/x")))
        self.assertEqual("", launcher.window_origin(W("about:blank"))); self.assertEqual("", launcher.window_origin(W(None)))


if __name__ == "__main__":
    unittest.main()
