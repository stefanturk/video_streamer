"""vsapp/deskmux.py: the desk's show mix (channels 7 and 8) goes into the USB camera's file on the Pi, once, after Stop (2026-11-30)."""
import json
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave

from vsapp import deskmux
from vsapp.autosend import show_start

FFMPEG = shutil.which("ffmpeg")
SHOW = "20261124-212149"


def write_wav(path, seconds, click_at=None, rate=48000):
    """24-bit mono: silence, plus a loud click at `click_at` seconds when asked."""
    n = int(seconds * rate)
    frames = bytearray(3 * n)
    if click_at is not None:
        i = int(click_at * rate)
        for k in range(i, i + 480):                        # 10 ms of a loud tone
            v = 6_000_000 if (k // 24) % 2 else -6_000_000
            frames[3 * k:3 * k + 3] = struct.pack("<i", v)[:3]
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(3); w.setframerate(rate); w.writeframes(bytes(frames))


def write_wav16(path, seconds, click_at=None, rate=48000):
    """16-bit mono, as the Pi's aux copy writes it."""
    n = int(seconds * rate)
    frames = bytearray(2 * n)
    if click_at is not None:
        i = int(click_at * rate)
        for k in range(i, i + 480):
            frames[2 * k:2 * k + 2] = struct.pack("<h", 20000 if (k // 24) % 2 else -20000)
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(frames))


@unittest.skipUnless(FFMPEG, "ffmpeg is not installed")
class DeskMuxTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.show = os.path.join(self.d, SHOW); self.adir = os.path.join(self.show, f"{SHOW} Audio"); os.makedirs(self.adir)
        self.ts = os.path.join(self.show, "usb.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-t", "4", "-c:v", "libx264",
                        "-g", "15", "-bf", "0", "-pix_fmt", "yuv420p", "-f", "mpegts", self.ts], check=True)
        self.t0 = show_start(SHOW)

    def wavs(self, click7=None, click8=None, seconds=6):
        write_wav(os.path.join(self.adir, "Ch07.wav"), seconds, click7); write_wav(os.path.join(self.adir, "Ch08.wav"), seconds, click8)

    def manifest(self, first_after_start, **sources):
        src = {"usb": {"file": "usb.ts", "pieces": ["usb.ts"], "first": self.t0 + first_after_start}}
        src.update(sources)
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": src}, fh)

    def aux_wavs(self, seconds=6, click=None):
        for n in deskmux.AUX_NAMES:
            write_wav16(os.path.join(self.adir, n), seconds, click)

    def test_a_show_with_no_mixer_channels_uses_the_aux_copy_for_the_cameras(self):
        self.aux_wavs(click=1.0); self.manifest(0.0)
        self.assertTrue(deskmux.mix_files_exist(self.show))
        self.assertFalse(deskmux.mixer_mix_exists(self.show))
        self.assertEqual(1, deskmux.process(self.show))
        mp4 = os.path.join(self.show, "usb.mp4")
        self.assertTrue(os.path.isfile(mp4))
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,channels", "-of", "csv=p=0", mp4], capture_output=True, text=True).stdout
        self.assertIn("audio,2", info)
        self.assertAlmostEqual(1.0, self.first_loud_s(mp4), delta=0.15)

    def test_the_mixer_channels_win_when_both_exist(self):
        self.wavs(); self.aux_wavs()
        self.assertEqual([os.path.join(self.adir, "Ch07.wav"), os.path.join(self.adir, "Ch08.wav")], deskmux.mix_wavs(self.show))
        self.assertTrue(deskmux.mixer_mix_exists(self.show))

    def test_an_aux_copy_still_being_written_holds_nothing_back_yet(self):
        self.aux_wavs(); self.manifest(0.0)
        for n in deskmux.AUX_NAMES:
            open(os.path.join(self.adir, n + ".part"), "wb").close()
        self.assertEqual([], deskmux.pending(self.show))

    def first_loud_s(self, mp4):
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", mp4, "-map", "0:a", "-f", "s16le", "-ac", "2", "-ar", "48000", "-"], capture_output=True).stdout
        vals = struct.unpack("<%dh" % (len(raw) // 2), raw)
        for i in range(0, len(vals), 2):
            if abs(vals[i]) > 3000:
                return i / 2 / 48000.0
        return None

    def test_the_camera_file_gets_the_two_mix_channels_as_stereo_and_the_ts_goes(self):
        self.wavs(); self.manifest(0.0)
        self.assertEqual(1, deskmux.process(self.show))
        mp4 = os.path.join(self.show, "usb.mp4")
        self.assertTrue(os.path.isfile(mp4)); self.assertFalse(os.path.exists(self.ts)); self.assertFalse(os.path.exists(mp4 + ".part"))
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,channels", "-of", "csv=p=0", mp4], capture_output=True, text=True).stdout
        self.assertIn("video", info); self.assertIn("audio,2", info)
        self.assertEqual(120, deskmux.packets(mp4))                                    # every picture of the 4 s clip is still there

    def test_the_sound_is_cut_by_how_late_the_camera_started(self):
        """The desk's sound starts with the show. The camera's first picture came 1.0 s later, so a click 2.0 s into the show is 1.0 s into the file."""
        self.wavs(click7=2.0, click8=2.0); self.manifest(1.0)
        deskmux.process(self.show)
        at = self.first_loud_s(os.path.join(self.show, "usb.mp4"))
        self.assertIsNotNone(at); self.assertAlmostEqual(1.0, at, delta=0.1)

    def test_a_camera_that_started_before_the_show_has_its_sound_delayed(self):
        self.wavs(click7=1.0, click8=1.0); self.manifest(-0.5)
        deskmux.process(self.show)
        self.assertAlmostEqual(1.5, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.1)

    def test_channel_7_is_left_and_channel_8_is_right(self):
        self.wavs(click7=1.0, click8=None); self.manifest(0.0)
        deskmux.process(self.show)
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", os.path.join(self.show, "usb.mp4"), "-map", "0:a", "-f", "s16le", "-ac", "2", "-ar", "48000", "-"], capture_output=True).stdout
        vals = struct.unpack("<%dh" % (len(raw) // 2), raw)
        self.assertGreater(max(abs(v) for v in vals[0::2]), 3000); self.assertLess(max(abs(v) for v in vals[1::2]), 300)

    def test_a_late_camera_gets_its_exact_offset_even_when_it_is_minutes_into_the_show(self):
        self.wavs(click7=200.0, click8=200.0, seconds=210); self.manifest(190.0)
        deskmux.process(self.show)
        self.assertAlmostEqual(10.0, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.15)

    def test_a_camera_that_came_back_or_a_recovered_or_split_clip_is_left_for_the_mac(self):
        self.wavs()
        for other in ("usb-recovered.ts", "usb-p2.ts", "usb-2.ts"):
            shutil.copy(self.ts, os.path.join(self.show, other))
        self.manifest(0.0, **{"usb-2": {"file": "usb-2.ts", "pieces": ["usb-2.ts"], "first": self.t0 + 2400}})
        self.assertEqual(["usb.ts"], [os.path.basename(t) for t, *_ in deskmux.pending(self.show)])    # source "usb-2" is not a first clip name
        self.manifest(0.0, usb={"file": "usb.ts", "pieces": ["usb.ts", "usb-p2.ts"], "first": self.t0})
        self.assertEqual([], deskmux.pending(self.show))                                                  # split in pieces

    def test_a_guests_or_a_screens_sound_less_file_is_never_given_desk_sound(self):
        self.wavs()
        os.rename(self.ts, os.path.join(self.show, "guest-ab12.ts"))
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"guest-ab12": {"file": "guest-ab12.ts", "pieces": ["guest-ab12.ts"], "first": self.t0 + 5}}}, fh)
        self.assertEqual([], deskmux.pending(self.show))

    def test_a_file_with_no_manifest_entry_is_left_alone(self):
        self.wavs()
        self.assertEqual([], deskmux.pending(self.show))

    def test_a_probe_that_cannot_run_counts_as_has_sound_so_nothing_is_replaced(self):
        self.assertTrue(deskmux.has_audio(self.ts, ffprobe="/nonexistent/ffprobe"))
        self.wavs(); self.manifest(0.0)
        self.assertEqual("the .ts has sound of its own (or it could not be checked)",
                         deskmux.mux(self.ts, os.path.join(self.show, "usb.mp4"), os.path.join(self.adir, "Ch07.wav"), os.path.join(self.adir, "Ch08.wav"),
                                     0.0, ffprobe="/nonexistent/ffprobe"))
        self.assertTrue(os.path.exists(self.ts))

    def test_a_half_made_mp4_from_a_power_cut_is_cleared_so_the_file_is_not_stuck(self):
        self.wavs(); self.manifest(0.0)
        open(os.path.join(self.show, "usb.mp4.part"), "wb").write(b"x" * 100)
        self.assertEqual([], deskmux.pending(self.show))                                               # while it exists the file waits...
        self.assertEqual(1, deskmux.clean_stale(self.show))
        self.assertEqual(1, deskmux.process(self.show))                                                 # ...and goes once it is cleared

    def test_without_the_desk_channels_or_with_them_unfinished_nothing_is_touched(self):
        self.assertEqual([], deskmux.pending(self.show))                                # no Audio files at all
        self.wavs(); open(os.path.join(self.adir, "Ch07.wav.part"), "wb").close()
        self.assertEqual([], deskmux.pending(self.show))                                # still recording
        self.assertTrue(os.path.exists(self.ts))

    def test_the_show_mix_can_be_other_channels(self):
        """2026-12-02: the set's show mix comes from the shared channel list (here 9+10), not always 7+8."""
        write_wav(os.path.join(self.adir, "Ch09.wav"), 6, 1.0); write_wav(os.path.join(self.adir, "Ch10.wav"), 6, None); self.manifest(0.0)
        self.assertEqual([], deskmux.pending(self.show))                                # 7 and 8 are not there
        [(_, _, left, right, _)] = deskmux.pending(self.show, mix=(9, 10))
        self.assertEqual(("Ch09.wav", "Ch10.wav"), (os.path.basename(left), os.path.basename(right)))
        self.assertEqual(1, deskmux.process(self.show, mix=(9, 10)))
        self.assertAlmostEqual(1.0, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.1)

    def test_a_one_channel_show_mix_is_heard_on_both_sides(self):
        write_wav(os.path.join(self.adir, "Ch07.wav"), 6, 1.0); self.manifest(0.0)
        self.assertEqual(1, deskmux.process(self.show, mix=(7,)))
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", os.path.join(self.show, "usb.mp4"), "-map", "0:a", "-f", "s16le", "-ac", "2", "-ar", "48000", "-"], capture_output=True).stdout
        vals = struct.unpack("<%dh" % (len(raw) // 2), raw)
        self.assertGreater(max(abs(v) for v in vals[0::2]), 3000); self.assertGreater(max(abs(v) for v in vals[1::2]), 3000)

    def test_a_show_already_sent_to_the_mac_is_never_changed(self):
        self.wavs(); self.manifest(0.0)
        self.assertEqual([], deskmux.pending(self.show, sent={"usb.ts"}))
        self.assertEqual(0, deskmux.process(self.show, sent={"usb.ts"})); self.assertTrue(os.path.exists(self.ts))

    def test_a_file_that_already_has_sound_is_left_alone(self):
        self.wavs(); self.manifest(0.0)
        guest = os.path.join(self.show, "Mac.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2",
                        "-c:v", "libx264", "-c:a", "aac", "-f", "mpegts", guest], check=True)
        self.assertEqual([self.ts], [t for t, *_ in deskmux.pending(self.show)])

    def test_a_failing_ffmpeg_leaves_the_ts_and_no_part_file_and_is_not_retried(self):
        self.wavs(); self.manifest(0.0); skip = set(); logs = []
        log = lambda ev, **k: logs.append(ev) if ev == "deskmux_failed" else None
        n = deskmux.process(self.show, ffmpeg="/nonexistent/ffmpeg", skip=skip, log=log)
        self.assertEqual(0, n); self.assertTrue(os.path.exists(self.ts))
        self.assertEqual([], [f for f in os.listdir(self.show) if f.endswith(".part") or f.startswith(".deskmux")])
        self.assertEqual(1, len(logs)); self.assertEqual(1, len(skip))
        deskmux.process(self.show, ffmpeg="/nonexistent/ffmpeg", skip=skip, log=log)
        self.assertEqual(1, len(logs))                                                  # the same bad file is not tried again

    def test_a_show_starting_stops_the_work_and_changes_nothing(self):
        self.wavs(); self.manifest(0.0)
        self.assertEqual(0, deskmux.process(self.show, stop=lambda: True))
        self.assertTrue(os.path.exists(self.ts)); self.assertFalse(os.path.exists(os.path.join(self.show, "usb.mp4")))

    def test_a_picture_count_mismatch_keeps_the_ts(self):
        self.wavs(); self.manifest(0.0)
        real = deskmux.check_mp4
        deskmux.check_mp4 = lambda p, f="ffprobe": {"packets": 50, "audio": True}
        self.addCleanup(setattr, deskmux, "check_mp4", real)
        deskmux.process(self.show)
        self.assertTrue(os.path.exists(self.ts)); self.assertFalse(os.path.exists(os.path.join(self.show, "usb.mp4")))

    def test_two_cameras_are_given_their_sound_at_the_same_time(self):
        import threading
        ts2 = os.path.join(self.show, "usb2.ts"); shutil.copy(self.ts, ts2)
        self.wavs()
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"usb": {"file": "usb.ts", "pieces": ["usb.ts"], "first": self.t0}, "usb2": {"file": "usb2.ts", "pieces": ["usb2.ts"], "first": self.t0}}}, fh)
        inflight, peak, lock = [0], [0], threading.Lock()
        real = deskmux.mux
        def watched(*a, **k):
            with lock:
                inflight[0] += 1; peak[0] = max(peak[0], inflight[0])
            try:
                import time; time.sleep(0.3)
                return real(*a, **k)
            finally:
                with lock:
                    inflight[0] -= 1
        deskmux.mux = watched; self.addCleanup(setattr, deskmux, "mux", real)
        self.assertEqual(2, deskmux.process(self.show))
        self.assertEqual(2, peak[0])                                                   # both ran together
        self.assertTrue(os.path.isfile(os.path.join(self.show, "usb.mp4"))); self.assertTrue(os.path.isfile(os.path.join(self.show, "usb2.mp4")))

    def test_every_usb_camera_gets_the_same_mix_whatever_it_is_called_and_a_phone_is_left_alone(self):
        """2026-12-13: the source names are the angle ids (usb, usb2, usb3), never the names on the panel, so a camera renamed "Fisheye" and a third
        camera are not skipped; with the same start they get the very same sound start. A phone's own sound-less file is not touched."""
        for n in ("usb2.ts", "usb3.ts", "a.ts"):
            shutil.copy(self.ts, os.path.join(self.show, n))
        write_wav(os.path.join(self.adir, "Ch07.wav"), 8, 3.0); write_wav(os.path.join(self.adir, "Ch08.wav"), 8, 3.0)
        first = self.t0 + 0.5
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"usb": {"file": "usb.ts", "pieces": ["usb.ts"], "first": first, "name": "Front"},
                                   "usb2": {"file": "usb2.ts", "pieces": ["usb2.ts"], "first": first, "name": "Fisheye"},
                                   "usb3": {"file": "usb3.ts", "pieces": ["usb3.ts"], "first": first, "name": "Third"},
                                   "a": {"file": "a.ts", "pieces": ["a.ts"], "first": first, "name": "Phone"}}}, fh)
        self.assertEqual(3, deskmux.process(self.show))
        starts = [self.first_loud_s(os.path.join(self.show, n + ".mp4")) for n in ("usb", "usb2", "usb3")]
        for s in starts:
            self.assertAlmostEqual(2.5, s, delta=0.005)                                       # 3.0 - 0.5, the same for all three
        self.assertEqual(1, len(set(round(s, 3) for s in starts)))
        self.assertTrue(os.path.isfile(os.path.join(self.show, "a.ts")))                       # a phone is never given the show mix
        self.assertFalse(os.path.exists(os.path.join(self.show, "a.mp4")))

    def test_a_plugged_in_usb_camera_gets_the_mix_whatever_its_source_is_called(self):
        """2026-12-13 (the owner): a USB camera is known by being plugged in (the recorder writes "usb": true), not by a name like usb2."""
        for n in ("fisheye.ts", "usb2.ts", "usb.ts"):
            if n != "usb.ts":
                shutil.copy(self.ts, os.path.join(self.show, n))
        shutil.copy(self.ts, os.path.join(self.show, "phone.ts"))
        write_wav(os.path.join(self.adir, "Ch07.wav"), 8, 3.0); write_wav(os.path.join(self.adir, "Ch08.wav"), 8, 3.0)
        f = self.t0 + 0.5
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"usb": {"file": "usb.ts", "pieces": ["usb.ts"], "first": f, "usb": True},
                                   "fisheye": {"file": "fisheye.ts", "pieces": ["fisheye.ts"], "first": f, "usb": True},       # not usb\d*
                                   "usb2": {"file": "usb2.ts", "pieces": ["usb2.ts"], "first": f, "usb": True},
                                   "phone": {"file": "phone.ts", "pieces": ["phone.ts"], "first": f, "usb": False}}}, fh)
        self.assertEqual(3, deskmux.process(self.show))
        starts = {n: self.first_loud_s(os.path.join(self.show, n + ".mp4")) for n in ("usb", "fisheye", "usb2")}
        for s in starts.values():
            self.assertAlmostEqual(2.5, s, delta=0.005)
        self.assertFalse(os.path.exists(os.path.join(self.show, "phone.mp4")))

    def test_a_source_the_recorder_did_not_see_plugged_in_is_not_a_usb_camera_even_if_named_usb(self):
        self.assertFalse(deskmux.is_usb_source("usb", {"usb": False}))
        self.assertTrue(deskmux.is_usb_source("fisheye", {"usb": True}))
        self.assertTrue(deskmux.is_usb_source("usb3", {}))               # a manifest from before the flag: the name decides
        self.assertFalse(deskmux.is_usb_source("fisheye", {}))

    def test_a_usb_cameras_own_microphone_is_never_captured(self):
        """The camera pipeline reads the video only (a dongle's H.264 over v4l2, or the Mac's built-in picture): there is no audio input at all,
        so nothing of the camera's microphone is recorded, and the .ts really is sound-less until the show mix is added."""
        from vsswitch.run import webcam_cmd
        for dev, native in (("/dev/video2", True), ("/dev/video2", False), ("avfoundation:0", False)):
            cmd = webcam_cmd(dev, (3840, 2160), native=native)
            text = " ".join(cmd)
            self.assertNotIn("-map 0:a", text); self.assertNotIn("alsa", text); self.assertNotIn("pulse", text)
            self.assertIn("0:v:0", text)

    def test_it_runs_at_a_normal_ish_priority_between_shows_not_the_idle_class(self):
        low = deskmux._low()
        if os.name == "posix":
            self.assertEqual(["nice", "-n", "10"], low[:3])
            if shutil.which("ionice"):
                self.assertNotIn("-c3", low); self.assertEqual(["ionice", "-c2", "-n6"], low[3:6])

    def test_the_done_line_says_where_the_seconds_went_phase_by_phase(self):
        self.wavs(); self.manifest(0.0)
        lines = []
        self.assertEqual(1, deskmux.process(self.show, log=lambda ev, **kw: lines.append((ev, kw))))
        ev, kw = lines[-1]
        self.assertEqual("deskmux_done", ev)
        for k in ("seconds", "size_mb", "mix_s", "ffmpeg_s", "count_ts_s", "count_mp4_s", "finish_s"):
            self.assertIn(k, kw, k); self.assertGreaterEqual(kw[k], 0)
        self.assertLessEqual(sum(kw[k] for k in ("mix_s", "ffmpeg_s", "count_ts_s", "count_mp4_s", "finish_s")), kw["seconds"] + 0.2)

    def test_two_cameras_with_different_starts_share_one_encode_and_each_keeps_its_own_exact_sound_start(self):
        """2026-12-12: the mix was encoded once per camera (18-23 s each on the Pi). Now once per show, then trimmed per camera with -ss."""
        ts2 = os.path.join(self.show, "usb2.ts"); shutil.copy(self.ts, ts2)
        write_wav(os.path.join(self.adir, "Ch07.wav"), 8, 3.0); write_wav(os.path.join(self.adir, "Ch08.wav"), 8, 3.0)
        with open(os.path.join(self.show, "manifest.json"), "w") as fh:
            json.dump({"sources": {"usb": {"file": "usb.ts", "pieces": ["usb.ts"], "first": self.t0 + 0.0},
                                   "usb2": {"file": "usb2.ts", "pieces": ["usb2.ts"], "first": self.t0 + 1.3}}}, fh)
        encodes = []
        real = deskmux.encode_mix
        def spy(*a, **k):
            encodes.append(a[2]); return real(*a, **k)
        deskmux.encode_mix = spy; self.addCleanup(setattr, deskmux, "encode_mix", real)
        self.assertEqual(2, deskmux.process(self.show))
        self.assertEqual(1, len(encodes))                                                # one encode for both
        self.assertAlmostEqual(3.0, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.005)
        self.assertAlmostEqual(1.7, self.first_loud_s(os.path.join(self.show, "usb2.mp4")), delta=0.005)    # 3.0 - 1.3: cut by how late it started
        self.assertEqual([], [f for f in os.listdir(self.show) if f.startswith(".deskmux") or f.endswith(".part")])   # the shared file is gone

    def test_a_camera_that_began_before_the_show_still_gets_its_own_delayed_sound(self):
        self.wavs(click7=1.0, click8=1.0); self.manifest(-0.8)
        self.assertEqual(1, deskmux.process(self.show))
        self.assertAlmostEqual(1.8, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.005)

    def test_a_shared_mix_that_fails_leaves_the_cameras_to_encode_their_own(self):
        self.wavs(click7=1.0, click8=1.0); self.manifest(0.0)
        real = deskmux.encode_mix
        deskmux.encode_mix = lambda *a, **k: "ffmpeg refused the mix: test"; self.addCleanup(setattr, deskmux, "encode_mix", real)
        self.assertEqual(1, deskmux.process(self.show))
        self.assertAlmostEqual(1.0, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.005)

    def test_the_ts_is_read_once_for_its_checks_and_a_sound_track_or_unreadable_file_is_never_replaced(self):
        s = deskmux.scan_ts(self.ts)
        self.assertEqual({"audio": False, "packets": 120, "lead": 0}, s)
        self.assertIsNone(deskmux.scan_ts(self.ts, ffprobe="/nonexistent/ffprobe"))
        self.assertIsNone(deskmux.check_mp4(self.ts + ".missing"))

    def test_a_show_starting_kills_the_read_of_a_camera_file_at_once(self):
        """2026-12-12 review: the read of a 4K .ts ran on to its end after a show started, at the disk's expense."""
        import time, threading
        fake = os.path.join(self.d, "slow_ffprobe")
        with open(fake, "w") as fh:
            fh.write('#!/bin/sh\ncase "$*" in *"select_streams a"*) exit 0;; esac\necho K_\nsleep 60\n')
        os.chmod(fake, 0o755)
        flag = threading.Event(); t0 = time.monotonic()
        threading.Timer(0.6, flag.set).start()
        r = deskmux.scan_ts(self.ts, ffprobe=fake, stop=flag.is_set)
        self.assertIsNone(r); self.assertLess(time.monotonic() - t0, 5.0)
        out = subprocess.run(["pgrep", "-f", fake], capture_output=True, text=True).stdout.strip()
        self.assertEqual("", out)                                                       # no probe left running

    def test_stopping_during_the_mux_leaves_the_ts_alone_and_returns_promptly(self):
        import time, threading
        self.wavs(); self.manifest(0.0)
        flag = threading.Event(); flag.set()
        t0 = time.monotonic()
        self.assertEqual(0, deskmux.process(self.show, stop=flag.is_set))
        self.assertLess(time.monotonic() - t0, 5.0); self.assertTrue(os.path.exists(self.ts))
        self.assertEqual([], [f for f in os.listdir(self.show) if f.endswith(".part") or f.startswith(".deskmux")])

    def test_a_shared_mix_left_by_a_power_cut_is_cleared_with_the_other_stale_files(self):
        open(os.path.join(self.show, deskmux.MIX_PART), "wb").write(b"x" * 50)
        open(os.path.join(self.show, "usb.mp4.part"), "wb").write(b"x" * 50)
        self.assertEqual(2, deskmux.clean_stale(self.show))
        self.assertEqual([], [f for f in os.listdir(self.show) if f.endswith(".part")])

    def test_the_pictures_are_counted_line_by_line_and_a_leading_non_key_run_is_left_out(self):
        s = deskmux.scan_ts(self.ts)                                                    # a normal clip starts on a keyframe
        self.assertEqual(0, s["lead"])
        lines = []
        real = deskmux._run_lines
        def fake(args, stop, on_line):
            for l in ["__", "__", "K_", "__", "K_"]: on_line(l)                          # starts mid-group: 2 pictures before the first keyframe
            return True
        deskmux._run_lines = fake; self.addCleanup(setattr, deskmux, "_run_lines", real)
        s = deskmux.scan_ts(self.ts)
        self.assertEqual({"audio": False, "packets": 3, "lead": 2}, s)

    def test_the_picture_count_is_the_same_for_the_old_and_the_new_ffprobe_output_styles(self):
        """2026-12-12: ffprobe 5.1 (the Pi) prints 'K_,' then an empty line per packet; 9.0 prints 'K_'. Both are the same pictures."""
        real = deskmux._run_lines
        self.addCleanup(setattr, deskmux, "_run_lines", real)
        styles = {"9.0": ["__", "__", "K_", "__", "K_"],
                  "5.1": ["__,", "", "__,", "", "K_,", "", "__,", "", "K_,", ""]}
        for name, lines in styles.items():
            def fake(args, stop, on_line, lines=lines):
                for l in lines: on_line(l)
                return True
            deskmux._run_lines = fake
            self.assertEqual({"audio": False, "packets": 3, "lead": 2}, deskmux.scan_ts(self.ts), name)
        def blank(args, stop, on_line):
            for l in ["", "", ""]: on_line(l)
            return True
        deskmux._run_lines = blank
        self.assertIsNone(deskmux.scan_ts(self.ts))                                     # nothing counted is "cannot tell", never "fine"

    def test_the_mix_is_encoded_with_the_fast_aac_coder_at_the_same_bitrate_and_stays_in_sync(self):
        seen = []
        real = deskmux.subprocess.Popen
        def spy(cmd, *a, **k):
            seen.append(list(cmd)); return real(cmd, *a, **k)
        deskmux.subprocess.Popen = spy; self.addCleanup(setattr, deskmux.subprocess, "Popen", real)
        self.wavs(click7=2.0, click8=2.0); self.manifest(0.5)
        self.assertEqual(1, deskmux.process(self.show))
        enc = [c for c in seen if "amerge=inputs=2[a]" in " ".join(c) and "-aac_coder" in c]
        self.assertTrue(enc); self.assertEqual("fast", enc[0][enc[0].index("-aac_coder") + 1]); self.assertEqual("192k", enc[0][enc[0].index("-b:a") + 1])
        self.assertAlmostEqual(1.5, self.first_loud_s(os.path.join(self.show, "usb.mp4")), delta=0.005)

    def test_a_file_that_cannot_be_read_just_now_is_looked_at_again_not_marked_done(self):
        """2026-12-12: pending() used to read "could not be checked" as "has sound" and remember the file as done, so a probe that failed once
        (the recorder still closing the file) kept the sound step away from it for good."""
        self.wavs(); self.manifest(0.0)
        skip = set()
        self.assertEqual([], deskmux.pending(self.show, None, ffprobe="/nonexistent/ffprobe", skip=skip))
        self.assertEqual(set(), skip)                                                    # not remembered
        self.assertEqual(1, len(deskmux.pending(self.show, None, skip=skip)))            # and found as soon as it can be read
        self.assertIsNone(deskmux.audio_streams(self.ts, ffprobe="/nonexistent/ffprobe"))
        self.assertFalse(deskmux.audio_streams(self.ts))


if __name__ == "__main__":
    unittest.main()
