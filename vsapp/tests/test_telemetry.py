import json
import os
import shutil
import struct
import tempfile
import unittest

from vsapp.telemetry import Telemetry


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.clock = Clock()

    def make(self, series=("a", "b")):
        return Telemetry(self.d, list(series), clock=self.clock)

    def test_each_power_on_gets_its_own_folder_with_what_the_columns_are(self):
        t = self.make(); t.close()
        (run,) = os.listdir(self.d)
        meta = json.load(open(os.path.join(self.d, run, "meta.json")))
        self.assertEqual(["a", "b"], meta["series"]); self.assertEqual(1.0, meta["sample_s"])
        self.assertEqual(self.clock.t, meta["t0_wall"])

    def test_one_row_per_sample_and_a_missing_value_is_minus_one(self):
        t = self.make()
        t.sample({"a": 1.5, "b": 2.0}); self.clock.t += 1
        t.sample({"a": 3.0}); self.clock.t += 1
        t.sample({"a": None, "b": 7, "unknown": 9})
        t.close()
        rows = Telemetry.read_samples(os.path.join(self.d, os.listdir(self.d)[0]))
        self.assertEqual([[1.5, 2.0], [3.0, -1.0], [-1.0, 7.0]], rows)

    def test_live_gives_the_samples_since_a_time_with_their_times(self):
        t = self.make()
        for i in range(5):
            t.sample({"a": i}); self.clock.t += 1
        live = t.live(since=self.clock.t - 2.5)
        self.assertEqual([3.0, 4.0], [r[1] for r in live["rows"]])
        self.assertEqual(["t", "a", "b"], live["columns"])
        t.close()

    def test_a_repeated_event_is_one_line_with_a_count(self):
        t = self.make()
        t.event("LOGO-RESTART", 2, "encoder refused"); self.clock.t += 2
        t.event("LOGO-RESTART", 2, "encoder refused again"); self.clock.t += 2
        t.event("SHOW", 1, "show started")
        t.close()
        lines = [json.loads(l) for l in open(os.path.join(self.d, os.listdir(self.d)[0], "events.jsonl"))]
        self.assertEqual(2, len(lines))
        self.assertEqual(("LOGO-RESTART", 2, "encoder refused again"), (lines[0][1], lines[0][4], lines[0][3]))
        self.assertEqual("SHOW", lines[1][1])

    def test_events_far_apart_are_separate_lines(self):
        t = self.make()
        t.event("X", 1, "one"); self.clock.t += 120
        t.event("X", 1, "two"); t.close()
        self.assertEqual(2, len(open(os.path.join(self.d, os.listdir(self.d)[0], "events.jsonl")).readlines()))

    def test_power_ons_older_than_48_hours_of_on_time_are_deleted(self):
        for i, hours in enumerate((30, 30)):       # two earlier runs of 30 h each: together beyond 48 h
            run = os.path.join(self.d, str(1000 + i)); os.makedirs(run)
            json.dump({"t0_wall": 0, "sample_s": 1.0, "series": ["a"]}, open(os.path.join(run, "meta.json"), "w"))
            with open(os.path.join(run, "samples.f32"), "wb") as fh:
                fh.write(struct.pack("<f", 1.0) * (hours * 3600))
        t = self.make(("a",)); t.close()
        self.assertEqual(["1001"], sorted(n for n in os.listdir(self.d) if n.startswith("100")))

    def test_a_torn_last_row_is_ignored(self):
        t = self.make()
        t.sample({"a": 1, "b": 2}); t.close()
        run = os.path.join(self.d, os.listdir(self.d)[0])
        with open(os.path.join(run, "samples.f32"), "ab") as fh:
            fh.write(b"\x00\x00")                  # power cut half way through a row
        self.assertEqual([[1.0, 2.0]], Telemetry.read_samples(run))

    def test_past_power_ons_are_thinned_to_a_few_points(self):
        run = os.path.join(self.d, "999"); os.makedirs(run)
        json.dump({"t0_wall": 100.0, "sample_s": 1.0, "series": ["a"]}, open(os.path.join(run, "meta.json"), "w"))
        with open(os.path.join(run, "samples.f32"), "wb") as fh:
            for i in range(1000):
                fh.write(struct.pack("<f", float(i)))
        open(os.path.join(run, "events.jsonl"), "w").write(json.dumps([5.0, "BOOT", 1, "x", 1]) + "\n")
        t = self.make(("a",))
        past = t.past(max_points=100)
        (p,) = [r for r in past if r["t0_wall"] == 100.0]
        self.assertLessEqual(len(p["rows"]), 100)
        self.assertEqual(999.0, max(r[1] for r in p["rows"]), "a peak survives the thinning")
        self.assertEqual("BOOT", p["events"][0][1])
        t.close()

    def test_no_root_means_nothing_is_written_but_live_still_works(self):
        t = Telemetry(None, ["a"], clock=self.clock)
        t.sample({"a": 2}); t.event("X", 1, "y")
        self.assertEqual([[self.clock.t, 2.0]], t.live(0)["rows"])
        self.assertEqual("X", t.live(0)["events"][0][1])
        t.close()


if __name__ == "__main__":
    unittest.main()
