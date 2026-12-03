"""2026-12-03: a guest's iPhone 12.5.8 (Safari 12) could not start its camera and the Start button did nothing. vendor/filmcam.js used
`??`, Safari 12 cannot parse it, so FilmCam was never defined and film.html stopped before it set the button's handler (the Pi's log said
"SyntaxError: Unexpected token '?' @filmcam.js:48" then "Can't find variable: FilmCam"). The pages and scripts a guest's phone loads must
stay in the syntax Safari 12 reads: no `??` and no `?.`."""
import os
import re
import unittest

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")
GUEST_FILES = ["film.html", "share.html", "watch.html", "send.html", "video.html",
               "vendor/filmcam.js", "vendor/clientlog.js", "vendor/program.js", "vendor/qrcode.js"]
NEWER = re.compile(r"\?\?|\?\.(?!\d)")


class OldSafariSyntaxTests(unittest.TestCase):
    def test_guest_pages_and_scripts_use_no_nullish_or_optional_chaining(self):
        bad = []
        for name in GUEST_FILES:
            with open(os.path.join(UI, name), encoding="utf-8") as fh:
                for n, line in enumerate(fh, 1):
                    code = re.sub(r"^\s*//.*$", "", line)
                    if NEWER.search(code):
                        bad.append("%s:%d: %s" % (name, n, line.strip()[:100]))
        self.assertEqual([], bad, "Safari 12 (an iPhone on iOS 12) cannot read these")

    def test_film_page_says_so_when_filmcam_did_not_load(self):
        page = open(os.path.join(UI, "film.html"), encoding="utf-8").read()
        self.assertIn('typeof FilmCam === "undefined"', page)


if __name__ == "__main__":
    unittest.main()
