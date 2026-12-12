import os
import tempfile
import unittest

from vsapp.webcam import find_webcams


class FindWebcamsTests(unittest.TestCase):
    def test_only_the_capture_node_of_each_camera_counts(self):
        d = tempfile.mkdtemp()
        for n in ("usb-HDMI_3.0_USB_Camera_X-video-index0", "usb-HDMI_3.0_USB_Camera_X-video-index1", "usb-Other-video-index0"):
            open(os.path.join(d, n), "w").close()
        got = find_webcams(d)
        self.assertEqual([os.path.join(d, "usb-HDMI_3.0_USB_Camera_X-video-index0"), os.path.join(d, "usb-Other-video-index0")], got)

    def test_no_directory_or_an_empty_one_is_no_camera(self):
        self.assertEqual([], find_webcams("/nonexistent/by-id"))
        self.assertEqual([], find_webcams(tempfile.mkdtemp()))


if __name__ == "__main__":
    unittest.main()


class ScanTests(unittest.TestCase):
    class _App:
        def __init__(self): self.calls = []
        def usb_seen(self, dev): self.calls.append(("seen", dev))
        def usb_gone(self, dev): self.calls.append(("gone", dev))

    def test_it_reports_a_camera_each_scan_and_forgets_it_only_after_two_empty_scans(self):
        from vsapp.webcam import Scanner
        app, found = self._App(), [["/dev/a"]]
        sc = Scanner(app, find=lambda: found[0])
        sc.scan(); sc.scan()
        found[0] = []
        sc.scan()                                   # one empty scan: a USB hiccup, not an unplug
        self.assertEqual([("seen", "/dev/a")] * 2, app.calls)
        sc.scan()
        self.assertEqual(("gone", "/dev/a"), app.calls[-1])
        sc.scan(); sc.scan()
        self.assertEqual(1, [c for c in app.calls if c[0] == "gone"].__len__())     # told once

    def test_every_camera_is_reported_and_each_is_forgotten_on_its_own(self):
        from vsapp.webcam import Scanner
        app, found = self._App(), [["/dev/a", "/dev/b"]]
        sc = Scanner(app, find=lambda: found[0])
        sc.scan()
        self.assertEqual([("seen", "/dev/a"), ("seen", "/dev/b")], app.calls)
        found[0] = ["/dev/a"]; app.calls.clear()
        sc.scan(); sc.scan()
        self.assertEqual([("seen", "/dev/a"), ("seen", "/dev/a"), ("gone", "/dev/b")], app.calls)
        found[0] = ["/dev/a", "/dev/b"]; app.calls.clear(); sc.scan()
        self.assertIn(("seen", "/dev/b"), app.calls)                    # plugged back in: back again
        found[0] = []; app.calls.clear(); sc.scan(); sc.scan()
        self.assertEqual({("gone", "/dev/a"), ("gone", "/dev/b")}, {c for c in app.calls if c[0] == "gone"})

    def test_the_unplug_delay_is_in_scans_so_a_faster_scan_keeps_the_same_patience(self):
        from vsapp.webcam import Scanner
        app, found = self._App(), [["/dev/a"]]
        sc = Scanner(app, find=lambda: found[0], gone_after=7)          # every 3 s: 21 s, as 2 scans were at every 10 s
        sc.scan(); found[0] = []; app.calls.clear()
        for _ in range(6): sc.scan()
        self.assertEqual([], app.calls)
        sc.scan()
        self.assertEqual([("gone", "/dev/a")], app.calls)

    def test_a_pinned_device_is_used_without_looking(self):
        from vsapp.webcam import Scanner
        app = self._App()
        Scanner(app, find=lambda: [], pinned="avfoundation:0").scan()
        self.assertEqual([("seen", "avfoundation:0")], app.calls)


class ReviveTests(unittest.TestCase):
    """2026-11-29: after a Pi reboot the camera dongle sometimes never shows up (its hub port reads 'not attached') until its port is
    power-cycled. The scanner does that once the camera has been missing for a minute."""

    class _App:
        def usb_seen(self, dev): pass
        def usb_gone(self, dev): pass

    def _scanner(self, found, port=("2-2.3", 4), recording=lambda: False):
        from vsapp.webcam import Scanner
        self.t, self.cycled, self.saved = [0.0], [], []
        return Scanner(self._App(), find=lambda: found[0], revive=lambda p: self.cycled.append(p), recording=recording,
                       saved_port=lambda: port, save_port=self.saved.append, clock=lambda: self.t[0])

    def test_a_camera_missing_for_a_minute_gets_its_port_power_cycled_once(self):
        sc = self._scanner([[]])
        sc.scan(); self.assertEqual([], self.cycled)
        self.t[0] = 61; sc.scan(); sc.scan()
        self.assertEqual([("2-2.3", 4)], self.cycled)

    def test_a_camera_that_shows_up_in_time_is_left_alone(self):
        found = [[]]
        sc = self._scanner(found)
        sc.scan(); self.t[0] = 30; found[0] = ["/dev/cam"]; sc.scan(); self.t[0] = 400; found[0] = []; sc.scan(); sc.scan()
        self.assertEqual([], self.cycled)                       # it was here: an unplug later is not this problem

    def test_one_retry_after_another_minute_then_never_again(self):
        sc = self._scanner([[]])
        for t in (61, 130, 200, 400, 4000):
            self.t[0] = t; sc.scan()
        self.assertEqual([("2-2.3", 4)] * 2, self.cycled)

    def test_nothing_is_cycled_while_recording_but_it_is_afterwards(self):
        rec = [True]
        sc = self._scanner([[]], recording=lambda: rec[0])
        self.t[0] = 100; sc.scan()
        self.assertEqual([], self.cycled)
        rec[0] = False; sc.scan()
        self.assertEqual(1, len(self.cycled))

    def test_with_no_remembered_port_nothing_happens(self):
        sc = self._scanner([[]], port=None)
        self.t[0] = 500; sc.scan()
        self.assertEqual([], self.cycled)

    def test_a_revive_that_blows_up_does_not_stop_the_scanner(self):
        from vsapp.webcam import Scanner
        sc = Scanner(self._App(), find=lambda: [], revive=lambda p: 1 / 0, saved_port=lambda: ("2-2.3", 4), clock=lambda: 100.0)
        sc.scan()                                                # no exception out

    def test_the_port_a_camera_was_seen_on_is_remembered(self):
        found = [["/dev/v4l/by-id/x-video-index0"]]
        sc = self._scanner(found, port=None)                      # none remembered yet
        sc.port_of = lambda dev: ("2-2.3", 4)
        sc.scan()
        self.assertEqual([("2-2.3", 4)], self.saved)

    def test_usb_port_of_reads_the_hub_and_port_from_a_sysfs_name(self):
        from vsapp.webcam import usb_port_of
        self.assertEqual(("2-2.3", 4), usb_port_of("/sys/devices/platform/scb/fd500000.pcie/pci0000:00/0000:00:00.0/0000:01:00.0/usb2/2-2/2-2.3/2-2.3.4/2-2.3.4:1.0/video4linux/video0"))
        self.assertEqual(("1-1", 2), usb_port_of("/sys/x/usb1/1-1/1-1.2/1-1.2:1.0/video4linux/video3"))
        self.assertIsNone(usb_port_of("/sys/devices/platform/bcm2835-codec/video4linux/video10"))


class PortSettingTests(unittest.TestCase):
    def test_the_remembered_port_survives_a_restart(self):
        from vsapp.app import DEFAULTS
        self.assertIn("usb_cam_port", DEFAULTS)                  # App._load keeps only DEFAULTS keys (the hdmi_mode lesson)
