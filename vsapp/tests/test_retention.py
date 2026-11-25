"""vsapp/retention.py: which filed recordings a phone or the Pi may clear (2026-11-25, the owner: keep them 30 days, or clear the
oldest when under 30% free; never one that is not filed)."""
import unittest

from vsapp import retention

DAY, NOW, GB = 86400, 2_000_000_000, 10 ** 9


def f(i, age_days, gb=1):
    return {"id": i, "t": NOW - age_days * DAY, "size": gb * GB}


class PickTests(unittest.TestCase):
    def pick(self, files, free=None, total=None, **kw):
        return retention.pick(files, NOW, free_gb=free, total_gb=total, **kw)

    def test_young_files_stay_and_old_ones_go(self):
        self.assertEqual([1], self.pick([f(1, 31), f(2, 29), f(3, 0)], free=80, total=100))

    def test_a_file_exactly_keep_days_old_stays(self):
        self.assertEqual([], self.pick([f(1, 30)], free=80, total=100))

    def test_under_the_free_floor_the_oldest_go_first_and_only_as_many_as_needed(self):
        files = [f(1, 5, 10), f(2, 20, 10), f(3, 10, 10), f(4, 0, 10)]
        self.assertEqual([2], self.pick(files, free=20, total=100))            # the 20-day file brings 20% to 30%: enough
        self.assertEqual([2, 3], self.pick(files, free=15, total=100))         # 15% needs two

    def test_the_newest_day_is_never_cleared_for_space(self):
        self.assertEqual([], self.pick([f(1, 0, 10), f(2, 0.5, 10)], free=5, total=100))

    def test_plenty_of_room_clears_nothing_young(self):
        self.assertEqual([], self.pick([f(1, 29, 10), f(2, 3, 10)], free=70, total=100))

    def test_an_unknown_total_uses_only_age(self):
        self.assertEqual([1], self.pick([f(1, 40), f(2, 2)], free=1, total=None))

    def test_settings_can_change_the_numbers(self):
        self.assertEqual([1], self.pick([f(1, 8), f(2, 2)], free=80, total=100, keep_days=7))
        self.assertEqual([1], self.pick([f(1, 5, 10), f(2, 0, 10)], free=40, total=100, min_free_pct=50))

    def test_files_with_no_time_are_never_picked(self):
        self.assertEqual([], self.pick([{"id": 1, "t": 0, "size": GB}], free=1, total=100))


if __name__ == "__main__":
    unittest.main()
