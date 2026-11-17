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
