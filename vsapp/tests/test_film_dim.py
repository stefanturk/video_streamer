"""film.html: the "still for 10 s" dim saves the phone's battery without touching what is sent (2026-12-13)."""
import os
import re
import unittest

SRC = open(os.path.join(os.path.dirname(__file__), "..", "ui", "film.html")).read()


class FilmDimTests(unittest.TestCase):
    def test_the_dimmer_is_solid_black_so_an_oled_screen_draws_nothing(self):
        css = re.search(r"#dimmer \{[^}]*\}", SRC).group(0)
        self.assertIn("background: #000", css)
        self.assertNotIn("rgba(0,0,0,.93)", css)

    def test_the_preview_is_not_drawn_while_dimmed_but_keeps_playing_for_the_camera_and_the_checks(self):
        paint = SRC[SRC.index("function paint()"):SRC.index("(function paintLoop()")]
        self.assertIn('v.style.visibility = dimmedNow ? "hidden" : ""', paint)      # hidden, not paused or removed: the track and the photos still read it
        self.assertNotIn("v.pause()", SRC)
        self.assertNotIn("v.srcObject = null", paint)

    def test_the_page_repaints_once_a_second_while_dimmed_and_four_times_a_second_otherwise(self):
        self.assertNotIn("setInterval(paint, 250)", SRC)
        self.assertRegex(SRC, r"setTimeout\(paintLoop, dimmedNow \? 1000 : 250\)")

    def test_a_movement_wakes_the_screen_at_once_not_at_the_next_slow_repaint(self):
        handler = SRC[SRC.index('addEventListener("devicemotion"'):SRC.index("hasMotion = true")]
        self.assertIn("if (dimmedNow) paint()", handler)

    def test_the_red_on_air_frame_still_shows_over_the_dimmer(self):
        self.assertLess(SRC.index("#dimmer {"), SRC.index("body.air::after") + 10 ** 6)
        z_dim = int(re.search(r"#dimmer \{[^}]*z-index: (\d+)", SRC).group(1))
        z_air = int(re.search(r"body\.air::after \{[^}]*z-index: (\d+)", SRC).group(1))
        self.assertGreater(z_air, z_dim)

    def test_what_is_sent_is_not_changed(self):
        self.assertIn("maxBitrate = 3000000", SRC)
        self.assertIn("frameRate: {ideal: 30}", SRC)


if __name__ == "__main__":
    unittest.main()
