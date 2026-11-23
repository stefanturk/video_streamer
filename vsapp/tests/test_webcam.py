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

    def test_a_pinned_device_is_used_without_looking(self):
        from vsapp.webcam import Scanner
        app = self._App()
        Scanner(app, find=lambda: [], pinned="avfoundation:0").scan()
        self.assertEqual([("seen", "avfoundation:0")], app.calls)
