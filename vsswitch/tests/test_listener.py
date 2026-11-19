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

    def test_it_asks_the_camera_for_its_own_h264_and_copies_it(self):
        from vsswitch.run import webcam_cmd
        argv = webcam_cmd(self.DEV, (1920, 1080), "ffmpeg")
        self.assertEqual("ffmpeg", argv[0])
        self.assertEqual("v4l2", argv[argv.index("-f") + 1])
        self.assertEqual("h264", argv[argv.index("-input_format") + 1])
        self.assertEqual("1920x1080", argv[argv.index("-video_size") + 1])
        self.assertEqual("30", argv[argv.index("-framerate") + 1])
        i = argv.index("-i")
        self.assertEqual(self.DEV, argv[i + 1])
        self.assertLess(argv.index("-input_format"), i)                 # input options come before -i
        self.assertEqual(["-c", "copy"], argv[argv.index("-c"):argv.index("-c") + 2])
        self.assertEqual(["-f", "mpegts", "-"], argv[-3:])

    def test_4k_is_just_another_size(self):
        from vsswitch.run import webcam_cmd
        self.assertEqual("3840x2160", webcam_cmd(self.DEV, (3840, 2160))[webcam_cmd(self.DEV, (3840, 2160)).index("-video_size") + 1])

    def test_the_mac_stand_in_encodes_the_built_in_camera(self):
        from vsswitch.run import webcam_cmd
        argv = webcam_cmd("avfoundation:0", (1920, 1080), "ffmpeg")
        self.assertEqual("avfoundation", argv[argv.index("-f") + 1])
        self.assertEqual("0", argv[argv.index("-i") + 1])
        self.assertEqual("libx264", argv[argv.index("-c:v") + 1])
        self.assertEqual("30", argv[argv.index("-g") + 1])              # a keyframe every second: clean cuts

    def test_it_tries_again_when_the_camera_is_unplugged_and_stops_when_asked(self):
        import os, queue, sys, tempfile, threading, time
        from vsswitch.run import webcam_reader
        d = tempfile.mkdtemp(); count = os.path.join(d, "n")
        fake = os.path.join(d, "fake.py")
        with open(fake, "w") as fh:
            fh.write(f"open({count!r}, 'a').write('x')\n")              # like ffmpeg with no device: exits at once
        stop = threading.Event()
        th = threading.Thread(target=webcam_reader, args=("usb", self.DEV, (1920, 1080), f"{sys.executable} {fake}", queue.Queue(), stop),
                              kwargs={"retry_s": 0.05}, daemon=True)
        th.start(); time.sleep(1.0); stop.set(); th.join(2)
        self.assertGreaterEqual(len(open(count).read()), 3)
        self.assertFalse(th.is_alive())
