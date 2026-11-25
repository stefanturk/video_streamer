import shutil
import tempfile
import unittest

from vsapp.health import SERIES, HealthMonitor


class FakeSink:
    def __init__(self):
        self.on_respawn = None


class FakeEngine:
    def __init__(self):
        self.sinks = {"hls": FakeSink(), "webrtc": FakeSink()}
        self.h = {"engine_q_frames": 15, "in_backlog_s": 0.1, "prog_bytes": 0, "current": "usb", "logo": None,
                  "mux": {"lag_s": 0.2, "q_bytes": 0, "restarts": 0, "bypassed": False},
                  "sinks": {"hls": {"lag_s": 0.3, "q_bytes": 0, "pid": None}, "webrtc": {"lag_s": 0.4, "q_bytes": 1_000_000, "pid": None}}}

    def health(self):
        return self.h


class Mono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class HealthMonitorTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.e = FakeEngine(); self.mono = Mono()
        self.m = HealthMonitor(self.e, self.d, read_rig=lambda: {"load": 2.5, "temp_c": 50.0}, mtx_api=None,
                               proc_root=self.d + "/noproc", mono=self.mono)
        self.addCleanup(self.m.tm.close)

    def step(self, prog_bytes_per_s=1_000_000):
        self.mono.t += 1.0
        self.e.h["prog_bytes"] += prog_bytes_per_s
        return self.m.sample()

    def test_every_series_is_sampled_and_stages_are_reported(self):
        v = self.step()
        self.assertEqual(set(SERIES), set(v))
        self.assertEqual((0.1, 0.2, 0.3, 0.4), (v["lag_in_s"], v["lag_mux_s"], v["lag_hls_s"], v["lag_webrtc_s"]))
        self.assertEqual(0.5, v["q_engine_s"])                     # 15 frames at 30 fps
        self.assertEqual((2.5, 50.0), (v["load1"], v["temp_c"]))

    def test_queued_bytes_become_seconds_at_the_programs_own_rate(self):
        self.step(); v = self.step(1_000_000)
        self.assertEqual(1.0, v["q_webrtc_s"])                     # 1 MB queued, the program runs at 1 MB/s
        self.assertEqual(8000.0, v["prog_kbps"])

    def test_a_stage_running_late_is_an_event_once_and_catching_up_is_another(self):
        self.step()
        self.e.h["sinks"]["webrtc"]["lag_s"] = 4.0
        self.step(); self.step()
        self.e.h["sinks"]["webrtc"]["lag_s"] = 0.2
        self.step()
        kinds = [(e[1], e[3]) for e in self.m.live()["events"]]
        self.assertEqual([("LATE", "the WebRTC sender is 4.0 s behind"), ("ON-TIME", "the WebRTC sender caught up (0.2 s)")], kinds)

    def test_viewers_report_and_the_worst_one_counts_until_they_go_quiet(self):
        self.m.viewer({"id": "ipad", "page": "control", "mode": "webrtc", "lag_s": 4.8, "buffer_s": 4.1, "fps": 30}, "192.168.8.104")
        self.m.viewer({"id": "tv", "page": "watch", "mode": "hls", "lag_s": 2.0, "buffer_s": 1.5, "fps": 24}, "192.168.8.50")
        v = self.step()
        self.assertEqual((4.8, 4.1, 24, 2), (v["viewer_lag_s"], v["viewer_buffer_s"], v["viewer_fps"], v["viewers"]))
        self.assertEqual({"ipad", "tv"}, {x["page"] and k for k, x in self.m.viewers.items()})
        self.mono.t += 20
        self.assertEqual(0, self.step()["viewers"])

    def test_bad_viewer_numbers_are_dropped_not_stored(self):
        self.m.viewer({"id": "x", "lag_s": "lots", "buffer_s": 1e99, "fps": None}, "1.2.3.4")
        v = self.step()
        self.assertIsNone(v["viewer_lag_s"]); self.assertIsNone(v["viewer_buffer_s"])

    def test_a_player_restart_is_an_event(self):
        self.e.sinks["hls"].on_respawn("hls")
        self.assertEqual("PLAYER-RESTART", self.m.live()["events"][0][1])

    def test_live_carries_the_latest_numbers_and_the_viewers(self):
        self.m.viewer({"id": "ipad", "lag_s": 1.0}, "1.2.3.4")
        self.step()
        d = self.m.live()
        self.assertIn("latest", d); self.assertEqual("ipad", next(iter(self.m.viewers)))
        self.assertNotIn("t", d["viewers"][0])


class FirstSampleTests(unittest.TestCase):
    def test_a_sample_moments_after_the_last_gives_no_cpu_rather_than_a_huge_one(self):
        """2026-11-24 on the Pi: the first sample came milliseconds after start and said the app used 414,000 % of a core."""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        mono = Mono()
        m = HealthMonitor(FakeEngine(), None, read_rig=lambda: {}, mtx_api=None, proc_root=d, mono=mono)
        sum(i * i for i in range(300000))                     # some CPU used between start and the first sample
        mono.t += 0.001
        v = m.sample()
        self.assertIsNone(v["cpu_app"]); self.assertIsNone(v["cpu_short_jobs"])
        mono.t += 1.0
        self.assertIsNotNone(m.sample()["cpu_app"])


if __name__ == "__main__":
    unittest.main()
