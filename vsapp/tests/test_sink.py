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

    def test_no_drm_at_all_counts_as_connected(self):
        self.assertTrue(hdmi_connected(os.path.join(tempfile.mkdtemp(), "nope")))   # Mac: let mpv open a window



class WebrtcTests(unittest.TestCase):
    def test_webrtc_feed_copies_the_program_to_mediamtx_over_srt(self):
        c = webrtc_cmd("srt://127.0.0.1:8890", "program")
        self.assertIn("-c:v copy", c); self.assertIn("-f mpegts", c)
        self.assertIn("srt://127.0.0.1:8890?streamid=publish:program", c)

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
