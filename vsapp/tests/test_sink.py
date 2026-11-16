import os
import tempfile
import time
import unittest

from vsapp.engine import Sink, hdmi_connected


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


if __name__ == "__main__":
    unittest.main()
