"""vsapp/showfile.py: show.json, what every file of a set is called on the 2TB (2026-11-25). The Pi decides; the Mac's filer obeys."""
import json
import os
import tempfile
import unittest

from vsapp import showfile


def put(root, rel, data=b"x", mtime=None):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.show = os.path.join(self.d, "20261124-214024")
        put(self.show, "usb.ts", mtime=100); put(self.show, "usb-2.ts", mtime=200); put(self.show, "guest-ab12.ts", mtime=150)
        for ch in (7, 8, 11, 12, 14):
            put(self.show, f"20261124-214024 Audio/Ch{ch:02d}.wav")
        put(self.show, "20261124-214024 Audio/Ch11-2.wav"); put(self.show, "20261124-214024 Audio/gaps.log"); put(self.show, "20261124-214024 Audio/audio-dropped.json")
        put(self.show, "vs-manifest.json"); put(self.show, "manifest.json")
        self.phone = put(self.d, "phones/pixel-8a-28ed/VS_20261124_214030.mp4")

    def build(self, **kw):
        args = dict(band="Other Band", where="Boom Boom Room", shows_folder="Other Band Shows", set_name="2026-11-24 Boom Boom Room",
                    cameras={"usb": "USB camera", "guest-ab12": "Sam", "pixel-8a-28ed": "Front", "moto-x": "Moto"},
                    desk={"11": "KICK", "12": "SNARE"}, start=1795930824.0, stop=1795933410.0,
                    extras={"Phones/pixel-8a-28ed/VS_20261124_214030.mp4": self.phone},
                    direct=[("moto-x", "VS_20261124_214031.mp4", 1795930831.0)])
        args.update(kw)
        return showfile.build("20261124-214024", self.show, **args)

    def test_the_set_says_who_and_where(self):
        j = self.build()
        self.assertEqual({"v": 1, "id": "20261124-214024", "set": "2026-11-24 Boom Boom Room", "band": "Other Band", "where": "Boom Boom Room",
                          "shows_folder": "Other Band Shows"}, {k: j[k] for k in ("v", "id", "set", "band", "where", "shows_folder")})

    def test_cameras_by_name_with_ts_repackaged_as_mp4(self):
        f = self.build()["files"]
        self.assertEqual({"to": "Video/USB camera.mp4", "kind": "camera", "remux": True}, f["usb.ts"])
        self.assertEqual("Video/USB camera 2.mp4", f["usb-2.ts"]["to"])            # the second clip, later in time
        self.assertEqual("Video/Sam.mp4", f["guest-ab12.ts"]["to"])
        self.assertEqual({"to": "Video/Front.mp4", "kind": "phone"}, f["Phones/pixel-8a-28ed/VS_20261124_214030.mp4"])

    def test_a_phone_file_that_went_straight_to_the_mac_is_named_too(self):
        self.assertEqual({"to": "Video/Moto.mp4", "kind": "phone"}, self.build()["direct"]["moto-x/VS_20261124_214031.mp4"])

    def test_channels_by_the_desks_names_and_the_show_mix_as_one_full_show_file(self):
        f = self.build()["files"]
        self.assertEqual({"to": "Audio/11 KICK.wav", "kind": "channel", "usb": 11}, f["20261124-214024 Audio/Ch11.wav"])
        self.assertEqual("Audio/11 KICK 2.wav", f["20261124-214024 Audio/Ch11-2.wav"]["to"])
        self.assertEqual("Audio/14 CH 4.wav", f["20261124-214024 Audio/Ch14.wav"]["to"])
        self.assertEqual({"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "L"}, f["20261124-214024 Audio/Ch07.wav"])
        self.assertEqual("R", f["20261124-214024 Audio/Ch08.wav"]["side"])
        self.assertEqual("Audio/gaps.log", f["20261124-214024 Audio/gaps.log"]["to"])
        self.assertEqual({"to": "Audio/audio-dropped.json", "kind": "note"}, f["20261124-214024 Audio/audio-dropped.json"])      # which silent channels were left out, and why

    # --- 2026-12-02 (shared audio map, step 3): the set says which channels were its show mix and its inputs ---------------------
    def test_the_show_mix_is_the_channels_the_set_was_recorded_with(self):
        for ch in (9, 10):
            put(self.show, f"20261124-214024 Audio/Ch{ch:02d}.wav")
        f = self.build(mix=[9, 10])["files"]
        self.assertEqual({"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "L"}, f["20261124-214024 Audio/Ch09.wav"])
        self.assertEqual({"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "R"}, f["20261124-214024 Audio/Ch10.wav"])
        self.assertEqual({"to": "Audio/More channels/07 USB 7.wav", "kind": "extra", "usb": 7}, f["20261124-214024 Audio/Ch07.wav"])

    def test_a_one_channel_show_mix_is_the_whole_full_show(self):
        f = self.build(mix=[7])["files"]
        self.assertEqual({"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "M"}, f["20261124-214024 Audio/Ch07.wav"])
        self.assertEqual("extra", f["20261124-214024 Audio/Ch08.wav"]["kind"])

    # --- 2026-12-03 (the owner: one copy of the stream): the USB camera's mp4 carries it -> no separate Full Show file ----------------
    def test_a_two_channel_input_files_its_pair_as_the_stream(self):
        for ch in (1, 2):
            put(self.show, f"20261124-214024 Audio/Ch{ch:02d}.wav")
        f = self.build(mix=[1, 2], inputs=[])["files"]
        self.assertEqual({"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "L"}, f["20261124-214024 Audio/Ch01.wav"])
        self.assertEqual("R", f["20261124-214024 Audio/Ch02.wav"]["side"])

    def test_with_the_usb_camera_mp4_carrying_the_stream_there_is_no_full_show_file(self):
        os.remove(os.path.join(self.show, "usb.ts")); os.remove(os.path.join(self.show, "usb-2.ts"))
        put(self.show, "usb.mp4", mtime=100)                              # the Pi's deskmux made it, with the show mix inside
        f = self.build()["files"]
        for rel in ("20261124-214024 Audio/Ch07.wav", "20261124-214024 Audio/Ch08.wav"):
            self.assertEqual("note", f[rel]["kind"], rel)                   # kept, out of sight, never a visible second copy
            self.assertTrue(f[rel]["to"].startswith(showfile.HIDDEN + "stream/"), f[rel]["to"])
            self.assertTrue(f[rel]["carried"])
        self.assertFalse([v for v in f.values() if v["to"] == "Full Show Audio Stream.wav"])

    def test_a_plugged_in_camera_with_another_name_is_a_usb_camera_by_the_recorders_manifest(self):
        """2026-12-13: known by being plugged in ("usb": true in manifest.json), not by a name like usb2."""
        os.remove(os.path.join(self.show, "usb.ts")); os.remove(os.path.join(self.show, "usb-2.ts"))
        put(self.show, "fisheye.mp4", mtime=100)
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"fisheye": {"file": "fisheye.ts", "usb": True}, "guest-ab12": {"file": "guest-ab12.ts", "usb": False}}}, fh)
        f = self.build()["files"]
        self.assertTrue(f["20261124-214024 Audio/Ch07.wav"].get("carried"))      # its .mp4 carries the stream
        put(self.show, "fisheye2.ts", mtime=100)                               # a second plugged-in camera, still a .ts
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"fisheye": {"usb": True}, "fisheye2": {"usb": True}}}, fh)
        self.assertEqual("mix", self.build()["files"]["20261124-214024 Audio/Ch07.wav"]["kind"])

    def test_one_usb_clip_still_without_its_sound_means_the_full_show_is_filed(self):
        os.remove(os.path.join(self.show, "usb.ts"))
        put(self.show, "usb.mp4", mtime=100)                              # usb-2.ts is still a .ts: deskmux has not (or could not) done it
        f = self.build()["files"]
        self.assertEqual("mix", f["20261124-214024 Audio/Ch07.wav"]["kind"])

    def test_the_usb_mp4_already_sent_and_cleared_still_counts_as_carrying_the_stream(self):
        os.remove(os.path.join(self.show, "usb.ts")); os.remove(os.path.join(self.show, "usb-2.ts"))
        f = self.build(gone=["usb.mp4"])["files"]
        self.assertTrue(f["20261124-214024 Audio/Ch07.wav"].get("carried"))

    def test_a_usb_camera_still_waiting_for_its_sound_leaves_the_full_show_to_be_filed(self):
        f = self.build()["files"]                                          # usb.ts: no mp4 yet
        self.assertEqual("mix", f["20261124-214024 Audio/Ch07.wav"]["kind"])

    def test_only_the_sets_inputs_go_in_the_multitrack(self):
        f = self.build(inputs=[11, 12])["files"]
        self.assertEqual("channel", f["20261124-214024 Audio/Ch12.wav"]["kind"])
        self.assertEqual({"to": "Audio/More channels/14 CH 4.wav", "kind": "extra", "usb": 14}, f["20261124-214024 Audio/Ch14.wav"])

    def test_with_no_channel_list_given_it_is_as_before(self):
        self.assertEqual(self.build(), self.build(mix=[7, 8], inputs=list(range(11, 33))))

    def test_the_pis_own_notes_go_out_of_sight(self):
        f = self.build()["files"]
        self.assertEqual(".video_streamer/vs-manifest.json", f["vs-manifest.json"]["to"])
        self.assertEqual(".video_streamer/manifest.json", f["manifest.json"]["to"])
        self.assertNotIn("show.json", f)

    def test_missing_desk_names_are_said(self):
        self.assertTrue(self.build(desk={})["desk_names_missing"])
        self.assertFalse(self.build()["desk_names_missing"])

    def test_files_already_sent_and_cleared_from_the_pi_are_still_named(self):
        """2026-11-25: last night's videos left the Pi before show.json existed; the Mac still needs their names."""
        os.remove(os.path.join(self.show, "usb.ts"))
        f = self.build(gone=["usb.ts", "Phones/pixel-7a-e071/VS_20261124_214031.mp4", "20261124-214024 Audio/Ch13.wav"])["files"]
        self.assertEqual("Video/USB camera.mp4", f["usb.ts"]["to"])
        self.assertEqual("Video/pixel-7a-e071.mp4", f["Phones/pixel-7a-e071/VS_20261124_214031.mp4"]["to"])
        self.assertEqual("Audio/13 CH 3.wav", f["20261124-214024 Audio/Ch13.wav"]["to"])

    def test_other_usb_channels_are_kept_out_of_the_multitrack(self):
        # 2026-11-25: one test set also recorded USB 1-6 and 9-10 (main mix, the lights' beat feed): kept, but not where
        # movie_maker and the Ableton loader look (one level of the Audio folder)
        put(self.show, "20261124-214024 Audio/Ch01.wav"); put(self.show, "20261124-214024 Audio/Ch09.wav")
        f = self.build()["files"]
        self.assertEqual("Audio/More channels/01 USB 1.wav", f["20261124-214024 Audio/Ch01.wav"]["to"])
        self.assertEqual("Audio/More channels/09 USB 9.wav", f["20261124-214024 Audio/Ch09.wav"]["to"])

    def test_write_is_atomic_and_read_back(self):
        j = self.build()
        showfile.write(self.show, j)
        self.assertEqual(j, showfile.read(self.show))
        self.assertEqual([], [n for n in os.listdir(self.show) if n.endswith(".tmp")])
        self.assertIsNone(showfile.read(self.d))


class KeepSentTests(unittest.TestCase):
    def test_a_sent_and_cleared_file_keeps_its_name_and_new_ones_number_around_it(self):
        old = {"files": {"a.ts": {"to": "Video/Front.mp4", "kind": "camera"}, "b.ts": {"to": "Video/Front 2.mp4", "kind": "camera"}}, "direct": {}}
        new = {"files": {"b.ts": {"to": "Video/Front.mp4", "kind": "camera"}, "c.ts": {"to": "Video/Front 2.mp4", "kind": "camera"}}, "direct": {}}
        got = showfile.keep_sent(old, new)["files"]
        self.assertEqual("Video/Front.mp4", got["a.ts"]["to"])                    # gone from the Pi: kept as sent
        self.assertNotEqual(got["b.ts"]["to"].lower(), "video/front.mp4")
        self.assertEqual(3, len({v["to"].lower() for v in got.values()}))

    def test_nothing_changed_is_the_same_file(self):
        j = {"files": {"a.ts": {"to": "Video/Front.mp4", "kind": "camera"}}, "direct": {}}
        self.assertEqual(j, showfile.keep_sent(j, j))


class SetNamesTests(unittest.TestCase):
    def test_sets_of_one_night_and_band_folder_number_in_start_order(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        t0 = datetime(2026, 11, 24, 21, 0, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp() - 1795930000
        sets = {"b": {"start": 200.0 + 1795930000 + t0, "band": "Other Band", "where": "Boom Boom Room"},
                "a": {"start": 100.0 + 1795930000 + t0, "band": "Other Band", "where": "Boom Boom Room"},
                "c": {"start": 300.0 + 1795930000 + t0, "band": "Another Band", "where": "Boom Boom Room"}}
        got = showfile.set_names(sets, lambda band: f"{band} Shows")
        self.assertEqual(("Other Band Shows", "2026-11-24 Boom Boom Room"), got["a"])
        self.assertEqual(("Other Band Shows", "2026-11-24 Boom Boom Room 2"), got["b"])
        self.assertEqual(("Another Band Shows", "2026-11-24 Boom Boom Room"), got["c"])


if __name__ == "__main__":
    unittest.main()
