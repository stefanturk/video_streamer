"""tools/pi_install.sh options, read from the script (it changes the Pi, so it is never run here)."""
import os
import re
import unittest

SH = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pi_install.sh")).read()


class MultitrackOptionTests(unittest.TestCase):
    def test_multitrack_starts_the_desk_channel_recorder_on_the_lights_port(self):
        """2026-11-24: the desk's channels (stage_lighting's VST2 tap, UDP 9411) are recorded beside the video only when vsapp
        has --multitrack-port; the installer had no way to say so."""
        self.assertRegex(SH, r"--multitrack\)\s*MT=1")
        block = re.search(r"if \[ \$MT = 1 \]; then(.*?)\nfi", SH, re.S)
        self.assertIsNotNone(block)
        self.assertIn("--multitrack-port 9411", block.group(1))
        self.assertIn("/tmp/video_streamer.service", block.group(1))


if __name__ == "__main__":
    unittest.main()
