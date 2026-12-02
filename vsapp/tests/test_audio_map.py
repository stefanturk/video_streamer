"""vsapp/audio_map.py: the desk's channel labels both apps share (the owner, 2026-12-02, group 3 step 1: read-only).

Three groups (Mixes 1-10, Inputs 11-32, Drums inside Inputs), the channel names, and two roles (stream = what viewers hear, beat = what the
lights follow). A missing or broken file must never stop either app: it falls back to today's values and says what was wrong."""
import json
import os
import tempfile
import unittest

from vsapp import audio_map as am
from vsapp import setnames as sn


class Defaults(unittest.TestCase):
    def test_the_defaults_are_todays_rig(self):
        m = am.defaults()
        self.assertEqual(m["groups"]["mixes"], list(range(1, 11)))
        self.assertEqual(m["groups"]["inputs"], list(range(11, 33)))
        self.assertEqual(m["roles"]["stream"], [7, 8])
        self.assertEqual(m["roles"]["beat"], [9, 10])           # the owner 2026-12-02: the lights follow 9+10 on his Pi (25+26 was stale)
        self.assertEqual(m["device"], "")                       # "" = the desk, found by itself

    def test_the_stream_default_is_the_video_apps_show_mix(self):
        self.assertEqual(tuple(am.stream_channels(am.defaults())), sn.MIX_USB)

    def test_the_inputs_default_is_the_video_apps_multitrack_range(self):
        self.assertEqual(am.defaults()["groups"]["inputs"], list(range(sn.FIRST_INPUT_USB, sn.LAST_INPUT_USB + 1)))

    def test_the_default_names_are_stefans_channel_list(self):
        names = am.defaults()["names"]
        self.assertEqual(names["11"], "Guit1")
        self.assertEqual(names["25"], "Kick")
        self.assertEqual(names["26"], "Snare")
        self.assertEqual(names["32"], "Ipod R")
        self.assertEqual(len(names), 22)

    def test_the_drums_are_the_drum_inputs(self):
        names = am.defaults()["names"]
        self.assertEqual([names[str(c)] for c in am.defaults()["groups"]["drums"]],
                         ["Tom F", "Kick", "Snare", "OH L", "OH R", "Tom L", "Tom R"])

    def test_the_default_map_is_itself_valid(self):
        m, problems = am.validate(am.defaults())
        self.assertEqual(problems, [])
        self.assertEqual(m, am.defaults())

    def test_defaults_are_a_fresh_copy_each_time(self):
        a = am.defaults(); a["roles"]["stream"].append(9); a["names"]["11"] = "x"
        self.assertEqual(am.defaults()["roles"]["stream"], [7, 8])
        self.assertEqual(am.defaults()["names"]["11"], "Guit1")


class Validate(unittest.TestCase):
    def test_a_good_custom_map_is_kept(self):
        d = am.defaults()
        d["groups"]["drums"] = [25, 26]
        d["roles"]["beat"] = [25, 26]
        d["names"]["7"] = "Stream L"
        m, problems = am.validate(d)
        self.assertEqual(problems, [])
        self.assertEqual(m["roles"]["beat"], [25, 26])
        self.assertEqual(m["names"]["7"], "Stream L")

    def test_not_a_map_at_all_gives_the_defaults(self):
        for junk in (None, [], "x", 3):
            m, problems = am.validate(junk)
            self.assertEqual(m, am.defaults())
            self.assertTrue(problems)

    def test_a_missing_part_takes_the_default_quietly(self):
        m, problems = am.validate({"version": 1, "roles": {"stream": [7, 8]}})
        self.assertEqual(problems, [])
        self.assertEqual(m["groups"], am.defaults()["groups"])
        self.assertEqual(m["roles"]["beat"], [9, 10])

    def test_the_stream_must_come_from_the_mixes(self):
        d = am.defaults(); d["roles"]["stream"] = [25, 26]
        m, problems = am.validate(d)
        self.assertEqual(m["roles"]["stream"], [7, 8])
        self.assertTrue(any("stream" in p for p in problems))

    def test_the_beat_may_come_from_mixes_or_inputs(self):
        for beat in ([9, 10], [25, 26], [25], [3, 26]):
            d = am.defaults(); d["roles"]["beat"] = beat
            m, problems = am.validate(d)
            self.assertEqual((m["roles"]["beat"], problems), (beat, []))

    def test_a_role_has_one_or_two_channels(self):
        for bad in ([], [7, 8, 9], [7, 7]):
            d = am.defaults(); d["roles"]["stream"] = bad
            m, problems = am.validate(d)
            self.assertEqual(m["roles"]["stream"], [7, 8], bad)
            self.assertTrue(problems, bad)

    def test_a_channel_outside_every_group_is_refused(self):
        d = am.defaults(); d["roles"]["beat"] = [40]
        m, problems = am.validate(d)
        self.assertEqual(m["roles"]["beat"], [9, 10])
        self.assertTrue(problems)

    def test_drums_must_be_inputs(self):
        d = am.defaults(); d["groups"]["drums"] = [9, 25]
        m, problems = am.validate(d)
        self.assertEqual(m["groups"], am.defaults()["groups"])
        self.assertTrue(any("drums" in p for p in problems))

    def test_a_channel_cannot_be_a_mix_and_an_input(self):
        d = am.defaults(); d["groups"]["mixes"] = list(range(1, 12))
        m, problems = am.validate(d)
        self.assertEqual(m["groups"], am.defaults()["groups"])
        self.assertTrue(problems)

    def test_moving_a_channel_between_groups_is_allowed(self):
        """Tap a channel, move it: 11 becomes a mix."""
        d = am.defaults()
        d["groups"]["mixes"] = list(range(1, 12)); d["groups"]["inputs"] = list(range(12, 33))
        m, problems = am.validate(d)
        self.assertEqual(problems, [])
        self.assertEqual(am.group_of(m, 11), "mixes")

    def test_bad_groups_bring_back_the_default_roles_too(self):
        """Roles are checked against the groups: when the groups fall back, so do roles that only fitted the broken groups."""
        d = am.defaults()
        d["groups"] = {"mixes": [1, 2, "x"], "inputs": list(range(11, 33)), "drums": []}
        d["roles"]["stream"] = [1, 2]
        m, problems = am.validate(d)
        self.assertEqual(m["roles"]["stream"], [1, 2])           # 1+2 are still mixes in the default groups
        d["roles"]["stream"] = [11, 12]
        m, problems = am.validate(d)
        self.assertEqual(m["roles"]["stream"], [7, 8])

    def test_channel_numbers_must_be_whole_numbers_in_range(self):
        for bad in ([0, 1], [1, 65], [1.5], [True], ["3"]):
            d = am.defaults(); d["groups"]["mixes"] = bad + list(range(2, 11))
            m, problems = am.validate(d)
            self.assertEqual(m["groups"], am.defaults()["groups"], bad)
            self.assertTrue(problems, bad)

    def test_a_bad_name_is_dropped_and_the_rest_kept(self):
        d = am.defaults()
        d["names"]["11"] = "  Lead guitar  "
        d["names"]["12"] = 5
        d["names"]["99"] = "nope"
        d["names"]["13"] = "x" * 100
        m, problems = am.validate(d)
        self.assertEqual(m["names"]["11"], "Lead guitar")
        self.assertNotIn("12", m["names"])
        self.assertNotIn("99", m["names"])
        self.assertEqual(len(m["names"]["13"]), am.NAME_MAX)
        self.assertEqual(len(problems), 2)                       # the number and the channel; a long name is only shortened

    def test_an_empty_name_means_no_name(self):
        d = am.defaults(); d["names"]["11"] = "   "
        m, problems = am.validate(d)
        self.assertNotIn("11", m["names"])
        self.assertEqual(problems, [])

    def test_a_newer_version_is_read_for_what_it_shares(self):
        d = am.defaults(); d["version"] = 2; d["something_new"] = {"a": 1}
        m, problems = am.validate(d)
        self.assertEqual(m["roles"], am.defaults()["roles"])
        self.assertNotIn("something_new", m)

    def test_rev_and_device_are_carried(self):
        d = am.defaults(); d["rev"] = 12; d["device"] = "mixer Ui24"
        m, problems = am.validate(d)
        self.assertEqual((m["rev"], m["device"], problems), (12, "mixer Ui24", []))
        d["rev"] = -1; d["device"] = 7
        m, problems = am.validate(d)
        self.assertEqual((m["rev"], m["device"]), (0, ""))
        self.assertEqual(len(problems), 2)


class Load(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "audio_map.json")

    def test_no_file_is_the_defaults_with_nothing_wrong(self):
        self.assertEqual(am.load(self.path), (am.defaults(), []))

    def test_a_file_is_read(self):
        d = am.defaults(); d["roles"]["beat"] = [25, 26]; d["rev"] = 3
        with open(self.path, "w") as f:
            json.dump(d, f)
        m, problems = am.load(self.path)
        self.assertEqual((m["roles"]["beat"], m["rev"], problems), ([25, 26], 3, []))

    def test_a_broken_file_is_the_defaults_and_says_so(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        m, problems = am.load(self.path)
        self.assertEqual(m, am.defaults())
        self.assertEqual(len(problems), 1)

    def test_an_unreadable_path_is_the_defaults_and_says_so(self):
        m, problems = am.load(self.dir)                            # a folder, not a file
        self.assertEqual(m, am.defaults())
        self.assertEqual(len(problems), 1)

    def test_load_never_writes(self):
        am.load(self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_the_shared_place_is_in_the_users_config(self):
        self.assertEqual(am.DEFAULT_PATH, os.path.join(os.path.expanduser("~"), ".config", "steezy", "audio_map.json"))


class Lookups(unittest.TestCase):
    def test_group_of(self):
        m = am.defaults()
        self.assertEqual([am.group_of(m, c) for c in (7, 11, 25, 40)], ["mixes", "inputs", "inputs", None])

    def test_is_drum(self):
        m = am.defaults()
        self.assertEqual([am.is_drum(m, c) for c in (25, 11, 7)], [True, False, False])

    def test_name_of_falls_back_to_the_channel_number(self):
        m = am.defaults()
        self.assertEqual(am.name_of(m, 25), "Kick")
        self.assertEqual(am.name_of(m, 7), "Ch 7")

    def test_role_lookups_return_copies(self):
        m = am.defaults()
        am.stream_channels(m).append(1); am.beat_channels(m).append(1)
        self.assertEqual((m["roles"]["stream"], m["roles"]["beat"]), ([7, 8], [9, 10]))


class Save(unittest.TestCase):
    """Step 2 (2026-12-02): the lights write the file. A save says which rev it was based on; one based on an older rev is refused,
    so two people editing at once never overwrite each other quietly."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "steezy", "audio_map.json")      # the folder does not exist yet

    def test_the_first_save_makes_the_folder_and_rev_1(self):
        m = am.save(am.defaults(), self.path, base_rev=0)
        self.assertEqual(m["rev"], 1)
        self.assertEqual(am.load(self.path), (m, []))

    def test_each_save_counts_up(self):
        am.save(am.defaults(), self.path, base_rev=0)
        d = am.defaults(); d["roles"]["beat"] = [25, 26]
        m = am.save(d, self.path, base_rev=1)
        self.assertEqual((m["rev"], am.load(self.path)[0]["roles"]["beat"]), (2, [25, 26]))

    def test_a_save_based_on_an_old_rev_is_refused(self):
        am.save(am.defaults(), self.path, base_rev=0)
        am.save(am.defaults(), self.path, base_rev=1)
        d = am.defaults(); d["roles"]["beat"] = [25, 26]
        with self.assertRaises(am.Conflict) as cm:
            am.save(d, self.path, base_rev=1)
        self.assertEqual(cm.exception.current["rev"], 2)
        self.assertEqual(am.load(self.path)[0]["roles"]["beat"], [9, 10])

    def test_a_save_with_no_base_rev_always_lands(self):
        am.save(am.defaults(), self.path, base_rev=0)
        self.assertEqual(am.save(am.defaults(), self.path)["rev"], 2)

    def test_a_broken_map_is_never_saved(self):
        d = am.defaults(); d["roles"]["stream"] = [25, 26]
        with self.assertRaises(ValueError) as cm:
            am.save(d, self.path, base_rev=0)
        self.assertIn("stream", str(cm.exception))
        self.assertFalse(os.path.exists(self.path))

    def test_a_broken_file_on_disk_counts_as_rev_0(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as f:
            f.write("{broken")
        self.assertEqual(am.save(am.defaults(), self.path, base_rev=0)["rev"], 1)

    def test_no_temporary_file_is_left_behind(self):
        am.save(am.defaults(), self.path, base_rev=0)
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.path))), ["audio_map.json", "audio_map.json.lock"])


class FromLights(unittest.TestCase):
    """The first time the lights run with this, the file is made from what the lights use now, so nothing changes."""
    def test_the_lights_channels_become_the_roles(self):
        m, problems = am.from_lights({"beat_channels": [9, 10], "video_tap_channels": [7, 8]})
        self.assertEqual((m["roles"], problems), ({"stream": [7, 8], "beat": [9, 10]}, []))

    def test_settings_without_them_take_the_lights_own_code_defaults(self):
        """The lights' code defaults are 25+26 and 7+8: a fresh lights install keeps behaving exactly as before."""
        m, problems = am.from_lights({})
        self.assertEqual((m["roles"], problems), ({"stream": [7, 8], "beat": [25, 26]}, []))

    def test_channels_that_break_the_rules_are_reported(self):
        m, problems = am.from_lights({"beat_channels": [9, 10], "video_tap_channels": [25, 26]})
        self.assertTrue(any("stream" in p for p in problems))

    def test_an_empty_stream_means_off_and_is_reported(self):
        m, problems = am.from_lights({"video_tap_channels": []})
        self.assertTrue(problems)

    def test_the_rest_comes_from_the_map_given(self):
        base = am.defaults(); base["names"]["7"] = "Stream L"; base["rev"] = 4
        m, problems = am.from_lights({"beat_channels": [25, 26]}, base)
        self.assertEqual((m["names"]["7"], m["rev"], m["roles"]["beat"]), ("Stream L", 4, [25, 26]))

    def test_same_roles(self):
        a = am.defaults(); b = am.defaults(); b["names"]["11"] = "x"
        self.assertTrue(am.same_roles(a, b))
        b["roles"]["beat"] = [25, 26]
        self.assertFalse(am.same_roles(a, b))


class SharedCopy(unittest.TestCase):
    def test_the_stage_lighting_copy_is_the_same_file(self):
        """Both apps read the same file, so they must read it the same way: the lights keep a byte-for-byte copy of this module."""
        here = os.path.abspath(am.__file__)
        sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(here))), "stage_lighting", "audio_map.py")
        if not os.path.exists(sibling):
            self.skipTest("no stage_lighting checkout beside this one")
        with open(here, "rb") as a, open(sibling, "rb") as b:
            self.assertEqual(a.read(), b.read(), "copy vsapp/audio_map.py to stage_lighting/audio_map.py")


if __name__ == "__main__":
    unittest.main()
