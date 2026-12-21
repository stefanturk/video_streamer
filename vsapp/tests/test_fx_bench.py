import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("fx_bench", os.path.join(HERE, "..", "..", "tools", "fx_bench.py"))
fx = importlib.util.module_from_spec(spec); spec.loader.exec_module(fx)

PS = """  100     1   0:10.00 /Applications/Video Streamer.app/Contents/MacOS/python -m vsapp --port 9200
  101   100   1:01.50 /opt/ffmpeg -i pipe:0 -filter_complex [0:v]null[o] -stats_period 0.02 -f mpegts -
  102   100   0:20.25 /opt/ffmpeg -i srt://x -c copy -f mpegts -
  103   101   0:00.50 /bin/sh -c something
  200     1   9:59.99 /usr/bin/other
garbage line
"""


class FxBenchTests(unittest.TestCase):
    def test_cpu_time_is_read_with_or_without_hours(self):
        self.assertEqual(61.5, fx.cpu_seconds("1:01.50")); self.assertEqual(3661.0, fx.cpu_seconds("1:01:01.00")); self.assertIsNone(fx.cpu_seconds("-"))

    def test_the_program_is_the_app_and_everything_it_started_and_the_stage_is_the_ffmpeg_that_listens_for_commands(self):
        procs = fx.parse_ps(PS)
        self.assertEqual({100, 101, 102, 103, 200}, set(procs))
        self.assertEqual({100, 101, 102, 103}, set(fx.tree(procs, 100)))
        total, stage = fx.cpu_split(procs, 100)
        self.assertAlmostEqual(10.0 + 61.5 + 20.25 + 0.5, total); self.assertAlmostEqual(61.5, stage)

    def test_percent_is_cpu_seconds_over_wall_seconds_of_one_core(self):
        self.assertEqual(150.0, fx.percent(10.0, 25.0, 10.0)); self.assertEqual(0.0, fx.percent(5.0, 4.0, 10.0)); self.assertEqual(0.0, fx.percent(1, 2, 0))

    def test_the_health_history_becomes_samples_and_the_worst_is_taken(self):
        live = {"columns": ["t", "lag_logo_s", "q_engine_s"], "rows": [[1, 0.1, 0.0], [2, 0.7, None], [3, None, 0.2]]}
        s = fx.samples_of(live)
        self.assertEqual(0.7, fx.worst(s, "lag_logo_s")); self.assertEqual(0.2, fx.worst(s, "q_engine_s")); self.assertIsNone(fx.worst(s, "nope"))

    def test_the_table_has_a_row_per_effect_and_a_dash_for_what_could_not_be_read(self):
        out = fx.table([{"name": "Warp", "cpu": 120.5, "stage": 90.0, "late": 0.25, "queue": 3.0}, {"name": "(none)", "cpu": 40.0, "stage": None, "late": None, "queue": None}])
        lines = out.splitlines()
        self.assertEqual(4, len(lines)); self.assertIn("Warp", lines[2]); self.assertIn("120.5", lines[2]); self.assertIn("-", lines[3])


if __name__ == "__main__":
    unittest.main()
