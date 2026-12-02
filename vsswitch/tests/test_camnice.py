"""The USB camera's reader runs a little ahead of the rest of the app on the Pi (2026-12-01): frames were lost when phones reconnected and
mediamtx took the CPU. Opt-in through VS_CAM_NICE (the service sets it), so a Mac or a test never changes priority."""
import unittest

from vsswitch.run import cam_nice_prefix


class CamNiceTests(unittest.TestCase):
    def test_off_unless_the_service_asks(self):
        self.assertEqual([], cam_nice_prefix({}))
        self.assertEqual([], cam_nice_prefix({"VS_CAM_NICE": ""}))

    def test_asks_for_a_priority_bump_by_that_many(self):
        self.assertEqual(["nice", "-n", "-3"], cam_nice_prefix({"VS_CAM_NICE": "-3"}, which=lambda c: "/usr/bin/nice"))

    def test_never_lowers_priority_and_ignores_nonsense(self):
        for bad in ("3", "+3", "x", "-99", "0", "-3; rm"):
            self.assertEqual([], cam_nice_prefix({"VS_CAM_NICE": bad}, which=lambda c: "/usr/bin/nice"), bad)

    def test_no_nice_tool_means_no_prefix(self):
        self.assertEqual([], cam_nice_prefix({"VS_CAM_NICE": "-3"}, which=lambda c: None))


if __name__ == "__main__":
    unittest.main()
