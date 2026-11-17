import json
import os
import tempfile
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
        self.srv = serve(self.app, port=0, host="127.0.0.1")
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.shutdown)

    def call(self, path, body=None, raw=None, method=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def js(self, *a, **k):
        code, body, _ = self.call(*a, **k)
        return code, json.loads(body)

    def test_index_page_is_served(self):
        code, body, h = self.call("/")
        self.assertEqual(code, 200); self.assertIn("text/html", h["Content-Type"]); self.assertIn(b"host.local", body)

    def test_watch_lan_opens_the_watch_page_and_video_lan_the_control_room(self):
        for host, title in (("watch.lan", b"<title>host.local watch</title>"), ("host.local", b"<title>host.local</title>"),
                            ("WATCH.LAN:80", b"<title>host.local watch</title>")):
            req = urllib.request.Request(self.base + "/", headers={"Host": host})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertIn(title, r.read(), host)

    def test_source_tile_photo_and_tap(self):
        d = os.path.join(self.dir, "Band A", "loops"); os.makedirs(d)
        open(os.path.join(d, "backdrop.ts"), "wb").write(b"v"); open(os.path.join(d, "backdrop.jpg"), "wb").write(b"\xff\xd8jpg")
        self.app.reload_assets(); self.app.set_band("Band A")
        code, body, h = self.call("/source/loops/backdrop.jpg")
        self.assertEqual((200, b"\xff\xd8jpg", "image/jpeg"), (code, body, h["Content-Type"]))
        self.assertEqual(404, self.call("/source/../../etc/passwd.jpg")[0])
        code, r = self.js("/api/source", {"id": "loops/backdrop.ts"})
        self.assertEqual(200, code)
        self.assertTrue(r["state"]["sources"][0]["quiet"])
        self.assertEqual(400, self.js("/api/source", {"id": "loops/nope.ts"})[0])

    def test_phone_report_roundtrip_gives_stream_target_and_commands(self):
        self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.js("/api/cmd", {"id": "a", "cmd": "zoom", "value": 2.0})
        code, r = self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.assertEqual(code, 200)
        self.assertEqual(r["stream_to"], "127.0.0.1:9000")
        self.assertEqual(r["commands"], [{"cmd": "zoom", "value": 2.0}])

    def test_zoom_endpoints_crop_the_on_air_phone_and_refuse_without_one(self):
        self.assertEqual(400, self.js("/api/zoom", {"x": 0.5, "y": 0.5})[0])
        self.js("/api/output", {"mode": "hdmi"}); self.js("/api/show", {"on": True})
        for _ in range(2):
            self.js("/api/phone/report", {"id": "a", "model": "Pixel 7a", "battery_pct": 50})
        self.assertEqual(200, self.js("/api/zoom", {"x": 0.3, "y": 0.6})[0])
        _, r = self.js("/api/phone/report", {"id": "a"})
        self.assertIn({"cmd": "crop", "x": 0.3, "y": 0.6, "scale": 2.0, "ramp_s": 4.0}, r["commands"])
        self.assertEqual(200, self.js("/api/zoom/off", {})[0])
        _, r = self.js("/api/phone/report", {"id": "a"})
        self.assertIn({"cmd": "crop", "x": 0.3, "y": 0.6, "scale": 1.0, "ramp_s": 4.0}, r["commands"])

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

    def test_addresses_have_no_join_link_until_guests_can_join(self):
        self.assertEqual([], self.js("/api/addresses")[1]["join"])
        self.app.join_urls = ["https://host.local/join"]
        self.assertEqual(["https://host.local/join"], self.js("/api/addresses")[1]["join"])

    def test_addresses_say_webrtc_when_the_engine_feeds_mediamtx(self):
        self.eng.sinks = {"webrtc": object()}
        self.assertTrue(self.js("/api/addresses")[1]["webrtc"])

    def test_path_traversal_is_not_possible_for_snapshots(self):
        self.assertEqual(self.call("/snapshot/../../etc/passwd.jpg")[0], 404)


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
