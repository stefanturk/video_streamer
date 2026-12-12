"""tools/mac_filer.py: each checked file of a set goes to its final name and place on the 2TB (2026-11-25)."""
import json
import os
import shutil
import stat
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
SHOW = {"v": 1, "id": "20261124-214024", "set": "2026-11-24 Boom Boom Room", "band": "Other Band", "where": "Boom Boom Room", "shows_folder": "Other Band Shows",
        "files": {"usb.ts": {"to": "Video/USB camera.mp4", "kind": "camera", "remux": True},
                  "Phones/pixel-8a/VS_1.mp4": {"to": "Video/Front.mp4", "kind": "phone"},
                  "A Audio/Ch11.wav": {"to": "Audio/11 KICK.wav", "kind": "channel", "usb": 11},
                  "A Audio/Ch07.wav": {"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "L"},
                  "A Audio/Ch08.wav": {"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "R"},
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
        return os.path.join(self.root, "Other Band Shows", "2026-11-24 Boom Boom Room", *parts)

    def test_a_file_waits_for_its_sets_show_json_then_goes_to_its_final_name(self):
        t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.assertEqual(0, self.f.file_all(self.recs)); self.assertFalse(self.recs[t].get("filed"))
        self.show_json()
        self.assertEqual(2, self.f.file_all(self.recs))                       # the phone file and show.json itself
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Boom Boom Room Video", "Front.mp4")))
        self.assertEqual(self.at("2026-11-24 Boom Boom Room Video", "Front.mp4"), self.recs[t]["dest"]); self.assertTrue(self.recs[t]["filed"])
        self.assertTrue(os.path.isfile(self.at("show.json")))

    def test_channels_notes_and_a_phone_that_went_straight_to_the_mac(self):
        self.show_json()
        self.receive("20261124-214024", "A_Audio__Ch11.wav"); self.receive("20261124-214024", "vs-manifest.json"); self.receive("moto", "VS_2.mp4")
        self.f.file_all(self.recs)
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Boom Boom Room Audio", "11 KICK.wav")))
        self.assertTrue(os.path.isfile(self.at(".video_streamer", "vs-manifest.json")))
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Boom Boom Room Video", "Moto.mp4")))

    def test_the_show_mix_becomes_one_stereo_full_show_once_both_sides_are_here(self):
        self.show_json()
        os.makedirs(os.path.join(self.inbox, "20261124-214024"), exist_ok=True)
        l = os.path.join(self.inbox, "20261124-214024", "A_Audio__Ch07.wav"); mono(l, 1000)
        tl = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=l)
        self.f.file_all(self.recs); self.assertFalse(self.recs[tl].get("filed"))       # waits for the right side
        r = os.path.join(self.inbox, "20261124-214024", "A_Audio__Ch08.wav"); mono(r, -5)
        self.receive("20261124-214024", "A_Audio__Ch08.wav", path=r)
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Boom Boom Room Full Show Audio Stream.wav")
        with wave.open(out) as w:
            self.assertEqual((2, 3, 48000, 1000), (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()))
            fr = w.readframes(1)
        self.assertEqual((1000).to_bytes(3, "little", signed=True) + (-5).to_bytes(3, "little", signed=True), fr)
        self.assertFalse(os.path.exists(l)); self.assertTrue(self.recs[tl]["filed"]); self.assertEqual(out, self.recs[tl]["dest"])

    def test_stream_channels_the_usb_camera_already_carries_are_kept_out_of_sight_and_make_no_full_show(self):
        """2026-12-03 (one copy of the stream): show.json marks them carried; they go under .video_streamer/stream, no Full Show file."""
        j = json.loads(json.dumps(SHOW))
        for ch in ("07", "08"):
            j["files"][f"A Audio/Ch{ch}.wav"] = {"to": f".video_streamer/stream/Ch{ch}.wav", "kind": "note", "carried": True}
        self.show_json(j)
        os.makedirs(os.path.join(self.inbox, "20261124-214024"), exist_ok=True)
        for ch in ("07", "08"):
            p = os.path.join(self.inbox, "20261124-214024", f"A_Audio__Ch{ch}.wav"); mono(p, 7)
            self.receive("20261124-214024", f"A_Audio__Ch{ch}.wav", path=p)
        self.f.file_all(self.recs)
        self.assertTrue(os.path.isfile(self.at(".video_streamer", "stream", "Ch07.wav")))
        self.assertTrue(os.path.isfile(self.at(".video_streamer", "stream", "Ch08.wav")))
        self.assertFalse(os.path.exists(self.at("2026-11-24 Boom Boom Room Full Show Audio Stream.wav")))

    def test_a_one_channel_show_mix_becomes_a_full_show_heard_on_both_sides(self):
        """2026-12-02: the shared channel list allows a show mix of one channel; show.json then names it side "M"."""
        j = json.loads(json.dumps(SHOW)); del j["files"]["A Audio/Ch08.wav"]; j["files"]["A Audio/Ch07.wav"]["side"] = "M"
        self.show_json(j)
        os.makedirs(os.path.join(self.inbox, "20261124-214024"), exist_ok=True)
        m = os.path.join(self.inbox, "20261124-214024", "A_Audio__Ch07.wav"); mono(m, 1000)
        t = self.receive("20261124-214024", "A_Audio__Ch07.wav", path=m)
        self.f.file_all(self.recs)
        out = self.at("2026-11-24 Boom Boom Room Full Show Audio Stream.wav")
        with wave.open(out) as w:
            self.assertEqual(2, w.getnchannels()); fr = w.readframes(1)
        self.assertEqual((1000).to_bytes(3, "little", signed=True) * 2, fr)
        self.assertFalse(os.path.exists(m)); self.assertTrue(self.recs[t]["filed"]); self.assertEqual(out, self.recs[t]["dest"])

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
        out = self.at("2026-11-24 Boom Boom Room Full Show Audio Stream.wav"); self.assertTrue(os.path.isfile(out))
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
        out = self.at("2026-11-24 Boom Boom Room Video", "USB camera.mp4")
        self.assertTrue(os.path.isfile(out)); self.assertFalse(os.path.exists(src)); self.assertEqual(out, self.recs[t]["dest"])

    def mid_gop_ts(self, path, lead=7, seconds=4):
        """A guest's .ts as the Pi writes it: the file starts part-way through a group of pictures, `lead` pictures before the first keyframe
        (2026-11-29: ffmpeg says "non-existing PPS 0 referenced" for them and an .mp4 cannot hold them)."""
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", str(seconds), "-c:v", "libx264", "-g", "30",
                        "-bf", "0", "-bsf:v", f"noise=drop='lt(n,{lead})'", "-f", "mpegts", path], check=True)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_guest_ts_that_starts_before_its_first_keyframe_is_still_repackaged(self):
        """Boom Boom Room 2026-11-29: 7 leading pictures meant .mp4 19460 vs .ts 19467 frames, over the 2 allowed: the guest stayed a .ts with no sound."""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src, dst = os.path.join(d, "g.ts"), os.path.join(d, "g.mp4")
        self.mid_gop_ts(src)
        n_ts, _ = mf._frames(src, "ffprobe")
        self.assertEqual("", mf.remux(src, dst))
        self.assertTrue(os.path.isfile(dst))
        self.assertGreater(n_ts - mf._frames(dst, "ffprobe")[0], 2)                  # the muxer really did leave the leading pictures out

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_ts_kept_for_want_of_ffmpeg_becomes_an_mp4_with_the_desk_sound_on_a_later_pass(self):
        """Boom Boom Room 2026-11-29: the guest stayed `Mac.ts` with no sound. When the filer can repackage it later, it does, and lays the mixer sound on."""
        self.show_json()
        d = os.path.join(self.inbox, "20261124-214024"); os.makedirs(d, exist_ok=True)
        src = os.path.join(d, "usb.ts"); self.mid_gop_ts(src)
        t = self.receive("20261124-214024", "usb.ts", path=src)
        for n in ("A_Audio__Ch07.wav", "A_Audio__Ch08.wav"):
            mono(os.path.join(d, n), 3000, frames=96000)
            self.receive("20261124-214024", n, path=os.path.join(d, n))
        self.f.ffmpeg = "/nonexistent/ffmpeg"
        self.f.file_all(self.recs)
        ts = self.at("2026-11-24 Boom Boom Room Video", "USB camera.ts")
        self.assertEqual(ts, self.recs[t]["dest"]); self.assertTrue(os.path.isfile(ts))
        self.f.file_all(self.recs)
        self.assertEqual(ts, self.recs[t]["dest"])                                     # not again in the same run
        self.f = mf.Filer(self.root, os.path.join(self.d, "state"))                    # the helper starts again, now with ffmpeg
        self.f.file_all(self.recs)
        mp4 = self.at("2026-11-24 Boom Boom Room Video", "USB camera.mp4")
        self.assertEqual(mp4, self.recs[t]["dest"]); self.assertEqual(os.path.getsize(mp4), self.recs[t]["filed_size"])
        self.assertFalse(os.path.exists(ts))                                           # the .ts goes only once the .mp4 is checked
        self.assertEqual(["USB camera.mp4"], os.listdir(self.at("2026-11-24 Boom Boom Room Video")))
        kinds = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", mp4], capture_output=True, text=True).stdout.split()
        self.assertEqual(["video", "audio"], kinds)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_ts_that_still_cannot_be_repackaged_is_tried_once_not_every_pass(self):
        self.show_json()
        src = os.path.join(self.inbox, "20261124-214024", "usb.ts"); os.makedirs(os.path.dirname(src), exist_ok=True)
        open(src, "wb").write(b"not a video" * 50)
        t = self.receive("20261124-214024", "usb.ts", path=src)
        self.f.file_all(self.recs)
        calls = []
        real = mf.remux; mf.remux = lambda *a, **k: calls.append(a) or "ffmpeg refused"; self.addCleanup(setattr, mf, "remux", real)
        self.f.file_all(self.recs)
        self.assertEqual(0, len(calls))                                                # just tried: not again in the same run
        self.f = mf.Filer(self.root, os.path.join(self.d, "state"))                    # the helper starts again
        self.f.file_all(self.recs); self.f.file_all(self.recs)
        self.assertEqual(1, len(calls))                                                # tried once after the restart, not on every pass
        self.assertTrue(self.recs[t]["dest"].endswith(".ts"))

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_real_frame_loss_is_still_refused(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "g.ts"); self.mid_gop_ts(src, lead=0)
        real = mf._frames
        mf._frames = lambda p, ff: (real(p, ff)[0] + 20, real(p, ff)[1]) if p == src else real(p, ff)     # the source claims 20 more than the mp4 holds
        self.addCleanup(setattr, mf, "_frames", real)
        self.assertIn("does not match", mf.remux(src, os.path.join(d, "g.mp4")))

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_a_ts_with_broken_times_gets_steady_ones_and_keeps_its_original_out_of_sight(self):
        """2026-11-25: the USB camera's .ts from the Boom Boom Room sets claimed 26 hours; ffmpeg refused to copy it into an .mp4."""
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
        v = self.at("2026-11-24 Boom Boom Room Video")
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
        out = self.at("2026-11-24 Boom Boom Room Video", "USB camera.mp4")
        kinds = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", out], capture_output=True, text=True).stdout.split()
        self.assertEqual(["video", "audio"], kinds)
        self.assertEqual(["USB camera.mp4"], os.listdir(self.at("2026-11-24 Boom Boom Room Video")))
        size = os.path.getsize(out); self.f.file_all(self.recs)
        self.assertEqual(size, os.path.getsize(out))                                  # not muxed a second time

    def _burst_at(self, offset):
        """The desk's sound has a clap 2.0 s into the show; the camera's first picture came `offset` s after the show began. Where does
        the clap land in the camera's own timeline? (seconds)"""
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        mp4, wav = os.path.join(d, "c.mp4"), os.path.join(d, "d.wav")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30", "-t", "4", "-c:v", "libx264", mp4], check=True)
        with wave.open(wav, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
            w.writeframes(b"\0\0" * (48000 * 2) + (20000).to_bytes(2, "little", signed=True) * 4800 + b"\0\0" * (48000 * 3))
        self.assertEqual("", mf.add_desk_sound(mp4, wav, offset, FFMPEG))
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", mp4, "-map", "0:a", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                             capture_output=True, check=True).stdout
        for i in range(0, len(raw) - 1, 2):
            if abs(int.from_bytes(raw[i:i + 2], "little", signed=True)) > 5000:
                return i / 2 / 8000
        return None

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_the_desk_sound_lines_up_with_a_camera_that_started_after_the_show(self):
        """2026-12-01: the camera's first picture is 1 s into the show, so a clap 2 s into the show is 1 s into the picture (the sound
        used to be pushed LATER by the offset instead of cut by it, 2 s out)."""
        t = self._burst_at(1.0)
        self.assertAlmostEqual(1.0, t, delta=0.1)

    @unittest.skipUnless(FFMPEG, "needs ffmpeg")
    def test_the_desk_sound_lines_up_with_a_camera_that_started_before_the_show(self):
        t = self._burst_at(-1.0)
        self.assertAlmostEqual(3.0, t, delta=0.1)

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
        self.assertEqual(self.at("2026-11-24 Boom Boom Room Video", "USB camera.ts"), self.recs[t]["dest"]); self.assertTrue(self.f.problems)

    def test_never_overwrites_and_an_identical_file_is_not_stored_twice(self):
        os.makedirs(self.at("2026-11-24 Boom Boom Room Video"))
        open(self.at("2026-11-24 Boom Boom Room Video", "Front.mp4"), "wb").write(b"someone else's")
        self.show_json(); t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        self.assertEqual(self.at("2026-11-24 Boom Boom Room Video", "Front 2.mp4"), self.recs[t]["dest"])
        self.assertEqual(b"someone else's", open(self.at("2026-11-24 Boom Boom Room Video", "Front.mp4"), "rb").read())

    def test_a_rename_moves_the_whole_set_and_the_records_follow(self):
        self.show_json(); t = self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        self.show_json(dict(SHOW, set="2026-11-24 Basement", band="Another Band", shows_folder="Another Band Shows"))
        self.f.file_all(self.recs)
        new = os.path.join(self.root, "Another Band Shows", "2026-11-24 Basement", "2026-11-24 Basement Video", "Front.mp4")
        self.assertTrue(os.path.isfile(new)); self.assertEqual(new, self.recs[t]["dest"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "Other Band Shows")))      # the emptied band folder went too

    def test_a_set_already_opened_in_an_app_is_not_moved(self):
        self.show_json(); self.receive("20261124-214024", "Phones__pixel-8a__VS_1.mp4")
        self.f.file_all(self.recs)
        os.makedirs(self.at("2026-11-24 Boom Boom Room Project"))
        self.show_json(dict(SHOW, set="2026-11-24 Basement"))
        self.f.file_all(self.recs)
        self.assertTrue(os.path.isfile(self.at("2026-11-24 Boom Boom Room Video", "Front.mp4")))
        self.assertIn("20261124-214024", self.f.status()["refused"])


class MigrateTests(unittest.TestCase):
    """2026-11-24/25: with the 2TB away the sets wait on the Mac's disk in the same layout, then move to the 2TB, checked."""

    def test_sets_move_across_checked_and_the_receiving_folder_stays(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d)
        mac, tb = os.path.join(d, "mac"), os.path.join(d, "2TB")
        for rel, data in (("Other Band Shows/2026-11-24 Boom Boom Room/2026-11-24 Boom Boom Room Video/Front.mp4", b"a" * 50),
                          ("Other Band Shows/2026-11-24 Boom Boom Room/.video_streamer/vs-manifest.json", b"{}"),
                          ("inbox/S1/half.mp4", b"waiting")):
            p = os.path.join(mac, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(data)
        os.makedirs(os.path.join(tb, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video"))
        open(os.path.join(tb, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video", "Front.mp4"), "wb").write(b"different")
        self.assertEqual(2, mf.migrate(mac, tb))
        v = os.path.join(tb, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video")
        self.assertEqual(b"different", open(os.path.join(v, "Front.mp4"), "rb").read())       # never overwritten
        self.assertEqual(b"a" * 50, open(os.path.join(v, "Front 2.mp4"), "rb").read())
        self.assertFalse(os.path.exists(os.path.join(mac, "Other Band Shows")))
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
        s = os.path.join(d, "Other Band Shows", "2026-11-24 Boom Boom Room")
        os.makedirs(os.path.join(s, "2026-11-24 Boom Boom Room Video")); os.makedirs(os.path.join(s, "2026-11-24 Boom Boom Room Audio"))
        for cam in ("USB camera", "Front", "Moto"):
            open(os.path.join(s, "2026-11-24 Boom Boom Room Video", cam + ".mp4"), "wb").write(b"\0" * 10)
        names = ["11 KICK", "12 SNARE", "13 OH L", "14 OH R", "15 BASS DI", "16 CH 6"]
        for n in names:
            mono(os.path.join(s, "2026-11-24 Boom Boom Room Audio", n + ".wav"), 1, frames=48000)
        with wave.open(os.path.join(s, "2026-11-24 Boom Boom Room Full Show Audio Stream.wav"), "wb") as w:
            w.setnchannels(2); w.setsampwidth(3); w.setframerate(48000); w.writeframes(b"\0" * 6 * 48000)
        code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from fcpkit.project import discover_show_folder as d; r=d(sys.argv[2]);"
                "print(json.dumps({k: r[k] for k in ('video_dir','stem_dir','northstar')} | {'videos': len(r['videos']), 'stems': len(r['stems'])}))")
        r = subprocess.run([sys.executable, "-c", code, os.path.abspath(mm), s], capture_output=True, text=True, timeout=120, cwd=mm)
        self.assertEqual(0, r.returncode, r.stderr[-500:])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertTrue(got["video_dir"].endswith("2026-11-24 Boom Boom Room Video")); self.assertEqual(3, got["videos"])
        self.assertTrue(got["stem_dir"].endswith("2026-11-24 Boom Boom Room Audio")); self.assertEqual(len(names), got["stems"])
        self.assertTrue(got["northstar"].endswith("Full Show Audio Stream.wav"))
        code = "import sys; sys.path.insert(0, sys.argv[1]); from matching import normalize; print('|'.join(normalize(n) for n in sys.argv[2:]))"
        r = subprocess.run([sys.executable, "-c", code, os.path.abspath(al)] + [n + ".wav" for n in names], capture_output=True, text=True, timeout=60)
        self.assertEqual("kick|snare|oh l|oh r|bass di|ch 6", r.stdout.strip(), r.stderr[-300:])


if __name__ == "__main__":
    unittest.main()


class MacCameraTests(unittest.TestCase):
    """2026-12-11: the Mac's own camera recording (kept in ~/Movies by the Mac app) is copied into the show's Video folder on the 2TB."""
    START, STOP = 1797050902.0, 1797050966.0

    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.cam = os.path.join(self.root, "Movies", "Mac camera"); os.makedirs(self.cam)
        self.folder = os.path.join(self.root, "2tb", "TEST Shows", "2026-12-11 Venue 4"); os.makedirs(os.path.join(self.folder, "2026-12-11 Venue 4 Video"))
        json.dump({"id": "20261211-204822", "start": self.START, "stop": self.STOP, "cameras": {"mac-x": "host"}}, open(os.path.join(self.folder, "show.json"), "w"))
        self.f = mf.Filer(os.path.join(self.root, "2tb"), os.path.join(self.root, "state"), mac_camera_dir=self.cam)
        self.f.state["sets"]["20261211-204822"] = self.folder

    def rec(self, at, body=b"m" * 5000):
        p = os.path.join(self.cam, "Mac camera " + __import__("time").strftime("%Y-%m-%d %H.%M.%S", __import__("time").localtime(at)) + ".mov")
        open(p, "wb").write(body); return p

    def vdir(self):
        return os.path.join(self.folder, "2026-12-11 Venue 4 Video")

    def test_a_recording_made_during_the_show_is_copied_into_its_video_folder_and_the_original_is_untouched(self):
        src = self.rec(self.START + 2); mt = os.path.getmtime(src)
        self.assertEqual([("Mac camera.mov", src)], [(os.path.basename(d), s) for s, d in self.f.carry_mac_camera()])
        self.assertEqual(b"m" * 5000, open(os.path.join(self.vdir(), "Mac camera.mov"), "rb").read())
        self.assertTrue(os.path.exists(src)); self.assertEqual(mt, os.path.getmtime(src))
        self.assertEqual([], [n for n in os.listdir(self.vdir()) if n.endswith(".part")])

    def test_a_recording_is_filed_even_before_any_other_file_of_the_set_has_arrived(self):
        """2026-12-12: the Pi's 4K files can take minutes to cross a weak Wi-Fi; the Mac's own camera file must not wait for them (the Files
        card said the Mac camera was missing until the first one landed)."""
        shutil.rmtree(self.vdir())
        src = self.rec(self.START + 2)
        self.assertEqual([("Mac camera.mov", src)], [(os.path.basename(d), s) for s, d in self.f.carry_mac_camera()])
        self.assertEqual(b"m" * 5000, open(os.path.join(self.vdir(), "Mac camera.mov"), "rb").read())
        self.assertEqual({"20261211-204822": [{"name": "Mac camera.mov", "size": 5000}]}, self.f.mac_camera_filed())

    def test_asking_again_copies_nothing_more(self):
        self.rec(self.START + 2); self.f.carry_mac_camera()
        self.assertEqual([], self.f.carry_mac_camera()); self.assertEqual(["Mac camera.mov"], os.listdir(self.vdir()))

    def test_a_file_already_filed_by_hand_under_any_name_is_not_copied_again(self):
        self.rec(self.START + 2)
        shutil.copy(os.path.join(self.cam, os.listdir(self.cam)[0]), os.path.join(self.vdir(), "Hand filed camera.mov"))
        self.assertEqual([], self.f.carry_mac_camera()); self.assertEqual(["Hand filed camera.mov"], os.listdir(self.vdir()))

    def test_a_recording_outside_the_show_is_left_alone(self):
        self.rec(self.START - 3600); self.rec(self.STOP + 3600)
        self.assertEqual([], self.f.carry_mac_camera()); self.assertEqual([], os.listdir(self.vdir()))

    def test_two_recordings_in_one_show_become_mac_camera_and_mac_camera_2(self):
        self.rec(self.START + 2, b"a" * 100); self.rec(self.START + 30, b"b" * 200)
        self.f.carry_mac_camera()
        self.assertEqual(["Mac camera 2.mov", "Mac camera.mov"], sorted(os.listdir(self.vdir())))
        self.assertEqual(100, os.path.getsize(os.path.join(self.vdir(), "Mac camera.mov")))

    def test_a_dry_run_lists_what_it_would_copy_and_writes_nothing(self):
        self.rec(self.START + 2)
        plan = self.f.carry_mac_camera(dry=True)
        self.assertEqual(1, len(plan)); self.assertEqual([], os.listdir(self.vdir()))

    def test_a_copy_that_does_not_match_is_not_kept(self):
        self.rec(self.START + 2)
        real = shutil.copyfile
        def bad(src, dst, *a, **k):
            real(src, dst, *a, **k); open(dst, "ab").write(b"!")
        mf.shutil.copyfile = bad
        try:
            self.assertEqual([], self.f.carry_mac_camera())
        finally:
            mf.shutil.copyfile = real
        self.assertEqual([], os.listdir(self.vdir()))

    def test_the_status_says_which_recordings_each_show_has_on_the_drive(self):
        self.rec(self.START + 2); self.f.carry_mac_camera()
        self.assertEqual({"20261211-204822": [{"name": "Mac camera.mov", "size": 5000}]}, self.f.status()["mac_camera"])

    def test_no_folder_set_or_no_recordings_is_quietly_nothing(self):
        self.assertEqual([], self.f.carry_mac_camera())
        self.assertEqual([], mf.Filer(os.path.join(self.root, "2tb"), os.path.join(self.root, "state2")).carry_mac_camera())


@unittest.skipUnless(sys.platform == "darwin", "the hidden flag is macOS's")
class HideShowFilesTests(unittest.TestCase):
    """2026-12-11 (manager): show.json and its copies never show in a set's Finder window; the pass is safe to repeat and never renames anything."""

    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.a = os.path.join(self.root, "TEST Shows", "2026-12-11 Venue 4"); os.makedirs(self.a)
        self.b = os.path.join(self.root, "Band Shows", "2026-11-20 Venue 5"); os.makedirs(self.b)
        for d in (self.a, self.b):
            json.dump({"id": os.path.basename(d)[:10], "set": os.path.basename(d)}, open(os.path.join(d, "show.json"), "w"))
        json.dump({"id": "x", "set": "y"}, open(os.path.join(self.b, "show_2.json"), "w"))          # a second copy a receiver saved
        json.dump({"unrelated": 1}, open(os.path.join(self.root, "TEST Shows", "show.json"), "w"))      # not a show note (no id/set)
        open(os.path.join(self.a, "show.json.bak"), "w").write("{}")                                    # looks similar, is not one
        self.f = mf.Filer(self.root, os.path.join(self.root, "state"))

    def hidden(self, p):
        return bool(os.stat(p).st_flags & stat.UF_HIDDEN)

    def test_a_dry_run_lists_them_and_changes_nothing(self):
        got = self.f.hide_show_files(dry=True)
        self.assertEqual({os.path.join(self.a, "show.json"), os.path.join(self.b, "show.json"), os.path.join(self.b, "show_2.json")}, set(got))
        self.assertFalse(self.hidden(os.path.join(self.a, "show.json")))

    def test_the_real_pass_hides_them_keeps_every_name_and_is_idempotent(self):
        before = sorted(os.listdir(self.a) + os.listdir(self.b))
        self.assertEqual(3, len(self.f.hide_show_files()))
        for p in (os.path.join(self.a, "show.json"), os.path.join(self.b, "show.json"), os.path.join(self.b, "show_2.json")):
            self.assertTrue(self.hidden(p), p)
        self.assertEqual(before, sorted(os.listdir(self.a) + os.listdir(self.b)))                  # nothing renamed or removed
        self.assertFalse(self.hidden(os.path.join(self.a, "show.json.bak")))
        self.assertFalse(self.hidden(os.path.join(self.root, "TEST Shows", "show.json")))
        self.assertEqual([], self.f.hide_show_files())                                              # the second pass finds nothing to do

    def test_a_file_rewritten_by_an_atomic_replace_is_hidden_again_by_the_next_pass(self):
        p = os.path.join(self.a, "show.json"); self.f.hide_show_files()
        tmp = p + ".new"; json.dump({"id": "z", "set": "z"}, open(tmp, "w")); os.replace(tmp, p)      # the flag stays with the old file
        self.assertFalse(self.hidden(p))
        self.assertEqual([p], self.f.hide_show_files()); self.assertTrue(self.hidden(p))
