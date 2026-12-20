import io, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import launcher


def opener_for(answers):
    def opener(url, timeout=None):
        if url not in answers:
            raise OSError("no route")
        return io.BytesIO(json.dumps(answers[url]).encode())
    return opener


NAMES = {"raspberrypi.local": "192.168.68.53", "showpi.local": "192.168.68.99"}      # what the names would look up to (never the real network in tests)


def _fake_resolve(host, port):
    import time
    time.sleep(_fake_resolve.delay)
    return NAMES.get(host)
_fake_resolve.delay = 0.0
import reconnect as _rc
_rc.resolve_name = _fake_resolve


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
        self.assertEqual("9410", a[a.index("--show-audio") + 1])      # the lights app's sound tap reaches the program
        val = lambda k: a[a.index(k) + 1]
        self.assertEqual(val("--port"), "9200"); self.assertEqual(val("--srt-base"), "9100")
        for k, f in (("--settings", "settings.json"), ("--assets", "assets"), ("--hls-dir", "hls")):
            self.assertEqual(val(k), os.path.join(self.d, f))
        self.assertEqual(val("--lights"), "http://127.0.0.1:9100/state")      # Stage Lighting's Mac app, if it runs here too
        self.assertNotIn("--docker", a)
        self.assertNotIn("--tls-port", a); self.assertNotIn("--tls-fallback", a)               # guests film through MediaMTX: no MediaMTX, no guest page
        self.assertNotIn("--webrtc-srt", a)

    def test_with_mediamtx_the_preview_and_guests_are_on(self):
        a = launcher.server_args(self.d, mediamtx=True)
        self.assertEqual(a[a.index("--webrtc-srt") + 1], "udp://127.0.0.1:8891")
        self.assertEqual(a[a.index("--tls-port") + 1], "443")                # no port in the guest link, same as the Pi
        self.assertEqual(a[a.index("--tls-fallback") + 1], "9443")           # if 443 is taken

    def test_the_studio_engines_ffmpeg_comes_first(self):
        env = launcher.with_engine_path({"PATH": "/usr/bin"}, engine_bin="/E/bin")
        self.assertEqual(env["PATH"].split(":")[:2], ["/E/bin", "/opt/homebrew/bin"])
        self.assertTrue(env["PATH"].endswith("/usr/bin"))

    def test_start_page_finds_the_saved_pi_and_only_a_video_one(self):
        import tempfile
        d = tempfile.mkdtemp(); os.environ["VIDEO_STREAMER_DATA"] = d
        try:
            s = launcher.make_start(lambda: (True, "x"), opener=opener_for({"http://192.0.2.10/state": VIDEO}))
            self.assertIsNone(s.look()["found"])                       # no Pi saved and no built-in name: nothing to find
            launcher._shared().save_memory(d, pi="http://192.0.2.10", last="pi")
            self.assertEqual(s.look()["found"], "http://192.0.2.10")
            s = launcher.make_start(lambda: (True, "x"), opener=opener_for({"http://192.0.2.10/state": LIGHTS}))
            self.assertIsNone(s.look()["found"])
        finally:
            os.environ.pop("VIDEO_STREAMER_DATA", None)

    def test_the_mac_announces_the_control_room_while_it_serves_and_stops_when_it_ends(self):
        started = []

        class Child:
            def __init__(self, cmd): self.cmd, self.ended = cmd, False
            def poll(self): return 0 if self.ended else None
            def terminate(self): self.ended = True
            def wait(self, timeout=None): return 0
        def popen(cmd, **kw):
            c = Child(cmd); started.append(c); return c
        d = tempfile.mkdtemp()
        s = launcher.Services(d, popen=popen, helper_script="/x/helper.py", state=os.path.join(d, "st"), helper_busy=lambda: True)
        s.start()
        self.assertEqual([["dns-sd", "-R", "videostreamer-mac", "_videostreamer._tcp", "local", "9200"]], [c.cmd for c in started])
        s.start()
        self.assertEqual(1, len(started))                     # started once however often it is asked
        s.stop()
        self.assertTrue(all(c.ended for c in started))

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

    def _run_main(self, option=False, saved_pi="", pi_up=False):
        """main() with a fake webview, a fake pi_or_mac and a fake show: returns (windows made, saved memory, rc)."""
        import types
        d = tempfile.mkdtemp()
        open(os.path.join(d, "login.json"), "w").write('{"start_at_login": false}')
        mem = {"pi": saved_pi} if saved_pi else {}
        os.environ["VIDEO_STREAMER_DATA"] = d
        self.addCleanup(os.environ.pop, "VIDEO_STREAMER_DATA", None)
        made, saved = [], {}
        class Win:
            def expose(s, *fns): pass
        wv = types.ModuleType("webview")
        wv.create_window = lambda *a, **k: (made.append((a, k)), Win())[1]
        wv.start = lambda **k: None
        shared = types.SimpleNamespace(
            option_held=lambda: option, page=lambda n: "<html>start</html>",
            Start=lambda *a: types.SimpleNamespace(attach=lambda w: None),
            load_memory=lambda dd: dict(mem), save_memory=lambda dd, **c: saved.update(c),
            looks_like=lambda *a, **k: True, video_state=None,
            find_pi=lambda cands, probe, deadline=3.0: ("http://pi.lan" if pi_up else None))
        local = lambda: (True, "http://127.0.0.1:9200/")
        local.stop = lambda: None
        old = (launcher._shared, launcher.Local)
        launcher._shared, launcher.Local = (lambda: shared), (lambda: local)
        sys.modules["webview"] = wv
        try:
            rc = launcher.main([])
        finally:
            launcher._shared, launcher.Local = old
            sys.modules.pop("webview", None)
        return made, saved, rc

    def test_no_saved_pi_goes_straight_to_this_macs_control_room(self):
        made, saved, rc = self._run_main()
        self.assertEqual(0, rc); self.assertEqual("http://127.0.0.1:9200/", made[0][0][1]); self.assertNotIn("html", made[0][1])

    def test_a_saved_pi_that_answers_opens_without_any_page_and_one_that_does_not_gets_a_looking_page_not_this_macs_program(self):
        made, saved, rc = self._run_main(saved_pi="http://pi.lan", pi_up=True)
        self.assertEqual("http://pi.lan/", made[0][0][1]); self.assertNotIn("html", made[0][1]); self.assertEqual({"last": "pi"}, saved)
        made, saved, rc = self._run_main(saved_pi="http://pi.lan", pi_up=False)
        self.assertIn("Looking for your Pi", made[0][1]["html"]); self.assertIn("js_api", made[0][1]); self.assertEqual({}, saved)     # no program of our own is started

    def test_option_held_still_shows_the_pi_or_mac_page(self):
        made, saved, rc = self._run_main(option=True, saved_pi="http://pi.lan", pi_up=True)
        self.assertEqual("<html>start</html>", made[0][1]["html"]); self.assertIn("js_api", made[0][1])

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


class BackdropDropTests(unittest.TestCase):
    class Win:
        def __init__(self, url): self.url = url
        def get_current_url(self): return self.url

    def test_a_dropped_video_is_sent_as_json_to_this_macs_own_control_room(self):
        sent = []
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return b"{}"
        ok, msg = launcher.add_backdrop(self.Win("http://127.0.0.1:9200/"), "/Users/x/clip.mov", opener=lambda req, timeout=0: sent.append(req) or R())
        self.assertTrue(ok)
        self.assertEqual("http://127.0.0.1:9200/api/backdrop_add", sent[0].full_url)
        self.assertEqual({"path": "/Users/x/clip.mov"}, json.loads(sent[0].data)); self.assertEqual("application/json", sent[0].headers["Content-type"])

    def test_a_window_showing_the_pi_takes_no_file_from_this_mac(self):
        for url in ("http://192.168.8.161/", "https://127.0.0.1/", "", None):
            ok, msg = launcher.add_backdrop(self.Win(url), "/Users/x/clip.mov", opener=lambda *a, **k: self.fail("sent"))
            self.assertFalse(ok)

    def test_paths_come_out_of_a_drop_event(self):
        ev = {"dataTransfer": {"files": [{"pywebviewFullPath": "/a/b.mov"}, {"name": "no path"}]}}
        self.assertEqual(["/a/b.mov"], launcher.drop_paths(ev)); self.assertEqual([], launcher.drop_paths({}))


class BackgroundPlanTests(unittest.TestCase):
    """2026-12-11: the helper files this Mac's own camera recordings into their shows, on the 2TB and on the Mac's disk alike."""
    def test_the_helper_is_told_where_this_macs_camera_recordings_are_kept(self):
        for present in (True, False):
            _, _, args = launcher.background_plan(present, vol="/Volumes/X", home="/Users/h", state="/s")
            self.assertEqual("/Users/h/Movies/Video Streamer/Mac camera", args[args.index("--mac-camera-dir") + 1])

class PiWatchTests(unittest.TestCase):
    """The Mac loses its Wi-Fi or changes network while the window shows the Pi."""
    PI = "http://192.168.8.161"

    class Win:
        def __init__(self, url): self.url, self.calls = url, []
        def get_current_url(self): return self.url
        def load_html(self, h): self.calls.append(("html", h)); self.url = "about:blank"
        def load_url(self, u): self.calls.append(("url", u)); self.url = u

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.up = {self.PI + "/state": VIDEO}
        self.win = self.Win(self.PI + "/files#tab=2")
        self.w = launcher.PiWatch(self.win, self.d, opener=lambda url, timeout=None: opener_for(self.up)(url, timeout))

    def run_ticks(self, n):
        for _ in range(n): self.w.tick()

    def test_a_pi_that_goes_away_puts_up_the_reconnecting_page_and_the_same_page_comes_back(self):
        self.run_ticks(2)
        self.assertEqual([], self.win.calls)
        self.up.clear()
        self.run_ticks(5)
        kinds = [c[0] for c in self.win.calls]
        self.assertEqual(["html"], kinds)
        self.assertIn("Lost contact with the Pi, reconnecting", self.win.calls[0][1])
        self.up[self.PI + "/state"] = VIDEO
        self.run_ticks(2)
        self.assertEqual(("url", self.PI + "/files#tab=2"), self.win.calls[-1])       # same page, same tab

    def test_it_looks_on_every_address_it_knows_and_goes_where_the_pi_now_is(self):
        import reconnect
        reconnect.remember(self.d, "http://192.168.68.53")                              # its address on the other network
        self.run_ticks(1)
        self.up.clear(); self.up["http://192.168.68.53/state"] = VIDEO
        self.run_ticks(6)
        self.assertEqual(("url", "http://192.168.68.53/files#tab=2"), self.win.calls[-1])
        import pi_or_mac
        self.assertIn("http://192.168.68.53", reconnect.seen(self.d))
        self.assertNotIn("pi", pi_or_mac.load_memory(self.d))                            # the saved name is left alone (it may be the one that works elsewhere)

    def test_a_pi_answering_under_a_name_is_found_too(self):
        import reconnect
        reconnect.remember(self.d, "http://showpi.local")                              # a name it was once reached by
        self.run_ticks(1)
        self.up.clear(); self.up["http://192.168.68.99/state"] = VIDEO                  # the name looks up to this
        self.run_ticks(6)
        self.assertEqual("url", self.win.calls[-1][0]); self.assertTrue(self.win.calls[-1][1].startswith("http://192.168.68.99/"))

    def test_this_macs_own_control_room_is_never_watched(self):
        win = self.Win("http://127.0.0.1:9200/"); w = launcher.PiWatch(win, self.d, opener=lambda url, timeout=None: (_ for _ in ()).throw(OSError("no")))
        for _ in range(8): w.tick()
        self.assertEqual([], win.calls)

    def test_the_app_bundle_ships_the_reconnect_module(self):
        sh = open(os.path.join(os.path.dirname(os.path.abspath(launcher.__file__)), "..", "make_app.sh")).read()
        self.assertIn('cp "$REPO/mac/reconnect.py" "$RES/reconnect.py"', sh)

    def test_every_address_the_pi_answers_on_is_remembered(self):
        import reconnect
        self.run_ticks(1)
        self.assertEqual([self.PI], reconnect.seen(self.d))


class LaunchOnAnotherNetworkTests(unittest.TestCase):
    """2026-12-12: the Pi was used on one network (saved as a name that only resolves there); the Mac opens on another network."""
    WIFI = "http://192.168.68.53:9200"

    def setUp(self):
        self.d = tempfile.mkdtemp(); self.P = launcher._shared()
        self.started = []
        self.local = lambda: (self.started.append(1) or True, "http://127.0.0.1:9200/")

    def opener(self, answers):
        return lambda url, timeout=None: opener_for(answers)(url, timeout)

    def use_before(self):
        self.P.save_memory(self.d, pi="http://video-name", last="pi")

    def test_a_known_pi_that_answers_only_on_its_wifi_address_is_used_and_remembered(self):
        import reconnect
        self.use_before(); reconnect.remember(self.d, self.WIFI)
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({self.WIFI + "/state": VIDEO}))
        self.assertEqual(("pi", self.WIFI + "/"), (what, where)); self.assertEqual([], self.started)
        self.assertIn(self.WIFI, reconnect.seen(self.d))                  # the next launch on this network goes straight to it

    def test_a_pi_answering_by_its_mdns_name_is_found_with_no_address_ever_saved(self):
        self.P.save_memory(self.d, last="pi")
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({"http://192.168.68.53/state": VIDEO}))
        self.assertEqual("pi", what); self.assertEqual([], self.started)

    def test_a_name_that_takes_seconds_to_look_up_is_waited_for_and_the_address_it_gave_is_saved(self):
        """2026-12-12: the Pi answered at its Wi-Fi address but raspberrypi.local took about 5 s to look up on the Mac: the app never found it."""
        import reconnect
        seen_deadlines = []
        real_find = self.P.find_pi
        self.P.find_pi = lambda c, probe, deadline=3.0: (seen_deadlines.append(deadline), real_find(c, probe, deadline=deadline))[1]
        self.addCleanup(setattr, self.P, "find_pi", real_find)
        self.assertGreaterEqual(reconnect.RESOLVE_S, 8.0); self.assertEqual(12.0, reconnect.DEADLINE_S)
        _fake_resolve.delay = 0.6; self.addCleanup(setattr, _fake_resolve, "delay", 0.0)
        self.P.save_memory(self.d, last="pi")
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({"http://192.168.68.53/state": VIDEO}))
        self.assertEqual(("pi", "http://192.168.68.53/"), (what, where)); self.assertEqual([], self.started)
        self.assertEqual([12.0], seen_deadlines)                                       # the search was given 12 s, not find_pi's 3
        self.assertIn("http://192.168.68.53", reconnect.seen(self.d))                  # pi_seen.json now holds the address: the next start needs no lookup
        _fake_resolve.delay = 5.0                                                      # next launch: the lookup would be slow again, but it is not needed
        import time; t0 = time.time()
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({"http://192.168.68.53/state": VIDEO}))
        self.assertEqual("pi", what); self.assertLess(time.time() - t0, 4.0)

    def test_a_name_that_does_not_look_up_is_a_miss_not_a_crash(self):
        import reconnect
        p = reconnect.Prober(lambda u: True)
        self.assertFalse(p("http://nowhere.local")); self.assertTrue(p("http://192.168.68.53:9200"))

    def test_a_pi_used_before_that_does_not_answer_never_starts_a_program_on_this_mac_by_itself(self):
        self.use_before()
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({}))
        self.assertEqual("seek", what); self.assertEqual([], self.started)
        import reconnect
        reconnect.remember(self.d, self.WIFI)                              # only an address seen before counts as history too
        d2 = tempfile.mkdtemp(); reconnect.remember(d2, self.WIFI)
        self.assertEqual("seek", launcher.choose_start(self.P, d2, self.local, self.opener({}))[0]); self.assertEqual([], self.started)

    def test_the_first_ever_launch_with_no_history_starts_this_macs_program_as_before(self):
        what, where = launcher.choose_start(self.P, self.d, self.local, self.opener({}))
        self.assertEqual(("mac", "http://127.0.0.1:9200/"), (what, where)); self.assertEqual([1], self.started)

    def test_option_held_still_gives_the_full_choice(self):
        self.use_before()
        self.assertEqual(("choose", ""), launcher.choose_start(self.P, self.d, self.local, self.opener({}), option=True)); self.assertEqual([], self.started)

    def test_the_seeker_keeps_looking_then_goes_to_the_pi_when_it_appears(self):
        class Win:
            calls = []
            def load_url(self, u): self.calls.append(u)
        import reconnect
        self.use_before(); reconnect.remember(self.d, self.WIFI)
        answers = {}
        s = launcher.Seeker(self.d, self.local, self.P, self.opener(answers)); s.window = Win()
        self.assertEqual("", s.look()["found"]); self.assertEqual([], Win.calls)
        answers[self.WIFI + "/state"] = VIDEO
        self.assertEqual(self.WIFI + "/", s.look()["found"]); self.assertEqual([self.WIFI + "/"], Win.calls)
        self.assertTrue(s.look().get("left")); self.assertEqual([], self.started)

    def test_run_on_this_mac_instead_is_the_only_way_to_start_our_own_program_from_the_seeker(self):
        class Win:
            calls = []
            def load_url(self, u): self.calls.append(u)
        self.use_before()
        s = launcher.Seeker(self.d, self.local, self.P, self.opener({})); s.window = Win()
        self.assertEqual({"ok": True}, s.run_here())
        self.assertEqual([1], self.started); self.assertEqual(["http://127.0.0.1:9200/"], Win.calls)
        self.assertEqual("mac", self.P.load_memory(self.d)["last"])

    def seeker_with_window(self, answers):
        class Win:
            calls = []
            def load_url(self, u): self.calls.append(u)
        s = launcher.Seeker(self.d, self.local, self.P, self.opener(answers)); s.window = Win()
        return s, Win

    def test_connect_to_my_pi_goes_to_a_typed_address_that_is_a_video_streamer_and_saves_it(self):
        import reconnect
        self.use_before()
        s, Win = self.seeker_with_window({self.WIFI + "/state": VIDEO})
        self.assertEqual({"ok": True}, s.connect("192.168.68.53:9200"))
        self.assertEqual([self.WIFI + "/"], Win.calls); self.assertEqual([], self.started)
        self.assertEqual(self.WIFI, self.P.load_memory(self.d)["pi"]); self.assertIn(self.WIFI, reconnect.seen(self.d))

    def test_connect_with_no_port_also_tries_the_dashboards_usual_port(self):
        s, Win = self.seeker_with_window({self.WIFI + "/state": VIDEO})
        self.assertEqual({"ok": True}, s.connect("192.168.68.53")); self.assertEqual([self.WIFI + "/"], Win.calls)

    def test_connect_refuses_nonsense_and_something_that_is_not_a_video_streamer_and_stays_on_the_page(self):
        s, Win = self.seeker_with_window({"http://192.168.68.9/state": LIGHTS})
        for bad in ("", "a b", "user@host", "http://x:99999", 5):
            r = s.connect(bad); self.assertFalse(r["ok"]); self.assertIn("address", r["message"])
        r = s.connect("192.168.68.9")
        self.assertFalse(r["ok"]); self.assertIn("Nothing at", r["message"])
        self.assertEqual([], Win.calls); self.assertEqual([], self.started)

    def test_the_seek_page_says_looking_and_offers_run_here_and_reaches_only_two_functions(self):
        h = launcher.seek_page()
        self.assertIn("Looking for your Pi", h); self.assertIn("Run on this Mac instead", h)
        self.assertEqual(("look", "run_here", "connect"), launcher.Seeker.FUNCTIONS)
        self.assertIn("Connect to my Pi", h)


if __name__ == "__main__":
    unittest.main()


class HelloToThePiTests(unittest.TestCase):
    """2026-12-20: the Pi never found a running receiver; the Mac app now tells it where it is."""
    class Resp:
        def __init__(self, obj, status=200): self.obj, self.status = obj, status
        def read(self): return json.dumps(self.obj).encode()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def state(self, key="k1"):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "key"), "w").write(key + "\n")
        return d

    def test_the_body_carries_the_key_the_port_and_every_address(self):
        opener = lambda req, timeout=0: self.Resp({"ips": ["192.168.8.207", "192.168.68.51"]})
        self.assertEqual({"key": "k1", "port": launcher.HELPER_PORT, "ips": ["192.168.8.207", "192.168.68.51"]},
                         launcher.hello_body(self.state(), opener))

    def test_no_body_while_the_receiver_is_silent(self):
        def down(req, timeout=0): raise OSError("refused")
        self.assertIsNone(launcher.hello_body(self.state(), down))
        self.assertIsNone(launcher.hello_body(tempfile.mkdtemp(), down))

    def test_hello_is_posted_to_the_pi_and_failure_is_quiet(self):
        sent = []
        def opener(req, timeout=0):
            if req.get_method() == "POST":
                sent.append((req.full_url, json.loads(req.data)))
                return self.Resp({"set": False})
            return self.Resp({"ips": ["192.168.8.207"]})
        self.assertTrue(launcher.say_hello("http://192.168.8.161:9200/", self.state(), opener))
        self.assertEqual("http://192.168.8.161:9200/api/mac/hello", sent[0][0])
        self.assertEqual(["192.168.8.207"], sent[0][1]["ips"])
        self.assertFalse(launcher.say_hello("", self.state(), opener))
        def down(req, timeout=0): raise OSError("no")
        self.assertFalse(launcher.say_hello("http://x:1", self.state(), down))
