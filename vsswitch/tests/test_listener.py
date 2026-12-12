import unittest

from vsswitch.run import listener_cmd


class ListenerCmdTests(unittest.TestCase):
    def test_native_ffmpeg_is_one_listener_per_connection(self):
        argv, cleanup, persistent = listener_cmd(9100, "ffmpeg", 120)
        self.assertEqual(argv[0], "ffmpeg")
        self.assertIn("srt://0.0.0.0:9100?mode=listener&latency=120000", argv)
        self.assertIsNone(cleanup)
        self.assertFalse(persistent)

    def test_docker_keeps_one_named_container_and_loops_ffmpeg_inside(self):
        argv, cleanup, persistent = listener_cmd(9101, "docker run --rm -p {port}:{port}/udp videostreamer-receiver ffmpeg", 120)
        self.assertEqual(argv[:4], ["docker", "run", "--name", "vs-srt-9101"])
        self.assertIn("9101:9101/udp", argv)
        self.assertEqual(argv[-3:-1], ["sh", "-c"])
        self.assertTrue(argv[-1].startswith("while :; do ffmpeg "))
        self.assertIn("latency=120000", argv[-1])
        self.assertEqual(cleanup, ["docker", "rm", "-f", "vs-srt-9101"])
        self.assertTrue(persistent)


if __name__ == "__main__":
    unittest.main()


class PullReaderTests(unittest.TestCase):
    """0.19c: a guest's camera is read from MediaMTX (we call it, it doesn't call us)."""
    def test_rtsp_is_read_over_tcp_and_copied_to_mpegts(self):
        from vsswitch.run import pull_cmd
        argv = pull_cmd("rtsp://127.0.0.1:8554/guest-ab12", "ffmpeg")
        self.assertEqual("ffmpeg", argv[0])
        i = argv.index("-i")
        self.assertEqual("rtsp://127.0.0.1:8554/guest-ab12", argv[i + 1])
        self.assertEqual("tcp", argv[argv.index("-rtsp_transport") + 1])
        self.assertLess(argv.index("-rtsp_transport"), i)
        self.assertEqual(["-c", "copy"], argv[argv.index("-c"):argv.index("-c") + 2])
        self.assertEqual(["-f", "mpegts", "-"], argv[-3:])

    def test_it_tries_again_while_the_guest_is_not_there_yet(self):
        import os, queue, sys, tempfile, threading, time
        from vsswitch.run import pull_reader
        d = tempfile.mkdtemp(); count = os.path.join(d, "n")
        fake = os.path.join(d, "fake.py")
        with open(fake, "w") as fh:
            fh.write(f"open({count!r}, 'a').write('x')\n")          # like ffmpeg when the path has no publisher: exits at once
        stop = threading.Event()
        th = threading.Thread(target=pull_reader, args=("g", "rtsp://x/g", f"{sys.executable} {fake}", queue.Queue(), stop),
                              kwargs={"retry_s": 0.05}, daemon=True)
        th.start(); time.sleep(1.0); stop.set(); th.join(2)
        self.assertGreaterEqual(len(open(count).read()), 3)
        self.assertFalse(th.is_alive())


class WebcamTests(unittest.TestCase):
    """A USB camera / HDMI capture dongle on the Pi (v4l2): its own H.264 is copied, never re-encoded."""
    DEV = "/dev/v4l/by-id/usb-HDMI_3.0_USB_Camera_X-video-index0"

    def test_it_reads_the_camera_with_four_buffers_and_copies_its_h264_on_the_wall_clock(self):
        # 2026-11-22, measured on the Pi: ffmpeg's own v4l2 reader takes every buffer the dongle offers, ~600 MB a camera. v4l2-ctl
        # with 4 buffers: ~70 MB. Its raw H.264 has no times, so ffmpeg stamps it with the clock (the 4K file stays in step with the mixer).
        import shlex
        from vsswitch.run import webcam_cmd
        argv = webcam_cmd(self.DEV, (3840, 2160), "ffmpeg")
        self.assertEqual(["sh", "-c"], argv[:2])
        setup, stream = argv[2].split(" && exec ")
        self.assertEqual(["v4l2-ctl", "-d", self.DEV, "--set-fmt-video=width=3840,height=2160,pixelformat=H264", "--set-parm=30"], shlex.split(setup))
        cam, ff = [shlex.split(x) for x in stream.split(" | ")]
        self.assertEqual(["v4l2-ctl", "-d", self.DEV, "--stream-mmap=4", "--stream-to=-"], cam)
        self.assertEqual("ffmpeg", ff[0])
        i = ff.index("-i"); self.assertEqual("-", ff[i + 1])
        self.assertEqual(["-use_wallclock_as_timestamps", "1"], ff[ff.index("-use_wallclock_as_timestamps"):][:2])
        self.assertLess(ff.index("-use_wallclock_as_timestamps"), i)
        self.assertEqual("h264", ff[ff.index("-f") + 1])
        self.assertEqual(["-c", "copy"], ff[ff.index("-c"):ff.index("-c") + 2])
        self.assertEqual(["-f", "mpegts", "-"], ff[-3:])

    def test_native_reading_uses_ffmpegs_own_v4l2_input_so_frame_times_come_from_the_driver(self):
        from vsswitch.run import webcam_cmd
        argv = webcam_cmd(self.DEV, (3840, 2160), "ffmpeg", native=True)
        self.assertNotEqual("sh", argv[0]); self.assertNotIn("-use_wallclock_as_timestamps", argv)
        self.assertEqual("v4l2", argv[argv.index("-f") + 1]); self.assertEqual("h264", argv[argv.index("-input_format") + 1])
        self.assertEqual("3840x2160", argv[argv.index("-video_size") + 1]); self.assertEqual(self.DEV, argv[argv.index("-i") + 1])
        self.assertEqual(["-c", "copy"], argv[argv.index("-c"):argv.index("-c") + 2]); self.assertEqual(["-f", "mpegts", "-"], argv[-3:])

    def test_the_first_usb_camera_reads_natively_and_further_ones_use_the_light_pipe(self):
        from unittest import mock
        import queue, threading
        from vsswitch import run
        seen = []
        stop = threading.Event(); stop.set()
        with mock.patch.object(run, "webcam_cmd", lambda *a, **k: seen.append(k.get("native")) or ["true"]):
            run.webcam_reader("usb", self.DEV, (1920, 1080), "ffmpeg", queue.Queue(), stop)
            run.webcam_reader("usb2", self.DEV, (1920, 1080), "ffmpeg", queue.Queue(), stop)
        self.assertEqual([True, False], seen)

    def test_the_mac_stand_in_encodes_the_built_in_camera(self):
        from vsswitch.run import webcam_cmd
        argv = webcam_cmd("avfoundation:0", (1920, 1080), "ffmpeg")
        self.assertEqual("avfoundation", argv[argv.index("-f") + 1])
        self.assertEqual("0", argv[argv.index("-i") + 1])
        self.assertEqual("libx264", argv[argv.index("-c:v") + 1])
        self.assertEqual("30", argv[argv.index("-g") + 1])              # a keyframe every second: clean cuts

    def test_frames_missing_between_the_camera_and_the_recorder_are_reported(self):
        """2026-12-01: the recorder's own counters stay 0 when the Pi is too busy to keep up and the camera drops frames upstream of it;
        the reader watches the frame times and says how many went missing and for how long."""
        import queue, sys, threading, time
        from types import SimpleNamespace
        from unittest import mock
        from vsswitch import run
        times = list(range(0, 3000 * 14, 3000)) + [3000 * 13 + 3000 * 5, 3000 * 13 + 3000 * 6]    # 14 steady frames, then 4 missing
        out = "import sys\nfor t in %r: sys.stdout.write('%%d\\n' %% t); sys.stdout.flush()\n" % (times,)

        class Pts:
            def feed(self, data):
                return [SimpleNamespace(pts=int(x)) for x in data.decode().split()]
        got = []
        stop = threading.Event()
        with mock.patch.object(run, "webcam_cmd", lambda *a, **k: [sys.executable, "-c", out]), mock.patch.object(run, "Splitter", Pts):
            th = threading.Thread(target=run.webcam_reader, args=("usb", self.DEV, (3840, 2160), "ffmpeg", queue.Queue(), stop),
                                  kwargs={"retry_s": 0.05, "lost": lambda name, n, gap: got.append((name, n, round(gap, 3)))}, daemon=True)
            th.start(); time.sleep(0.6); stop.set(); th.join(3)
        self.assertEqual(("usb", 4), got[0][:2])
        self.assertAlmostEqual(5 * 3000 / 90000, got[0][2], places=2)

    def test_stopping_ends_the_whole_pipe_not_just_the_shell(self):
        import os, queue, sys, tempfile, threading, time
        from vsswitch.run import webcam_reader
        d = tempfile.mkdtemp(); pidf = os.path.join(d, "pid")
        fake = os.path.join(d, "fake.py")
        with open(fake, "w") as fh:
            fh.write(f"import os, time\nopen({pidf!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")   # an ffmpeg that runs until killed
        stop = threading.Event()
        th = threading.Thread(target=webcam_reader, args=("usb", self.DEV, (3840, 2160), f"{sys.executable} {fake}", queue.Queue(), stop),
                              kwargs={"retry_s": 0.05, "v4l2_cmd": "true"}, daemon=True)
        th.start()
        for _ in range(50):
            if os.path.exists(pidf) and open(pidf).read():
                break
            time.sleep(0.05)
        pid = int(open(pidf).read())
        stop.set(); th.join(3)
        self.assertFalse(th.is_alive())
        time.sleep(0.2)
        with self.assertRaises(OSError):
            os.kill(pid, 0)                                              # the ffmpeg in the pipe is gone too

    def test_it_tries_again_when_the_camera_is_unplugged_and_stops_when_asked(self):
        import os, queue, sys, tempfile, threading, time
        from vsswitch.run import webcam_reader
        d = tempfile.mkdtemp(); count = os.path.join(d, "n")
        fake = os.path.join(d, "fake.py")
        with open(fake, "w") as fh:
            fh.write(f"open({count!r}, 'a').write('x')\n")              # like ffmpeg with no device: exits at once
        stop = threading.Event()
        th = threading.Thread(target=webcam_reader, args=("usb", self.DEV, (1920, 1080), f"{sys.executable} {fake}", queue.Queue(), stop),
                              kwargs={"retry_s": 0.05, "v4l2_cmd": "true"}, daemon=True)
        th.start(); time.sleep(1.0); stop.set(); th.join(2)
        self.assertGreaterEqual(len(open(count).read()), 3)
        self.assertFalse(th.is_alive())


class WebcamReaderComesBackFastTests(unittest.TestCase):
    def test_it_starts_again_within_a_fraction_of_a_second_of_the_camera_node_coming_back(self):
        """2026-12-12: the working camera drops and re-enumerates when another device is plugged into the same hub; the camera's
        node is gone for about 15 s. The reader must not sit out a full retry pause once the node is back."""
        import os, queue, sys, tempfile, threading, time
        from vsswitch.run import webcam_reader
        d = tempfile.mkdtemp(); count = os.path.join(d, "n"); dev = os.path.join(d, "video-index0")
        fake = os.path.join(d, "fake.py")
        with open(fake, "w") as fh:
            fh.write(f"import time\nopen({count!r}, 'a').write('%.3f\\n' % time.time())\n")
        stop = threading.Event()
        th = threading.Thread(target=webcam_reader, args=("usb", dev, (1920, 1080), f"{sys.executable} {fake}", queue.Queue(), stop),
                              kwargs={"retry_s": 3.0, "v4l2_cmd": "true"}, daemon=True)
        th.start(); time.sleep(0.5)                                      # first try: no node, exits at once; now waiting out the pause
        open(dev, "w").close(); back = time.time()
        for _ in range(40):
            if len(open(count).read().split()) >= 2:
                break
            time.sleep(0.05)
        stop.set(); th.join(3)
        starts = [float(x) for x in open(count).read().split()]
        self.assertGreaterEqual(len(starts), 2)
        self.assertLess(starts[1] - back, 0.6)                          # not the 3 s pause

    def test_no_control_call_is_made_while_the_node_is_missing(self):
        import os, queue, tempfile, threading, time
        from vsswitch import run
        dev = os.path.join(tempfile.mkdtemp(), "gone"); calls = []
        stop = threading.Event()
        from unittest import mock
        with mock.patch.object(run, "apply_camera_controls", lambda *a, **k: calls.append(a)), mock.patch.object(run, "webcam_cmd", lambda *a, **k: ["true"]):
            th = threading.Thread(target=run.webcam_reader, args=("usb", dev, (1920, 1080), "ffmpeg", queue.Queue(), stop),
                                  kwargs={"retry_s": 0.05, "controls": {"default": {"gain": 1}}}, daemon=True)
            th.start(); time.sleep(0.4); stop.set(); th.join(2)
        self.assertEqual([], calls)                                      # a half-enumerated camera would hang each call for seconds


class FileReaderTests(unittest.TestCase):
    """The backdrop loop (2026-11-22, the owner: "the occasional view of the band even when there is silence"). Each wrap re-read and
    re-parsed the whole file: 2.55 s for the 65 MB backdrop on the Pi, longer than the switch's 2 s dead_after, so the backdrop went
    "dead" and the camera underneath was on air for a moment every loop (seen in a recording of the program at the wrap)."""

    def run_loops(self, n_frames, loops):
        import os, tempfile, threading
        from unittest import mock
        from vsswitch import run as run_mod
        parses = []

        class F:
            def __init__(self, pts): self.pts = pts

        class FakeSplitter:
            def __init__(self): parses.append(1)
            def feed(self, data): return [F(i * 300) for i in range(n_frames)]   # 300/90000 s apart
            def flush(self): return []

        stop = threading.Event(); got = []

        class Q:
            def put(self, item):
                got.append(item)
                if len(got) >= n_frames * loops:
                    stop.set()

        fd, path = tempfile.mkstemp(); os.write(fd, b"x"); os.close(fd)
        self.addCleanup(os.remove, path)
        with mock.patch.object(run_mod, "Splitter", FakeSplitter):
            run_mod.file_reader("logo", path, Q(), stop)
        return parses, got

    def test_the_file_is_parsed_once_however_many_times_it_loops(self):
        parses, got = self.run_loops(4, 3)
        self.assertEqual(12, len(got))
        self.assertEqual(1, len(parses))
