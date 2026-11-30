"""The Director decides what should be on air and which phones must stream. Pure: the test drives the clock and the inputs."""
import unittest

from vsapp.director import Director


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


ANGLES = ["a", "b", "c"]


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.d = Director(interval=6.0, prewarm=2.0, start_timeout=3.0, overlap=1.0, now=self.clock)

    def step(self, dt=0.0, available=ANGLES, current="__same__", silent=False, smart=None):
        """Advance time, then update. `current` = what the switcher actually shows; default: whatever the Director wants
        (i.e. every cut lands instantly)."""
        self.clock.t += dt
        if current != "__same__":
            return self.d.update(available=available, current=current, silent=silent, smart_choice=smart)
        dec = self.d.update(available=available, current=self.d.target, silent=silent, smart_choice=smart)
        if dec.target != self.d.target or not dec.landed:              # the switcher cuts at once: report it in the same instant
            dec = self.d.update(available=available, current=dec.target, silent=silent, smart_choice=smart)
        return dec


class KeptOut(Base):
    """Keep out of the Stream: auto and smart never pick the angle, a tap still shows it (the normal tap rules)."""

    def test_auto_skips_a_kept_out_angle(self):
        self.d.set_kept_out({"b"})
        self.step()
        self.assertEqual("a", self.step(0.0).target)
        self.assertEqual("c", self.step(6.1).target)
        self.assertEqual("a", self.step(6.1).target)

    def test_keeping_the_on_air_angle_out_moves_off_it_at_once(self):
        self.step()
        self.d.set_kept_out({"a"})
        self.assertEqual("b", self.step(0.0).target)

    def test_in_manual_too(self):
        self.d.set_mode("manual")
        self.step()
        self.d.set_kept_out({"a"})
        self.assertEqual("b", self.step(0.0).target)

    def test_keeping_out_the_camera_you_tapped_in_manual_moves_off_it(self):
        self.d.set_mode("manual")
        self.step()
        self.d.tap("b"); self.assertEqual("b", self.step(0.0).target)
        self.d.set_kept_out({"b"})
        self.assertEqual("c", self.step(0.0).target)

    def test_keeping_out_the_camera_you_tapped_in_auto_moves_off_it(self):
        self.step()
        self.d.tap("b"); self.assertEqual("b", self.step(0.0).target)
        self.d.set_kept_out({"b"})
        self.assertEqual("c", self.step(0.0).target)

    def test_a_tap_shows_it_for_one_interval_then_rotation_carries_on(self):
        self.d.set_kept_out({"b"})
        self.step()
        self.d.tap("b")
        self.assertEqual("b", self.step(0.0).target)
        self.assertEqual("b", self.step(5.9).target)
        self.assertEqual("c", self.step(0.2).target)

    def test_a_manual_tap_stays_until_the_next_tap(self):
        self.d.set_mode("manual")
        self.d.set_kept_out({"b"})
        self.step()
        self.d.tap("b")
        self.assertEqual("b", self.step(0.0).target)
        self.assertEqual("b", self.step(60.0).target)

    def test_a_hold_works_on_it(self):
        self.d.set_kept_out({"b"})
        self.step()
        self.d.hold("b")
        self.assertEqual("b", self.step(0.0).target)
        self.d.release()
        self.assertEqual("a", self.step(0.1).target)

    def test_keeping_the_only_camera_out_shows_the_logo_and_lets_it_stop(self):
        self.step(available=["a"])
        self.d.set_kept_out({"a"})
        dec = self.step(0.0, available=["a"], current="a")
        self.assertIsNone(dec.target)
        self.assertTrue(dec.logo)
        self.assertEqual(set(), self.step(2.0, available=["a"], current="a").streaming)
        self.d.tap("a")                                        # a tap still shows it
        self.assertEqual("a", self.step(0.0, available=["a"]).target)

    def test_smart_never_follows_it(self):
        self.d.set_mode("smart")
        self.d.set_kept_out({"b"})
        self.step(smart="a")
        self.assertEqual("a", self.step(3.0, smart="b").target)


class AutoCycle(Base):
    def test_starts_on_the_first_available_angle(self):
        dec = self.step()
        self.assertEqual("a", dec.target)
        self.assertIn("a", dec.streaming)

    def test_cycles_in_rotation_order_every_interval(self):
        self.step()
        self.assertEqual("a", self.step(5.9).target)
        self.assertEqual("b", self.step(0.2).target)
        self.assertEqual("c", self.step(6.1).target)
        self.assertEqual("a", self.step(6.1).target)

    def test_prewarms_the_next_angle_before_the_cut(self):
        self.step()
        dec = self.step(3.0)
        self.assertEqual({"a"}, dec.streaming)
        dec = self.step(1.5)                       # 4.5 s in: inside the 2 s prewarm window
        self.assertEqual("b", dec.next)
        self.assertEqual({"a", "b"}, dec.streaming)

    def test_cut_schedule_does_not_drift_by_the_start_time(self):
        """Each cut takes 0.5 s to land; "every 6 s" must still mean a cut every 6 s, not every 6.5 s."""
        self.step()                                            # a lands at once at t=0
        cuts = []
        on = "a"
        for _ in range(int(40 / 0.1)):
            self.clock.t += 0.1
            dec = self.d.update(available=ANGLES, current=on, silent=False, smart_choice=None)
            if dec.target != on and self.clock.t - self.d.requested_at >= 0.5 - 1e-9:
                on = dec.target                                # the switcher shows it 0.5 s after the ask
                cuts.append(self.clock.t)
        gaps = [round(b - a, 1) for a, b in zip(cuts, cuts[1:])]
        self.assertTrue(gaps and all(abs(g - 6.0) <= 0.15 for g in gaps), gaps)

    def test_a_slow_start_shortens_its_own_turn_not_the_next(self):
        self.step()
        self.step(6.1)                                         # asks for b at t=6.1
        self.step(2.5, current="a")                            # b takes 2.5 s to land (under the 3 s rollback)
        self.step(0.0, current="b")
        self.assertEqual("b", self.step(3.3, current="b").target)   # 5.8 s after the ask: still b
        self.assertEqual("c", self.step(0.4, current="b").target)   # 6.2 s after the ask: next cut, on schedule

    def test_only_one_phone_streams_in_steady_state(self):
        self.step()
        self.step(6.1)                             # cut to b lands at once
        dec = self.step(1.5)                       # past the 1 s overlap
        self.assertEqual({"b"}, dec.streaming)

    def test_old_angle_keeps_streaming_until_the_new_one_lands_plus_overlap(self):
        self.step()
        dec = self.step(6.1, current="a")          # Director wants b, switcher still shows a (b not arrived)
        self.assertEqual("b", dec.target)
        self.assertEqual({"a", "b"}, dec.streaming)
        dec = self.step(0.5, current="b")          # b landed
        self.assertEqual({"a", "b"}, dec.streaming)
        dec = self.step(1.1, current="b")
        self.assertEqual({"b"}, dec.streaming)

    def test_skips_angles_that_are_not_available(self):
        self.step()
        self.assertEqual("c", self.step(6.1, available=["a", "c"]).target)

    def test_a_single_angle_just_stays(self):
        self.step(available=["a"])
        dec = self.step(30, available=["a"])
        self.assertEqual("a", dec.target)
        self.assertEqual({"a"}, dec.streaming)

    def test_nothing_available_means_no_target_and_no_streams(self):
        dec = self.step(available=[])
        self.assertIsNone(dec.target)
        self.assertEqual(set(), dec.streaming)

    def test_set_interval_changes_the_cadence(self):
        self.d.set_interval(10)
        self.step()
        self.assertEqual("a", self.step(9.0).target)
        self.assertEqual("b", self.step(1.1).target)


class Taps(Base):
    def test_tap_in_auto_cuts_now_and_cycling_resumes_one_interval_later(self):
        self.step()
        self.step(2.0)
        self.d.tap("c")
        self.assertEqual("c", self.step().target)
        self.assertEqual("c", self.step(5.9).target)
        self.assertEqual("a", self.step(0.2).target)   # rotation continues after c

    def test_tap_in_manual_stays_forever(self):
        self.d.set_mode("manual")
        self.step()
        self.d.tap("b")
        self.step()
        self.assertEqual("b", self.step(120).target)

    def test_manual_without_a_tap_stays_on_what_was_on(self):
        self.step()
        self.step(6.1)                     # b
        self.d.set_mode("manual")
        self.assertEqual("b", self.step(60).target)

    def test_tap_on_an_unknown_angle_is_ignored(self):
        self.step()
        self.d.tap("zzz")
        self.assertEqual("a", self.step().target)

    def test_tap_on_an_unavailable_angle_waits_for_it_without_breaking_air(self):
        self.d.set_mode("manual")
        self.step()
        self.d.tap("b")
        dec = self.step(available=["a", "c"])
        self.assertEqual("a", dec.target)            # b cannot stream: stay on a


class Hold(Base):
    def test_hold_shows_the_angle_and_release_returns_to_the_previous(self):
        self.step()
        self.step(1.0)
        self.d.hold("c")
        dec = self.step()
        self.assertEqual("c", dec.target)
        self.assertEqual("c", dec.held)
        self.assertIn("a", dec.streaming)          # previous stays warm so release is instant
        self.d.release()
        dec = self.step(0.5)
        self.assertEqual("a", dec.target)
        self.assertIsNone(dec.held)

    def test_holding_the_on_air_angle_stays_on_it_after_an_earlier_hold(self):
        self.step()
        self.d.hold("c"); self.step(0.5)
        self.d.release(); self.assertEqual("a", self.step(0.5).target)    # first hold: back to a
        self.d.hold("a"); self.step(0.5)                                   # now hold the one on air
        self.d.release()
        self.assertEqual("a", self.step(0.5).target)                       # not the stale "c"

    def test_hold_during_a_cut_that_has_not_landed_returns_to_what_was_shown(self):
        self.step()
        self.step(6.1, current="a")                 # auto asks for b; the TV still shows a
        self.assertEqual("b", self.d.target)
        self.d.hold("c")
        self.step(0.2, current="a"); self.step(0.0, current="c")
        self.d.release()
        self.assertEqual("a", self.step(0.3, current="c").target)

    def test_a_second_finger_hold_still_returns_to_the_original(self):
        self.step()
        self.d.hold("b"); self.step(0.5)
        self.d.hold("c"); self.step(0.5)
        self.d.release()
        self.assertEqual("a", self.step(0.5).target)

    def test_auto_does_not_cut_away_while_held(self):
        self.step()
        self.d.hold("c")
        self.assertEqual("c", self.step(30).target)

    def test_release_restarts_the_auto_timer(self):
        self.step()
        self.step(5.0)
        self.d.hold("c")
        self.step(3.0)
        self.d.release()
        self.assertEqual("a", self.step(0.1).target)
        self.assertEqual("a", self.step(5.5).target)
        self.assertEqual("b", self.step(0.6).target)

    def test_release_keep_turns_a_short_press_into_a_normal_tap(self):
        self.step()
        self.step(1.0)
        self.d.hold("c")                             # finger down: c starts at once
        self.step(0.1)
        self.d.release(keep=True)                    # finger up quickly: it was a tap, stay on c
        dec = self.step(0.1)
        self.assertEqual("c", dec.target)
        self.assertIsNone(dec.held)
        self.assertEqual("c", self.step(5.5).target)
        self.assertEqual("a", self.step(0.6).target)  # auto resumes after one interval, from c

    def test_release_keep_in_manual_stays(self):
        self.d.set_mode("manual")
        self.step()
        self.d.hold("b"); self.step()
        self.d.release(keep=True)
        self.assertEqual("b", self.step(100).target)

    def test_release_without_hold_is_harmless(self):
        self.step()
        self.d.release()
        self.assertEqual("a", self.step().target)


class Silence(Base):
    def test_silence_freezes_the_rotation_and_keeps_one_phone_warm(self):
        self.step()
        dec = self.step(1.0, silent=True)
        self.assertTrue(dec.logo)
        self.assertEqual({"a"}, dec.streaming)
        dec = self.step(30, silent=True)
        self.assertEqual("a", dec.target)            # no cycling under the logo
        self.assertFalse(self.step(1.0).logo)

    def test_music_back_starts_a_fresh_interval(self):
        self.step()
        self.step(5.0, silent=True)
        self.step(10.0)
        self.assertEqual("a", self.step(5.0).target)
        self.assertEqual("b", self.step(1.1).target)

    def test_a_cut_asked_for_under_the_logo_is_not_called_a_failure(self):
        """Release a hold while the band is quiet: the TV shows the logo, so the angle cannot 'arrive'. That is not its fault."""
        self.step()
        self.d.hold("c"); self.step(0.5)
        self.d.release()
        self.step(0.1, silent=True, current="logo")          # asks for a; the logo is on the TV
        dec = self.step(5.0, silent=True, current="logo")
        self.assertEqual("a", dec.target)
        self.assertEqual(set(), dec.failed)
        dec = self.step(1.0, current="logo")                 # music back: gets a fresh start time ...
        self.assertEqual(set(), dec.failed)
        dec = self.step(0.3, current="a")                    # ... and lands
        self.assertTrue(dec.landed)
        self.assertEqual(set(), dec.failed)


class LogoControl(Base):
    """the owner, 2026-11-16: "I'm the controller", then "remove the auto logo button, make it part of auto and smart".
    Auto and Smart show the logo on silence; a tap always wins for one interval, then the logo comes back if it is still
    quiet. 2026-11-19: the Auto-backdrop switch decides, in every mode (Manual too); off = only a tap shows it."""

    def quiet(self):
        self.step()
        dec = self.step(1.0, silent=True)
        self.assertTrue(dec.logo)

    def test_a_tap_under_the_logo_puts_that_angle_on(self):
        self.quiet()
        self.d.tap("b")
        dec = self.step(0.0, silent=True)
        self.assertFalse(dec.logo)
        self.assertEqual("b", dec.target)
        self.assertTrue(dec.landed)

    def test_the_logo_comes_back_one_interval_after_the_tap_if_still_quiet(self):
        self.quiet()
        self.d.tap("b"); self.step(0.0, silent=True)
        self.assertFalse(self.step(5.9, silent=True).logo)
        dec = self.step(0.2, silent=True)
        self.assertTrue(dec.logo)
        self.assertEqual("b", dec.target)          # the tapped angle stays warm under the logo

    def test_smart_shows_the_logo_on_silence_too(self):
        self.d.set_mode("smart")
        self.quiet()

    def test_with_auto_backdrop_off_no_mode_shows_the_logo_by_itself(self):
        self.d.set_auto_backdrop(False)
        for mode in ("manual", "auto", "smart"):
            self.d.set_mode(mode)
            self.step()
            self.assertFalse(self.step(30.0, silent=True).logo, mode)
        self.assertFalse(self.d.status()["auto_logo"])

    def test_manual_with_auto_backdrop_shows_it_and_comes_back_to_the_same_camera(self):
        self.d.set_mode("manual")
        self.d.tap("b"); self.step()
        self.assertEqual("b", self.step(7.0).target)              # past the tap's one interval
        self.assertTrue(self.step(1.0, silent=True).logo)
        self.assertTrue(self.step(30.0, silent=True).logo)          # stays through the quiet
        dec = self.step(0.5)
        self.assertFalse(dec.logo); self.assertEqual("b", dec.target)   # the music is back: the camera that was up
        self.assertTrue(self.d.status()["auto_logo"])

    def test_turning_auto_backdrop_off_under_the_logo_brings_the_camera_back(self):
        self.quiet()
        self.d.set_auto_backdrop(False)
        self.assertFalse(self.step(0.0, silent=True).logo)
        self.d.set_auto_backdrop(True)
        self.assertTrue(self.step(0.0, silent=True).logo)

    def test_status_says_when_the_logo_comes_back(self):
        self.quiet()
        self.d.tap("b"); self.step(0.0, silent=True)
        self.step(2.0, silent=True)
        s = self.d.status()
        self.assertTrue(s["auto_logo"])
        self.assertFalse(s["logo_pinned"])
        self.assertAlmostEqual(4.0, s["logo_back_in"], places=3)


class StartFailure(Base):
    def test_an_angle_that_never_arrives_is_rolled_back_and_skipped(self):
        self.step()
        self.step(6.1, current="a")                  # wants b
        dec = self.step(3.1, current="a")            # b never showed up within 3 s
        self.assertEqual("c", dec.target)            # move on (auto)
        self.assertIn("b", dec.failed)
        self.assertNotIn("b", dec.streaming)

    def test_manual_pick_that_never_arrives_goes_back_to_what_was_showing(self):
        self.d.set_mode("manual")
        self.step()
        self.d.tap("b")
        self.step(0.0, current="a")
        dec = self.step(3.1, current="a")
        self.assertEqual("a", dec.target)
        self.assertIn("b", dec.failed)

    def test_tapping_a_failed_angle_tries_it_again_at_once(self):
        self.d.set_mode("manual")
        self.step()
        self.d.tap("b")
        self.step(0.0, current="a")
        self.step(3.1, current="a")                  # b failed
        self.d.tap("b")                              # I'm the controller: try again now
        dec = self.step(0.1, current="a")
        self.assertEqual("b", dec.target)
        self.assertNotIn("b", dec.failed)
        self.assertIn("b", dec.streaming)

    def test_failed_angle_is_retried_later(self):
        self.step()
        self.step(6.1, current="a")
        self.step(3.1, current="a")                  # b failed, on c now
        self.step(0.1, current="c")
        dec = self.step(31.0)
        self.assertNotIn("b", dec.failed)


class LostOnAir(Base):
    def test_on_air_phone_that_stops_sending_is_replaced_within_the_timeout(self):
        self.step()                                     # a on air
        self.step(1.0)
        self.step(1.0, current=None)                    # a's picture is gone (app closed), it still counts as reachable
        self.assertEqual("a", self.step(2.0, current=None).target)    # inside the 3 s grace
        dec = self.step(1.1, current=None)
        self.assertEqual("b", dec.target)
        self.assertIn("a", dec.failed)

    def test_manual_also_moves_off_a_dead_phone(self):
        self.d.set_mode("manual")
        self.step()
        self.step(1.0, current=None)
        self.assertEqual("b", self.step(3.1, current=None).target)

    def test_the_logo_during_silence_is_not_a_lost_phone(self):
        self.step()
        self.step(1.0, current="logo", silent=True)
        dec = self.step(10.0, current="logo", silent=True)
        self.assertEqual("a", dec.target)
        self.assertEqual(set(), dec.failed)

    def test_a_short_gap_is_forgiven(self):
        self.step()
        self.step(1.0, current=None)
        self.step(1.0)                                  # back
        dec = self.step(5.0)
        self.assertEqual(set(), dec.failed)


class Smart(Base):
    def test_smart_follows_the_picker(self):
        self.d.set_mode("smart")
        self.step()
        self.assertEqual("c", self.step(0.5, smart="c").target)

    def test_smart_without_a_choice_cycles_like_auto(self):
        self.d.set_mode("smart")
        self.step()
        self.assertEqual("b", self.step(6.1).target)

    def test_no_countdown_while_smart_follows_a_player(self):
        self.d.set_mode("smart")
        self.step(smart="c")
        self.assertIsNone(self.d.status()["next_cut_in"])

    def test_a_tap_in_smart_holds_for_one_interval(self):
        self.d.set_mode("smart")
        self.step(smart="c")
        self.d.tap("a")
        self.assertEqual("a", self.step(1.0, smart="c").target)
        self.assertEqual("a", self.step(5.5, smart="c").target)      # tap was seen at +1.0: still inside its 6 s
        self.assertEqual("c", self.step(0.6, smart="c").target)


class View(Base):
    def test_status_reports_mode_interval_and_when_the_next_cut_is_due(self):
        self.step()
        self.step(2.0)
        st = self.d.status()
        self.assertEqual("auto", st["mode"])
        self.assertEqual(6.0, st["interval"])
        self.assertAlmostEqual(4.0, st["next_cut_in"], places=3)

    def test_bad_mode_and_interval_are_rejected(self):
        with self.assertRaises(ValueError):
            self.d.set_mode("random")
        with self.assertRaises(ValueError):
            self.d.set_interval(0.5)


if __name__ == "__main__":
    unittest.main()


class Holders(Base):
    """Feature me (a phone asks to be on air) and iPad fingers: one holder is on air in every mode and over the logo;
    several alternate every interval / 4 (1.5 s at every 6 s); none = back to what was on before the first."""

    def test_a_featured_phone_goes_on_air_and_stays(self):
        self.step()
        self.d.feature("c", True)
        dec = self.step(0.1)
        self.assertEqual("c", dec.target)
        self.assertEqual("c", dec.held)
        self.assertEqual("c", self.step(60).target)          # auto does not cut away
        self.assertEqual(["c"], self.d.status()["featured"])

    def test_unfeature_goes_back_to_what_was_on(self):
        self.step()
        self.d.feature("c", True); self.step(0.1)
        self.d.feature("c", False)
        dec = self.step(0.1)
        self.assertEqual("a", dec.target)
        self.assertIsNone(dec.held)

    def test_feature_steers_in_manual(self):
        self.d.set_mode("manual")
        self.step()
        self.d.feature("b", True)
        self.assertEqual("b", self.step(0.1).target)
        self.d.feature("b", False)
        self.assertEqual("a", self.step(0.1).target)

    def test_a_logo_tap_from_the_ipad_ends_every_feature_and_shows_the_logo(self):
        self.step(); self.d.feature("c", True); self.step(0.1)
        self.assertEqual(["c"], self.d.featured())
        self.d.tap("logo"); dec = self.step(0.1)
        self.assertEqual([], self.d.featured()); self.assertTrue(dec.logo)                  # the director always has priority
        self.assertIsNone(dec.held)

    def test_a_logo_tap_ends_two_features_but_a_feature_pressed_after_it_still_works(self):
        self.step(); self.d.feature("b", True); self.d.feature("c", True); self.step(0.1)
        self.d.tap("logo"); self.step(0.1); self.assertEqual([], self.d.featured())
        self.d.feature("c", True); self.assertEqual("c", self.step(0.1).target)

    # the owner, 2026-11-22: "guests should not override auto backdrop. Or ANY time it's on backdrop ... it means we don't want any
    # video". Feature me is refused while the backdrop shows (the quiet, or the logo tapped); the iPad can still pick anyone.
    def test_feature_is_refused_while_auto_backdrop_shows(self):
        self.step()
        self.assertTrue(self.step(1.0, silent=True).logo)
        self.d.feature("b", True)
        dec = self.step(0.1, silent=True)
        self.assertTrue(dec.logo)
        self.assertEqual([], self.d.featured())
        self.assertEqual(["b"], self.d.take_refused())
        self.assertEqual([], self.d.take_refused())                    # said once

    def test_feature_is_refused_while_the_logo_is_tapped_on(self):
        self.step(); self.d.tap("logo"); self.step(0.1)
        self.d.feature("c", True)
        self.assertTrue(self.step(0.1).logo)
        self.assertEqual([], self.d.featured())

    def test_a_featured_phone_leaves_the_air_when_the_quiet_brings_the_backdrop(self):
        self.step(); self.d.feature("c", True)
        self.assertEqual("c", self.step(0.1).held)
        dec = self.step(0.1, silent=True)
        self.assertTrue(dec.logo)
        self.assertIsNone(dec.held)
        self.assertEqual([], self.d.featured())

    def test_the_ipad_still_beats_the_backdrop_and_a_feature_works_while_its_camera_shows(self):
        self.step(); self.assertTrue(self.step(1.0, silent=True).logo)
        self.d.hold("b"); self.assertEqual("b", self.step(0.1, silent=True).target)      # a finger always wins
        self.d.release("b", keep=True); dec = self.step(0.1, silent=True)
        self.assertFalse(dec.logo)                                      # a quick tap: that camera shows for one interval
        self.d.feature("c", True)
        self.assertEqual("c", self.step(0.1, silent=True).target)      # the stage is not on the backdrop, so Feature me works

    def test_an_ipad_tap_on_another_camera_ends_the_feature(self):
        self.step()
        self.d.feature("c", True); self.step(0.1)
        self.d.tap("b")
        dec = self.step(0.1)
        self.assertEqual("b", dec.target)
        self.assertIsNone(dec.held)
        self.assertEqual([], self.d.status()["featured"])

    def test_a_tap_on_the_featured_camera_keeps_it_featured(self):
        self.step()
        self.d.feature("c", True); self.step(0.1)
        self.d.tap("c"); self.step(0.1)
        self.assertEqual(["c"], self.d.status()["featured"])

    def test_a_featured_phone_that_disappears_is_dropped(self):
        self.step()
        self.d.feature("c", True); self.step(0.1)
        dec = self.step(0.1, available=["a", "b"])
        self.assertEqual("a", dec.target)
        self.assertEqual([], self.d.status()["featured"])

    def test_feature_on_a_phone_that_is_not_available_is_ignored(self):
        self.step()
        self.d.feature("z", True)
        self.assertEqual("a", self.step(0.1).target)
        self.assertEqual([], self.d.status()["featured"])

    def test_two_featured_phones_alternate_every_quarter_interval(self):
        self.step()
        self.d.feature("b", True); self.step(0.1)
        self.d.feature("c", True)
        self.assertEqual("c", self.step(0.1).target)          # the newest goes on at once
        dec = self.step(1.0)
        self.assertEqual("c", dec.target)
        self.assertIn("b", dec.streaming)                     # the other holder stays warm
        self.assertEqual("b", self.step(0.6).target)          # 1.5 s after c landed
        self.assertEqual("b", self.step(1.0).target)
        self.assertEqual("c", self.step(0.6).target)

    def test_a_feature_and_an_ipad_hold_alternate(self):
        self.step()
        self.d.feature("b", True); self.step(0.1)
        self.d.hold("c"); self.assertEqual("c", self.step(0.1).target)
        self.assertEqual("b", self.step(1.6).target)
        self.d.release("c")                                    # let go of c: only the feature is left
        self.assertEqual("b", self.step(0.1).target)
        self.assertEqual("b", self.step(10).target)

    def test_two_fingers_on_two_tiles_alternate_and_let_go_of_one_keeps_the_other(self):
        self.step()
        self.d.hold("b"); self.step(0.1)
        self.d.hold("c"); self.assertEqual("c", self.step(0.1).target)
        self.assertEqual("b", self.step(1.6).target)
        self.assertEqual("c", self.step(1.6).target)
        self.d.release("c")
        self.assertEqual("b", self.step(0.1).target)
        self.d.release("b")
        self.assertEqual("a", self.step(0.1).target)          # back to what was on before the first finger

    def test_letting_go_of_the_last_finger_with_a_feature_left_stays_on_the_feature(self):
        self.step()
        self.d.hold("c"); self.step(0.1)
        self.d.feature("b", True); self.step(0.1)
        self.d.release()                                        # all fingers up
        self.assertEqual("b", self.step(0.1).target)
        self.d.feature("b", False)
        self.assertEqual("a", self.step(0.1).target)

    def test_a_feature_on_the_camera_already_on_air_just_keeps_it(self):
        self.step()
        self.d.feature("a", True)
        self.assertEqual("a", self.step(30).target)
        self.d.feature("a", False)
        self.assertNotEqual("a", self.step(0.1).target)          # letting go leaves the phone at once (2026-11-30), it does not linger

    def test_a_repeated_feature_on_then_off_still_leaves_the_phone(self):
        self.step()
        self.d.feature("c", True); self.step(0.1)
        self.step(4.0); self.d.feature("c", True); self.step(0.1)   # the phone says on twice (seen live 2026-11-30)
        self.d.feature("c", False)
        dec = self.step(0.1)
        self.assertNotEqual("c", dec.target)
        self.assertIsNone(dec.held)

    def test_letting_go_leaves_the_phone_in_auto_after_it_came_on_by_rotation(self):
        self.step()
        while self.d.target != "b":
            self.step(1.0)
        self.d.feature("b", True); self.step(0.1)
        self.step(10)
        self.d.feature("b", False)
        self.assertNotEqual("b", self.step(0.1).target)


class Zoom(Base):
    """Hold on the program view: the on-air phone zooms its stream; the scene never changes until the zoom-out has finished."""

    def test_zoom_freezes_auto_rotation(self):
        self.step()
        self.assertEqual("a", self.d.zoom_on())
        self.assertEqual("a", self.step(30).target)
        self.assertIsNone(self.d.status()["next_cut_in"])

    def test_the_scene_waits_for_the_zoom_out_then_a_fresh_interval_starts(self):
        self.step()
        self.d.zoom_on(); self.step(10)
        self.d.zoom_off(ramp_s=4.0)
        self.assertEqual("a", self.step(3.9).target)          # still easing out
        self.assertEqual("a", self.step(0.2).target)          # done: a fresh interval
        self.assertEqual("a", self.step(5.0).target)
        self.assertEqual("b", self.step(1.0).target)

    def test_after_a_zoom_out_the_scene_stays_a_while_longer(self):
        """A person was just driving the picture: auto/smart do not cut the moment the zoom-out ends (one more interval)."""
        self.step()
        self.d.zoom_on(); self.step(10)
        self.d.zoom_off(ramp_s=1.5, stay_s=6.0)
        self.assertEqual("a", self.step(1.4).target)
        self.assertEqual("a", self.step(5.0).target)          # past the ramp, inside the extra stay
        self.assertEqual("a", self.step(1.2).target)          # stay over: a fresh interval starts here
        self.assertEqual("a", self.step(5.0).target)
        self.assertEqual("b", self.step(1.5).target)

    def test_zoom_freezes_the_logo(self):
        self.step()
        self.d.zoom_on()
        self.assertFalse(self.step(5, silent=True).logo)

    def test_zoom_freezes_taking_turns(self):
        self.step()
        self.d.hold("b"); self.step(0.1); self.d.hold("c"); self.step(0.1)
        self.d.zoom_on()
        self.assertEqual("c", self.step(10).target)

    def test_a_tap_ends_the_zoom_and_cuts(self):
        self.step()
        self.d.zoom_on(); self.step(1)
        self.d.tap("b")
        dec = self.step(0.1)
        self.assertEqual("b", dec.target)
        self.assertEqual("a", self.d.take_unzoom())          # the app tells a to drop its crop
        self.assertIsNone(self.d.take_unzoom())
        self.assertIsNone(self.d.zoomed)

    def test_a_feature_ends_the_zoom(self):
        self.step()
        self.d.zoom_on(); self.step(1)
        self.d.feature("c", True)
        self.assertEqual("c", self.step(0.1).target)

    def test_no_zoom_on_the_logo_or_nothing(self):
        self.assertIsNone(self.d.zoom_on())                   # nothing on air yet
        self.step()
        self.step(1.0, silent=True)
        self.assertIsNone(self.d.zoom_on())                   # the logo is on air


class ScreenShares(Base):
    """Session 4 (2026-11-22): a computer's screen share. Never picked by the rotation. "Backdrop in silence" shows instead of the
    backdrop in the quiet; "Show while playing" is what Auto stays on (and comes back to) while the band plays. Tapping a share holds it."""
    AV = ["a", "b", "c", "s"]

    def setUp(self):
        super().setUp()
        self.d.set_kept_out({"s"})                    # the app keeps every guest (and so every share) out of the rotation

    def go(self, dt=0.0, silent=False, available=None):
        return self.step(dt, available=available or self.AV, silent=silent)

    def tap(self, angle):                            # what the iPad sends for a quick tap: a finger down, then up with keep
        self.d.hold(angle); self.go(0.05); self.d.release(angle, keep=True); return self.go(0.05)

    def test_the_rotation_never_picks_a_share(self):
        self.d.set_screens({"s": "backdrop"})
        seen = {self.go(6.1 if i else 0).target for i in range(8)}
        self.assertNotIn("s", seen)

    def test_a_backdrop_share_shows_instead_of_the_backdrop_in_the_quiet(self):
        self.d.set_screens({"s": "backdrop"})
        self.go()
        dec = self.go(0.1, silent=True)
        self.assertEqual("s", dec.target)
        self.assertFalse(dec.logo)

    def test_a_backdrop_share_in_the_quiet_can_be_zoomed_and_stays_while_zoomed(self):
        self.d.set_screens({"s": "backdrop"})
        self.go()
        self.go(0.1, silent=True)
        self.assertEqual("s", self.d.zoom_on())
        self.assertEqual("s", self.go(30, silent=False).target)     # the band plays again: the zoomed share holds still

    def test_without_a_share_the_quiet_still_shows_the_backdrop(self):
        self.go()
        self.assertTrue(self.go(0.1, silent=True).logo)

    def test_when_the_band_plays_again_the_backdrop_share_goes_and_the_camera_that_was_up_comes_back(self):
        self.d.set_screens({"s": "backdrop"})
        self.go(); self.assertEqual("b", self.go(6.1).target)
        self.assertEqual("s", self.go(0.1, silent=True).target)
        self.go(20, silent=True)
        dec = self.go(0.1)
        self.assertEqual("b", dec.target)
        self.assertFalse(dec.logo)

    def test_a_backdrop_share_that_never_lands_falls_back_to_the_backdrop(self):
        self.d.set_screens({"s": "backdrop"})
        self.go()
        self.d.update(available=self.AV, current="a", silent=True)
        dec = self.step(3.5, available=self.AV, current="a", silent=True)
        self.assertNotEqual("s", dec.target)
        self.assertTrue(dec.logo)

    def test_a_playing_share_is_on_while_the_band_plays_and_stays_on(self):
        self.d.set_screens({"s": "playing"})
        self.assertEqual("s", self.go().target)
        for _ in range(5):
            self.assertEqual("s", self.go(6.1).target)

    def test_a_playing_share_gives_way_to_the_backdrop_in_the_quiet_then_comes_back(self):
        self.d.set_screens({"s": "playing"})
        self.go()
        self.assertTrue(self.go(0.1, silent=True).logo)
        self.assertEqual("s", self.go(0.1).target)

    def test_a_tapped_camera_has_one_interval_then_the_playing_share_is_back(self):
        self.d.set_screens({"s": "playing"})
        self.go()
        self.assertEqual("b", self.tap("b").target)
        self.assertEqual("b", self.go(5.0).target)
        self.assertEqual("s", self.go(1.2).target)

    def test_the_playing_share_is_warmed_up_before_a_tapped_camera_hands_back(self):
        self.d.set_screens({"s": "playing"})
        self.go(); self.tap("b")
        self.assertEqual("s", self.go(4.5).next)

    def test_tapping_a_share_in_auto_holds_it_past_the_interval(self):
        self.d.set_screens({"s": "backdrop"})
        self.go()
        self.assertEqual("s", self.tap("s").target)
        for _ in range(4):
            self.assertEqual("s", self.go(6.1).target)

    def test_a_tapped_share_stays_on_through_the_quiet(self):
        self.d.set_screens({"s": "playing"})
        self.d.set_mode("manual"); self.go()
        self.tap("s")
        dec = self.go(0.1, silent=True)
        self.assertEqual("s", dec.target); self.assertFalse(dec.logo)

    def test_tapping_a_camera_ends_the_held_share_and_auto_carries_on(self):
        self.d.set_screens({"s": "backdrop"})
        self.go(); self.tap("s")
        self.assertEqual("c", self.tap("c").target)
        self.assertEqual("a", self.go(6.1).target)

    def test_tapping_the_logo_ends_the_held_share(self):
        self.d.set_screens({"s": "backdrop"})
        self.go(); self.tap("s")
        self.d.tap("logo")
        self.assertTrue(self.go(0.1).logo)

    def test_a_held_share_that_stops_lets_auto_carry_on(self):
        self.d.set_screens({"s": "backdrop"})
        self.go(); self.tap("s")
        self.d.set_screens({})
        self.assertNotEqual("s", self.go(0.1, available=["a", "b", "c"]).target)

    def test_after_the_quiet_a_playing_share_comes_straight_back_not_the_old_camera_first(self):
        av = self.AV + ["t"]
        self.d.set_kept_out({"s", "t"}); self.d.set_screens({"s": "backdrop", "t": "playing"})
        self.go(available=av)
        self.assertEqual("s", self.go(0.1, silent=True, available=av).target)
        self.clock.t += 0.1
        dec = self.d.update(available=av, current="s", silent=False)
        self.assertEqual("t", dec.target)

    def test_no_countdown_to_the_next_cut_while_a_share_is_on(self):
        self.d.set_screens({"s": "playing"})
        self.go()
        self.assertIsNone(self.d.status()["next_cut_in"])
