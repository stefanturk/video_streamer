import io, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher


def opener_for(answers):
    def opener(url, timeout=None):
        if url not in answers:
            raise OSError("no route")
        return io.BytesIO(json.dumps(answers[url]).encode())
    return opener


VIDEO = {"mode": "logo", "angles": [], "bands": ["The Band"], "show": False}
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

    # --- phones only: this Mac collects their files (no Pi) ---------------------------------------------------------------
    def test_the_helper_gets_the_chosen_drive_and_insists_it_is_mounted_when_it_is_external(self):
        a = launcher.helper_args("/Volumes/2TB Storage/Shows", "/S", 9300)
        val = lambda k: a[a.index(k) + 1]
        self.assertEqual(val("--dest"), "/Volumes/2TB Storage/Shows"); self.assertEqual(val("--state"), "/S"); self.assertEqual(val("--port"), "9300")
        self.assertIn("--require-mount", a)              # an unplugged 2TB must never make the Mac's own disk fill up instead
        self.assertEqual(val("--kind"), "mac")
        self.assertNotIn("--require-mount", launcher.helper_args("/Users/me/Movies/VideoStreamer", "/S", 9300))

    def test_the_server_is_told_about_the_helper_and_its_key(self):
        a = launcher.server_args(self.d, mediamtx=False, store="/S/key")
        spec = a[a.index("--store") + 1]
        self.assertEqual(spec, "mac=http://127.0.0.1:9300,/S/key")
        self.assertNotIn("--store", launcher.server_args(self.d, mediamtx=False))

    def test_the_helper_key_is_made_once_and_kept_private(self):
        k1 = launcher.ensure_key(self.d); k2 = launcher.ensure_key(self.d)
        self.assertEqual(k1, k2); self.assertGreaterEqual(len(k1), 12)
        self.assertEqual(oct(os.stat(os.path.join(self.d, "key")).st_mode & 0o777), "0o600")

    def test_the_destination_is_remembered_and_defaults_to_the_movies_folder(self):
        self.assertTrue(launcher.collect_dest(self.d).endswith("Movies/VideoStreamer"))
        launcher.set_collect_dest(self.d, "/Volumes/2TB Storage/Shows")
        self.assertEqual(launcher.collect_dest(self.d), "/Volumes/2TB Storage/Shows")
        open(os.path.join(self.d, "collect.json"), "w").write("not json")
        self.assertTrue(launcher.collect_dest(self.d).endswith("Movies/VideoStreamer"))          # a damaged file never blocks starting

    def test_the_mac_tells_phones_where_it_is_by_name(self):
        self.assertEqual(launcher.advertise_cmd(9200), ["dns-sd", "-R", "videostreamer-mac", "_videostreamer._tcp", "local", "9200"])
        self.assertTrue(launcher.ADVERTISE_NAME.startswith("videostreamer-"))     # the phone ignores any other name

    def test_the_collecting_services_start_the_helper_and_the_announcement_and_stop_with_it(self):
        started = []

        class P:
            def __init__(self, cmd): self.cmd, self.dead = cmd, False
            def poll(self): return 1 if self.dead else None
            def terminate(self): self.dead = True
            def wait(self, timeout=None): return 0
            def kill(self): self.dead = True
        svc = launcher.Services(self.d, popen=lambda cmd, **kw: started.append(P(cmd)) or started[-1], helper_script="/H/mac_helper.py",
                                helper_busy=lambda: False)
        svc.start()
        self.assertTrue(any("mac_helper.py" in " ".join(p.cmd) for p in started))
        self.assertTrue(any(p.cmd[0] == "dns-sd" for p in started))
        n = len(started); svc.start()
        self.assertEqual(n, len(started))                    # started once however often it is called
        svc.stop()
        self.assertTrue(all(p.dead for p in started))

    def test_use_this_computer_posts_this_macs_address_and_key_to_the_pi(self):
        sent = {}
        def post(url, body):
            sent["url"], sent["body"] = url, body
            return {"ok": True}
        win = type("W", (), {"get_current_url": lambda s: "http://192.168.8.161/"})()
        r = launcher.use_this_computer(win, post=post, key="K1", ip="192.168.8.40", running=lambda: True)
        self.assertEqual(sent["url"], "http://192.168.8.161/api/mac")
        self.assertEqual(sent["body"], {"url": "http://192.168.8.40:9300", "key": "K1"})
        self.assertTrue(r["ok"]); self.assertNotIn("K1", json.dumps(r))      # the page never sees the key

    def test_use_this_computer_refuses_on_the_start_page_and_without_the_receiver(self):
        post = lambda u, b: self.fail("must not post")
        start = type("W", (), {"get_current_url": lambda s: "about:blank"})()
        self.assertFalse(launcher.use_this_computer(start, post=post, key="K", ip="1.2.3.4", running=lambda: True)["ok"])
        pi = type("W", (), {"get_current_url": lambda s: "http://pi.lan/"})()
        r = launcher.use_this_computer(pi, post=post, key="K", ip="1.2.3.4", running=lambda: False)
        self.assertFalse(r["ok"]); self.assertIn("receiver", r["message"].lower())

    def test_this_mac_ip_is_the_address_facing_the_pi(self):
        class S:
            def connect(s, a): s.a = a
            def getsockname(s): return ("192.168.8.40", 5)
            def close(s): pass
        self.assertEqual(launcher.this_mac_ip("http://192.168.8.161:9200/", sock=S()), "192.168.8.40")


if __name__ == "__main__":
    unittest.main()


class BackgroundTests(unittest.TestCase):
    """2026-11-25 (the owner): the Mac app starts at login and quietly receives and files every set; one app only."""

    def test_with_the_2tb_it_receives_onto_it_files_into_its_root_and_counts_as_safe(self):
        dest, state, args = launcher.background_plan(True, vol="/Volumes/2TB Storage", home="/Users/x")
        self.assertEqual("/Volumes/2TB Storage/video_streamer/inbox", dest)
        val = lambda k: args[args.index(k) + 1]
        self.assertEqual(("/Volumes/2TB Storage", "2TB"), (val("--file-into"), val("--label")))
        self.assertIn("--archive", args); self.assertIn("--require-mount", args)
        self.assertTrue(state.endswith("/2tb"))

    def test_with_the_2tb_it_takes_over_what_the_macs_own_disk_received_while_it_was_away(self):
        _, state, args = launcher.background_plan(True, vol="/Volumes/2TB Storage", home="/Users/x", state="/s")
        val = lambda k: args[args.index(k) + 1]
        self.assertEqual(("/s/mac", "/Users/x/Movies/VideoStreamer"), (val("--adopt-from"), val("--adopt-root")))
        _, _, args = launcher.background_plan(False, vol="/Volumes/2TB Storage", home="/Users/x")
        self.assertNotIn("--adopt-from", args)

    def test_without_the_2tb_it_uses_the_macs_disk_in_the_same_layout(self):
        dest, state, args = launcher.background_plan(False, vol="/Volumes/2TB Storage", home="/Users/x")
        self.assertEqual("/Users/x/Movies/VideoStreamer/.incoming", dest)          # hidden: no visible "inbox" beside the shows
        self.assertEqual("/Users/x/Movies/VideoStreamer", args[args.index("--file-into") + 1])
        self.assertIn("--archive", args); self.assertNotIn("--require-mount", args)          # 2026-11-25: safe on the Mac is enough
        self.assertTrue(state.endswith("/mac"))

    def test_both_places_share_one_key(self):
        d = tempfile.mkdtemp()
        k = launcher.ensure_key(d)
        launcher.share_key(d)
        for sub in ("2tb", "mac"):
            self.assertEqual(k, open(os.path.join(d, sub, "key")).read().strip())

    def test_the_login_agent_opens_the_real_app_so_macos_asks_the_app_for_the_2tb(self):
        app = tempfile.mkdtemp() + "/Video Streamer.app"                   # an old build: no background app inside, so the agent opens the app itself
        p = launcher.login_plist(app)
        self.assertIn("<string>/usr/bin/open</string>", p); self.assertIn("<string>-n</string>", p)
        self.assertIn("<string>%s</string>" % app, p); self.assertIn("<string>--background</string>", p)
        self.assertIn("<key>RunAtLoad</key><true/>", p)

    def test_the_login_agent_opens_the_background_app_inside_the_bundle_not_the_main_app(self):
        app = tempfile.mkdtemp() + "/Video Streamer.app"
        bg = os.path.join(app, launcher.BG_REL); os.makedirs(bg)
        self.assertIn("<string>%s</string>" % bg, launcher.login_plist(app))
        self.assertNotIn("<string>%s</string>" % app, launcher.login_plist(app))      # same bundle id as the window app = no window on a Dock click
        self.assertIn("<string>/x/Video Streamer.app</string>", launcher.login_plist("/x/Video Streamer.app"))   # old build: falls back

    def test_the_viewer_window_opens_the_watch_page_of_the_control_room_in_view(self):
        self.assertEqual("http://host.local/watch", launcher.viewer_url("http://host.local/"))
        self.assertEqual("http://192.168.8.161:9200/watch", launcher.viewer_url("http://192.168.8.161:9200/anything?x=1"))
        for nothing in (None, "", "about:blank", "data:text/html,hi", "file:///x"):
            self.assertEqual("", launcher.viewer_url(nothing))             # still on the start page: nothing to watch yet

    def _fakes(self):
        class Ev:
            def __init__(s): s.fns = []
            def __iadd__(s, f): s.fns.append(f); return s
        class Win:
            def __init__(s, **k): s.k = k; s.events = type("E", (), {"closed": Ev()})(); s.fronted = 0
            def close(s):
                for f in list(s.events.closed.fns): f()
        class Cur:
            def __init__(s, u): s.u = u
            def get_current_url(s): return s.u
        made = []
        def create(title, **k):
            w = Win(title=title, **k); made.append(w); return w
        return made, create, Cur

    def test_one_window_per_kind_a_second_press_brings_it_to_the_front(self):
        made, create, Cur = self._fakes()
        front = lambda w: setattr(w, "fronted", w.fronted + 1)
        ws = launcher.Windows(create=create, front=front)
        self.assertEqual("opened", ws.open("film", "http://pi/film", "Film", 800, 600))
        self.assertEqual("opened", ws.open("watch", "http://pi/watch", "Viewer", 800, 600))      # another kind: its own window
        self.assertEqual("fronted", ws.open("film", "http://pi/film", "Film", 800, 600))
        self.assertEqual(2, len(made)); self.assertEqual(1, made[0].fronted)
        self.assertNotIn("js_api", made[0].k)                                                   # the page gets no bridge into the app
        made[0].close()                                                                         # closed: the next press opens a new one
        self.assertEqual("opened", ws.open("film", "http://pi/film", "Film", 800, 600)); self.assertEqual(3, len(made))

    def test_film_and_share_arrive_named_after_this_mac_and_connect_once(self):
        made, create, Cur = self._fakes()
        ws = launcher.Windows(create=create, front=lambda w: None)
        connects = []
        go = lambda kind, cur: launcher.open_here(cur, ws, kind, connect=lambda: connects.append(kind) or {"ok": True}, name="Sam's Mac")
        self.assertFalse(go("film", Cur(None))); self.assertEqual([], made)                     # still on the start page
        self.assertTrue(go("film", Cur("http://host.local/")))
        self.assertEqual("http://host.local/film?name=Sam%27s%20Mac", made[0].k["url"])
        self.assertTrue(go("share", Cur("http://host.local/")))
        self.assertTrue(go("watch", Cur("http://host.local/")))
        self.assertEqual("http://host.local/watch", made[2].k["url"])
        self.assertEqual(["film"], connects)                       # connected the first time only, and Watch alone never connects

    def test_a_failed_connect_never_stops_the_window(self):
        made, create, Cur = self._fakes()
        ws = launcher.Windows(create=create, front=lambda w: None)
        def boom(): raise OSError("no receiver")
        self.assertTrue(launcher.open_here(Cur("http://host.local/"), ws, "film", connect=boom, name="M"))
        self.assertEqual(1, len(made))

    def _run_main(self, ask):
        """main() with a fake webview, a fake start page and a fake show: returns (windows made, exposed names, start called, rc)."""
        import types
        d = tempfile.mkdtemp()
        open(os.path.join(d, "login.json"), "w").write('{"start_at_login": false}')
        os.environ["VIDEO_STREAMER_DATA"] = d
        self.addCleanup(os.environ.pop, "VIDEO_STREAMER_DATA", None)
        made, exposed, started = [], [], []
        class Win:
            def expose(s, *fns): exposed.extend(f.__name__ for f in fns)
            events = type("E", (), {"closed": type("C", (), {"__iadd__": lambda s, f: s})()})()
        wv = types.ModuleType("webview")
        wv.create_window = lambda *a, **k: (made.append((a, k)), Win())[1]
        wv.start = lambda **k: started.append(k)
        menu = types.ModuleType("webview.menu")
        menu.Menu = lambda *a, **k: a; menu.MenuAction = lambda *a, **k: a
        shared = types.SimpleNamespace(should_ask=lambda d: ask, page=lambda n: "<html>start</html>",
                                       Start=lambda *a: types.SimpleNamespace(attach=lambda w: None),
                                       looks_like=lambda *a, **k: False, video_state=None)
        local = lambda: (True, "http://127.0.0.1:9200/")
        local.stop = lambda: None
        old = (launcher._shared, launcher.Local, dict(sys.modules))
        launcher._shared, launcher.Local = (lambda: shared), (lambda: local)
        sys.modules.update({"webview": wv, "webview.menu": menu})
        try:
            rc = launcher.main([])
        finally:
            launcher._shared, launcher.Local = old[0], old[1]
            for k in ("webview", "webview.menu"):
                sys.modules.pop(k, None)
        return made, exposed, started, rc

    def test_no_saved_pi_goes_straight_into_the_app_with_no_start_page(self):
        made, exposed, started, rc = self._run_main(ask=False)
        self.assertEqual(0, rc); self.assertEqual(1, len(made))
        self.assertEqual("http://127.0.0.1:9200/", made[0][0][1])                 # the Mac's own control room, not the Pi-or-Mac page
        self.assertNotIn("html", made[0][1]); self.assertNotIn("js_api", made[0][1])
        self.assertEqual(["film_here", "share_screen_here", "watch_here"], exposed)   # the buttons work on this path too
        self.assertEqual(1, len(started))

    def test_a_saved_pi_or_option_shows_the_start_page_as_before(self):
        made, exposed, started, rc = self._run_main(ask=True)
        self.assertEqual("<html>start</html>", made[0][1]["html"]); self.assertIn("js_api", made[0][1])
        self.assertEqual(["film_here", "share_screen_here", "watch_here"], exposed)

    def test_the_window_does_not_start_a_second_receiver_when_one_answers(self):
        started = []
        s = launcher.Services(tempfile.mkdtemp(), popen=lambda cmd, **k: started.append(cmd) or type("P", (), {"poll": lambda self: 0})(),
                              helper_script="/x/mac_helper.py", state=tempfile.mkdtemp(), helper_busy=lambda: True)
        s.start()
        self.assertFalse(any("/x/mac_helper.py" in c for c in started))


class OneBackgroundTests(unittest.TestCase):
    def test_only_one_background_copy_runs(self):
        d = tempfile.mkdtemp()
        a = launcher.single_instance(os.path.join(d, "background.lock"))
        self.assertIsNotNone(a)
        self.assertIsNone(launcher.single_instance(os.path.join(d, "background.lock")))     # a second copy gets nothing: it exits
        a.close()
        self.assertIsNotNone(launcher.single_instance(os.path.join(d, "background.lock")))  # free again once the first is gone
