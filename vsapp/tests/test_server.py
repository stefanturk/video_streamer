import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from vsapp.app import App
from vsapp.registry import Registry
from vsapp.server import serve
from vsapp.tests.test_app import FakeAudio, FakeEngine


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.eng = FakeEngine()
        self.app = App(os.path.join(self.dir, "s.json"), self.eng, Registry(), FakeAudio(), assets_dir=self.dir)
        self.app.s["sync_until"] = 1e12                     # 2026-11-30: copying waits for Start syncing; these tests are about what follows it
        self.srv = serve(self.app, port=0, host="127.0.0.1")
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.shutdown)

    def call(self, path, body=None, raw=None, method=None, headers=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        hdrs = {"Content-Type": "application/json"} if (body is not None and raw is None) else {}
        hdrs.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data is not None else "GET"), headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def js(self, *a, **k):
        code, body, _ = self.call(*a, **k)
        return code, json.loads(body)

    # --- health (2026-11-24) ------------------------------------------------------------------------------------------------------
    def with_health(self):
        from vsapp.health import HealthMonitor
        self.eng.health = lambda: {"engine_q_frames": 0, "in_backlog_s": 0.0, "prog_bytes": 0, "logo": None, "mux": None, "sinks": {}}
        self.eng.sinks = {}
        self.app.health = HealthMonitor(self.eng, os.path.join(self.dir, "tele"), lambda: {"load": 1.0}, mtx_api=None)
        self.addCleanup(self.app.health.tm.close)

    def test_the_health_history_is_read_live_and_past(self):
        self.assertEqual(503, self.js("/api/health")[0])                                # no monitor: says so
        self.with_health(); self.app.health.sample()
        code, r = self.js("/api/health?since=0")
        self.assertEqual(200, code); self.assertIn("lag_webrtc_s", r["columns"]); self.assertEqual(1, len(r["rows"]))
        self.assertEqual([], self.js("/api/health?past=1")[1]["past"])

    def test_the_profile_route_samples_the_running_app_for_the_asked_time(self):
        code, r = self.js("/api/profile?secs=1")
        self.assertEqual(200, code)
        self.assertGreaterEqual(r["samples"], 5)
        self.assertIn("threads", r); self.assertIn("cpu_known", r)
        self.assertLess(r["secs"], 5)

    def test_the_places_preview_route_is_read_only_and_lists_what_the_2tb_helper_would_adopt(self):
        calls = []
        self.app.places_preview = lambda: calls.append(1) or [{"pid": "p", "name": "n", "would_adopt": "/x"}]
        code, r = self.js("/api/places")
        self.assertEqual(200, code); self.assertEqual([{"pid": "p", "name": "n", "would_adopt": "/x"}], r["would_adopt"]); self.assertEqual([1], calls)

    def test_check_the_2tb_route_runs_the_check_and_returns_its_answer(self):
        self.app.check_places = lambda: {"ok": True, "changed": 3}
        code, r = self.js("/api/places/check", {})
        self.assertEqual(200, code); self.assertEqual(3, r["changed"])

    def test_the_stop_sharing_route_calls_the_app(self):
        calls = []
        self.app.stop_sharing = lambda aid: calls.append(aid) or True
        code, r = self.js("/api/angle/stop_sharing", {"id": "s1"})
        self.assertEqual(200, code); self.assertEqual(["s1"], calls)

    def test_a_viewer_reports_its_own_lag_and_gets_the_pis_time(self):
        self.with_health()
        code, r = self.js("/api/viewer_stats", {"id": "ipad", "page": "control", "mode": "webrtc", "lag_s": 4.5, "buffer_s": 4.0})
        self.assertEqual(200, code); self.assertAlmostEqual(time.time(), r["t"], delta=5)
        self.assertEqual(4.5, self.app.health.sample()["viewer_lag_s"])

    def test_viewer_stats_must_be_json_like_every_control_post(self):
        self.with_health()
        self.assertEqual(415, self.call("/api/viewer_stats", raw=b"lag_s=4", headers={"Content-Type": "text/plain"})[0])

    # --- storage 1: deleting needs the operator PIN ------------------------------------------------------------------------------
    def test_purge_and_keep_off_need_a_pin_and_say_so(self):
        code, r = self.js("/api/purge", {})
        self.assertEqual((403, "pin_needed"), (code, r["error"]))
        self.assertEqual(403, self.js("/api/keep", {"on": False})[0])
        self.assertEqual(200, self.js("/api/keep", {"on": True})[0])                   # keeping is never destructive

    def test_a_refused_delete_does_nothing_at_all(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel", "files": [{"id": 1, "name": "VS_1.mp4", "size": 9, "t": 1}]})
        self.app.pin_set("4321")
        for body in ({}, {"pin": "0000"}):
            self.assertEqual(403, self.js("/api/purge", body)[0])
            self.assertEqual(403, self.js("/api/delete", dict(body, id="a", ids=[1], force=True))[0])
            self.assertEqual(403, self.js("/api/keep", dict(body, on=False))[0])
        self.assertTrue(self.app.state()["keep_recordings"])
        cmds = self.js("/api/phone/report", {"id": "a", "model": "Pixel"})[1]["commands"]
        self.assertEqual([], [c for c in cmds if c["cmd"] in ("delete", "purge")])        # nothing was queued behind the refusal

    # --- 2026-11-30: Delete set ------------------------------------------------------------------------------------------------
    def a_set_on_the_drive(self):
        root = os.path.join(tempfile.mkdtemp(), "video_streamer", "guests"); show = os.path.join(root, "20261124-212149")
        os.makedirs(show); open(os.path.join(show, "usb.ts"), "wb").write(b"x" * 1000)
        self.app.engine.recorder = type("R", (), {"root": root})()
        return show

    def test_delete_set_needs_the_pin_and_a_refused_one_does_nothing(self):
        show = self.a_set_on_the_drive(); self.app.pin_set("4321")
        for body in ({"show": "20261124-212149"}, {"show": "20261124-212149", "pin": "0000"}):
            self.assertEqual(403, self.js("/api/set/delete", body)[0])
        self.assertTrue(os.path.exists(os.path.join(show, "usb.ts"))); self.assertEqual([], self.app.trash.entries())
        code, r = self.js("/api/set/delete", {"show": "20261124-212149", "pin": "4321"})
        self.assertEqual(200, code); self.assertEqual(1, r["result"]["trashed"])
        self.assertFalse(os.path.exists(os.path.join(show, "usb.ts"))); self.assertEqual(1, len(self.app.trash.entries()))

    def test_the_preview_and_the_undo_need_no_pin_and_bad_input_is_refused(self):
        show = self.a_set_on_the_drive(); self.app.pin_set("4321")
        code, r = self.js("/api/set/preview", {"show": "20261124-212149"})
        self.assertEqual(200, code); self.assertEqual(1, r["preview"]["pi_files"])
        self.assertEqual(400, self.js("/api/set/preview", {"show": "nope"})[0])
        self.assertEqual(400, self.js("/api/set/delete", {"show": "../x", "pin": "4321"})[0])
        self.js("/api/set/delete", {"show": "20261124-212149", "pin": "4321"})
        code, r = self.js("/api/set/undo", {"show": "20261124-212149"})
        self.assertEqual(200, code); self.assertTrue(os.path.exists(os.path.join(show, "usb.ts")))
        self.assertEqual(200, self.js("/api/set/undo", {"show": "20261124-212149"})[0])                      # undoing twice is harmless

    def test_set_pin_then_the_cookie_unlocks_deleting_and_a_wrong_pin_does_not(self):
        self.assertEqual(400, self.js("/api/pin/set", {"pin": "12"})[0])               # 4 to 8 digits
        code, body, h = self.call("/api/pin/set", {"pin": "4321"})
        self.assertEqual(200, code); cookie = h["Set-Cookie"]
        self.assertIn("HttpOnly", cookie); self.assertIn("SameSite=Strict", cookie)
        self.assertTrue(self.js("/state")[1]["pin_set"])
        self.assertNotIn(b"4321", self.call("/state")[1])
        ck = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(200, self.call("/api/purge", {}, headers=ck)[0])
        self.assertEqual(403, self.js("/api/purge", {})[0])                             # another browser has no cookie
        self.assertEqual("pin_wrong", self.js("/api/purge", {"pin": "0000"})[1]["error"])
        self.assertEqual(200, self.js("/api/purge", {"pin": "4321"})[0])

    def test_changing_the_pin_needs_the_old_one_and_lock_forgets_the_ipad(self):
        self.app.pin_set("4321")
        self.assertEqual(403, self.js("/api/pin/set", {"pin": "9999"})[0])
        self.assertEqual(200, self.js("/api/pin/set", {"pin": "9999", "old": "4321"})[0])
        self.assertEqual(403, self.js("/api/purge", {"pin": "4321"})[0])
        code, body, h = self.call("/api/pin/login", {"pin": "9999"}); self.assertEqual(200, code)
        self.assertIn("vs_pin=", h["Set-Cookie"])
        code, body, h = self.call("/api/pin/lock", {}); self.assertIn("Max-Age=0", h["Set-Cookie"])

    def test_pin_guessing_is_slowed_down(self):
        self.app.pin_set("4321")
        codes = [self.js("/api/purge", {"pin": "%04d" % i})[0] for i in range(8)]
        self.assertEqual(429, codes[-1])
        self.assertEqual(429, self.js("/api/purge", {"pin": "4321"})[0])                # even the right one waits

    # --- storage 9a: guests send a video they already have ---------------------------------------------------------------------------
    def _uploads(self, **kw):
        from vsapp.uploads import GuestUploads
        root = os.path.join(self.dir, "rec"); os.makedirs(root, exist_ok=True)
        self.app.uploads = GuestUploads(root, floor_bytes=0, max_file=10 ** 6, mount_ok=lambda p: True, is_video=lambda p: True, **kw)

    def test_uploads_say_plainly_when_there_is_no_drive(self):
        code, r = self.js("/film/upload/start", {"name": "a.mp4", "size": 10})
        self.assertEqual(503, code); self.assertIn("drive", r["error"])

    def test_a_video_goes_up_in_pieces_over_http_and_the_resume_point_is_askable(self):
        self._uploads()
        data = bytes(range(256)) * 400
        code, r = self.js("/film/upload/start", {"name": "a.mov", "size": len(data)}); self.assertEqual(201, code)
        tok = r["token"]
        code, body, _ = self.call(f"/film/upload/chunk?token={tok}&offset=0", raw=data[:50000])
        self.assertEqual((200, 50000), (code, json.loads(body)["received"]))
        self.assertEqual(50000, self.js(f"/film/upload/status?token={tok}")[1]["received"])
        code, out = self.js(f"/film/upload/chunk?token={tok}&offset=50000", raw=data[50000:]); self.assertEqual((200, "stored"), (code, out["state"]))

    def test_the_send_page_is_served_takes_several_videos_and_the_film_page_links_to_it(self):
        code, body, h = self.call("/film/send"); self.assertEqual(200, code); self.assertIn(b"Send your video", body)
        self.assertIn(b"multiple", body)                                              # several at once, one after another
        self.assertIn("default-src", h.get("Content-Security-Policy", ""))
        self.assertIn(b"vs_done_", body)                                              # a finished video is remembered: a retry does not send it again
        self.assertIn(b"const queue = files.slice()", body)                           # the list is fixed when Send is pressed
        film = open(os.path.join(os.path.dirname(__file__), "..", "ui", "film.html"), "rb").read()
        self.assertIn(b"/film/send", film)                                            # offered on the first screen, no show needed

    def test_upload_refusals(self):
        self._uploads()
        self.assertEqual(413, self.js("/film/upload/start", {"name": "a.mp4", "size": 10 ** 9})[0])
        self.assertEqual(404, self.js("/film/upload/chunk?token=nope&offset=0", raw=b"x")[0])
        self.assertEqual(400, self.js("/film/upload/chunk?token=nope&offset=zz", raw=b"x")[0])
        self.assertEqual(404, self.js("/film/upload/status?token=../../etc")[0])

    def test_the_film_code_guards_uploads_when_it_is_on(self):
        self._uploads(); self.app.set_film_code(True); code = self.app.s["film_code"]
        self.assertEqual(403, self.js("/film/upload/start", {"name": "a.mp4", "size": 10})[0])
        self.assertEqual(201, self.js("/film/upload/start", {"name": "a.mp4", "size": 10, "code": code})[0])
        self.assertEqual(403, self.js("/film/upload/status?token=x")[0])

    def test_files_route_lists_phones_and_never_the_pin_or_key(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel", "files": [{"id": 1, "name": "VS_1.mp4", "size": 9, "t": 1}]})
        self.app.pin_set("4321"); self.app.set_mac("http://192.168.68.5:9300", "secretkey")
        code, body, _ = self.call("/api/files")
        self.assertEqual(200, code); j = json.loads(body)
        self.assertEqual("VS_1.mp4", j["phones"][0]["files"][0]["name"])
        self.assertNotIn(b"secretkey", body); self.assertNotIn(b"4321", body)

    def test_collect_and_delete_routes(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel", "files": [{"id": 1, "name": "VS_1.mp4", "size": 9, "t": 1}]})
        code, r = self.js("/api/collect", {"id": "a"})                       # it queued itself on the report already (automatic copying)
        self.assertEqual((200, [], {"1": "already queued"}), (code, r["result"]["queued"], r["result"]["skipped"]))
        self.assertEqual(200, self.js("/api/next", {"band": "Other Band", "where": "Boom Boom Room"})[0])          # 2026-11-25: Band and Where
        self.assertEqual({"band": "Other Band", "where": "Boom Boom Room"}, self.app.s["next_set"])
        self.assertEqual(200, self.js("/api/sets/name", {"ids": ["20261124-210637", "20261124-212149"], "band": "Another Band"})[0])
        self.assertEqual("Another Band", self.app.s["sets"]["20261124-212149"]["band"])
        self.assertEqual(400, self.js("/api/sets/name", {"ids": "all", "band": "x"})[0])
        self.assertEqual(200, self.js("/api/copy/pause", {"on": True})[0]); self.assertTrue(self.app.collector.paused)
        self.assertEqual(200, self.js("/api/copy/pause", {"on": False})[0]); self.assertFalse(self.app.collector.paused)
        self.app._send_backoff = {("s", "f"): (1, time.monotonic() + 99)}                                     # 2026-12-12: Retry now
        self.assertEqual(200, self.js("/api/copy/retry", {})[0]); self.assertEqual({}, self.app._send_backoff)
        self.assertEqual(400, self.js("/api/copy/speedtest", {})[0])                                          # no Mac helper ready here: said plainly
        self.assertEqual(400, self.js("/api/mac/hello", {"key": "k", "ips": ["8.8.8.8"]})[0])                 # the Mac app's hello: junk refused
        self.assertEqual(200, self.js("/api/mac/hello", {"key": "k", "ips": ["192.168.8.207"], "port": 9300})[0])
        self.assertIn("192.168.8.207", self.app.targets["mac"].ips)
        self.assertEqual(200, self.js("/api/sync", {"all": True})[0]); self.assertTrue(self.app.s["sync_until"])
        self.assertEqual(200, self.js("/api/sync", {"first": "20261124-212149"})[0]); self.assertEqual("20261124-212149", self.app.s["sync_first"])
        self.assertEqual(400, self.js("/api/sync", {"first": ["x"]})[0]); self.assertEqual(400, self.js("/api/sync", {"first": "../x"})[0])
        self.assertEqual(400, self.js("/api/band/delete", {"band": "../x"})[0]); self.assertEqual(400, self.js("/api/band/delete", {})[0])
        self.assertEqual(200, self.js("/api/band/delete", {"band": "Nobody"})[0]); self.assertIn("Nobody", self.app.s["hidden_bands"])
        self.assertEqual(200, self.js("/api/auto_copy", {"on": True})[0]); self.assertTrue(self.app.s["auto_copy"])
        self.assertEqual(200, self.js("/api/auto_copy", {"on": False})[0]); self.assertFalse(self.app.s["auto_copy"])
        self.assertEqual(400, self.js("/api/auto_copy", {"on": "yes"})[0]); self.assertEqual(400, self.js("/api/auto_copy", {})[0])
        self.assertEqual(400, self.js("/api/collect", {"id": "a", "ids": "all"})[0])
        self.assertEqual(400, self.js("/api/collect", {"id": "nobody"})[0])
        self.assertEqual("pin_needed", self.js("/api/delete", {"id": "a", "ids": [1]})[1]["error"])    # deleting needs the PIN
        self.app.pin_set("4321")
        code, r = self.js("/api/delete", {"id": "a", "ids": [1], "pin": "4321"})
        self.assertEqual(400, code); self.assertIn("not copied", r["error"])
        code, r = self.js("/api/delete", {"id": "a", "ids": [1], "pin": "4321", "force": True})
        self.assertEqual((200, 1), (code, r["queued"]))

    def test_index_page_is_served(self):
        code, body, h = self.call("/")
        self.assertEqual(code, 200); self.assertIn("text/html", h["Content-Type"]); self.assertIn(b"Video Streamer", body); self.assertNotIn(b".lan\"", body)

    def test_watch_lan_opens_the_watch_page_and_an_address_the_control_room(self):
        for host, title in (("watch.lan", b"<title>Video Streamer watch</title>"), ("192.168.8.161", b"<title>Video Streamer</title>"),
                            ("WATCH.LAN:80", b"<title>Video Streamer watch</title>")):
            req = urllib.request.Request(self.base + "/", headers={"Host": host})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertIn(title, r.read(), host)

    def test_source_tile_photo_and_tap(self):
        d = os.path.join(self.dir, "The Band", "loops"); os.makedirs(d)
        open(os.path.join(d, "backdrop.ts"), "wb").write(b"v"); open(os.path.join(d, "backdrop.jpg"), "wb").write(b"\xff\xd8jpg")
        self.app.reload_assets(); self.app.set_band("The Band")
        code, body, h = self.call("/source/loops/backdrop.jpg")
        self.assertEqual((200, b"\xff\xd8jpg", "image/jpeg"), (code, body, h["Content-Type"]))
        self.assertEqual(404, self.call("/source/../../etc/passwd.jpg")[0])
        code, r = self.js("/api/backdrop_set", {"ids": ["loops/backdrop.ts"]})
        self.assertEqual(200, code)
        self.assertTrue(r["state"]["sources"][0]["in_set"])
        self.assertEqual(400, self.js("/api/backdrop_set", {"ids": ["loops/nope.ts"]})[0])
        self.assertEqual(400, self.js("/api/backdrop_set", {"ids": []})[0])
        self.assertEqual(404, self.js("/api/source", {"id": "loops/backdrop.ts"})[0])       # one Backdrop tile now (2026-11-19)

    def test_phone_report_roundtrip_gives_stream_target_and_commands(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.js("/api/cmd", {"id": "a", "cmd": "zoom", "value": 2.0})
        code, r = self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.assertEqual(code, 200)
        self.assertEqual(r["stream_to"], "127.0.0.1:9000")
        self.assertEqual(r["commands"], [{"cmd": "zoom", "value": 2.0}])

    def test_addresses_say_whether_this_client_is_a_filming_phone(self):
        self.assertIs(False, self.js("/api/addresses")[1]["filming"])
        self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})     # from loopback: never counts
        self.assertIs(False, self.js("/api/addresses")[1]["filming"])
        self.app.note_client("a", "127.0.0.2"); self.app.note_client("b", "10.1.2.3")
        self.assertTrue(self.app.filming_ip("127.0.0.2") is False)

    def test_zoom_endpoints_crop_the_on_air_phone_and_refuse_without_one(self):
        self.assertEqual(400, self.js("/api/zoom", {"x": 0.5, "y": 0.5})[0])
        self.js("/api/output", {"mode": "hdmi"}); self.js("/api/show", {"on": True})
        for _ in range(2):
            self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.assertEqual(200, self.js("/api/zoom", {"x": 0.3, "y": 0.6})[0])
        _, r = self.js("/api/phone/report", {"id": "a"})
        self.assertIn({"cmd": "crop", "x": 0.3, "y": 0.6, "scale": 2.0, "ramp_s": 1.2}, r["commands"])
        self.assertEqual(200, self.js("/api/zoom/move", {"x": 0.7, "y": 0.2})[0])
        _, r = self.js("/api/phone/report", {"id": "a"})
        self.assertIn({"cmd": "crop", "x": 0.7, "y": 0.2, "scale": 2.0, "ramp_s": 0.5}, r["commands"])
        self.assertEqual(200, self.js("/api/zoom/off", {})[0])
        _, r = self.js("/api/phone/report", {"id": "a"})
        self.assertIn({"cmd": "crop", "x": 0.7, "y": 0.2, "scale": 1.0, "ramp_s": 1.5}, r["commands"])

    def test_the_qr_link_carries_the_film_code(self):
        self.app.join_urls = ["https://192.168.8.161/film"]
        self.assertEqual(["https://192.168.8.161/film"], self.js("/api/addresses")[1]["join"])
        self.js("/api/film_code", {"on": True}); c = self.js("/state")[1]["film_code"]
        self.assertEqual([f"https://192.168.8.161/film?code={c}"], self.js("/api/addresses")[1]["join"])

    def test_the_film_code_cannot_be_dodged_by_using_the_plain_http_door(self):
        self.js("/api/film_code", {"on": True}); c = self.js("/state")[1]["film_code"]
        g = {"id": "guest-ab12", "guest": True, "model": "Ana"}
        for path in ("/api/phone/report", "/api/phone/poll?wait=0"):
            self.assertEqual(403, self.js(path, g)[0], path)
            self.assertEqual(200, self.js(path, dict(g, code=c))[0], path)
        # real phones are not guests and never need the code
        self.assertEqual(200, self.js("/api/phone/report", {"id": "pixel-8a-3f9c", "model": "Pixel 8a", "battery_pct": 50})[0])

    def test_filming_open_with_no_code_lets_a_bare_link_film_on_the_wifi(self):
        self.js("/api/film_code", {"on": True})
        self.assertEqual(200, self.js("/api/guests_open", {"on": True, "no_code": True})[0])
        g = {"id": "guest-ab12", "guest": True, "model": "Ana"}
        self.assertEqual(200, self.js("/api/phone/poll?wait=0", g)[0])
        self.assertEqual("open", self.js("/api/access")[1]["film"])
        self.assertEqual(200, self.js("/api/guests_open", {"on": True})[0])          # back to "with the code"
        self.assertEqual(403, self.js("/api/phone/poll?wait=0", dict(g, id="guest-cd34"))[0])

    def test_a_flood_of_fake_phone_ids_cannot_create_unlimited_cameras(self):
        for i in range(40):
            self.js("/api/phone/report", {"id": f"fake-{i}", "model": "x"})
        phones = [a for a in self.js("/state")[1]["angles"] if not a["guest"]]
        self.assertLessEqual(len(phones), 16)
        self.assertEqual(200, self.js("/api/phone/report", {"id": "fake-0", "model": "x"})[0])      # known phones keep working

    def test_test_tvs_endpoint_refuses_while_the_show_is_on(self):
        self.app.make_test_clip = lambda path: open(path, "wb").write(b"ts")
        self.assertEqual(200, self.js("/api/test_tvs", {"on": True})[0]); self.assertTrue(self.js("/state")[1]["test_tvs"])
        self.assertEqual(200, self.js("/api/test_tvs", {"on": False})[0])
        self.js("/api/show", {"on": True})
        self.assertEqual(400, self.js("/api/test_tvs", {"on": True})[0])

    def test_back_endpoint_is_refused_with_nothing_before(self):
        self.assertEqual(400, self.js("/api/back", {})[0])

    def test_viewing_access_closed_code_open_has_its_own_gate(self):
        # the owner, 2026-12-06: Closed / Open with a code / Open (no code) for VIEWING, apart from Filming's switch
        self.assertEqual("open", self.js("/state")[1]["view_access"])
        self.assertEqual(200, self.call("/watch")[0]); self.assertEqual(200, self.js("/api/watch/hello", {"id": "w-abcdef12", "name": "A"})[0])
        self.assertEqual(200, self.js("/api/view_access", {"value": "closed"})[0])
        self.assertEqual(403, self.call("/watch")[0]); self.assertIn(b"closed", self.call("/watch")[1])
        self.assertEqual(403, self.js("/api/watch/hello", {"id": "w-abcdef12", "name": "A"})[0])
        self.assertEqual(403, self.call("/program/live.m3u8")[0])
        self.assertEqual(404, self.call("/program/live.m3u8", headers={"Referer": self.base + "/"})[0])   # the control room's own preview passes the gate
        self.assertEqual(200, self.call("/state")[0]); self.assertEqual(200, self.call("/film/send")[0])  # filming and the control room are untouched
        self.assertEqual(200, self.js("/api/view_access", {"value": "code", "code": "sesame"})[0])
        st = self.js("/state")[1]; self.assertEqual(("code", "sesame"), (st["view_access"], st["view_code"]))
        code, body, _ = self.call("/watch"); self.assertEqual(403, code); self.assertIn(b"code", body)
        self.assertEqual(403, self.call("/watch?code=wrong")[0])
        code, _, hdr = self.call("/watch?code=sesame"); self.assertEqual(200, code)
        cookie = hdr["Set-Cookie"].split(";")[0]
        self.assertEqual(200, self.call("/watch", headers={"Cookie": cookie})[0])                       # the player's own requests carry it
        self.assertEqual(404, self.call("/program/live.m3u8", headers={"Cookie": cookie})[0])
        self.assertEqual(200, self.js("/api/film_code", {"on": True, "value": "other"})[0])             # Filming's code is a different one
        self.assertEqual(403, self.call("/watch?code=other")[0])
        self.assertEqual(200, self.js("/api/view_access", {"value": "open"})[0])
        self.assertEqual(200, self.call("/watch")[0]); self.assertEqual("sesame", self.js("/state")[1]["view_code"])   # kept for next time
        self.assertEqual(400, self.js("/api/view_access", {"value": "sometimes"})[0])
        self.assertEqual(400, self.js("/api/view_access", {"value": "code", "code": "bad code!"})[0])

    def test_guests_open_endpoint(self):
        self.assertEqual(200, self.js("/api/guests_open", {"on": False})[0])
        self.assertFalse(self.js("/state")[1]["guests_open"])
        self.assertEqual(200, self.js("/api/guests_open", {"on": True})[0])

    def test_mode_endpoint_switches_between_logo_streaming_and_recording(self):
        self.assertEqual("logo", self.js("/state")[1]["mode"])
        self.assertEqual(200, self.js("/api/mode", {"mode": "stream"})[0])
        st = self.js("/state")[1]; self.assertEqual(("stream", False), (st["mode"], st["show"]))
        self.assertEqual(200, self.js("/api/mode", {"mode": "record"})[0])
        self.assertEqual("record", self.js("/state")[1]["mode"])
        self.assertEqual(400, self.js("/api/mode", {"mode": "party"})[0])
        self.js("/api/show", {"on": False}); self.assertEqual("logo", self.js("/state")[1]["mode"])

    def test_past_shows_endpoint(self):
        self.assertEqual({"shows": []}, self.js("/api/shows")[1])

    def test_set_length_endpoint_is_gone(self):
        self.assertEqual(404, self.js("/api/set_minutes", {"minutes": 75})[0])

    def test_quiet_rotation_switch(self):
        self.assertEqual(200, self.js("/api/auto_backdrop", {"on": False})[0])
        self.assertFalse(self.js("/state")[1]["auto_backdrop"])

    def test_release_of_one_finger(self):
        self.js("/api/show", {"on": True})
        for p in ("a", "b", "c"):
            self.js("/api/phone/report", {"id": p})
        self.js("/api/hold", {"angle": "b"}); self.js("/api/hold", {"angle": "c"})
        self.js("/api/release", {"angle": "c"})
        _, st = self.js("/state")
        self.assertEqual(["b"], st["director"]["holders"])

    def test_state_lists_the_phone(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 5})
        _, st = self.js("/state")
        self.assertEqual(st["angles"][0]["name"], "Pixel 7a")
        self.assertEqual(st["alert_count"], 1)

    def test_snapshot_upload_and_download(self):
        self.js("/api/phone/report", {"id": "a"})
        jpeg = b"\xff\xd8\xff\xe0fakejpeg"
        self.assertEqual(self.call("/api/phone/snapshot?id=a", raw=jpeg)[0], 200)
        code, body, h = self.call("/snapshot/a.jpg")
        self.assertEqual((code, body, h["Content-Type"]), (200, jpeg, "image/jpeg"))
        self.assertEqual(self.call("/snapshot/zzz.jpg")[0], 404)

    def test_snapshot_must_be_a_jpeg_and_have_an_id(self):
        self.assertEqual(self.call("/api/phone/snapshot?id=a", raw=b"<html>")[0], 400)
        self.assertEqual(self.call("/api/phone/snapshot", raw=b"\xff\xd8x")[0], 400)

    def test_oversized_snapshot_is_refused(self):
        self.assertEqual(self.call("/api/phone/snapshot?id=a", raw=b"\xff\xd8" + b"0" * 500_000)[0], 400)

    def test_pick_control_output_band_angle_endpoints(self):
        self.js("/api/phone/report", {"id": "a"})
        self.assertEqual(self.js("/api/pick", {"angle": "a"})[1]["state"]["control"], "auto")
        self.assertEqual(self.js("/api/control", {"mode": "manual"})[1]["state"]["control"], "manual")
        self.assertEqual(self.js("/api/interval", {"seconds": 9})[1]["state"]["interval"], 9)
        self.assertEqual(self.call("/api/interval", {"seconds": 0})[0], 400)
        self.assertEqual(self.js("/api/hold", {"angle": "a"})[0], 200)
        self.assertEqual(self.js("/api/release", {})[0], 200)
        self.assertEqual(self.js("/api/release", {"keep": True})[0], 200)
        self.assertEqual(self.js("/api/output", {"mode": "both"})[1]["state"]["output"], "both")
        st = self.js("/api/angle", {"id": "a", "name": "Horns", "audio_channels": [1, 2], "enabled": False})[1]["state"]
        self.assertEqual((st["angles"][0]["name"], st["angles"][0]["enabled"]), ("Horns", False))

    def test_bad_input_is_a_400_not_a_crash(self):
        self.assertEqual(self.call("/api/output", {"mode": "projector"})[0], 400)
        self.assertEqual(self.call("/api/control", {})[0], 400)
        self.assertEqual(self.call("/api/cmd", {"id": "a", "cmd": "format"})[0], 400)
        self.assertEqual(self.call("/api/phone/report", raw=b"{nope")[0], 400)
        self.assertEqual(self.call("/api/phone/report", {"model": "x"})[0], 400)
        self.assertEqual(self.call("/api/phone/report", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.call("/api/nope", {})[0], 404)
        self.assertEqual(self.call("/state")[0], 200)

    def test_phone_long_poll_answers_with_the_same_reply_as_report(self):
        code, r = self.js("/api/phone/poll?wait=0.2", {"id": "a", "model": "Pixel 7a", "streaming": False})
        self.assertEqual(code, 200)
        self.assertEqual(r["stream_to"], "127.0.0.1:9000")
        self.assertIn("size", r)
        self.assertEqual(self.call("/api/phone/poll?wait=0.1", {"model": "x"})[0], 400)

    def test_program_hls_files_are_served_with_the_right_types(self):
        hls = tempfile.mkdtemp(); self.eng.hls_dir = hls
        open(os.path.join(hls, "index.m3u8"), "w").write("#EXTM3U\n")
        open(os.path.join(hls, "seg000001.ts"), "wb").write(b"\x47" * 188)
        code, body, h = self.call("/program/index.m3u8")
        self.assertEqual((code, h["Content-Type"]), (200, "application/vnd.apple.mpegurl"))
        code, body, h = self.call("/program/seg000001.ts")
        self.assertEqual((code, h["Content-Type"], len(body)), (200, "video/mp2t", 188))
        self.assertEqual(self.call("/program/../s.json")[0], 404)
        self.assertEqual(self.call("/program/nope.ts")[0], 404)

    def test_program_is_404_without_an_hls_output(self):
        self.assertEqual(self.call("/program/index.m3u8")[0], 404)

    def test_watch_page_and_vendored_player_are_served(self):
        code, body, h = self.call("/watch")
        self.assertEqual(code, 200); self.assertIn(b"/vendor/program.js", body)
        code, body, h = self.call("/vendor/hls.min.js")
        self.assertEqual(code, 200); self.assertIn("javascript", h["Content-Type"]); self.assertGreater(len(body), 100000)

    def test_home_screen_icon_is_served_as_png_and_linked_from_the_pages(self):
        code, body, h = self.call("/apple-touch-icon.png")
        self.assertEqual(code, 200); self.assertEqual(h["Content-Type"], "image/png"); self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertIn(b"apple-touch-icon", self.call("/")[1])

    def test_favicon_ico_is_the_same_icon_because_safari_asks_for_it_by_name(self):
        code, body, h = self.call("/favicon.ico")
        self.assertEqual(code, 200); self.assertEqual(h["Content-Type"], "image/png"); self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertIn(b'type="image/png"', self.call("/")[1])

    def test_the_guest_camera_maths_is_served_to_guests_and_used_by_the_film_page(self):
        from vsapp.server import TLS_GET
        code, body, h = self.call("/vendor/filmcam.js")
        self.assertEqual(code, 200); self.assertIn("javascript", h["Content-Type"]); self.assertIn(b"cropWindow", body)
        self.assertIn("/vendor/filmcam.js", TLS_GET)                 # the https door is what guests use
        page = open(os.path.join(os.path.dirname(__file__), "..", "ui", "film.html"), "rb").read()      # /film is https-only
        self.assertIn(b"/vendor/filmcam.js", page)

    def test_the_film_page_reports_when_it_is_hidden_dark_or_still_and_lets_go_when_booted(self):
        page = open(os.path.join(os.path.dirname(__file__), "..", "ui", "film.html"), "r").read()
        for needle in ("hidden: document.visibilityState", "dark: darkNow", "fresh: fresh", "moving:", "last.booted", "Join again"):
            self.assertIn(needle, page)
        self.assertNotIn("recorded", page.lower().split("booted && !stream")[1].split("\n")[0])    # the guest is never told about the recording

    def page(self, name):
        return open(os.path.join(os.path.dirname(__file__), "..", "ui", name), "r").read()

    def test_the_chooser_asks_the_name_once_and_hands_it_on(self):
        p = self.page("video.html")
        self.assertIn('id="who"', p); self.assertIn("vs_guest_name", p)
        self.assertIn("name=", p)                                        # carried to /film and /watch (another origin: https)

    def test_film_and_watch_take_the_name_from_the_link_and_have_a_way_back_to_the_menu(self):
        for name in ("film.html", "watch.html"):
            p = self.page(name)
            self.assertIn('get("name")', p, name); self.assertIn('id="menu"', p, name); self.assertIn("/video", p, name)
        self.assertIn("leave()", self.page("film.html").split('$("#menu").onclick')[1].split("\n")[0])    # frees the guest's place first

    def test_the_film_page_asks_for_the_camera_inside_the_tap_before_any_wait(self):
        start = self.page("film.html").split('$("#start").onclick')[1].split("\n};")[0]
        self.assertLess(start.index("getUserMedia") if "getUserMedia" in start else start.index("camera("), start.index("setTimeout") if "setTimeout" in start else 10 ** 9)
        self.assertNotIn("await new Promise(r => setTimeout(r, 700));\n  try { await camera(); }", start)

    def test_shared_program_player_is_served_and_used_by_both_pages(self):
        code, body, h = self.call("/vendor/program.js")
        self.assertEqual(code, 200); self.assertIn("javascript", h["Content-Type"])
        self.assertIn(b"/program/whep", body); self.assertIn(b"/program/index.m3u8", body)
        self.assertIn(b"/vendor/program.js", self.call("/")[1])

    def test_addresses_list_watch_urls(self):
        code, r = self.js("/api/addresses")
        self.assertEqual(code, 200)
        self.assertTrue(any(u.endswith("/watch") for u in r["watch"]))
        self.assertFalse(r["webrtc"])

    def test_qr_library_is_served_for_the_stream_sheet(self):
        code, body, h = self.call("/vendor/qrcode.js")
        self.assertEqual(code, 200); self.assertIn("javascript", h["Content-Type"]); self.assertIn(b"createSvgTag", body)
        self.assertIn(b"/vendor/qrcode.js", self.call("/")[1])

    # --- session 3: errors on a guest's phone reach the Pi's log, and ?debug=1 prints them on the page
    def log_lines(self):
        try:
            return [json.loads(l) for l in open(self.app.log_path)]
        except OSError:
            return []

    def test_a_page_error_is_written_to_the_show_log(self):
        code, r = self.js("/api/client_log", {"page": "film", "kind": "error", "msg": "x is not defined @film:12", "ua": "iPhone"})
        self.assertEqual(200, code)
        ev = [l for l in self.log_lines() if l["ev"] == "client"]
        self.assertEqual(1, len(ev)); self.assertEqual(("film", "error", "x is not defined @film:12", "iPhone"), (ev[0]["page"], ev[0]["kind"], ev[0]["msg"], ev[0]["ua"]))
        self.assertIn("ip", ev[0])

    def test_page_errors_are_cut_short_and_limited(self):
        self.js("/api/client_log", {"page": "p" * 99, "kind": "k" * 99, "msg": "m" * 5000, "ua": "u" * 999})
        ev = [l for l in self.log_lines() if l["ev"] == "client"][0]
        self.assertLessEqual(len(ev["msg"]), 500); self.assertLessEqual(len(ev["ua"]), 200); self.assertLessEqual(len(ev["page"]), 24); self.assertLessEqual(len(ev["kind"]), 16)
        codes = [self.js("/api/client_log", {"msg": str(i)})[0] for i in range(40)]
        self.assertIn(429, codes)                                                          # one phone can't fill the log
        self.assertLessEqual(len([l for l in self.log_lines() if l["ev"] == "client"]), 31)

    def test_every_guest_page_loads_the_error_reporter_first(self):
        code, body, h = self.call("/vendor/clientlog.js")
        self.assertEqual(200, code); self.assertIn("javascript", h["Content-Type"])
        for needle in (b"/api/client_log", b"debug=1", b"unhandledrejection", b"window.fetch"):
            self.assertIn(needle, body)
        for name in ("video.html", "film.html", "watch.html", "send.html"):
            p = self.page(name)
            self.assertIn('<script src="/vendor/clientlog.js"></script>', p.split("</head>")[0], name)

    def test_the_chooser_hands_debug_on_to_film_and_watch(self):
        self.assertIn('searchParams.set("debug"', self.page("video.html"))

    def test_addresses_give_one_video_link_for_the_qr_code(self):
        go = self.js("/api/addresses")[1]["video"]
        self.assertTrue(go and all(u.endswith("/video") for u in go))
        self.assertFalse(any("watch.lan" in u for u in go))                                  # that name only ever shows the picture

    def test_the_plain_door_refuses_anything_that_came_through_a_tunnel(self):
        for h in ({"CF-Ray": "abc123"}, {"CF-Connecting-IP": "203.0.113.5"}):
            for path in ("/", "/state", "/api/files"):
                self.assertEqual((path, 403), (path, self.call(path, headers=h)[0]))
            self.assertEqual(403, self.call("/api/guests_open", {"on": True}, headers=h)[0])
        self.assertEqual(200, self.call("/state")[0])                                       # the same pages straight on the LAN are fine

    def test_the_ipad_can_forget_a_phone_that_is_gone(self):
        self.app.report({"id": "pixel-old", "model": "Old"}, "1.2.3.4")
        self.assertEqual(400, self.call("/api/angle", {"id": "pixel-old", "forget": True})[0])
        self.assertIn("pixel-old", [a["id"] for a in self.app.state()["angles"]])             # still calling: it is online, so it stays (and the iPad is told)
        self.app.registry.age = lambda aid: 10 ** 6                                          # silent for a long time
        self.assertEqual(200, self.call("/api/angle", {"id": "pixel-old", "forget": True})[0])
        self.assertNotIn("pixel-old", [a["id"] for a in self.app.state()["angles"]])

    def test_the_ipad_turns_the_public_door_on_and_off(self):
        self.app.pin_set("1234")
        self.assertIs(False, self.js("/state")[1]["public_open"])
        code, r = self.js("/api/public", {"on": True, "pin": "1234"})
        self.assertEqual(200, code); self.assertTrue(r["state"]["public_open"]); self.assertTrue(self.app.s["film_code"])
        self.assertTrue(self.js("/state")[1]["public_open"])
        self.assertFalse(self.js("/api/public", {"on": False})[1]["state"]["public_open"])      # off never asks for the PIN

    def test_opening_the_public_door_needs_the_operator_pin_and_closing_it_never_does(self):
        code, r = self.js("/api/public", {"on": True})
        self.assertEqual((403, "pin_needed"), (code, r["error"])); self.assertFalse(self.app.public_open())
        self.app.pin_set("1234")
        self.assertEqual(403, self.call("/api/public", {"on": True, "pin": "9999"})[0]); self.assertFalse(self.app.public_open())
        self.assertEqual(200, self.call("/api/public", {"on": True, "pin": "1234"})[0]); self.assertTrue(self.app.public_open())
        self.assertEqual(200, self.call("/api/public", {"on": False})[0]); self.assertFalse(self.app.public_open())

    def test_changing_the_code_while_the_public_door_is_open_needs_the_pin(self):
        self.app.pin_set("1234"); self.app.set_public(True)
        self.assertEqual(403, self.call("/api/film_code", {"on": True, "value": "newword"})[0]); self.assertNotEqual("newword", self.app.s["film_code"])
        self.assertEqual(200, self.call("/api/film_code", {"on": True, "value": "newword", "pin": "1234"})[0])
        self.assertEqual(400, self.call("/api/film_code", {"on": True, "value": "bad code", "pin": "1234"})[0])
        self.app.set_public(False)
        self.assertEqual(200, self.call("/api/film_code", {"on": True, "value": "again"})[0])   # public closed: no PIN needed

    def test_the_internet_control_asks_the_pin_to_open_and_never_to_close(self):
        code, r = self.js("/api/internet", {"mode": "code"})
        self.assertEqual((403, "pin_needed"), (code, r["error"])); self.assertFalse(self.app.public_open())
        self.app.pin_set("1234")
        self.assertEqual(403, self.call("/api/internet", {"mode": "open", "pin": "9999"})[0]); self.assertFalse(self.app.public_open())
        code, r = self.js("/api/internet", {"mode": "watch_open", "pin": "1234"})
        self.assertEqual((200, "watch_open"), (code, r["state"]["internet"]))
        self.assertEqual(200, self.call("/api/internet", {"mode": "off"})[0]); self.assertFalse(self.app.public_open())
        self.assertEqual(400, self.call("/api/internet", {"mode": "nonsense", "pin": "1234"})[0])

    def test_a_web_page_on_the_lan_cannot_flip_switches_from_another_site(self):
        self.assertEqual(415, self.call("/api/guests_open", raw=b'{"on": false}', headers={"Content-Type": "text/plain"})[0])
        self.assertEqual(415, self.call("/api/guests_open", raw=b'{"on": false}')[0])           # no content type at all
        self.assertEqual(403, self.call("/api/guests_open", {"on": False}, headers={"Sec-Fetch-Site": "cross-site"})[0])
        self.assertEqual(403, self.call("/api/guests_open", {"on": False}, headers={"Origin": "http://evil.example"})[0])
        self.assertTrue(self.app.s["guests_open"])
        self.assertEqual(200, self.call("/api/guests_open", {"on": False}, headers={"Origin": self.base})[0])   # the iPad's own page is fine
        self.assertEqual(200, self.call("/api/phone/report", raw=b'{"id":"a","model":"Pixel"}', headers={"Content-Type": "text/plain"})[0])   # the phones' app is exempt

    def test_video_is_the_one_page_a_qr_code_points_at(self):
        code, body, h = self.call("/video")
        self.assertEqual(200, code); self.assertIn("text/html", h["Content-Type"])
        page = body.decode()
        self.assertIn("Film", page); self.assertIn("Watch", page); self.assertIn("/api/addresses", page)
        self.assertIn("Content-Security-Policy", h)                                         # a guest page: same strict policy as /film
        self.assertEqual(200, self.call("/video.html")[0])

    def test_addresses_follow_the_network_the_pi_is_on_now(self):
        import vsapp.net as net
        self.app.tls_port = 443
        old = net.local_ips
        try:
            net.local_ips = lambda: ["192.168.8.161"]
            first = self.js("/api/addresses")[1]
            net.local_ips = lambda: ["192.168.8.161", "192.168.68.77"]       # the Pi joined a second Wi-Fi after it started
            second = self.js("/api/addresses")[1]
        finally:
            net.local_ips = old
        self.assertNotIn("https://192.168.68.77/film", first["join"]); self.assertIn("https://192.168.68.77/film", second["join"])
        self.assertTrue(any("192.168.68.77" in u for u in second["watch"])); self.assertTrue(any("192.168.68.77" in u for u in second["video"]))

    def test_addresses_list_each_network_with_its_own_links(self):
        import vsapp.net as net
        self.app.tls_port = 443; self.app.public_port = 80; self.app.s["film_code"] = "ilovetone"
        old = net.networks
        try:
            net.networks = lambda: [{"iface": "eth0", "ip": "192.168.8.161", "name": "the rig's router"},
                                    {"iface": "wlan0", "ip": "192.168.68.53", "name": "HomeNet"}]
            nets = self.js("/api/addresses")[1]["networks"]
        finally:
            net.networks = old
        self.assertEqual(["the rig's router", "HomeNet"], [n["name"] for n in nets])
        self.assertEqual("http://192.168.8.161/video?code=ilovetone", nets[0]["video"])               # always the address itself, never a name
        self.assertEqual("http://192.168.68.53/video?code=ilovetone", nets[1]["video"])                # nowhere else: the address itself
        self.assertEqual("https://192.168.68.53/film?code=ilovetone", nets[1]["join"])
        self.assertEqual("http://192.168.68.53/watch", nets[1]["watch"])

    def test_the_control_rooms_qr_carries_the_viewing_code_and_nobody_else_is_shown_it(self):
        import vsapp.net as net
        self.app.tls_port = 443; self.app.public_port = 80; self.app.s["film_code"] = "ilovetone"
        self.app.s["view_access"] = "code"; self.app.s["view_code"] = "sesame"
        old = net.networks
        try:
            net.networks = lambda: [{"iface": "eth0", "ip": "192.168.8.161", "name": "x"}]
            req = urllib.request.Request(self.base + "/api/addresses", headers={"Referer": self.base + "/"})
            with urllib.request.urlopen(req, timeout=5) as r:
                mine = json.loads(r.read())["networks"][0]
            guest = self.js("/api/addresses")[1]["networks"][0]
        finally:
            net.networks = old
        self.assertEqual("http://192.168.8.161/video?code=ilovetone&vcode=sesame", mine["video"])
        self.assertEqual("http://192.168.8.161/watch?code=sesame", mine["watch"])
        self.assertNotIn("sesame", json.dumps(guest))                                               # a guest's page is never handed the viewing code

    def test_the_control_room_link_carries_both_codes_even_with_no_referer(self):
        """2026-12-08: the Mac app's window sends no Referer, so "Play on this device" lost the viewing code; the page now says room=1."""
        import vsapp.net as net
        self.app.tls_port = 443; self.app.public_port = 80; self.app.s["film_code"] = "ilovetone"
        self.app.s["view_access"] = "code"; self.app.s["view_code"] = "sesame"
        old = net.networks
        try:
            net.networks = lambda: [{"iface": "eth0", "ip": "192.168.8.161", "name": "x"}]
            mine = self.js("/api/addresses?room=1")[1]["networks"][0]
            guest = self.js("/api/addresses")[1]["networks"][0]
        finally:
            net.networks = old
        self.assertEqual("http://192.168.8.161/video?code=ilovetone&vcode=sesame", mine["video"])
        self.assertNotIn("sesame", json.dumps(guest))
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")) as fh:
            self.assertIn("/api/addresses?room=1", fh.read())

    def test_addresses_have_no_join_link_until_guests_can_join(self):
        self.assertEqual([], self.js("/api/addresses")[1]["join"])
        self.app.join_urls = ["https://192.168.8.161/film"]
        self.assertEqual(["https://192.168.8.161/film"], self.js("/api/addresses")[1]["join"])

    def test_addresses_say_webrtc_when_the_engine_feeds_mediamtx(self):
        self.eng.sinks = {"webrtc": object()}
        self.assertTrue(self.js("/api/addresses")[1]["webrtc"])

    def test_path_traversal_is_not_possible_for_snapshots(self):
        self.assertEqual(self.call("/snapshot/../../etc/passwd.jpg")[0], 404)

    # --- 2026-11-21: the Pi's drives --------------------------------------------------------------------------------------------------
    def _drives(self):
        from vsapp.drives import DriveManager
        self.mnt = tempfile.mkdtemp(); open(os.path.join(self.mnt, "holiday.mov"), "w").write("x")
        self.ran, self.formatted = [], []
        self.app.enable_drives(DriveManager(sd_root=""), run=lambda a: self.ran.append(a) or {"ok": True},
                               fmt=lambda dev, u, l: self.formatted.append((dev, u, l)) or {"ok": True, "uuid": "NEW1"}, is_mount=lambda p: False)
        self.app.drives_update([{"uuid": "C0FF", "label": "SANDISK", "fstype": "exfat", "size_gb": 128.0, "free_gb": 100.0, "mountpoint": self.mnt,
                                 "read_only": False, "removable": True, "role": "guest_new", "device": "/dev/sdc1", "disk": "/dev/sdc"},
                                {"uuid": "SYS", "label": "rootfs", "fstype": "ext4", "size_gb": 64.0, "free_gb": 30.0, "mountpoint": "/",
                                 "read_only": False, "removable": False, "role": "system", "device": "/dev/mmcblk0p2", "disk": "/dev/mmcblk0"}])

    def test_state_carries_the_drives_and_their_banner(self):
        self.assertIsNone(self.js("/state")[1]["drives"])
        self._drives()
        st = self.js("/state")[1]["drives"]
        self.assertIn("not recording", st["banner"]); self.assertEqual({"C0FF", "SYS"}, {d["uuid"] for d in st["drives"]})

    def test_approve_and_ignore_go_through_and_say_why_when_they_cannot(self):
        self._drives()
        self.assertEqual("pin_needed", self.js("/api/drive/approve", {"uuid": "C0FF"})[1]["error"])      # lending a drive to the Pi asks for the PIN
        self.assertEqual([], self.app.approved_drives())
        self.app.pin_set("4321")
        self.assertEqual(400, self.js("/api/drive/approve", {"uuid": "SYS", "pin": "4321"})[0])
        code, r = self.js("/api/drive/approve", {"uuid": "C0FF", "pin": "4321"})
        self.assertEqual(200, code); self.assertEqual(["C0FF"], self.app.approved_drives())
        self.assertEqual(200, self.js("/api/drive/ignore", {"uuid": "C0FF"})[0]); self.assertEqual([], self.app.approved_drives())

    def test_preview_then_format_needs_the_pin_the_phrase_and_the_owners_permission(self):
        self._drives()
        code, p = self.js("/api/drive/preview", {"uuid": "C0FF"})
        self.assertEqual((200, "ERASE SANDISK", ["holiday.mov"]), (code, p["confirm"], [i["name"] for i in p["items"]]))
        body = {"uuid": "C0FF", "confirm": "ERASE SANDISK", "label": "SANDISK", "owner_ok": True}
        self.assertEqual("pin_needed", self.js("/api/drive/format", body)[1]["error"])
        self.app.pin_set("4321")
        self.assertEqual(400, self.js("/api/drive/format", dict(body, pin="4321", owner_ok=False))[0])
        self.assertEqual(400, self.js("/api/drive/format", dict(body, pin="4321", owner_ok="yes"))[0])       # only a real tick counts
        self.assertEqual(400, self.js("/api/drive/format", dict(body, pin="4321", confirm="erase"))[0])
        self.assertEqual([], self.formatted)
        code, r = self.js("/api/drive/format", dict(body, pin="4321"))
        self.assertEqual(200, code); self.assertEqual([("/dev/sdc1", "C0FF", "SANDISK")], self.formatted)

    def test_the_system_disk_cannot_even_be_previewed(self):
        self._drives()
        self.assertEqual(400, self.js("/api/drive/preview", {"uuid": "SYS"})[0])


if __name__ == "__main__":
    unittest.main()


class SnapshotCacheTests(unittest.TestCase):
    setUp = ServerTests.setUp; call = ServerTests.call; js = ServerTests.js
    def test_state_get_counts_as_an_ipad_watching(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a"})
        self.js("/state")
        _, r = self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a"})
        self.assertEqual(r["snapshot_every"], 1)

    def test_snapshot_has_an_etag_and_answers_304_when_unchanged(self):
        self.call("/api/phone/snapshot?id=a", raw=b"\xff\xd8jpegdata")
        code, _, h = self.call("/snapshot/a.jpg")
        self.assertEqual(code, 200)
        tag = h["ETag"]; self.assertTrue(tag)
        req = urllib.request.Request(self.base + "/snapshot/a.jpg", headers={"If-None-Match": tag})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 304)


class JoinServerTests(unittest.TestCase):
    """0.19c: the guest page needs https (camera access); its WHIP offer is passed on to MediaMTX."""
    def setUp(self):
        import ssl
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from vsapp.net import ensure_cert
        from vsapp.server import serve_tls
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.app.start_show()
        seen = self.seen = {}

        class Up(BaseHTTPRequestHandler):                    # stands in for MediaMTX's WHIP endpoint
            def log_message(self, *a): pass
            def do_GET(self):                                 # MediaMTX's control API: who is publishing what
                seen.setdefault("api", []).append(("GET", self.path))
                out = json.dumps({"items": [{"id": "sess-1", "path": "guest-ab12", "state": "publish"},
                                            {"id": "sess-2", "path": "program", "state": "read"},
                                            {"id": "sess-3", "path": "guest-other", "state": "publish"}]}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
            def do_POST(self):
                if "/kick/" in self.path:
                    seen.setdefault("api", []).append(("POST", self.path))
                    self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers(); return
                seen["path"], seen["ctype"] = self.path, self.headers.get("Content-Type")
                seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
                out = b"v=0 answer"
                self.send_response(201); self.send_header("Content-Type", "application/sdp")
                self.send_header("Location", "/x/whip/1"); self.send_header("Content-Length", str(len(out))); self.end_headers()
                self.wfile.write(out)
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Up)
        import threading; threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.addCleanup(self.up.shutdown)
        self.app.whip_base = self.app.mtx_api = f"http://127.0.0.1:{self.up.server_address[1]}"
        cert, key = ensure_cert(self.dir, ["127.0.0.1"])
        self.srv = serve_tls(self.app, 0, cert, key, host="127.0.0.1")
        self.addCleanup(self.srv.shutdown)
        self.base = f"https://127.0.0.1:{self.srv.server_address[1]}"
        self.ctx = ssl.create_default_context(); self.ctx.check_hostname = False; self.ctx.verify_mode = ssl.CERT_NONE

    def call(self, path, data=None, ctype="application/json", headers=None):
        req = urllib.request.Request(self.base + path, data=data, headers={"Content-Type": ctype, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=5, context=self.ctx) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_the_film_page_is_served_over_https(self):
        code, body = self.call("/film")
        self.assertEqual(200, code); self.assertIn(b"Feature me", body)
        self.assertIn(b"film", body.lower()); self.assertNotIn(b"lan join", body)

    def test_the_share_page_is_served_over_https(self):
        code, body = self.call("/share")
        self.assertEqual(200, code); self.assertIn(b"getDisplayMedia", body)

    def test_a_screen_share_polls_over_https(self):
        code, body = self.call("/api/phone/poll?wait=0", json.dumps({"id": "guest-s1abc", "guest": True, "screen": True, "model": "Ana"}).encode())
        self.assertEqual(200, code); self.assertTrue(json.loads(body)["screen"])

    def test_the_old_join_link_goes_to_film(self):
        import http.client
        port = int(self.base.rsplit(":", 1)[1].split("/")[0])
        c = http.client.HTTPSConnection("127.0.0.1", port, timeout=5, context=self.ctx)
        c.request("GET", "/join"); r = c.getresponse(); r.read()
        self.assertEqual((302, "/film"), (r.status, r.getheader("Location")))

    def test_a_guest_polls_over_https_like_a_phone(self):
        code, body = self.call("/api/phone/poll?wait=0", json.dumps({"id": "guest-ab12", "guest": True, "model": "Ana"}).encode())
        self.assertEqual(200, code); self.assertTrue(json.loads(body)["guest"])

    def test_whip_is_passed_on_to_mediamtx_for_a_guest_in_the_show(self):
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        code, body = self.call("/join/whip?id=guest-ab12", b"v=0 offer", "application/sdp")
        self.assertEqual((201, b"v=0 answer"), (code, body))
        self.assertEqual(("/guest-ab12/whip", "application/sdp", b"v=0 offer"), (self.seen["path"], self.seen["ctype"], self.seen["body"]))

    def test_a_new_tab_takes_over_the_guests_publish_by_kicking_the_old_session(self):
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        self.assertEqual(201, self.call("/join/whip?id=guest-ab12", b"v=0 offer", "application/sdp")[0])
        posts = [a for a in self.seen["api"] if a[0] == "POST"]
        self.assertEqual([("POST", "/v3/webrtcsessions/kick/sess-1")], posts)         # only this guest's publisher
        self.assertEqual("/guest-ab12/whip", self.seen["path"])                       # then the new offer goes through

    def test_whip_still_goes_through_when_the_control_api_is_not_there(self):
        self.app.mtx_api = "http://127.0.0.1:9"                                       # nothing listens
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        self.assertEqual(201, self.call("/join/whip?id=guest-ab12", b"v=0 offer", "application/sdp")[0])

    # --- 0.20 hardening: the guests' https door opens onto the guest pages only ------------------------------------------------
    def test_the_guest_door_has_no_control_room_behind_it(self):
        self.app.report({"id": "a", "model": "Pixel 7a", "battery_pct": 50}, "127.0.0.1")
        for path in ("/", "/state", "/source/logos/x.jpg", "/snapshot/a.jpg", "/api/band", "/api/shows", "/index.html", "/nope"):
            self.assertEqual((path, 404), (path, self.call(path)[0]))
        for path in ("/api/purge", "/api/pick", "/api/cmd", "/api/band", "/api/show", "/api/zoom", "/api/release", "/api/keep", "/api/pin/set", "/api/pin/login", "/api/collect", "/api/delete", "/api/mac", "/api/files", "/api/needs/snooze", "/api/send/start", "/api/send/cancel",
                     "/api/drive/approve", "/api/drive/ignore", "/api/drive/preview", "/api/drive/format"):
            self.assertEqual((path, 404), (path, self.call(path, b"{}")[0]))
        self.assertEqual(200, self.call("/film")[0]); self.assertEqual(200, self.call("/watch")[0])
        self.assertEqual(200, self.call("/api/addresses")[0]); self.assertEqual(200, self.call("/health")[0])
        self.assertEqual(200, self.call("/video")[0])                                           # the QR's chooser page is a guest page too

    def test_the_share_qr_maker_and_the_error_reporter_are_served_on_the_guest_door(self):
        for path in ("/vendor/qrcode.js", "/vendor/clientlog.js"):
            self.assertEqual((path, 200), (path, self.call(path)[0]))                         # /video on https or the internet draws its Share QR with it
        self.open_public()
        for path in ("/vendor/qrcode.js", "/vendor/clientlog.js"):
            self.assertEqual((path, 200), (path, self.tunnel(path)[0]))

    def test_a_guest_page_error_is_logged_from_the_guest_door(self):
        self.assertEqual(200, self.call("/api/client_log", json.dumps({"page": "film", "msg": "boom"}).encode())[0])
        self.open_public()
        self.assertEqual(200, self.tunnel("/api/client_log", json.dumps({"page": "video", "msg": "boom"}).encode())[0])
        lines = [json.loads(l) for l in open(self.app.log_path)]
        self.assertEqual(["boom", "boom"], [l["msg"] for l in lines if l["ev"] == "client"])

    def test_the_guest_door_carries_exactly_the_upload_routes_and_no_more(self):
        self.assertEqual(200, self.call("/film/send")[0])
        self.assertEqual(404, self.call("/film/upload/chunk_all", b"x")[0])
        code, body = self.call("/film/upload/start", json.dumps({"name": "a.mp4", "size": 10}).encode())
        self.assertEqual(503, code); self.assertIn(b"drive", body)                              # reachable, and honest about being off
        self.assertEqual(404, self.call("/api/purge", b"{}")[0])

    def test_the_guest_door_never_hands_out_the_show_code(self):
        self.app.s["film_code"] = "ilovetone"
        self.app.join_urls = ["https://192.168.8.161/film"]
        code, body = self.call("/api/addresses")
        self.assertEqual(200, code)
        self.assertNotIn(b"ilovetone", body); self.assertNotIn(b"code=", body)             # the code is typed in by a friend, not served to strangers
        self.assertEqual(404, self.call("/go")[0])

    # --- behind a tunnel every guest arrives from the tunnel's own address: the real one comes in a header, believed only from it
    def test_guests_behind_a_tunnel_are_limited_one_by_one(self):
        self.app.whip_per_min = 2
        self.open_public()
        self.app.report({"id": "guest-ab12", "guest": True, "remote": True}, "127.0.0.1")
        def whip(ip): return self.call("/join/whip?id=guest-ab12&code=ilovetone", b"v=0", "application/sdp", {"CF-Connecting-IP": ip})[0]
        self.assertEqual([201, 201, 429], [whip("203.0.113.5"), whip("203.0.113.5"), whip("203.0.113.5")])
        self.assertEqual(201, whip("203.0.113.9"))                                          # a different guest still gets in

    def test_only_an_admitted_internet_guest_gets_relay_credentials_and_never_the_key(self):
        class T:
            def mint(self, ttl): return {"iceServers": [{"urls": ["turn:t:3478"], "username": "u1", "credential": "c1"}]}
            def revoke(self, u): return True
        self.app.turn = T(); self.app.turn_sync = True
        self.open_public()
        ice = lambda gid, ip="203.0.113.7", code="ilovetone": self.tunnel(f"/api/ice?id={gid}&code={code}", b"{}", ip=ip)
        self.assertEqual(403, ice("guest-aa11")[0])                                         # not in the show yet
        self.app.report({"id": "guest-aa11", "guest": True, "remote": True}, "127.0.0.1")
        self.app.note_client("guest-aa11", "203.0.113.7")
        self.assertEqual(403, ice("guest-aa11", code="wrong")[0])
        self.assertEqual(403, ice("guest-aa11", ip="203.0.113.99")[0])                      # a stranger who knows the id and the code
        code, body = ice("guest-aa11")
        self.assertEqual(200, code); self.assertEqual("u1", json.loads(body)["iceServers"][0]["username"])
        self.assertNotIn(b"Bearer", body)
        wifi = self.call("/api/ice?id=guest-aa11&code=ilovetone", b"{}")                    # not through the tunnel: nothing to give
        self.assertEqual(403, wifi[0])
        self.app.set_public(False)
        self.assertEqual(503, ice("guest-aa11")[0])

    def test_rehearsal_door_off_mid_show_and_the_cap_both_cut_internet_guests_but_not_the_wifi(self):
        class T:
            n = 0; revoked = []
            def mint(self, ttl): T.n += 1; return {"iceServers": [{"urls": ["turn:t:1"], "username": f"u{T.n}", "credential": "c"}]}
            def revoke(self, u): T.revoked.append(u); return True
        self.app.turn = T(); self.app.turn_sync = True
        self.open_public()
        poll = lambda gid, ip: self.tunnel("/api/phone/poll?wait=0", json.dumps({"id": gid, "guest": True, "code": "ilovetone"}).encode(), ip=ip)
        ice = lambda gid, ip: self.tunnel(f"/api/ice?id={gid}&code=ilovetone", b"{}", ip=ip)
        self.assertEqual(200, poll("guest-aa11", "203.0.113.1")[0]); self.assertEqual(200, ice("guest-aa11", "203.0.113.1")[0])
        wifi = lambda: self.call("/api/phone/poll?wait=0", json.dumps({"id": "guest-wf22", "guest": True, "code": "ilovetone"}).encode())
        self.assertEqual(200, wifi()[0])
        # the door goes off mid-show
        self.app.set_internet("off")
        self.assertEqual(["u1"], T.revoked)
        self.assertEqual(503, poll("guest-aa11", "203.0.113.1")[0]); self.assertEqual(503, ice("guest-aa11", "203.0.113.1")[0])
        self.assertEqual(200, wifi()[0])                                                    # the Wi-Fi guest never noticed
        # open again, a guest in, then the month's allowance runs out
        self.open_public()
        self.assertEqual(200, poll("guest-bb33", "203.0.113.2")[0]); self.assertEqual(200, ice("guest-bb33", "203.0.113.2")[0])
        self.app._turn_account(); self.app.s["turn_gb"] = 799.999; self.app._turn_t = self.app.now() - 4.0; self.app._turn_account()
        self.assertEqual(503, ice("guest-bb33", "203.0.113.2")[0]); self.assertEqual(["u1", "u2"], T.revoked)
        self.assertEqual(200, wifi()[0])
        with self.assertRaises(ValueError):
            self.app.set_internet("code")

    def test_a_wifi_guest_is_told_there_is_no_relay(self):
        self.app.report({"id": "guest-bb22", "guest": True}, "127.0.0.1"); self.app.note_client("guest-bb22", "127.0.0.1")
        code, body = self.call("/api/ice?id=guest-bb22", b"{}")
        self.assertEqual((200, {"iceServers": []}), (code, json.loads(body)))

    def test_the_forwarded_address_is_ignored_unless_the_tunnel_sent_it(self):
        self.app.whip_per_min = 2
        self.app.trusted_proxies = ()                                                       # nobody is a trusted tunnel
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        codes = [self.call("/join/whip?id=guest-ab12", b"v=0", "application/sdp", {"CF-Connecting-IP": f"203.0.113.{i}"})[0] for i in range(4)]
        self.assertEqual([201, 201], codes[:2]); self.assertIn(429, codes[2:])              # a header can't dodge the limit

    def test_a_guest_cannot_claim_to_be_on_the_wifi_to_dodge_the_internet_cap(self):
        self.app.guest_max_remote = 1
        self.open_public()
        post = lambda gid, ip: self.call("/api/phone/report", json.dumps({"id": gid, "guest": True, "remote": False, "code": "ilovetone"}).encode(), headers={"CF-Connecting-IP": ip})
        self.assertTrue(json.loads(post("guest-aa11", "203.0.113.1")[1])["ok"])
        self.assertTrue(json.loads(post("guest-bb22", "203.0.113.2")[1]).get("full"))      # said "remote: false", but came through the tunnel

    def test_a_guest_straight_on_the_wifi_is_not_counted_as_internet(self):
        self.app.guest_max_remote = 0
        r = json.loads(self.call("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True, "remote": True}).encode())[1])
        self.assertTrue(r["ok"])                                                           # claimed remote, but no tunnel header: it is on the Wi-Fi

    def open_public(self, code="ilovetone"):
        self.app.set_film_code(True, code); self.app.set_public(True)

    def tunnel(self, path, data=None, ctype="application/json", ip="203.0.113.7"):
        return self.call(path, data, ctype, {"CF-Connecting-IP": ip})

    # --- Stage 0: the public door is a switch, needs a code, and carries the guest pages only
    def test_with_the_public_door_off_every_tunnel_request_is_refused_and_the_wifi_is_not(self):
        for path in ("/film", "/video", "/api/addresses", "/health", "/watch"):
            self.assertEqual((path, 503), (path, self.tunnel(path)[0]))
        self.assertEqual(503, self.tunnel("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True}).encode())[0])
        self.assertEqual(503, self.tunnel("/join/whip?id=guest-aa11", b"v=0", "application/sdp")[0])
        for path in ("/film", "/video", "/api/addresses", "/watch"):
            self.assertEqual((path, 200), (path, self.call(path)[0]))                     # straight on the Wi-Fi: unaffected

    def test_the_public_door_open_but_no_code_set_lets_nobody_in(self):
        self.app.s["public_open"] = True; self.app.s["film_code"] = ""
        r = self.tunnel("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True}).encode())
        self.assertEqual(403, r[0])
        self.assertEqual(403, self.tunnel("/join/whip?id=guest-aa11", b"v=0", "application/sdp")[0])
        self.assertEqual(200, self.call("/api/phone/report", json.dumps({"id": "guest-bb22", "guest": True}).encode())[0])   # the Wi-Fi still can

    def test_through_the_tunnel_the_right_code_gets_a_guest_in_and_a_wrong_one_does_not(self):
        self.open_public()
        ok = self.tunnel("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True, "code": "ilovetone"}).encode())
        self.assertEqual(200, ok[0]); self.assertTrue(json.loads(ok[1])["ok"])
        self.assertEqual(403, self.tunnel("/api/phone/report", json.dumps({"id": "guest-bb22", "guest": True, "code": "nope"}).encode())[0])

    def test_watching_through_the_tunnel_follows_the_watch_switch(self):
        self.open_public()
        paths = ("/watch", "/watch.html", "/vendor/program.js", "/vendor/hls.min.js", "/program/index.m3u8")
        for path in paths:                                                              # off (the default)
            self.assertEqual((path, 403), (path, self.tunnel(path)[0]))
        self.assertEqual(200, self.call("/watch")[0]); self.assertEqual(200, self.call("/vendor/program.js")[0])   # the Wi-Fi always can
        self.app.set_watch_access("open")
        for path in paths[:4]:
            self.assertEqual((path, 200), (path, self.tunnel(path)[0]))
        self.assertNotEqual(403, self.tunnel("/program/index.m3u8")[0])

    def test_watching_with_the_code_needs_it_once_then_a_cookie_carries_it(self):
        self.open_public(); self.app.set_watch_access("code")
        self.assertEqual(403, self.tunnel("/watch")[0])
        self.assertEqual(403, self.tunnel("/watch?code=nope")[0])
        req = urllib.request.Request(self.base + "/watch?code=ilovetone", headers={"CF-Connecting-IP": "203.0.113.7"})
        with urllib.request.urlopen(req, timeout=5, context=self.ctx) as r:
            self.assertEqual(200, r.status); cookie = r.headers.get("Set-Cookie", "")
        self.assertIn("vs_watch=", cookie); self.assertIn("HttpOnly", cookie); self.assertIn("Secure", cookie)
        jar = cookie.split(";")[0]
        self.assertNotEqual(403, self.call("/program/index.m3u8", None, "application/json", {"CF-Connecting-IP": "203.0.113.7", "Cookie": jar})[0])
        self.assertEqual(403, self.call("/program/index.m3u8", None, "application/json", {"CF-Connecting-IP": "203.0.113.7", "Cookie": "vs_watch=forged"})[0])

    def test_the_menu_page_asks_what_is_open(self):
        self.open_public(); self.app.set_watch_access("open"); self.app.set_film_access(False)
        self.assertEqual({"watch": "open", "film": "off"}, json.loads(self.tunnel("/api/access")[1]))
        self.assertEqual({"watch": "open", "film": "off"}, json.loads(self.call("/api/access")[1]))

    def test_a_watcher_says_hello_from_the_wifi_or_the_internet(self):
        self.open_public(); self.app.set_watch_access("open")
        self.assertEqual(200, self.call("/api/watch/hello", json.dumps({"id": "w-aaaa1111", "name": "Ana"}).encode())[0])
        self.assertEqual(200, self.tunnel("/api/watch/hello", json.dumps({"id": "w-bbbb2222", "name": "Bo"}).encode())[0])
        self.assertEqual({("Ana", False), ("Bo", True)}, {(x["name"], x["remote"]) for x in self.app.state()["watchers"]["list"]})
        self.app.set_watch_access("off")
        self.assertEqual(403, self.tunnel("/api/watch/hello", json.dumps({"id": "w-cccc3333", "name": "Cy"}).encode())[0])

    def test_addresses_through_the_tunnel_are_relative_and_say_nothing_about_the_lan(self):
        self.open_public(); self.app.join_urls = ["https://192.168.8.161/film"]
        code, body = self.tunnel("/api/addresses")
        self.assertEqual(200, code)
        r = json.loads(body); text = body.decode()
        self.assertNotIn("192.168", text); self.assertNotIn(".lan", text); self.assertNotIn("ilovetone", text)
        self.assertNotIn("filming", r); self.assertEqual(["/film"], r["join"]); self.assertEqual(["/video"], r["video"])

    def test_a_video_sent_through_the_tunnel_is_small_and_one_on_the_wifi_is_not(self):
        calls = []
        class Up:
            def start(self, ip, name, size, max_file=None, per_ip=None): calls.append((max_file, per_ip)); return 201, {"token": "t"}
        self.app.uploads = Up(); self.open_public()
        body = lambda: json.dumps({"name": "a.mp4", "size": 10, "code": "ilovetone"}).encode()
        self.assertEqual(201, self.tunnel("/film/upload/start", body())[0]); self.assertEqual(201, self.call("/film/upload/start", body())[0])
        self.assertEqual([(500 * 10 ** 6, 1500 * 10 ** 6), (None, None)], calls)

    def test_a_stranger_guessing_through_the_tunnel_locks_the_tunnel_but_not_the_wifi_or_guests_already_in(self):
        self.open_public()
        self.assertTrue(json.loads(self.tunnel("/api/phone/report", json.dumps({"id": "guest-in11", "guest": True, "code": "ilovetone"}).encode())[1])["ok"])
        for i in range(30):
            self.tunnel("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True, "code": f"g{i}"}).encode(), ip=f"203.0.113.{i}")
        wifi = self.call("/api/phone/report", json.dumps({"id": "guest-cc33", "guest": True, "code": "ilovetone"}).encode())
        self.assertEqual(200, wifi[0])                                                      # the Wi-Fi still works
        again = self.tunnel("/api/phone/poll?wait=0", json.dumps({"id": "guest-in11", "guest": True, "code": "ilovetone"}).encode())
        self.assertEqual(200, again[0])                                                     # a guest already in keeps going
        stranger = self.tunnel("/api/phone/report", json.dumps({"id": "guest-dd44", "guest": True, "code": "ilovetone"}).encode(), ip="203.0.113.99")
        self.assertEqual(403, stranger[0])                                                  # a new one from the internet waits

    # Every route the guests' door serves must be classified here. Adding a route to TLS_GET/TLS_POST without saying who may call it fails this.
    PAGES = {"/video", "/video.html", "/film", "/film.html", "/share", "/share.html", "/join", "/join.html", "/film/send", "/film/send.html", "/vendor/filmcam.js",
             "/apple-touch-icon.png", "/api/addresses", "/health", "/api/access",
             "/vendor/qrcode.js", "/vendor/clientlog.js"}                                  # no code needed to load (they are pages and harmless data)
    WATCHING = {"/watch", "/watch.html", "/vendor/program.js", "/vendor/hls.min.js"}      # through the tunnel only as the Watching switch says
    WATCH_POST = {"/api/watch/hello"}
    LOG_POST = {"/api/client_log"}                                                        # anyone with a page open: rate-limited, only written to the log                                                     # the same: refused through the tunnel while Watching is off
    NEEDS_CODE_GET = {"/film/upload/status"}
    NEEDS_CODE_POST = {"/api/phone/report", "/api/phone/poll", "/api/phone/snapshot", "/join/whip", "/join/leave", "/api/ice",
                       "/film/upload/start", "/film/upload/chunk"}

    def test_every_guest_door_route_is_classified(self):
        from vsapp.server import TLS_GET, TLS_POST
        self.assertEqual(set(), set(TLS_GET) - self.PAGES - self.WATCHING - self.NEEDS_CODE_GET, "unclassified GET route")
        self.assertEqual(set(), set(TLS_POST) - self.NEEDS_CODE_POST - self.WATCH_POST - self.LOG_POST, "unclassified POST route")

    def test_nothing_that_needs_the_code_works_through_the_tunnel_without_it(self):
        self.open_public()
        guest = {"id": "guest-aa11", "guest": True}
        cases = [("/api/phone/report", guest), ("/api/phone/poll?wait=0", guest), ("/film/upload/start", {"name": "a.mp4", "size": 10}),
                 ("/join/whip?id=guest-aa11", b"v=0"), ("/join/leave?id=guest-aa11", b"{}"), ("/api/ice?id=guest-aa11", b"{}"), ("/api/phone/snapshot?id=guest-aa11", b"\xff\xd8x")]
        for path, body in cases:
            for extra in ("", "&code=wrong" if "?" in path else "?code=wrong"):
                data = body if isinstance(body, bytes) else json.dumps({**body, **({"code": "wrong"} if extra else {})}).encode()
                ctype = "application/sdp" if "whip" in path else ("image/jpeg" if "snapshot" in path else "application/json")
                code = self.tunnel(path + (extra if isinstance(body, bytes) else ""), data, ctype)[0]
                self.assertEqual((path, extra, 403), (path, extra, code))
        for path in self.NEEDS_CODE_GET:
            self.assertEqual((path, 403), (path, self.tunnel(path + "?token=x")[0]))
        try:
            code = self.tunnel("/film/upload/chunk?token=x&offset=0&code=wrong", b"data", "application/octet-stream")[0]
        except OSError:
            code = 403                                       # hung up on the unread body: refused
        self.assertEqual(403, code)

    def test_a_tunnel_request_with_a_bad_or_missing_address_header_is_still_a_tunnel_request(self):
        # cloudflared is the only thing on this machine that talks to :443: a Cloudflare header, whatever its value, means "through the tunnel"
        for h in ({"CF-Connecting-IP": "not an ip"}, {"CF-Connecting-IP": "127.0.0.1"}, {"CF-Ray": "abc-LAX"}, {"CF-Connecting-IP": ""}):
            code = self.call("/api/phone/report", json.dumps({"id": "guest-aa11", "guest": True}).encode(), headers=h)[0]
            self.assertEqual((str(h), 503), (str(h), code))                           # public door off: closed, not waved through as the Wi-Fi

    def test_a_bad_header_is_rate_limited_by_the_peer_not_trusted(self):
        self.open_public(); self.app.whip_per_min = 1
        self.app.report({"id": "guest-ab12", "guest": True, "remote": True}, "127.0.0.1")
        codes = [self.call("/join/whip?id=guest-ab12&code=ilovetone", b"v=0", "application/sdp", {"CF-Connecting-IP": f"not an ip {i}"})[0] for i in range(3)]
        self.assertIn(429, codes)

    def test_the_wifi_host_name_trick_cannot_reach_the_watch_page_through_the_tunnel(self):
        self.open_public()
        self.assertEqual(403, self.call("/", None, "application/json", {"CF-Connecting-IP": "203.0.113.7", "Host": "watch.lan"})[0])

    def test_a_chunked_body_is_refused_on_the_guest_door(self):
        import http.client
        conn = http.client.HTTPSConnection("127.0.0.1", self.srv.server_address[1], context=self.ctx, timeout=5)
        conn.putrequest("POST", "/api/phone/report"); conn.putheader("Transfer-Encoding", "chunked"); conn.putheader("Content-Type", "application/json")
        conn.endheaders(); conn.send(b"2\r\n{}\r\n0\r\n\r\n")
        r = conn.getresponse()
        self.assertEqual(400, r.status); self.assertEqual("close", (r.getheader("Connection") or "").lower())

    def test_a_guest_cannot_pose_as_a_real_phone_through_the_guest_door(self):
        for path in ("/api/phone/report", "/api/phone/poll?wait=0"):
            code, _ = self.call(path, json.dumps({"id": "pixel-8a-3f9c", "model": "Pixel 8a"}).encode())
            self.assertEqual((path, 403), (path, code))
            code, _ = self.call(path, json.dumps({"id": "pixel-8a-3f9c", "guest": True}).encode())
            self.assertEqual((path, 403), (path, code))
        self.assertEqual(403, self.call("/api/phone/snapshot?id=pixel-8a-3f9c", b"\xff\xd8x", "image/jpeg")[0])
        self.assertNotIn("pixel-8a-3f9c", [a["id"] for a in self.app.state()["angles"]])

    def test_too_many_offers_from_one_address_are_slowed_down(self):
        self.app.whip_per_min = 3
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        codes = [self.call("/join/whip?id=guest-ab12", b"v=0", "application/sdp")[0] for _ in range(6)]
        self.assertEqual([201, 201, 201], codes[:3]); self.assertIn(429, codes[3:])

    def test_guest_names_are_short_and_cannot_carry_markup(self):
        self.call("/api/phone/poll?wait=0", json.dumps({"id": "guest-ab12", "guest": True,
                  "model": "<img src=x onerror=alert(1)>" + "A" * 80}).encode())
        name = [a["name"] for a in self.app.state()["angles"] if a["id"] == "guest-ab12"][0]
        self.assertLessEqual(len(name), 24)
        for ch in "<>&\"'":
            self.assertNotIn(ch, name)

    def test_pages_carry_basic_security_headers(self):
        import urllib.request
        for path in ("/film", "/watch", "/health"):
            with urllib.request.urlopen(urllib.request.Request(self.base + path), timeout=5, context=self.ctx) as r:
                self.assertEqual("nosniff", r.headers["X-Content-Type-Options"]); self.assertEqual("no-referrer", r.headers["Referrer-Policy"])
                if path != "/health":
                    csp = r.headers["Content-Security-Policy"]
                    self.assertIn("default-src 'self'", csp); self.assertIn("frame-ancestors 'self'", csp)

    def test_with_a_film_code_the_guest_door_wants_it_everywhere(self):
        self.app.set_film_code(True); c = self.app.state()["film_code"]
        guest = lambda **k: json.dumps(dict({"id": "guest-ab12", "guest": True, "model": "Ana"}, **k)).encode()
        self.assertEqual(403, self.call("/api/phone/poll?wait=0", guest())[0])
        self.assertEqual(403, self.call("/api/phone/poll?wait=0", guest(code="wrong0"))[0])
        self.assertEqual(200, self.call("/api/phone/poll?wait=0", guest(code=c))[0])
        self.assertEqual(403, self.call("/join/whip?id=guest-ab12", b"v=0", "application/sdp")[0])
        self.assertEqual(403, self.call("/join/whip?id=guest-ab12&code=wrong0", b"v=0", "application/sdp")[0])
        self.assertEqual(201, self.call(f"/join/whip?id=guest-ab12&code={c}", b"v=0", "application/sdp")[0])
        self.assertEqual(403, self.call("/api/phone/snapshot?id=guest-ab12", b"\xff\xd8x", "image/jpeg")[0])
        self.assertEqual(200, self.call(f"/api/phone/snapshot?id=guest-ab12&code={c}", b"\xff\xd8x", "image/jpeg")[0])
        self.assertEqual(403, self.call("/join/leave?id=guest-ab12", b"")[0])          # a stranger cannot remove a guest
        self.assertEqual(200, self.call(f"/join/leave?id=guest-ab12&code={c}", b"")[0])
        self.assertEqual(200, self.call("/film")[0])                                    # the page itself still loads: it explains

    def test_a_guest_leaving_the_page_is_forgotten_over_https(self):
        self.app.report({"id": "guest-ab12", "guest": True}, "127.0.0.1")
        self.assertEqual(200, self.call("/join/leave?id=guest-ab12", b"")[0])
        self.assertNotIn("guest-ab12", [a["id"] for a in self.app.state()["angles"]])
        self.assertEqual(400, self.call("/join/leave?id=pixel-8a-3f9c", b"")[0])      # only guest ids

    def test_whip_refuses_unknown_guests_and_odd_ids(self):
        self.assertEqual(403, self.call("/join/whip?id=guest-nobody", b"v=0", "application/sdp")[0])
        self.assertEqual(400, self.call("/join/whip?id=program", b"v=0", "application/sdp")[0])
        self.assertEqual({}, self.seen)

    def test_join_on_plain_http_sends_you_to_https(self):
        srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(srv.shutdown)
        self.app.tls_port = 9443
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("GET", "/join", headers={"Host": "192.168.68.52:9200"})
        r = c.getresponse()
        self.assertEqual((302, "https://192.168.68.52:9443/film"), (r.status, r.getheader("Location")))

    def test_share_on_plain_http_sends_you_to_https(self):
        srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(srv.shutdown)
        self.app.tls_port = 9443
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("GET", "/share", headers={"Host": "192.168.68.52:9200"})
        r = c.getresponse()
        self.assertEqual((302, "https://192.168.68.52:9443/share"), (r.status, r.getheader("Location")))
