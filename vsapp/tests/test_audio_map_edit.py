"""Editing the shared channel list from the video app (group 3 step 4, 2026-12-02).

The lights own the sound card, so while they run every edit goes through their POST /audio_map (it applies kick/snare, the
stream pair and a new card at once). When they do not answer, the video app writes the file itself, but cannot pick a card.
The lights here are a small local HTTP server; nothing reaches the real lights or the real ~/.config."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from vsapp import audio_map as am
from vsapp.app import App
from vsapp.registry import Registry
from vsapp.tests.test_app import FakeAudio, FakeEngine


class FakeLights:
    """GET /audio_map, /audio_devices and POST /audio_map, answering as the lights do. `post_reply` overrides the POST answer."""

    def __init__(self, map_status=200):
        self.map = dict(am.defaults(), rev=4)
        self.devices = {"available": True, "listed": True, "preferred": "", "in_use": "", "enabled": True, "problems": [],
                        "cards": [{"name": "mixer Ui24", "channels": 32, "preferred": False, "in_use": True}]}
        self.posts, self.post_reply, self.map_status = [], None, map_status
        lights = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

            def do_GET(self):
                if self.path == "/audio_map":
                    if lights.map_status != 200:
                        return self._send(lights.map_status, {"error": "not found"})
                    return self._send(200, {"available": True, "map": lights.map, "problems": [], "note": ""})
                if self.path == "/audio_devices":
                    return self._send(200, lights.devices)
                self._send(404, {})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                lights.posts.append(body)
                if lights.post_reply:
                    return self._send(*lights.post_reply)
                lights.map = dict(body["map"], rev=body["rev"] + 1)
                self._send(200, {"map": lights.map, "applied": {"beat_live": True}})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/state" % self.srv.server_address[1]

    def close(self):
        self.srv.shutdown(); self.srv.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = FakeAudio()
        self.app = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: 1000.0), self.audio,
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: 1000.0, srt_base=9000)
        self.map_path = os.path.join(self.dir, "steezy", "audio_map.json")

    def use_file(self, **parts):
        m = am.defaults(); m.update(parts)
        am.save(m, self.map_path)
        self.app.audio_map_path = self.map_path
        return am.load(self.map_path)[0]

    def use_lights(self, **kw):
        lights = FakeLights(**kw)
        self.addCleanup(lights.close)
        self.audio.url = lights.url
        return lights


class WithoutTheLights(Base):
    def test_the_view_is_the_file_and_says_the_lights_are_not_there(self):
        self.use_file(names={"11": "Lead"})
        v = self.app.audio_map_view()
        self.assertEqual((v["lights"], v["devices"], v["map"]["names"]["11"], v["problems"]), (False, None, "Lead", []))

    def test_no_file_place_shows_the_usual_list_and_refuses_to_save(self):
        v = self.app.audio_map_view()
        self.assertEqual(v["map"]["roles"], am.defaults()["roles"])
        code, out = self.app.save_audio_map({"map": v["map"], "rev": 0})
        self.assertEqual(code, 400)

    def test_an_edit_is_written_to_the_file(self):
        m = self.use_file()
        m["names"]["11"] = "Lead"; m["groups"]["drums"] = [25, 26]
        code, out = self.app.save_audio_map({"map": m, "rev": m["rev"]})
        self.assertEqual(code, 200, out)
        got = am.load(self.map_path)[0]
        self.assertEqual((got["names"]["11"], got["groups"]["drums"], got["rev"]), ("Lead", [25, 26], m["rev"] + 1))
        self.assertEqual(out["map"]["rev"], got["rev"])
        self.assertEqual(self.app._audio_of(self.app.audio_map())["names"]["11"], "Lead")   # the next Record keeps the edit

    def test_an_edit_on_an_old_rev_is_refused_with_the_list_as_it_is(self):
        m = self.use_file()
        am.save(dict(m, names={"11": "Other"}), self.map_path)
        code, out = self.app.save_audio_map({"map": m, "rev": m["rev"]})
        self.assertEqual((code, out["map"]["names"]), (409, {"11": "Other"}))

    def test_a_broken_edit_is_refused_with_reasons(self):
        m = self.use_file()
        m["roles"]["stream"] = [25, 26]
        code, out = self.app.save_audio_map({"map": m, "rev": m["rev"]})
        self.assertEqual(code, 400)
        self.assertTrue(any("stream" in p for p in out["problems"]), out)

    def test_the_card_cannot_be_picked_without_the_lights(self):
        m = self.use_file()
        m["device"] = "Scarlett 2i2 USB"
        code, out = self.app.save_audio_map({"map": m, "rev": m["rev"]})
        self.assertEqual(code, 400)
        self.assertIn("lights", " ".join(out["problems"]))
        self.assertEqual(am.load(self.map_path)[0]["device"], "")

    def test_the_lights_own_fields_are_kept_from_the_file(self):
        self.use_file()
        m = am.load(self.map_path)[0]
        am.save(am.switch_card(m, "Scarlett 2i2 USB", 2), self.map_path)        # the lights switched card meanwhile
        cur = am.load(self.map_path)[0]
        edit = dict(cur, in_use="", cards={}, channels=0)
        edit["names"] = {"1": "Left"}
        code, out = self.app.save_audio_map({"map": edit, "rev": cur["rev"]})
        got = am.load(self.map_path)[0]
        self.assertEqual(code, 200, out)
        self.assertEqual((got["in_use"], got["channels"], list(got["cards"]), got["names"]),
                         ("Scarlett 2i2 USB", 2, [""], {"1": "Left"}))

    def test_lights_that_do_not_answer_mean_the_file(self):
        self.use_file()
        self.audio.url = "http://127.0.0.1:9/state"                              # nothing listens there
        self.assertFalse(self.app.audio_map_view()["lights"])

    def test_lights_too_old_for_the_list_mean_the_file(self):
        self.use_file(names={"11": "Lead"})
        self.use_lights(map_status=404)
        v = self.app.audio_map_view()
        self.assertEqual((v["lights"], v["map"]["names"]["11"]), (False, "Lead"))

    def test_nonsense_is_refused(self):
        self.use_file()
        for body in (None, [], {"map": 3}, {"rev": 1}):
            self.assertEqual(self.app.save_audio_map(body)[0], 400, body)


class ThroughTheLights(Base):
    def test_the_view_is_the_lights_map_and_cards(self):
        self.use_file()
        lights = self.use_lights()
        lights.map["names"]["11"] = "From lights"
        v = self.app.audio_map_view()
        self.assertEqual((v["lights"], v["map"]["names"]["11"], v["devices"]["cards"][0]["name"]),
                         (True, "From lights", "mixer Ui24"))

    def test_an_edit_goes_to_the_lights_not_the_file(self):
        self.use_file()
        lights = self.use_lights()
        m = dict(lights.map); m["device"] = "Scarlett 2i2 USB"
        code, out = self.app.save_audio_map({"map": m, "rev": 4})
        self.assertEqual(code, 200)
        self.assertEqual(lights.posts, [{"map": m, "rev": 4}])
        self.assertEqual(out["map"]["rev"], 5)
        self.assertEqual(am.load(self.map_path)[0]["rev"], 1)                     # the video app did not write it

    def test_the_lights_refusals_pass_through(self):
        lights = self.use_lights()
        lights.post_reply = (409, {"map": lights.map, "error": "changed by someone else since you opened it"})
        self.assertEqual(self.app.save_audio_map({"map": lights.map, "rev": 1})[0], 409)
        lights.post_reply = (400, {"problems": ["Scarlett is not plugged in"]})
        code, out = self.app.save_audio_map({"map": lights.map, "rev": 4})
        self.assertEqual((code, out), (400, {"problems": ["Scarlett is not plugged in"]}))


class Route(Base):
    def test_get_and_post_api_audio_map(self):
        import urllib.error
        import urllib.request
        from vsapp.server import serve
        m = self.use_file()
        srv = serve(self.app, port=0, host="127.0.0.1")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = "http://127.0.0.1:%d" % srv.server_address[1]

        def call(path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"} if data else {})
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        code, v = call("/api/audio_map")
        self.assertEqual((code, v["lights"], v["map"]["rev"]), (200, False, m["rev"]))
        m["names"]["11"] = "Lead"
        code, out = call("/api/audio_map", {"map": m, "rev": m["rev"]})
        self.assertEqual((code, out["map"]["names"]["11"]), (200, "Lead"))
        code, out = call("/api/audio_map", {"map": m, "rev": m["rev"]})
        self.assertEqual(code, 409)


if __name__ == "__main__":
    unittest.main()
