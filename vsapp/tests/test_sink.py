import os
import tempfile
import time
import unittest

import socket

from vsapp.engine import Engine, Sink, hdmi_connected, port_open, webrtc_cmd


class SinkReadyTests(unittest.TestCase):
    def _run(self, ready):
        out = os.path.join(tempfile.mkdtemp(), "out")
        s = Sink("hdmi", f"sh -c 'cat > {out}'", ready=ready, ready_every=0.1)
        s.start(); self.addCleanup(s.close)
        for _ in range(10):
            s.write(b"x" * 188); time.sleep(0.05)
        return s, out

    def test_no_tv_means_no_player_is_started(self):
        s, out = self._run(lambda: False)
        self.assertIsNone(s.proc)
        self.assertFalse(os.path.exists(out))
        self.assertGreater(s.bytes, 0)            # still counted, so the iPad sees the program is flowing

    def test_player_starts_once_a_tv_is_plugged_in(self):
        plugged = {"on": False}
        s, out = self._run(lambda: plugged["on"])
        self.assertIsNone(s.proc)
        plugged["on"] = True
        for _ in range(10):
            s.write(b"x" * 188); time.sleep(0.05)
        self.assertIsNotNone(s.proc)

    def test_hdmi_connected_reads_the_drm_status_files(self):
        d = tempfile.mkdtemp()
        for name, st in (("card1-HDMI-A-1", "disconnected"), ("card1-HDMI-A-2", "disconnected"), ("card1-Writeback-1", "unknown")):
            os.makedirs(os.path.join(d, name)); open(os.path.join(d, name, "status"), "w").write(st + "\n")
        self.assertFalse(hdmi_connected(d))
        open(os.path.join(d, "card1-HDMI-A-2", "status"), "w").write("connected\n")
        self.assertTrue(hdmi_connected(d))

    def test_hdmi_force_runs_the_player_with_no_tv_detected(self):
        from unittest import mock
        with mock.patch("vsapp.engine.hdmi_connected", return_value=False):      # no TV anywhere
            e = Engine(hdmi_cmd="cat >/dev/null")
            self.assertFalse(e.sinks["hdmi"].ready())
            e.hdmi_force = True
            self.assertTrue(e.sinks["hdmi"].ready())

    def test_hdmi_off_stops_the_player_even_with_a_tv_detected(self):
        from unittest import mock
        with mock.patch("vsapp.engine.hdmi_connected", return_value=True):
            e = Engine(hdmi_cmd="cat >/dev/null")
            self.assertTrue(e.sinks["hdmi"].ready())
            e.hdmi_mode = "off"
            self.assertFalse(e.sinks["hdmi"].ready())
            e.hdmi_mode = "on"
            self.assertTrue(e.sinks["hdmi"].ready())

    def test_a_running_player_is_killed_when_hdmi_goes_off(self):
        s = Sink("hdmi", "cat >/dev/null", ready=lambda: self.on, ready_every=0.0)
        self.on = True; s.start(); s.write(b"x" * 100)
        for _ in range(50):
            if s.proc is not None: break
            time.sleep(0.05)
        p = s.proc; self.assertIsNotNone(p)
        self.on = False; s.write(b"y" * 100); time.sleep(1.0)
        self.assertIsNotNone(p.poll()); s.close()

    def test_no_drm_at_all_counts_as_connected(self):
        self.assertTrue(hdmi_connected(os.path.join(tempfile.mkdtemp(), "nope")))   # Mac: let mpv open a window



class WebrtcTests(unittest.TestCase):
    def test_webrtc_feed_copies_the_program_to_mediamtx_over_srt(self):
        c = webrtc_cmd("srt://127.0.0.1:8890", "program")
        self.assertIn("-c:v copy", c); self.assertIn("-f mpegts", c)
        self.assertIn("srt://127.0.0.1:8890?streamid=publish:program", c)

    def test_webrtc_sound_goes_out_as_it_is_made_not_in_lumps(self):
        """2026-11-30 Pi lab: with ffmpeg's default 0.7 s mux delay the Opus sound left in ~0.1 s lumps (held 0.245 s vs 0.148 s), and a
        browser playing with sound holds the picture back to match it."""
        c = webrtc_cmd("srt://127.0.0.1:8890", "program")
        self.assertIn("-muxdelay 0", c); self.assertIn("-flush_packets 1", c)
        self.assertLess(c.index("-muxdelay 0"), c.index("srt://"))

    def test_webrtc_cmd_over_local_udp_for_the_mac(self):
        # the Mac's Homebrew ffmpeg has no libsrt: MediaMTX takes the program as UDP MPEG-TS there instead
        c = webrtc_cmd("udp://127.0.0.1:8891", "program")
        self.assertIn("-c:v copy", c); self.assertIn("-f mpegts", c)
        self.assertIn("udp://127.0.0.1:8891?pkt_size=1316", c)
        self.assertNotIn("streamid", c)

    def test_engine_has_a_webrtc_sink_only_when_asked_and_only_feeds_a_running_mediamtx(self):
        self.assertNotIn("webrtc", Engine().sinks)
        e = Engine(webrtc_srt="srt://127.0.0.1:8890")
        self.assertIn("webrtc", e.sinks)
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); self.addCleanup(srv.close)
        self.assertTrue(port_open("127.0.0.1", srv.getsockname()[1]))
        self.assertFalse(port_open("127.0.0.1", 1))


if __name__ == "__main__":
    unittest.main()


class HealthCountingTests(unittest.TestCase):
    """2026-11-24: how much picture each player holds is counted (frames given minus the frames it reports written)."""

    def frames(self, n):
        from vsapp.tests.test_lagprobe import cont, video_start
        return [video_start() + cont() for _ in range(n)]

    def wait(self, cond, t=5.0):
        end = time.time() + t
        while time.time() < end and not cond():
            time.sleep(0.05)
        return cond()

    def test_the_hls_and_webrtc_players_report_their_progress(self):
        from vsapp.engine import hls_cmd
        self.assertIn("-progress pipe:1", hls_cmd("/tmp/x")); self.assertIn("-progress pipe:1", webrtc_cmd("srt://127.0.0.1:8890"))

    def test_frames_given_minus_frames_written_is_the_players_delay(self):
        import sys
        script = "import sys; sys.stdin.buffer.read(1); print('frame=3', flush=True); sys.stdin.buffer.read()"
        s = Sink("webrtc", f"{sys.executable} -c \"{script}\" -progress pipe:1"); s.start(); self.addCleanup(s.close)
        for f in self.frames(33):
            s.write(f)
        self.assertTrue(self.wait(lambda: s.lag_s() is not None and s.frames.frames == 33))
        self.assertAlmostEqual(1.0, s.lag_s())                                # 30 frames held = 1 s at 30 fps

    def test_a_player_that_keeps_dying_is_counted(self):
        import sys
        s = Sink("hls", f"{sys.executable} -c pass"); s.start(); self.addCleanup(s.close)
        seen = []; s.on_respawn = seen.append
        for f in self.frames(40):
            s.write(f); time.sleep(0.03)
        self.assertTrue(self.wait(lambda: s.respawns >= 1, 6))
        self.assertIn("hls", seen)

    def test_queued_bytes_go_up_and_come_down(self):
        s = Sink("x", None)
        s.write(b"a" * 100); s.write(b"b" * 50)
        self.assertEqual(150, s.q_bytes)
        s.start(); self.addCleanup(s.close)
        self.assertTrue(self.wait(lambda: s.q_bytes == 0))

    def test_engine_health_names_each_stage(self):
        e = Engine()
        h = e.health()
        for k in ("engine_q_frames", "in_backlog_s", "prog_bytes", "logo", "mux", "sinks"):
            self.assertIn(k, h)
