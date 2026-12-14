"""2026-12-13: tagged people. A tap on an angle's picture says which of THAT angle's own instruments a person plays (design: DESIGN_follow_spot.md)."""
import json
import os
import tempfile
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


class PeoplePageTests(unittest.TestCase):
    def test_the_angle_sheet_has_a_picture_to_tap_and_posts_to_the_people_api(self):
        page = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")).read()
        for needle in ('id="s_people"', "function paintPeople", '"/api/people"', "data-pc", "data-prm", "/snapshot/"):
            self.assertIn(needle, page)
        server = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server.py")).read()
        self.assertIn('"/api/people"', server)


if __name__ == "__main__":
    unittest.main()
