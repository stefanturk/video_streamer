"""A sampling profiler for the running app (2026-12-11): which of its threads use the CPU, and in which functions. Read from /proc where
there is one (the Pi); the clock and the thread CPU reader are injectable so the tests run anywhere."""
import threading
import time
import unittest

from vsapp import profiler


def burn_cpu_here(stop):
    while not stop.is_set():
        sum(i * i for i in range(2000))


def sleep_here(stop):
    while not stop.is_set():
        time.sleep(0.01)


def calls_the_library_here(stop):
    import json
    blob = {"a": list(range(300))}
    while not stop.is_set():
        json.loads(json.dumps(blob))


class ProfilerTests(unittest.TestCase):
    def test_a_busy_thread_is_named_with_the_function_that_burns_and_a_sleeping_one_is_not_reported_busy(self):
        stop = threading.Event()
        a = threading.Thread(target=burn_cpu_here, args=(stop,), name="burner", daemon=True)
        b = threading.Thread(target=sleep_here, args=(stop,), name="sleeper", daemon=True)
        a.start(); b.start()
        try:
            r = profiler.sample(secs=0.6, interval=0.01, thread_cpu=profiler.fake_thread_cpu({"burner": 1.0, "sleeper": 0.0}))
        finally:
            stop.set()
        by = {t["thread"]: t for t in r["threads"]}
        self.assertIn("burner", by)
        self.assertGreater(by["burner"]["cpu_pct"], 90)
        self.assertEqual("burn_cpu_here", by["burner"]["top"][0]["function"])
        self.assertGreater(by["burner"]["top"][0]["pct"], 50)
        self.assertLess(by.get("sleeper", {"cpu_pct": 0})["cpu_pct"], 5)
        self.assertEqual("burner", r["threads"][0]["thread"])                      # busiest first
        self.assertGreater(r["samples"], 10)

    def test_a_hot_spot_inside_the_standard_library_names_the_app_function_that_called_it(self):
        stop = threading.Event()
        a = threading.Thread(target=calls_the_library_here, args=(stop,), name="caller", daemon=True)
        a.start()
        try:
            r = profiler.sample(secs=0.6, interval=0.01, thread_cpu=profiler.fake_thread_cpu({"caller": 1.0}))
        finally:
            stop.set()
        top = {t["thread"]: t for t in r["threads"]}["caller"]["top"]
        self.assertTrue(any(x["via"].startswith("calls_the_library_here") for x in top), top)

    def test_without_proc_the_cpu_numbers_are_none_and_nothing_raises(self):
        r = profiler.sample(secs=0.1, interval=0.01, thread_cpu=lambda: None)
        self.assertIsNone(r["cpu_known"] or None)
        self.assertIn("threads", r)

    def test_the_asked_time_is_capped(self):
        self.assertEqual(profiler.MAX_SECS, profiler.clamp_secs(10 ** 6))
        self.assertEqual(1.0, profiler.clamp_secs(-5))
        self.assertEqual(7.0, profiler.clamp_secs("7"))
        self.assertEqual(profiler.DEFAULT_SECS, profiler.clamp_secs("abc"))


if __name__ == "__main__":
    unittest.main()
