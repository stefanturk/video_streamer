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
