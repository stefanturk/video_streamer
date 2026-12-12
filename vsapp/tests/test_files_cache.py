"""The Files sheet used to re-run the slow scan of every recorded show on every look, every 2 s while open (2026-12-11: 0.5-6 s each on a
busy Pi). Now the scan result is served at once and refreshed in the background; an action that needs the truth now asks for it fresh."""
import threading
import time
import unittest


class FilesCacheTests(unittest.TestCase):
    def setUp(self):
        from vsapp.tests.test_app import AppTests
        self.t = AppTests("setUp"); self.t.setUp(); self.addCleanup(self.t.tearDown)
        self.app = self.t.app
        self.calls = 0
        self.gate = threading.Event(); self.gate.set()

        def slow():
            self.calls += 1
            self.gate.wait(5)
            return [{"id": f"s{self.calls}", "title": "x", "state": "todo", "when": "", "video": [], "audio": {}, "length_s": None}]
        self.app.shows_view = slow

    def ids(self, **kw):
        return [c["id"] for c in self.app.files_view(**kw)["shows"]]

    def test_the_first_full_look_scans_and_the_next_one_does_not_wait(self):
        self.assertEqual(["s1"], self.ids())
        self.gate.clear()                                   # any further scan would now block for seconds
        t0 = time.time()
        self.assertEqual(["s1"], self.ids())                # the old answer, at once
        self.assertLess(time.time() - t0, 1.0)
        self.gate.set()

    def test_an_old_answer_is_refreshed_in_the_background(self):
        self.ids()
        self.app._shows_at = time.time() - 60               # long out of date
        self.assertEqual(["s1"], self.ids())                # still the old one now ...
        for _ in range(50):
            if self.calls >= 2 and self.ids() == ["s2"]:
                break
            time.sleep(0.05)
        self.assertEqual(["s2"], self.ids())                # ... and the new one shortly after
        self.assertEqual(2, self.calls)

    def test_only_one_background_scan_runs_at_a_time(self):
        self.ids()
        self.app._shows_at = 0
        self.gate.clear()
        for _ in range(5):
            self.ids()
        time.sleep(0.2)
        self.assertEqual(2, self.calls)                     # the first scan plus ONE background scan
        self.gate.set()

    def test_an_action_can_ask_for_the_truth_now(self):
        self.ids()
        self.assertEqual(["s2"], self.ids(fresh=True))
        self.assertEqual(2, self.calls)


if __name__ == "__main__":
    unittest.main()
