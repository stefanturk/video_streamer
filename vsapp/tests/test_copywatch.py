import unittest

from vsapp import copywatch as cw


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.c = Clock(); self.m = cw.Meter(self.c)

    def feed(self, secs, total):
        self.c.t += secs; self.m.feed(total)

    def test_bytes_arriving_give_a_recent_rate_and_no_idle_time(self):
        self.feed(0, 0); self.feed(5, 5_000_000); self.feed(5, 10_000_000)
        self.assertAlmostEqual(1_000_000, self.m.rate(), delta=1); self.assertEqual(0.0, self.m.idle_s())
        self.assertFalse(self.m.stalled(True))

    def test_a_total_that_stops_growing_is_stalled_after_twenty_seconds_only_when_a_copy_is_wanted(self):
        self.feed(0, 0); self.feed(5, 1_000_000)
        for _ in range(4): self.feed(5, 1_000_000)
        self.assertGreaterEqual(self.m.idle_s(), 20.0)
        self.assertTrue(self.m.stalled(True)); self.assertFalse(self.m.stalled(False))

    def test_the_rate_is_the_last_thirty_seconds_not_an_average_of_the_whole_copy(self):
        self.feed(0, 0)
        for _ in range(6): self.feed(5, 0 + (_ + 1) * 10_000_000)            # 2 MB/s for the first 30 s
        for _ in range(7): self.feed(5, 60_000_000)                           # then nothing for 35 s
        self.assertEqual(0.0, self.m.rate())
        self.assertIsNone(cw.eta_s(2_000_000_000, self.m.rate(), self.m.stalled(True)))      # no "done in a minute" for 2 GB

    def test_the_rate_is_unknown_until_there_are_a_few_seconds_of_history(self):
        self.feed(0, 0); self.feed(1, 1_000_000)
        self.assertIsNone(self.m.rate())

    def test_a_mac_that_restarted_starts_the_count_again_without_a_negative_rate(self):
        self.feed(0, 0); self.feed(5, 50_000_000); self.feed(5, 90_000_000)
        self.feed(5, 1_000_000)                                              # its counter went back to ~0
        self.assertIsNone(self.m.rate()) if self.m.rate() is None else self.assertGreaterEqual(self.m.rate(), 0.0)
        self.assertEqual(0.0, self.m.idle_s())

    def test_a_new_copy_does_not_inherit_the_quiet_time_of_the_last_one(self):
        self.feed(0, 5); self.feed(40, 5)
        self.assertGreater(self.m.idle_s(), 30)
        self.m.reset(); self.assertEqual(0.0, self.m.idle_s())


class EtaTests(unittest.TestCase):
    def test_the_time_left_comes_from_the_measured_rate_and_is_never_a_guess(self):
        self.assertEqual(100.0, cw.eta_s(100_000_000, 1_000_000, False))
        self.assertIsNone(cw.eta_s(100_000_000, None, False))                   # not measured yet
        self.assertIsNone(cw.eta_s(100_000_000, 5_000, False))                  # a trickle is not a speed
        self.assertIsNone(cw.eta_s(100_000_000, 1_000_000, True))               # stalled: say stalled
        self.assertIsNone(cw.eta_s(0, 1_000_000, False))


class DiagnoseTests(unittest.TestCase):
    BASE = dict(reachable=True, ready=True, free_gb=500.0, floor_gb=20.0, host="showmac.local", resolves_to="192.168.8.130",
                known_ips=["192.168.8.130"], retry_in_s=None, failed_why="", rtt_s=0.05, busy_other=False, rate=0.0)

    def say(self, **kw):
        return cw.diagnose(**{**self.BASE, **kw})

    def test_a_name_pointing_at_an_address_the_mac_no_longer_has_says_so_and_what_is_tried(self):
        code, text = self.say(reachable=False, resolves_to="192.168.68.51", known_ips=["192.168.8.130", "10.0.0.4"])
        self.assertEqual("stale_name", code)
        self.assertIn("192.168.68.51", text); self.assertIn("192.168.8.130", text)

    def test_an_unreachable_mac_with_a_name_that_resolves_fine_says_it_may_be_asleep_or_elsewhere(self):
        code, text = self.say(reachable=False, known_ips=[])
        self.assertEqual("unreachable", code); self.assertIn("showmac.local", text); self.assertIn("another network", text)

    def test_a_drive_that_is_away_or_full_is_named_before_anything_else_about_a_reachable_mac(self):
        self.assertEqual("drive_away", self.say(ready=False)[0])
        code, text = self.say(free_gb=3.0, floor_gb=20.0)
        self.assertEqual("drive_full", code); self.assertIn("3 GB", text)

    def test_a_file_waiting_out_its_retry_says_how_long(self):
        code, text = self.say(retry_in_s=94.2, failed_why="No route to host")
        self.assertEqual("retry_wait", code); self.assertIn("94 s", text); self.assertIn("No route to host", text)

    def test_a_busy_mac_a_very_slow_wifi_and_a_plain_failure_each_have_their_own_words(self):
        self.assertEqual("busy", self.say(busy_other=True)[0])
        code, text = self.say(rtt_s=1.4)
        self.assertEqual("slow_link", code); self.assertIn("1.4 s", text)
        self.assertEqual("failed", self.say(failed_why="the helper stopped answering")[0])
        self.assertEqual("no_data", self.say()[0])


if __name__ == "__main__":
    unittest.main()
