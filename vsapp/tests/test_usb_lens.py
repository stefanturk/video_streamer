"""The Lens buttons of a USB camera that has its own zoom (2026-12-11): 1x, 1.3x, 1.6x, 2x drive the camera's zoom_absolute, the choice is saved
for that camera (it forgets zoom every replug), and a camera with no zoom gets no Lens buttons."""
import json
import unittest

from vsapp.app import usb_key, usb_lens_for, usb_zoom_for

DEV = "/dev/v4l/by-id/usb-USB_Cam_Manufacturer_HDMI_USB_Camera_c88834180025d783-video-index0"
CTRLS = "                  zoom_absolute 0x009a090d (int)    : min=0 max=50 step=1 default=0 value=0\n"


class LensMathTests(unittest.TestCase):
    def test_the_four_buttons_land_on_the_measured_zoom_values(self):
        self.assertEqual([0, 23, 37, 50], [usb_zoom_for(x, 50) for x in (1, 1.3, 1.6, 2)])

    def test_between_buttons_is_a_straight_line_and_the_ends_hold(self):
        self.assertEqual(0, usb_zoom_for(0.5, 50))
        self.assertEqual(50, usb_zoom_for(3, 50))
        self.assertEqual(round(23 + (37 - 23) / 2), usb_zoom_for(1.45, 50))

    def test_a_camera_with_a_different_range_is_scaled(self):
        self.assertEqual(100, usb_zoom_for(2, 100))
        self.assertEqual(46, usb_zoom_for(1.3, 100))

    def test_the_other_way_picks_the_nearest_button(self):
        self.assertEqual([1.0, 1.3, 1.6, 2.0], [usb_lens_for(z, 50) for z in (0, 23, 37, 50)])
        self.assertEqual(1.3, usb_lens_for(25, 50))

    def test_the_saved_key_is_the_serial_not_the_port(self):
        self.assertEqual("c88834180025d783", usb_key(DEV))
        self.assertEqual("c88834180025d783", usb_key(DEV.replace("index0", "index1")))


class LensCommandTests(unittest.TestCase):
    def setUp(self):
        from vsapp.tests.test_app import AppTests
        self.t = AppTests("setUp"); self.t.setUp(); self.addCleanup(self.t.tearDown)
        self.app = self.t.app
        self.calls = []

        def fake(argv, **kw):
            self.calls.append(argv)
            return CTRLS if "--list-ctrls" in argv else ""
        self.app.v4l2 = fake
        self.app.usb_seen(DEV)
        self.aid = "usb"

    def test_pressing_a_lens_button_sets_the_cameras_zoom(self):
        self.app.command(self.aid, {"cmd": "zoom", "value": 1.6})
        self.assertIn(["v4l2-ctl", "-d", DEV, "--set-ctrl=zoom_absolute=37"], self.calls)

    def test_the_choice_is_saved_for_the_next_start(self):
        self.app.command(self.aid, {"cmd": "zoom", "value": 2})
        self.assertEqual(50, self.app.s["usb_controls"]["c88834180025d783"]["zoom_absolute"])
        self.assertEqual(50, self.app.engine.usb_controls["c88834180025d783"]["zoom_absolute"])
        self.assertEqual({"exposure_dynamic_framerate": 0}, self.app.s["usb_controls"]["default"])     # the default stays

    def test_the_tile_reports_the_lens_it_is_on(self):
        self.app.command(self.aid, {"cmd": "zoom", "value": 1.3})
        self.app._usb_tick_report(self.aid)
        p = self.app.registry.last_of(self.aid)
        self.assertEqual((1.0, 2.0, 1.3), (p["zoom_min"], p["zoom_max"], p["zoom"]))

    def test_a_camera_with_no_zoom_says_so_and_reports_no_lens(self):
        self.app.v4l2 = lambda argv, **kw: "gain 0x00980913 (int) : min=0 max=40\n" if "--list-ctrls" in argv else ""
        self.app._usb_caps.clear()
        with self.assertRaises(ValueError):
            self.app.command(self.aid, {"cmd": "zoom", "value": 2})
        self.app._usb_tick_report(self.aid)
        self.assertNotIn("zoom_max", self.app.registry.last_of(self.aid) or {})

    def test_the_saved_zoom_survives_settings_reload(self):
        self.app.command(self.aid, {"cmd": "zoom", "value": 2})
        with open(self.app.path) as fh:
            saved = json.load(fh)
        self.assertEqual(50, saved["usb_controls"]["c88834180025d783"]["zoom_absolute"])


class LensPageTests(unittest.TestCase):
    def test_the_page_offers_four_buttons_to_a_usb_camera_and_none_without_zoom(self):
        import os
        src = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")).read()
        self.assertIn('a.kind === "usb" ? [1, 1.3, 1.6, 2] : [0.5, 1, 2, 3]', src)
        self.assertIn('(a.kind === "usb" && (a.phone || {}).zoom_max == null) || String(a.id).startsWith("mac-") ? ""', src)
        self.assertIn('if ($("#s_lens")) $("#s_lens").onclick', src)


if __name__ == "__main__":
    unittest.main()
