"""tools/mac_filer.py: each checked file of a set goes to its final name and place on the 2TB (2026-11-25)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", ".."))
import mac_filer as mf

FFMPEG = shutil.which("ffmpeg")
SHOW = {"v": 1, "id": "20261124-214024", "set": "2026-11-24 Venue A", "band": "Rourke", "where": "Venue A", "shows_folder": "Rourke Shows",
        "files": {"usb.ts": {"to": "Video/USB camera.mp4", "kind": "camera", "remux": True},
                  "Phones/pixel-8a/VS_1.mp4": {"to": "Video/Front.mp4", "kind": "phone"},
                  "A Audio/Ch11.wav": {"to": "Audio/11 KICK.wav", "kind": "channel", "usb": 11},
                  "A Audio/Ch07.wav": {"to": "Full Show (desk).wav", "kind": "mix", "side": "L"},
                  "A Audio/Ch08.wav": {"to": "Full Show (desk).wav", "kind": "mix", "side": "R"},
                  "vs-manifest.json": {"to": ".video_streamer/vs-manifest.json", "kind": "note"}},
        "direct": {"moto/VS_2.mp4": {"to": "Video/Moto.mp4", "kind": "phone"}}}


def mono(path, value, frames=1000):
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(3); w.setframerate(48000)
        w.writeframes(value.to_bytes(3, "little", signed=True) * frames)


class FilerTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d)
        self.inbox, self.root = os.path.join(self.d, "inbox"), os.path.join(self.d, "2TB")
        os.makedirs(self.root)
        self.f = mf.Filer(self.root, os.path.join(self.d, "state")) if os.makedirs(os.path.join(self.d, "state")) is None else None
        self.recs, self.n = {}, 0

    def receive(self, pid, name, data=b"x" * 100, path=None):
        p = path or os.path.join(self.inbox, pid, name)
        if path is None:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as fh:
                fh.write(data)
        self.n += 1
        self.recs[f"t{self.n}"] = {"pid": pid, "name": name, "dest": p, "size": os.path.getsize(p), "t": self.n}
        return f"t{self.n}"

    def show_json(self, j=None):
        return self.receive("20261124-214024", "show.json", json.dumps(j or SHOW).encode())

    def at(self, *parts):
        return os.path.join(self.root, "Rourke Shows", "2026-11-24 Venue A", *parts)

    def test_a_file_waits_for_its_sets_show_json_then_goes_to_its_final_name(self):
        t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.assertEqual(0, self.f.file_all(self.recs)); self.assertFalse(self.recs[t].get("filed"))
        self.show_json()
        self.assertEqual(2, self.f.file_all(self.recs))                       # the phone file and show.json itself
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Venue A Video", "Front.mp4")))
        self.assertEqual(self.at("2026-11-24 Venue A Video", "Front.mp4"), self.recs[t]["dest"]); self.assertTrue(self.recs[t]["filed"])
        self.assertTrue(os.path.isfile(self.at("show.json")))

    def test_channels_notes_and_a_phone_that_went_straight_to_the_mac(self):
        self.show_json()
        self.receive("20261124-214024", "A_Audio__Ch11.wav"); self.receive("20261124-214024", "vs-manifest.json"); self.receive("moto", "VS_2.mp4")
        self.f.file_all(self.recs)
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Venue A Audio", "11 KICK.wav")))
        self.assertTrue(os.path.isfile(self.at(".video_streamer", "vs-manifest.json")))
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Venue A Video", "Moto.mp4")))

    def test_the_show_mix_becomes_one_stereo_full_show_once_both_sides_are_here(self):
        self.show_json()
        os.makedirs(os.path.join(self.inbox, "20261124-214024"), exist_ok=True)
        l = os.path.join(self.inbox, "20261124-214024", "A_Audio__Ch07.wav"); mono(l, 1000)
        tl = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=l)
        self.f.file_all(self.recs); self.assertFalse(self.recs[tl].get("filed"))       # waits for the right side
        r = os.path.join(self.inbox, "20261124-214024", "A_Audio__Ch08.wav"); mono(r, -5)
        self.receive("20261124-214024", "A_Audio__Ch08.wav", path=r)
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Venue A Full Show (desk).wav")
        with wave.open(out) as w:
            self.assertEqual((2, 3, 48000, 1000), (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()))
            fr = w.readframes(1)
        self.assertEqual((1000).to_bytes(3, "little", signed=True) + (-5).to_bytes(3, "little", signed=True), fr)
        self.assertFalse(os.path.exists(l)); self.assertTrue(self.recs[tl]["filed"]); self.assertEqual(out, self.recs[tl]["dest"])

    def _pair(self, l_val=1000, r_val=-5):
        self.show_json()
        d = os.path.join(self.inbox, "20261124-214024"); os.makedirs(d, exist_ok=True)
        for n, v in (("A_Audio__Ch07.wav", l_val), ("A_Audio__Ch08.wav", r_val)):
            mono(os.path.join(d, n), v)
        return d

    def test_a_lone_mix_side_says_it_is_waiting_for_its_partner_so_the_pi_does_not_stall_on_it(self):
        d = self._pair()
        t = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=os.path.join(d, "A_Audio__Ch07.wav"))
        self.f.file_all(self.recs)
        self.assertTrue(self.recs[t].get("waiting")); self.assertFalse(self.recs[t].get("filed"))

    def test_a_mix_side_sent_again_after_the_full_show_exists_is_just_filed(self):
        """2026-11-25: the Pi re-sent Ch07 after Ch08 was gone; with no partner it was never filed and the Pi retried for ever."""
        d = self._pair()
        tl = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=os.path.join(d, "A_Audio__Ch07.wav"))
        self.receive("20261124-214024", "A_Audio__Ch08.wav", path=os.path.join(d, "A_Audio__Ch08.wav"))
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Venue A Full Show (desk).wav"); self.assertTrue(os.path.isfile(out))
        again = os.path.join(d, "A_Audio__Ch07.wav"); mono(again, 1000)
        t2 = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=again)
        self.f.file_all(self.recs)
        self.assertTrue(self.recs[t2]["filed"]); self.assertEqual(out, self.recs[t2]["dest"]); self.assertFalse(os.path.exists(again))
        self.assertEqual([os.path.basename(out)], [n for n in os.listdir(os.path.dirname(out)) if "Full Show" in n])   # no "Full Show 2"

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_cameras_ts_is_repackaged_as_mp4_and_checked(self):
        self.show_json()
        src = os.path.join(self.inbox, "20261124-214024", "usb.ts"); os.makedirs(os.path.dirname(src), exist_ok=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", "2", "-c:v", "libx264",
                        "-f", "mpegts", src], check=True)
        t = self.receive("20261124-214024", "usb.ts", path=src)
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Venue A Video", "USB camera.mp4")
        self.assertTrue(os.path.isfile(out)); self.assertFalse(os.path.exists(src)); self.assertEqual(out, self.recs[t]["dest"])

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_ts_with_broken_times_gets_steady_ones_and_keeps_its_original_out_of_sight(self):
        """2026-11-25: the USB camera's .ts from the Venue A sets claimed 26 hours; ffmpeg refused to copy it into an .mp4."""
        self.show_json()
        src = os.path.join(self.inbox, "20261124-214024", "usb.ts"); os.makedirs(os.path.dirname(src), exist_ok=True)
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", "2", "-c:v", "libx264",
                        "-f", "mpegts", src], check=True)
        real = mf.remux
        calls = []
        def first_fails(s, d, ffmpeg="ffmpeg", ffprobe="ffprobe", retime=False):
            calls.append(retime)
            return "ffmpeg refused: Not yet implemented" if not retime else real(s, d, ffmpeg, ffprobe, retime=True)
        mf.remux = first_fails; self.addCleanup(setattr, mf, "remux", real)
        t = self.receive("20261124-214024", "usb.ts", path=src)
        self.f.file_all(self.recs)
        v = self.at("2026-11-24 Venue A Video")
        self.assertEqual([False, True], calls)
        self.assertEqual(["USB camera.mp4"], os.listdir(v))                        # one video file, no .ts or " 2" beside it
        self.assertTrue(os.path.isfile(self.at(".video_streamer", "originals", "USB camera.ts")))
        self.assertTrue(self.recs[t]["filed"])
        # the Pi sends the same .ts again: still one video file
        again = os.path.join(self.inbox, "20261124-214024", "usb_again.ts"); shutil.copyfile(os.path.join(self.at(".video_streamer", "originals", "USB camera.ts")), again)
        self.receive("20261124-214024", "usb.ts", path=again)
        self.f.file_all(self.recs)
        self.assertEqual(["USB camera.mp4"], os.listdir(v))

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_usb_camera_file_gets_the_desk_sound_once(self):
        self.show_json()
        d = os.path.join(self.inbox, "20261124-214024"); os.makedirs(d, exist_ok=True)
        src = os.path.join(d, "usb.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", "2", "-c:v", "libx264",
                        "-f", "mpegts", src], check=True)
        self.receive("20261124-214024", "usb.ts", path=src)
        for n in ("A_Audio__Ch07.wav", "A_Audio__Ch08.wav"):
            mono(os.path.join(d, n), 3000, frames=96000)
            self.receive("20261124-214024", n, path=os.path.join(d, n))
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Venue A Video", "USB camera.mp4")
        kinds = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", out], capture_output=True, text=True).stdout.split()
        self.assertEqual(["video", "audio"], kinds)
        self.assertEqual(["USB camera.mp4"], os.listdir(self.at("2026-11-24 Venue A Video")))
        size = os.path.getsize(out); self.f.file_all(self.recs)
        self.assertEqual(size, os.path.getsize(out))                                  # not muxed a second time

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_ts_whose_first_frame_alone_has_a_wrong_time_keeps_every_real_frame_time(self):
        """The Pi's USB .ts: frame 1 stamped ~26 h before the rest. The .mp4 keeps the real gaps (a 0.5 s dropout stays 0.5 s)."""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        a, b, c = (os.path.join(d, n) for n in ("a.ts", "b.ts", "c.ts"))
        mk = ["-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-c:v", "libx264", "-g", "30", "-bf", "0"]
        subprocess.run([FFMPEG] + mk + ["-frames:v", "1", "-f", "mpegts", a], check=True)
        subprocess.run([FFMPEG] + mk + ["-t", "2", "-output_ts_offset", "95000", "-f", "mpegts", b], check=True)
        with open(c, "wb") as out:
            out.write(open(a, "rb").read()); out.write(open(b, "rb").read())
        self.assertIsNotNone(mf.stale_first_stamp(c))
        self.assertIsNone(mf.stale_first_stamp(b))
        dst = os.path.join(d, "o.mp4")
        self.assertEqual("", mf.remux(c, dst, retime=True))
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=dts_time", "-of", "csv=p=0", dst], capture_output=True, text=True)
        t = [float(x.strip(",")) for x in r.stdout.split() if x.strip(",") not in ("", "N/A")]
        self.assertGreaterEqual(len(t), 60); self.assertLess(t[-1] - t[0], 2.2)                # real time, not 26 hours and not stretched

    def test_a_show_json_saved_under_a_second_name_still_counts(self):
        self.receive("20261124-214024", "show_2.json", json.dumps(SHOW).encode())       # the old receiver named a second copy so
        t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        self.assertTrue(self.recs[t]["filed"])

    def test_a_ts_that_cannot_be_repackaged_keeps_its_ts_at_the_final_name(self):
        self.f.ffmpeg = "/nonexistent/ffmpeg"
        self.show_json(); t = self.receive("20261124-214024", "usb.ts")
        self.f.file_all(self.recs)
        self.assertEqual(self.at("2026-11-24 Venue A Video", "USB camera.ts"), self.recs[t]["dest"]); self.assertTrue(self.f.problems)

    def test_never_overwrites_and_an_identical_file_is_not_stored_twice(self):
        os.makedirs(self.at("2026-11-24 Venue A Video"))
        open(self.at("2026-11-24 Venue A Video", "Front.mp4"), "wb").write(b"someone else's")
        self.show_json(); t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        self.assertEqual(self.at("2026-11-24 Venue A Video", "Front 2.mp4"), self.recs[t]["dest"])
        self.assertEqual(b"someone else's", open(self.at("2026-11-24 Venue A Video", "Front.mp4"), "rb").read())

    def test_a_rename_moves_the_whole_set_and_the_records_follow(self):
        self.show_json(); t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        self.show_json(dict(SHOW, set="2026-11-24 Basement", band="Pabsy", shows_folder="Pabsy Shows"))
        self.f.file_all(self.recs)
        new = os.path.join(self.root, "Pabsy Shows", "2026-11-24 Basement", "2026-11-24 Basement Video", "Front.mp4")
        self.assertTrue(os.path.isfile(new)); self.assertEqual(new, self.recs[t]["dest"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "Rourke Shows")))      # the emptied band folder went too

    def test_a_set_already_opened_in_an_app_is_not_moved(self):
        self.show_json(); self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        os.makedirs(self.at("2026-11-24 Venue A Project"))
        self.show_json(dict(SHOW, set="2026-11-24 Basement"))
        self.f.file_all(self.recs)
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Venue A Video", "Front.mp4")))
        self.assertIn("20261124-214024", self.f.status()["refused"])


class MigrateTests(unittest.TestCase):
    """2026-11-24/25: with the 2TB away the sets wait on the Mac's disk in the same layout, then move to the 2TB, checked."""

    def test_sets_move_across_checked_and_the_receiving_folder_stays(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        mac, tb = os.path.join(d, "mac"), os.path.join(d, "2TB")
        for rel, data in (("Rourke Shows/2026-11-24 Venue A/2026-11-24 Venue A Video/Front.mp4", b"a" * 50),
                          ("Rourke Shows/2026-11-24 Venue A/.video_streamer/vs-manifest.json", b"{}"),
                          ("inbox/S1/half.mp4", b"waiting")):
            p = os.path.join(mac, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(data)
        os.makedirs(os.path.join(tb, "Rourke Shows", "2026-11-24 Venue A", "2026-11-24 Venue A Video"))
        open(os.path.join(tb, "Rourke Shows", "2026-11-24 Venue A", "2026-11-24 Venue A Video", "Front.mp4"), "wb").write(b"different")
        self.assertEqual(2, mf.migrate(mac, tb))
        v = os.path.join(tb, "Rourke Shows", "2026-11-24 Venue A", "2026-11-24 Venue A Video")
        self.assertEqual(b"different", open(os.path.join(v, "Front.mp4"), "rb").read())       # never overwritten
        self.assertEqual(b"a" * 50, open(os.path.join(v, "Front 2.mp4"), "rb").read())
        self.assertFalse(os.path.exists(os.path.join(mac, "Rourke Shows")))
        self.assertTrue(os.path.isfile(os.path.join(mac, "inbox", "S1", "half.mp4")))        # the receiving folder is not a set
        self.assertEqual(0, mf.migrate(mac, tb))


class AgreesWithThePiTests(unittest.TestCase):
    def test_the_filer_flattens_names_exactly_like_the_pis_sender(self):
        from vsapp.sender import sent_name
        for rel in ("usb.ts", "Phones/pixel-8a-28ed/VS_20261124_214030.mp4", "20261124-214024 Audio/Ch11.wav", "show.json", "a b/c:d.wav"):
            self.assertEqual(sent_name(rel), mf.sent_name(rel))

    def test_a_set_made_by_the_pi_opens_in_movie_maker_and_the_ableton_loader_without_fixing(self):
        """The real check (2026-11-25, the owner: "make sure movie maker and Ableton loader will work with these names flawlessly")."""
        mm = os.path.join(HERE, "..", "..", "..", "movie_maker"); al = os.path.join(HERE, "..", "..", "..", "ableton_loader")
        if not (os.path.isdir(mm) and os.path.isdir(al)):
            raise unittest.SkipTest("movie_maker and ableton_loader are not checked out beside video_streamer")
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        s = os.path.join(d, "Rourke Shows", "2026-11-24 Venue A")
        os.makedirs(os.path.join(s, "2026-11-24 Venue A Video")); os.makedirs(os.path.join(s, "2026-11-24 Venue A Audio"))
        for cam in ("USB camera", "Front", "Moto"):
            open(os.path.join(s, "2026-11-24 Venue A Video", cam + ".mp4"), "wb").write(b"\0" * 10)
        names = ["11 KICK", "12 SNARE", "13 OH L", "14 OH R", "15 BASS DI", "16 CH 6"]
        for n in names:
            mono(os.path.join(s, "2026-11-24 Venue A Audio", n + ".wav"), 1, frames=48000)
        with wave.open(os.path.join(s, "2026-11-24 Venue A Full Show (desk).wav"), "wb") as w:
            w.setnchannels(2); w.setsampwidth(3); w.setframerate(48000); w.writeframes(b"\0" * 6 * 48000)
        code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from fcpkit.project import discover_show_folder as d; r=d(sys.argv[2]);"
                "print(json.dumps({k: r[k] for k in ('video_dir','stem_dir','northstar')} | {'videos': len(r['videos']), 'stems': len(r['stems'])}))")
        r = subprocess.run([sys.executable, "-c", code, os.path.abspath(mm), s], capture_output=True, text=True, timeout=120, cwd=mm)
        self.assertEqual(0, r.returncode, r.stderr[-500:])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(got["video_dir"].endswith("2026-11-24 Venue A Video")); self.assertEqual(3, got["videos"])
        self.assertTrue(got["stem_dir"].endswith("2026-11-24 Venue A Audio")); self.assertEqual(len(names), got["stems"])
        self.assertTrue(got["northstar"].endswith("Full Show (desk).wav"))
        code = "import sys; sys.path.insert(0, sys.argv[1]); from matching import normalize; print('|'.join(normalize(n) for n in sys.argv[2:]))"
        r = subprocess.run([sys.executable, "-c", code, os.path.abspath(al)] + [n + ".wav" for n in names], capture_output=True, text=True, timeout=60)
        self.assertEqual("kick|snare|oh l|oh r|bass di|ch 6", r.stdout.strip(), r.stderr[-300:])


if __name__ == "__main__":
    unittest.main()
