"""2026-12-13: tagged people. A tap on an angle's picture says which of THAT angle's own instruments a person plays (design: DESIGN_follow_spot.md)."""
import json
import os
import tempfile
import time
import unittest

from vsapp import showfile
from vsapp.app import App
from vsapp.registry import Registry
from vsapp.tests.test_app import FakeAudio, FakeEngine, rep


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.eng = FakeEngine(); self.audio = FakeAudio()
        self.path = os.path.join(self.dir, "settings.json")
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), self.audio, assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app.set_angle("a", {"audio_channels": [6, 7]})           # 0-based mixer inputs 6 and 7: channels 7 and 8 on the shared list
        self.app.set_angle("b", {"audio_channels": [0]})

    def people(self, aid="a"):
        return next(x for x in self.app.state()["angles"] if x["id"] == aid)["people"]

    def test_a_tap_on_a_picture_tags_a_person_with_one_of_that_angles_own_instruments(self):
        r = self.app.tag_person("a", 0.4, 0.6, 6)
        self.assertEqual([{"id": "p1", "instrument": self.app.audio_map()["names"].get("7") or "Ch 7", "channel": 6, "x": 0.4, "y": 0.6}], r["people"])
        self.assertEqual(r["people"], self.people())
        self.assertEqual([], self.people("b"))

    def test_an_instrument_that_is_not_this_angles_own_is_refused(self):
        for ch in (0, 5, 99, -1, True, "6", None, 6.0):
            with self.assertRaises(ValueError, msg=repr(ch)):
                self.app.tag_person("a", 0.4, 0.6, ch)
        self.assertEqual([], self.people())

    def test_tagging_an_instrument_again_moves_its_tag_and_there_is_one_per_instrument(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        r = self.app.tag_person("a", 0.7, 0.5, 6)
        self.assertEqual([("p1", 0.7, 0.5)], [(p["id"], p["x"], p["y"]) for p in r["people"]])
        self.app.tag_person("a", 0.2, 0.5, 7)
        self.assertEqual(["p1", "p2"], [p["id"] for p in self.people()])

    def test_a_tag_can_be_moved_to_another_instrument_by_its_id_and_a_taken_instrument_wins(self):
        self.app.tag_person("a", 0.4, 0.6, 6); self.app.tag_person("a", 0.2, 0.5, 7)
        self.app.tag_person("a", 0.3, 0.3, 7, pid="p1")             # p1 now plays what p2 plays: p2's tag is the one that moves, p1 goes
        self.assertEqual([(7, 0.3, 0.3)], [(p["channel"], p["x"], p["y"]) for p in self.people()])

    def test_bad_positions_are_refused(self):
        for x, y in ((-0.1, 0.5), (1.1, 0.5), (0.5, 2), (True, 0.5), ("0.5", 0.5), (None, 0.5), (float("nan"), 0.5)):
            with self.assertRaises(ValueError, msg=repr((x, y))):
                self.app.tag_person("a", x, y, 6)
        with self.assertRaises(ValueError):
            self.app.tag_person("nobody", 0.5, 0.5, 6)

    def test_removing_a_tag_and_a_limit_on_how_many(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        self.assertEqual([], self.app.untag_person("a", "p1")["people"])
        self.assertEqual([], self.app.untag_person("a", "p9")["people"])           # nothing to remove: not an error
        self.app.set_angle("a", {"audio_channels": list(range(10))})
        for c in range(self.app.PEOPLE_MAX):
            self.app.tag_person("a", 0.1, 0.1, c)
        with self.assertRaises(ValueError):
            self.app.tag_person("a", 0.1, 0.1, 8)

    def test_untying_an_instrument_from_the_camera_removes_its_tag(self):
        self.app.tag_person("a", 0.4, 0.6, 6); self.app.tag_person("a", 0.2, 0.5, 7)
        self.app.set_angle("a", {"audio_channels": [7]})
        self.assertEqual([7], [p["channel"] for p in self.people()])

    def test_the_tag_follows_the_channels_current_name(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        m = self.app.audio_map(); m["names"]["7"] = "Tenor Sax"
        self.app.audio_map = lambda: m
        self.assertEqual("Tenor Sax", self.people()[0]["instrument"])

    def test_tags_survive_a_restart(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        again = App(self.path, self.eng, Registry(now=lambda: self.t[0]), self.audio, assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertEqual([(6, 0.4, 0.6)], [(p["channel"], p["x"], p["y"]) for p in again.s["angles"]["a"]["people"]])

    def test_a_set_keeps_who_was_tagged_and_show_json_names_them_per_camera(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        d = tempfile.mkdtemp()
        data = showfile.with_people(showfile.build("20261213-200000", d, "The Band", "The Club", "Shows", "s", {"a": "Front"}, {}, 1.0, 2.0),
                                    self.app._people_all())
        self.assertEqual(["Ch 7" if not self.app.audio_map()["names"].get("7") else self.app.audio_map()["names"]["7"]],
                         [p["instrument"] for p in data["people"]["a"]])
        json.dumps(data)

    def test_a_show_keeps_who_was_tagged_when_it_started_and_when_it_stopped(self):
        self.app.tag_person("a", 0.4, 0.6, 6)
        self.app.start_show(); self.t[0] += 5
        sid = next(iter(self.app.s["sets"]))
        self.assertEqual([6], [p["channel"] for p in self.app.s["sets"][sid]["people"]["a"]])
        self.app.tag_person("a", 0.8, 0.6, 6); self.t[0] += 5
        self.app.stop_show()
        self.assertEqual([0.8], [p["x"] for p in self.app.s["sets"][sid]["people"]["a"]])

    def test_show_json_has_no_people_key_when_nobody_is_tagged(self):
        d = tempfile.mkdtemp()
        data = showfile.build("20261213-200000", d, "", "", "Shows", "s", {}, {}, 1.0, 2.0)
        self.assertNotIn("people", showfile.with_people(dict(data), None))
        self.assertNotIn("people", showfile.with_people(dict(data), {"a": []}))


class FollowTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.app = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(),
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)
        self.sent = []
        self.app.follow_post = self.sent.append
        self.app.wall = lambda: 5000.0 + self.t[0]
        self.app.report(rep("a"), "1.2.3.4")
        self.app.set_angle("a", {"audio_channels": [6, 7]})
        self.app.tag_person("a", 0.4, 0.6, 6); self.app.tag_person("a", 0.7, 0.6, 7)
        self.sax = self.app.state()["angles"][0]["people"][0]["instrument"]

    def test_a_position_for_a_tagged_person_goes_to_the_lights_as_instrument_x_conf_and_time(self):
        self.assertEqual(1, self.app.track("a", [{"id": "p1", "x": 0.41, "conf": 0.9}]))
        self.assertEqual([{"instrument": self.sax, "x": 0.41, "conf": 0.9, "t": 6000.0}], self.sent)

    def test_the_status_report_can_carry_the_positions_too(self):
        self.app.report(dict(rep("a"), track=[{"id": "p2", "x": 0.2, "conf": 0.5}]), "1.2.3.4")
        self.assertEqual([0.2], [p["x"] for p in self.sent])

    def test_nothing_is_sent_for_untagged_people_bad_numbers_guests_or_unknown_cameras(self):
        self.assertEqual(0, self.app.track("a", [{"id": "p9", "x": 0.4}, {"id": "p1", "x": 1.5}, {"id": "p1", "x": True}, {"id": "p1", "x": "0.4"},
                                                  {"id": "p1", "x": 0.4, "conf": 7}, "p1", None, {"x": 0.4}]))
        self.assertEqual(0, self.app.track("nobody", [{"id": "p1", "x": 0.4}]))
        self.assertEqual(0, self.app.track("a", "p1"))
        self.assertEqual([], self.sent)

    def test_a_flood_is_thinned_to_about_twelve_a_second_per_instrument_and_each_instrument_has_its_own_clock(self):
        for i in range(30):
            self.t[0] += 0.01                                               # 100 a second from one phone
            self.app.track("a", [{"id": "p1", "x": 0.4, "conf": 1}, {"id": "p2", "x": 0.6, "conf": 1}])
        mine = [p for p in self.sent if p["instrument"] == self.sax]
        self.assertTrue(3 <= len(mine) <= 5, len(mine))                    # 0.3 s of input at one per 0.08 s
        self.assertTrue(len(self.sent) > len(mine))                        # the other instrument was not starved by it

    def test_the_reply_names_whom_to_follow_only_when_the_angles_track_switch_is_on(self):
        reply = self.app.report(rep("a"), "1.2.3.4")
        self.assertNotIn("track_init", reply)                               # default OFF: the reply an older app always got
        self.app.set_angle("a", {"track": True})
        reply = self.app.report(rep("a"), "1.2.3.4")
        self.assertEqual([("p1", 0.4, 0.6), ("p2", 0.7, 0.6)], [(p["id"], p["x"], p["y"]) for p in reply["track_init"]])
        self.assertTrue(self.app.state()["angles"][0]["track"])
        self.app.set_angle("a", {"track": False})
        self.assertNotIn("track_init", self.app.report(rep("a"), "1.2.3.4"))

    def test_the_track_switch_is_only_for_a_phone_not_a_guest_a_screen_or_a_usb_camera(self):
        self.app.s["angles"]["a"]["usb"] = True
        self.app.set_angle("a", {"track": True})
        self.assertFalse(self.app.s["angles"]["a"].get("track"))

    def test_the_sender_thread_hands_each_position_to_the_lights_api_and_never_raises_when_they_are_down(self):
        got = []
        app = self.app
        app.follow_post = app._post_follow
        app._lights_call = lambda path, body=None, timeout=4.0: got.append((path, body)) or (200, {})
        app.track("a", [{"id": "p1", "x": 0.3, "conf": 0.8}])
        for _ in range(100):
            if got: break
            time.sleep(0.02)
        self.assertEqual(("/api/follow/position", {"instrument": self.sax, "x": 0.3, "conf": 0.8, "t": 6000.0}), got[0])
        app._lights_call = lambda *a, **k: None                              # lights down: no exception, a log line at most
        app.track("a", [{"id": "p1", "x": 0.5, "conf": 0.8}]); time.sleep(0.2)

    def test_the_simulated_tracker_makes_the_same_positions_the_phone_would(self):
        from vsapp import simtrack
        sent = simtrack.run(lambda b: self.app.track(b["id"], b["track"]), "a", "p1", "sweep", seconds=2, fps=8, sleep=lambda s: self.t.__setitem__(0, self.t[0] + s))
        self.assertEqual(16, len(sent))
        self.assertTrue(all(0 <= p["x"] <= 1 for p in self.sent))
        self.assertGreaterEqual(len(self.sent), 12)
        lost = simtrack.run(lambda b: None, "a", "p1", "lost", seconds=24, fps=2, sleep=lambda s: None)
        self.assertTrue(0 < len(lost) < 48)                                  # it goes quiet for stretches
        jump = {round(x, 1) for _, x in simtrack.positions("jump", 6, 4)}
        self.assertEqual({0.2, 0.8}, jump)


class FollowServerTests(unittest.TestCase):
    def setUp(self):
        from vsapp.server import serve
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.app.report(rep("a"), "1.2.3.4"); self.app.set_angle("a", {"audio_channels": [6]}); self.app.tag_person("a", 0.4, 0.6, 6)
        self.sent = []; self.app.follow_post = self.sent.append
        self.srv = serve(self.app, port=0, host="127.0.0.1")
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.shutdown)

    def post(self, path, body):
        import urllib.request
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())

    def test_the_phones_fast_lane_forwards_positions_and_the_simulator_talks_to_it(self):
        self.assertEqual((200, {"ok": True, "n": 1}), self.post("/api/phone/track", {"id": "a", "track": [{"id": "p1", "x": 0.5, "conf": 1}]}))
        from vsapp import simtrack
        time.sleep(0.12)                                                      # past the per-instrument thinning gap
        simtrack.http_post(self.base)({"id": "a", "track": [{"id": "p1", "x": 0.6, "conf": 1}]})
        time.sleep(0.1)
        self.assertEqual([0.5, 0.6], [p["x"] for p in self.sent])

    def test_people_can_be_tagged_over_http_and_the_tile_photo_has_the_lights_name_too(self):
        import urllib.error, urllib.request
        self.assertEqual(200, self.post("/api/people", {"id": "a", "x": 0.2, "y": 0.3, "channel": 6})[0])
        self.assertEqual(200, self.post("/api/people", {"id": "a", "remove": "p1"})[0])
        self.app.registry.set_snapshot("a", b"\xff\xd8jpeg")
        for path in ("/snapshot/a.jpg", "/api/tile/a.jpg"):
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                self.assertEqual((200, b"\xff\xd8jpeg"), (r.status, r.read()), path)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(self.base + "/api/tile/nobody.jpg", timeout=5)
        self.assertEqual(404, cm.exception.code)


class PeoplePageTests(unittest.TestCase):
    def test_the_angle_sheet_has_a_picture_to_tap_and_posts_to_the_people_api(self):
        page = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")).read()
        for needle in ('id="s_people"', "function paintPeople", '"/api/people"', "data-pc", "data-prm", "/snapshot/"):
            self.assertIn(needle, page)
        server = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server.py")).read()
        self.assertIn('"/api/people"', server)


if __name__ == "__main__":
    unittest.main()
