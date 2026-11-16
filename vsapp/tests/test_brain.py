import unittest

from vsapp.brain import SilenceDetector, SmartPicker, parse_lights_state


class SilenceTests(unittest.TestCase):
    def test_silence_after_n_seconds_of_no_signal(self):
        d = SilenceDetector(quiet_s=4, back_s=0.5)
        self.assertFalse(d.update(True, 0))
        self.assertFalse(d.update(True, 3.9))
        self.assertTrue(d.update(True, 4.1))

    def test_blip_of_sound_resets_the_clock(self):
        d = SilenceDetector(quiet_s=4, back_s=0.5)
        d.update(True, 0); d.update(True, 3)
        d.update(False, 3.1); d.update(False, 3.8)            # sound for >= back_s... but not silent yet anyway
        self.assertFalse(d.update(True, 4.2))                  # clock restarted at 4.2

    def test_sound_must_last_before_leaving_silence(self):
        d = SilenceDetector(quiet_s=1, back_s=0.5)
        d.update(True, 0); self.assertTrue(d.update(True, 1.1))
        self.assertTrue(d.update(False, 1.2))                  # a click: still silent
        self.assertTrue(d.update(False, 1.5))
        self.assertFalse(d.update(False, 1.8))                 # 0.6 s of real sound: leave

    def test_unknown_signal_never_counts_as_silence(self):
        d = SilenceDetector(quiet_s=1, back_s=0.5)
        self.assertFalse(d.update(None, 0)); self.assertFalse(d.update(None, 10))


class SmartTests(unittest.TestCase):
    def angles(self):
        return {"horns": [0, 1], "stefan": [2], "drums": [3]}

    def test_loudest_angle_wins_after_min_hold(self):
        p = SmartPicker(self.angles(), min_hold=2.0, margin=1.3)
        t = 0.0
        self.assertEqual(p.update([0.9, 0.9, 0.1, 0.1], t), "horns")
        t += 1.0   # louder elsewhere but inside min hold
        self.assertEqual(p.update([0.1, 0.1, 0.9, 0.1], t), "horns")
        t += 2.0
        self.assertEqual(p.update([0.1, 0.1, 0.9, 0.1], t), "stefan")

    def test_needs_a_clear_margin_to_switch(self):
        p = SmartPicker(self.angles(), min_hold=0.1, margin=1.5)
        p.update([0.8, 0.8, 0.1, 0.1], 0)
        self.assertEqual(p.update([0.8, 0.8, 0.9, 0.1], 5), "horns")   # stefan only slightly louder than horns' loudest

    def test_quiet_room_returns_none(self):
        p = SmartPicker(self.angles(), min_hold=0.1)
        self.assertIsNone(p.update([0.001] * 4, 0))

    def test_channels_beyond_the_levels_list_are_ignored(self):
        p = SmartPicker({"a": [0, 9]}, min_hold=0.1)
        self.assertEqual(p.update([0.5], 0), "a")

    def test_normalises_quiet_instruments_against_their_own_peak(self):
        p = SmartPicker({"flute": [0], "drums": [1]}, min_hold=0.1, margin=1.2)
        for i in range(20):                               # drums are always 10x louder in absolute terms
            p.update([0.05, 0.9], i * 0.2)
        self.assertEqual(p.update([0.05, 0.09], 10), "flute")   # drums quiet for them, flute at its own peak


class ParseTests(unittest.TestCase):
    def test_parse_lights_state(self):
        lv, ns = parse_lights_state({"channel_levels": [1, 2, 3], "audio_no_signal": True})
        self.assertEqual((lv, ns), ([1.0, 2.0, 3.0], True))

    def test_parse_garbage_is_unknown(self):
        self.assertEqual(parse_lights_state({}), ([], None))
        self.assertEqual(parse_lights_state(None), ([], None))


if __name__ == "__main__":
    unittest.main()
