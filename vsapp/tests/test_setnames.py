"""vsapp/setnames.py: the names a set and its files get on the 2TB, always on the Pacific clock (the owner, 2026-11-25)."""
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from vsapp import setnames as sn

LA = ZoneInfo("America/Los_Angeles")


def t(s):
    """'2026-11-24 21:40' on the Pacific wall clock -> epoch seconds."""
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=LA).timestamp()


class ClockTests(unittest.TestCase):
    def test_the_night_is_the_pacific_date_and_a_set_after_midnight_belongs_to_the_night_before(self):
        self.assertEqual("2026-11-24", sn.night_date(t("2026-11-24 21:40")))
        self.assertEqual("2026-11-24", sn.night_date(t("2026-11-25 01:30")))
        self.assertEqual("2026-11-25", sn.night_date(t("2026-11-25 06:00")))

    def test_summer_is_the_wall_clock_too(self):
        self.assertEqual("21:40", sn.pacific(t("2026-07-04 21:40")).strftime("%H:%M"))

    def test_the_title_reads_like_a_person(self):
        self.assertEqual("Tue 24 Nov, 21:40", sn.title(t("2026-11-24 21:40")))


class SafeTests(unittest.TestCase):
    def test_finder_unsafe_characters_go_and_long_names_are_cut(self):
        self.assertEqual("AC-DC - live", sn.safe("AC/DC : live"))
        self.assertEqual("hidden", sn.safe("..hidden"))
        self.assertEqual("a b", sn.safe("  a \t  b  "))
        self.assertEqual(80, len(sn.safe("x" * 200)))
        self.assertEqual("", sn.safe(None))


class FolderTests(unittest.TestCase):
    def test_the_set_is_named_by_where_else_by_band_else_unnamed(self):
        at = t("2026-11-24 21:40")
        self.assertEqual("2026-11-24 Boom Boom Room", sn.set_folder(at, "The Band", "Boom Boom Room"))
        self.assertEqual("2026-11-24 The Band", sn.set_folder(at, "The Band", ""))
        self.assertEqual("2026-11-24 Unnamed set", sn.set_folder(at, "", None))

    def test_a_second_set_of_the_same_night_gets_a_number(self):
        at = t("2026-11-24 22:40")
        self.assertEqual("2026-11-24 Boom Boom Room 2", sn.set_folder(at, "The Band", "Boom Boom Room", taken={"2026-11-24 Boom Boom Room"}))
        self.assertEqual("2026-11-24 Boom Boom Room 3", sn.set_folder(at, "The Band", "Boom Boom Room", taken={"2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room 2"}))

    def test_the_bands_folder(self):
        self.assertEqual("Another Band Shows", sn.shows_folder("Another Band"))
        self.assertEqual("The Band Shows", sn.shows_folder("The Band", "The Band Shows"))
        self.assertEqual("Unnamed sets", sn.shows_folder(""))


class FileNameTests(unittest.TestCase):
    def test_cameras_by_their_name_and_a_second_clip_gets_a_number_in_time_order(self):
        got = sn.video_names([("b", "Front", 20.0, ".mp4"), ("a", "Front", 10.0, ".mp4"), ("u", "USB camera", 5.0, ".mp4"),
                              ("m", "Moto", 7.0, ".MOV")])
        self.assertEqual({"a": "Front.mp4", "b": "Front 2.mp4", "u": "USB camera.mp4", "m": "Moto.mov"}, got)

    def test_two_cameras_with_one_name_never_collide(self):
        got = sn.video_names([("a", "Phone", 1.0, ".mp4"), ("b", "phone", 2.0, ".mp4")])
        self.assertEqual({"Phone.mp4", "phone 2.mp4"}, set(got.values()))

    def test_channels_keep_the_usb_number_then_the_desks_name(self):
        self.assertEqual("11 KICK.wav", sn.channel_name(11, "KICK"))
        self.assertEqual("14 CH 4.wav", sn.channel_name(14, ""))            # unnamed: the desk's own default
        self.assertEqual("11 KICK 2.wav", sn.channel_name(11, "KICK", part=2))
        self.assertEqual("12 Vox-Lead.wav", sn.channel_name(12, "Vox/Lead"))
        self.assertEqual(4, sn.input_of(14))
        self.assertIsNone(sn.input_of(7))


if __name__ == "__main__":
    unittest.main()
