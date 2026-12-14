"""film.html: "turn your phone sideways" applies only to a device that can be turned (a phone or tablet), never to a tall narrow computer window."""
import json
import os
import re
import shutil
import subprocess
import unittest

UI = os.path.join(os.path.dirname(__file__), "..", "ui", "film.html")
NODE = shutil.which("node")


def run(ua, touch, coarse, w, h):
    """The page's own canTurn/landscape lines, run with a pretend browser; returns {canTurn, landscape}."""
    src = open(UI).read()
    block = src[src.index("// canTurn:begin"):src.index("// canTurn:end")]
    isdesk = re.search(r"^const isDesktop = .*$", src, re.M).group(0)
    js = ("const navigator = %s; const matchMedia = q => ({matches: %s}); const innerWidth = %d, innerHeight = %d;\n%s\n%s\n"
          "console.log(JSON.stringify({canTurn, landscape: landscape()}));"
          % (json.dumps({"userAgent": ua, "maxTouchPoints": touch}), "true" if coarse else "false", w, h, isdesk, block))
    return json.loads(subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout)


MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Safari/605.1.15"
PHONE = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/126 Mobile Safari/537.36"
IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"


@unittest.skipUnless(NODE, "node not installed")
class TurnTests(unittest.TestCase):
    def test_phone_upright_must_turn(self):
        r = run(PHONE, 5, True, 400, 850); self.assertEqual((True, False), (r["canTurn"], r["landscape"]))
        r = run(IPHONE, 5, True, 390, 800); self.assertEqual((True, False), (r["canTurn"], r["landscape"]))

    def test_phone_sideways_is_fine(self):
        r = run(PHONE, 5, True, 850, 400); self.assertEqual((True, True), (r["canTurn"], r["landscape"]))

    def test_a_tall_narrow_mac_window_is_never_asked_to_turn(self):
        r = run(MAC, 0, False, 420, 900); self.assertEqual((False, True), (r["canTurn"], r["landscape"]))

    def test_an_ipad_that_says_mac_still_counts_as_turnable(self):
        r = run(MAC, 5, True, 820, 1180); self.assertEqual((True, False), (r["canTurn"], r["landscape"]))
        r = run(MAC, 5, True, 1180, 820); self.assertEqual((True, True), (r["canTurn"], r["landscape"]))

    def test_a_square_split_screen_window_does_not_pause_the_camera(self):
        r = run(PHONE, 5, True, 600, 600); self.assertTrue(r["landscape"])

    def test_the_turn_overlay_and_gravity_use_the_same_rule(self):
        s = open(UI).read()
        self.assertIn("refGrav = canTurn && landscape()", s); self.assertIn("!refGrav && canTurn && landscape()", s)
        self.assertIn("const turn = stream && !landscape()", s)


if __name__ == "__main__":
    unittest.main()
