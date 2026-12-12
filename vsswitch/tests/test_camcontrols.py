"""A USB camera's own settings (zoom, fixed frame rate) are put back every time its reader starts (2026-12-11): the camera forgets them
whenever it is unplugged or the Pi restarts. The table is keyed by a piece of the camera's /dev/v4l/by-id name (its serial number), with
"default" applying to every camera first."""
import unittest

from vsswitch.run import apply_camera_controls, camera_controls_for

DEV = "/dev/v4l/by-id/usb-USB_Cam_Manufacturer_HDMI_USB_Camera_abc123-video-index0"
TABLE = {"default": {"exposure_dynamic_framerate": 0}, "abc123": {"zoom_absolute": 25}}


class CameraControlsTests(unittest.TestCase):
    def test_default_then_the_camera_named_by_its_serial(self):
        self.assertEqual([("exposure_dynamic_framerate", 0), ("zoom_absolute", 25)], camera_controls_for(TABLE, DEV))

    def test_another_camera_only_gets_the_default(self):
        self.assertEqual([("exposure_dynamic_framerate", 0)], camera_controls_for(TABLE, "/dev/v4l/by-id/usb-other_xyz-video-index0"))

    def test_a_specific_entry_beats_the_default(self):
        t = {"default": {"zoom_absolute": 0}, "abc123": {"zoom_absolute": 25}}
        self.assertEqual([("zoom_absolute", 25)], camera_controls_for(t, DEV))

    def test_no_table_or_nonsense_means_nothing_to_set(self):
        for t in (None, {}, [], "x", {"abc123": "zoom"}, {"abc123": {"zoom_absolute": "big"}}, {"abc123": {"zoom;rm": 1}}):
            self.assertEqual([], camera_controls_for(t, DEV), t)

    def test_each_control_is_its_own_v4l2_call_so_an_unknown_one_cannot_stop_the_rest(self):
        calls = []
        apply_camera_controls(DEV, [("zoom_absolute", 25), ("nope", 1), ("exposure_dynamic_framerate", 0)],
                              run=lambda argv, **kw: calls.append(argv) or (1 if "nope=1" in argv[-1] else 0))
        self.assertEqual([["v4l2-ctl", "-d", DEV, "--set-ctrl=zoom_absolute=25"],
                          ["v4l2-ctl", "-d", DEV, "--set-ctrl=nope=1"],
                          ["v4l2-ctl", "-d", DEV, "--set-ctrl=exposure_dynamic_framerate=0"]], calls)

    def test_a_crashing_tool_never_stops_the_camera_starting(self):
        def boom(argv, **kw):
            raise OSError("no v4l2-ctl")
        apply_camera_controls(DEV, [("zoom_absolute", 25)], run=boom)


class AppHandsTheTableToTheEngine(unittest.TestCase):
    def test_a_fresh_app_asks_every_camera_for_a_fixed_frame_rate(self):
        from vsapp.tests.test_app import AppTests
        t = AppTests("setUp"); t.setUp(); self.addCleanup(t.tearDown)
        self.assertEqual({"exposure_dynamic_framerate": 0}, t.app.engine.usb_controls["default"])
        self.assertIn(("exposure_dynamic_framerate", 0), camera_controls_for(t.app.engine.usb_controls, DEV))


if __name__ == "__main__":
    unittest.main()
