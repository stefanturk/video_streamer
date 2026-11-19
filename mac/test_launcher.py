import io, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher


def opener_for(answers):
    def opener(url, timeout=None):
        if url not in answers:
            raise OSError("no route")
        return io.BytesIO(json.dumps(answers[url]).encode())
    return opener


VIDEO = {"mode": "logo", "angles": [], "bands": ["Band A"], "show": False}
LIGHTS = {"audio_kick_level_raw": 3, "scene": "x"}


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        os.environ["VIDEO_STREAMER_DATA"] = self.d
        self.addCleanup(os.environ.pop, "VIDEO_STREAMER_DATA", None)

    def test_data_dir_honours_env(self):
        self.assertEqual(launcher.data_dir(), self.d)

    def test_server_writes_only_to_the_data_folder_and_needs_no_docker(self):
        a = launcher.server_args(self.d, mediamtx=False)
        val = lambda k: a[a.index(k) + 1]
        self.assertEqual(val("--port"), "9200"); self.assertEqual(val("--srt-base"), "9100")
        for k, f in (("--settings", "settings.json"), ("--assets", "assets"), ("--hls-dir", "hls")):
            self.assertEqual(val(k), os.path.join(self.d, f))
        self.assertEqual(val("--lights"), "http://127.0.0.1:9100/state")      # Stage Lighting's Mac app, if it runs here too
        self.assertNotIn("--docker", a)
        self.assertNotIn("--tls-port", a)               # guests film through MediaMTX: no MediaMTX, no guest page
        self.assertNotIn("--webrtc-srt", a)

    def test_with_mediamtx_the_preview_and_guests_are_on(self):
        a = launcher.server_args(self.d, mediamtx=True)
        self.assertEqual(a[a.index("--webrtc-srt") + 1], "udp://127.0.0.1:8891")
        self.assertEqual(a[a.index("--tls-port") + 1], "9443")

    def test_the_studio_engines_ffmpeg_comes_first(self):
        env = launcher.with_engine_path({"PATH": "/usr/bin"}, engine_bin="/E/bin")
        self.assertEqual(env["PATH"].split(":")[:2], ["/E/bin", "/opt/homebrew/bin"])
        self.assertTrue(env["PATH"].endswith("/usr/bin"))

    def test_start_page_finds_the_video_pi_only(self):
        s = launcher.make_start(lambda: (True, "x"), opener=opener_for({"http://host.local/state": VIDEO}))
        self.assertEqual(s.look()["found"], "http://host.local")
        s = launcher.make_start(lambda: (True, "x"), opener=opener_for({"http://host.local/state": LIGHTS}))
        self.assertIsNone(s.look()["found"])

    def test_run_here_starts_one_server_however_often_it_is_pressed(self):
        started = []

        class Child:
            def poll(self): return None
        local = launcher.Local(popen=lambda cmd, **kw: started.append(cmd) or Child(), wait=lambda c: True, port_busy=lambda p: False)
        self.assertEqual(local(), (True, "http://127.0.0.1:9200/"))
        self.assertEqual(local(), (True, "http://127.0.0.1:9200/"))
        self.assertEqual(len(started), 1)
        self.assertIn("--serve", started[0])

    def test_run_here_refuses_when_something_else_has_the_port(self):
        # an old tools/mac_show.sh still on 9200 answered the "is it up?" check for us once: never trust a busy port
        started = []
        ok, msg = launcher.Local(popen=lambda cmd, **kw: started.append(cmd), wait=lambda c: True, port_busy=lambda p: True)()
        self.assertFalse(ok); self.assertEqual(started, [])
        self.assertIn("9200", msg); self.assertIn("mac_show.sh", msg)

    def test_port_busy_sees_a_real_listener(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(1); self.addCleanup(s.close)
        self.assertTrue(launcher.port_busy(s.getsockname()[1]))
        free = socket.socket(); free.bind(("127.0.0.1", 0)); port = free.getsockname()[1]; free.close()
        self.assertFalse(launcher.port_busy(port))

    def test_run_here_that_fails_says_so(self):
        class Dead:
            def poll(self): return 1
        ok, msg = launcher.Local(popen=lambda cmd, **kw: Dead(), wait=lambda c: False, port_busy=lambda p: False)()
        self.assertFalse(ok); self.assertIn("could not start", msg)


if __name__ == "__main__":
    unittest.main()
