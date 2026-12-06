"""The Pi announces itself on every network it is on (avahi), the same way a phone control room does, so camera phones find it where
the Video Streamer server does not resolve (the home network). The app's NsdFinder keeps only `_videostreamer._tcp` names starting "videostreamer-"
(app/.../hub/ControlRoomLogic.kt NSD_TYPE / NSD_PREFIX) and uses the port it resolves (9200, HUB_PORT)."""
import os
import unittest
import xml.etree.ElementTree as ET

TOOLS = os.path.join(os.path.dirname(__file__), "..")


class PiAnnouncesItselfTests(unittest.TestCase):
    def setUp(self):
        self.svc = ET.parse(os.path.join(TOOLS, "pi_avahi_videostreamer.service")).getroot()

    def test_it_is_the_name_type_and_port_the_phone_app_looks_for(self):
        self.assertTrue(self.svc.findtext("name").startswith("videostreamer-"))
        s = self.svc.find("service")
        self.assertEqual(s.findtext("type"), "_videostreamer._tcp")
        self.assertEqual(s.findtext("port"), "9200")

    def test_the_installer_puts_it_where_avahi_reads_it(self):
        sh = open(os.path.join(TOOLS, "pi_install.sh")).read()
        self.assertIn("tools/pi_avahi_videostreamer.service", sh)
        self.assertIn("/etc/avahi/services/videostreamer.service", sh)


if __name__ == "__main__":
    unittest.main()
