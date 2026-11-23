import unittest

from vsapp.brain import AutoDim, SilenceDetector, SmartPicker, parse_lights_state, silent_for_from_state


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


class AutoDimTests(unittest.TestCase):
    """The quiet logo follows the lights' Auto Dim (stage_lighting parts/01_tap_tempo.py AUDIO_DIM_*): it reads the same
    `audio_silent_for` number with the same thresholds, so the logo comes up with the lights' Pulse (about 1.7 s after the
    music stops) and goes the moment the music is back."""

    def feed(self, d, pairs):
        out = None
        for t, sf in pairs:
            out = d.update(sf, t)
        return out

    def test_the_song_stopping_shows_the_logo_after_1_7_s(self):
        d = AutoDim()
        self.assertFalse(self.feed(d, [(0, 0.0), (1.0, 1.0), (1.6, 1.6)]))
        self.assertTrue(d.update(1.75, 1.75))

    def test_a_one_second_fill_does_not(self):
        d = AutoDim()
        self.assertFalse(self.feed(d, [(t / 4, (t / 4) % 1.1) for t in range(40)]))    # gaps of up to 1.1 s

    def test_the_music_coming_back_wakes_in_0_1_s(self):
        d = AutoDim()
        self.feed(d, [(0, 0.0), (2.0, 2.0)])
        self.assertTrue(d.update(0.1, 2.25))                 # first loud reading: not yet
        self.assertFalse(d.update(0.05, 2.36))               # held 0.1 s: wake

    def test_a_reading_between_the_thresholds_changes_nothing(self):
        d = AutoDim()
        self.feed(d, [(0, 0.0), (2.0, 2.0)])
        self.assertTrue(self.feed(d, [(2.25, 0.4), (2.5, 0.4), (3.0, 0.4)]))          # 0.25..0.55: the dead band holds

    def test_a_new_quiet_spell_is_ignored_for_4_s_after_waking(self):
        d = AutoDim()
        self.feed(d, [(0, 0.0), (2.0, 2.0), (2.25, 0.0), (2.4, 0.0)])                # woke at 2.4
        self.assertFalse(self.feed(d, [(4.5, 2.0), (6.3, 3.8)]))                     # still inside the cooldown
        self.assertTrue(d.update(4.1, 6.5))                                           # cooldown over, still quiet

    def test_unknown_never_counts_as_quiet(self):
        d = AutoDim()
        self.feed(d, [(0, 0.0), (2.0, 2.0)])
        self.assertFalse(d.update(None, 2.2))
        self.assertFalse(d.picture)

    # The picture (2026-11-22, the owner: "I still see the occasional view of the band even when there is silence"). The Pi's log showed
    # each blip as the logo leaving on 0.1 s of sound (a word, a hit, a tuning note) and the 4 s cooldown holding the camera up. The
    # sound still opens at once (viewers hear the first note); the picture leaves the backdrop only once the sound has kept going.
    def quiet(self):
        d = AutoDim()
        self.feed(d, [(0, 0.0), (2.0, 2.0)])
        self.assertTrue(d.silent and d.picture)
        return d

    def test_a_short_sound_in_the_quiet_opens_the_sound_but_keeps_the_backdrop(self):
        d = self.quiet()
        self.feed(d, [(2.0 + i / 10, 0.0) for i in range(1, 16)])                    # 1.5 s of sound
        self.assertFalse(d.silent)                                                     # the sound is open
        self.assertTrue(d.picture)
        self.feed(d, [(3.5 + i / 10, i / 10) for i in range(1, 60)])                  # and quiet again
        self.assertTrue(d.picture)

    def test_the_band_playing_on_brings_the_cameras_back_after_2_s(self):
        d = self.quiet()
        self.feed(d, [(2.0 + i / 10, 0.0) for i in range(1, 20)])                    # 1.9 s
        self.assertTrue(d.picture)
        self.feed(d, [(4.0, 0.1), (4.1, 0.0)])
        self.assertFalse(d.picture)

    def test_a_gap_in_the_sound_starts_the_count_again(self):
        d = self.quiet()
        self.feed(d, [(2.0 + i / 10, 0.0) for i in range(1, 16)])                    # 1.5 s of sound
        self.feed(d, [(3.6, 0.3), (3.8, 0.6)])                                         # a 0.6 s gap: quiet again
        self.feed(d, [(3.8 + i / 10, 0.0) for i in range(1, 16)])                    # 1.5 s more
        self.assertTrue(d.picture)

    def test_the_dead_band_inside_the_music_does_not_restart_the_count(self):
        d = self.quiet()
        self.feed(d, [(2.0 + i / 10, 0.4 if i % 3 == 0 else 0.0) for i in range(1, 22)])   # beats with short gaps
        self.assertFalse(d.picture)

    def test_silent_for_is_read_from_the_lights_state(self):
        self.assertEqual(3.5, silent_for_from_state({"audio_silent_for": 3.5}))
        self.assertIsNone(silent_for_from_state({"audio_no_signal": True}))          # an older lights build
        self.assertIsNone(silent_for_from_state({"audio_silent_for": "x"}))
        self.assertIsNone(silent_for_from_state(None))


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


class MeterFromLightsTests(unittest.TestCase):
    """2026-11-19: the control room draws the lights' kick/snare meter and its silence line (shared threshold)."""
    def test_kick_snare_and_the_threshold_come_through(self):
        from vsapp.brain import meter_from_state
        m = meter_from_state({"audio_kick_level_raw": 1200.4, "audio_snare_level_raw": 800, "audio_sound_floor": 5000,
                              "audio_gate": 5000, "audio_source": "mixer", "audio_silent_for": 2.5})
        self.assertEqual({"kick": 1200, "snare": 800, "floor": 5000, "source": "mixer", "silent_for": 2.5, "max": 20000}, m)

    def test_an_old_or_broken_lights_state_gives_none(self):
        from vsapp.brain import meter_from_state
        self.assertIsNone(meter_from_state({}))
        self.assertIsNone(meter_from_state("x"))
        self.assertIsNone(meter_from_state({"audio_kick_level_raw": "loud", "audio_sound_floor": 5000}))
