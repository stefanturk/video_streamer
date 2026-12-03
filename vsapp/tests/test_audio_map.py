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


class Cards(unittest.TestCase):
    """Step 4 (the owner, 2026-12-02): each sound card keeps its own labels; the top level is the card in use."""

    def test_old_maps_read_as_the_desk_with_nothing_stored(self):
        m, problems = am.validate(am.defaults())
        self.assertEqual((m["in_use"], m["channels"], m["cards"], problems), ("", 0, {}, []))

    def test_card_name_drops_the_alsa_numbers(self):
        self.assertEqual(am.card_name("mixer Ui24: USB Audio (hw:3,0)"), "mixer Ui24")
        self.assertEqual(am.card_name("  MacBook Pro Microphone "), "MacBook Pro Microphone")
        self.assertEqual(am.card_name("Scarlett 2i2 USB"), "Scarlett 2i2 USB")

    def test_same_card_survives_a_new_alsa_number_and_the_short_name(self):
        self.assertTrue(am.same_card("mixer Ui24: USB Audio (hw:3,0)", "mixer Ui24: USB Audio (hw:2,0)"))
        self.assertTrue(am.same_card("mixer Ui24", "mixer ui24: USB Audio (hw:2,0)"))
        self.assertTrue(am.same_card("Ui24", "mixer Ui24"))
        self.assertFalse(am.same_card("Scarlett 2i2 USB", "mixer Ui24"))
        self.assertFalse(am.same_card("Scarlett 2i2 USB", ""))

    def test_the_empty_name_is_the_desk(self):
        self.assertTrue(am.same_card("", "mixer Ui24: USB Audio (hw:3,0)"))
        self.assertFalse(am.same_card("", "MacBook Pro Microphone"))

    def test_fresh_labels_for_a_two_channel_card(self):
        f = am.fresh_labels(2, "Scarlett 2i2 USB")
        self.assertEqual(f["groups"], {"mixes": [1, 2], "inputs": [], "drums": []})
        self.assertEqual((f["roles"], f["names"], f["channels"]), ({"stream": [1, 2], "beat": [1, 2]}, {}, 2))

    def test_fresh_labels_for_one_channel_and_for_many(self):
        self.assertEqual(am.fresh_labels(1, "Mic")["roles"], {"stream": [1], "beat": [1]})
        f = am.fresh_labels(8, "Interface")
        self.assertEqual(f["groups"], {"mixes": [1, 2], "inputs": [3, 4, 5, 6, 7, 8], "drums": []})
        self.assertEqual(f["roles"], {"stream": [1, 2], "beat": [1, 2]})

    def test_fresh_labels_for_known_mixers_put_the_main_mix_where_it_is(self):
        f = am.fresh_labels(18, "XR18")
        self.assertEqual(f["groups"], {"mixes": [17, 18], "inputs": list(range(1, 17)), "drums": []})
        self.assertEqual(f["roles"], {"stream": [17, 18], "beat": [17, 18]})
        self.assertEqual(am.fresh_labels(18, "MIDAS MR18")["groups"]["mixes"], [17, 18])
        f = am.fresh_labels(14, "ZOOM L-12")
        self.assertEqual((f["groups"]["mixes"], f["groups"]["inputs"]), ([13, 14], list(range(1, 13))))
        self.assertEqual(am.fresh_labels(22, "LiveTrak L-20")["roles"]["stream"], [21, 22])

    def test_known_and_unknown_interfaces(self):
        for name in ("mixer Ui24", "XR18", "ZOOM L-12", "Scarlett 18i20 USB", "MOTU 828", "USB Aux"):
            self.assertTrue(am.known_interface(name), name)
        for name in ("Mystery 16", "USB Audio Device", ""):
            self.assertFalse(am.known_interface(name), name)
        f = am.fresh_labels(18, "Scarlett 18i20 USB")                 # a plain interface: 1+2 stay the mix
        self.assertEqual(f["groups"]["mixes"], [1, 2])

    def test_fresh_labels_for_a_ui24_are_stefans_desk(self):
        f = am.fresh_labels(32, "mixer Ui24")
        d = am.defaults()
        self.assertEqual((f["groups"], f["names"], f["roles"], f["channels"]), (d["groups"], d["names"], d["roles"], 32))

    def test_each_fresh_label_set_is_itself_valid(self):
        for n in (1, 2, 3, 8, 32, 64):
            m = dict(am.defaults(), **am.fresh_labels(n, "x"))
            self.assertEqual(am.validate(m)[1], [], n)

    def test_switching_away_and_back_brings_the_desk_labels_back(self):
        m = am.defaults(); m["names"]["11"] = "Lead"; m["roles"]["beat"] = [25, 26]
        m, _ = am.validate(m)
        away = am.switch_card(m, "Scarlett 2i2 USB", 2)
        self.assertEqual((away["in_use"], away["channels"], away["roles"]), ("Scarlett 2i2 USB", 2, {"stream": [1, 2], "beat": [1, 2]}))
        self.assertEqual(am.validate(away)[1], [])
        back = am.switch_card(away, "mixer Ui24: USB Audio (hw:2,0)", 32)
        self.assertEqual((back["names"]["11"], back["roles"]["beat"]), ("Lead", [25, 26]))
        self.assertEqual(back["in_use"], "mixer Ui24")
        self.assertEqual(list(back["cards"]), ["Scarlett 2i2 USB"])             # the desk is in use, so it is not stored too
        again = am.switch_card(back, "Scarlett 2i2 USB", 2)
        self.assertEqual(again["roles"], away["roles"])
        self.assertEqual(am.validate(again)[1], [])

    def test_switching_to_the_same_card_only_updates_the_count(self):
        m, _ = am.validate(am.defaults())
        s = am.switch_card(m, "mixer Ui24: USB Audio (hw:3,0)", 32)
        self.assertEqual((s["groups"], s["roles"], s["cards"], s["channels"]), (m["groups"], m["roles"], {}, 32))
        self.assertEqual(s["in_use"], "")                                       # still "the desk": not renamed under the user
        self.assertIsNot(s, m)

    def test_a_card_too_small_for_its_stored_labels_gets_fresh_ones(self):
        m, _ = am.validate(am.defaults())
        away = am.switch_card(m, "Box", 32)
        away["roles"]["stream"] = [1, 2]
        s = am.switch_card(am.switch_card(away, "mixer Ui24", 32), "Box", 2)   # the Box came back with only 2 channels
        self.assertEqual(s["groups"]["mixes"], [1, 2])
        self.assertEqual(am.validate(s)[1], [])

    def test_a_broken_stored_card_is_dropped_and_said(self):
        d = am.defaults(); d["cards"] = {"Good": am.fresh_labels(2, "Good"), "Bad": {"groups": {"mixes": [1], "inputs": [1]}}, "N": 5}
        m, problems = am.validate(d)
        self.assertEqual(list(m["cards"]), ["Good"])
        self.assertEqual(len(problems), 2)
        self.assertEqual(m["roles"], am.defaults()["roles"])                  # the card in use is never touched by them

    def test_in_use_and_channels_are_carried_and_checked(self):
        d = am.defaults(); d["in_use"] = "mixer Ui24"; d["channels"] = 32
        m, problems = am.validate(d)
        self.assertEqual((m["in_use"], m["channels"], problems), ("mixer Ui24", 32, []))
        d["in_use"] = 3; d["channels"] = -1
        m, problems = am.validate(d)
        self.assertEqual((m["in_use"], m["channels"], len(problems)), ("", 0, 2))

    def test_a_save_past_the_cards_channels_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "audio_map.json")
            m = dict(am.defaults(), **am.fresh_labels(2, "Box")); m["in_use"] = "Box"
            m["groups"]["mixes"] = [1, 2, 3]
            with self.assertRaises(ValueError) as e:
                am.save(m, path)
            self.assertIn("only 2", str(e.exception))
            m["groups"]["mixes"] = [1, 2]
            self.assertEqual(am.save(m, path)["rev"], 1)

    def test_an_unknown_count_never_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(am.save(am.defaults(), os.path.join(tmp, "a.json"))["channels"], 0)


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
