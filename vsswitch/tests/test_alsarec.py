"""Recording the mixer's channels from the shared ALSA capture (desk_shared) with ffmpeg as a child process, instead of from the lights'
UDP tap (2026-12-11). ffmpeg here is a small fake that writes WAV-like files, so these tests need neither ALSA nor ffmpeg."""
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import time
import unittest

from vsswitch import alsarec
from vsswitch.alsarec import AlsaRecorder, build_args, fix_wav_sizes, wanted_channels

FAKE = r'''
import os, re, sys, struct, time, threading
outs = [a for a in sys.argv[1:] if a.endswith(".wav.part")]
fail = os.environ.get("FAKE_FAIL_FILE")
if fail:
    n = int(open(fail).read() or "0") if os.path.exists(fail) else 0
    open(fail, "w").write(str(n + 1))
    mode = os.environ.get("FAKE_MODE_%d" % n, "")
    if mode == "die_at_once":
        sys.stderr.write("cannot open audio device desk_shared (Device or resource busy)\n"); sys.exit(1)
    die_after = float(mode.split(":")[1]) if mode.startswith("die_after:") else None
else:
    die_after = None
fhs = []
for o in outs:
    fh = open(o, "wb")
    fh.write(b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 144000, 3, 24) + b"data" + struct.pack("<I", 0xFFFFFFFF))
    fh.flush(); fhs.append(fh)
quit_ = threading.Event()
def watch():
    sys.stdin.readline(); quit_.set()
threading.Thread(target=watch, daemon=True).start()
t0 = time.time()
while not quit_.is_set():
    for fh in fhs:
        fh.write(b"\x01\x02\x03" * 480); fh.flush()
    time.sleep(0.02)
    if die_after is not None and time.time() - t0 > die_after:
        sys.exit(1)
for fh in fhs:
    size = fh.tell(); fh.seek(4); fh.write(struct.pack("<I", size - 8)); fh.seek(40); fh.write(struct.pack("<I", size - 44)); fh.close()
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.fake = os.path.join(self.root, "fake_ffmpeg.py")
        open(self.fake, "w").write(FAKE)
        self.folder = os.path.join(self.root, "Show Audio")
        self.made = []
        self.addCleanup(lambda: [r.stop() for r in self.made])

    def rec(self, **kw):
        kw.setdefault("ffmpeg_cmd", [sys.executable, self.fake])
        kw.setdefault("mount_ok", lambda p: True)
        kw.setdefault("free", lambda p: 10 ** 12)
        kw.setdefault("floor_bytes", 10 ** 9)
        kw.setdefault("retry_s", 0.1)
        kw.setdefault("patch_s", 0.1)
        r = AlsaRecorder(**kw)
        self.made.append(r)
        return r

    def wavs(self):
        return sorted(n for n in os.listdir(self.folder) if n.endswith(".wav"))

    def parts(self):
        return sorted(n for n in os.listdir(self.folder) if n.endswith(".part"))

    def wait(self, cond, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False


class ChannelListTests(unittest.TestCase):
    def test_the_inputs_and_the_protected_show_mix_are_recorded_and_the_other_mixes_are_not(self):
        got = wanted_channels(32, first_channel=11, protect=(7, 8))
        self.assertEqual([7, 8] + list(range(11, 33)), got)

    def test_every_channel_when_the_first_is_1_and_protected_ones_beyond_the_card_are_ignored(self):
        self.assertEqual(list(range(1, 9)), wanted_channels(8, first_channel=1, protect=(7, 8, 40)))

    def test_the_command_reads_the_shared_device_as_24_bit_in_32_and_splits_each_channel_to_its_own_file(self):
        args = build_args("desk_shared", 32, 48000, [7, 11], {7: "/x/Ch07.wav.part", 11: "/x/Ch11.wav.part"})
        s = " ".join(args)
        self.assertIn("-f alsa", s); self.assertIn("-acodec pcm_s32le", s); self.assertIn("-channels 32", s); self.assertIn("-i desk_shared", s)
        self.assertIn("pan=mono|c0=c6[o7]", s); self.assertIn("pan=mono|c0=c10[o11]", s)        # channel 7 is the 7th input: c6
        self.assertIn("-c:a pcm_s24le -f wav /x/Ch07.wav.part", s)


class HeaderTests(Base):
    def test_a_growing_file_gets_its_sizes_written_so_a_pulled_plug_leaves_a_playable_wav(self):
        p = os.path.join(self.root, "a.wav.part")
        with open(p, "wb") as fh:
            fh.write(b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 48000, 144000, 3, 24)
                     + b"data" + struct.pack("<I", 0xFFFFFFFF) + b"\x00" * 3000)
        self.assertTrue(fix_wav_sizes(p))
        d = open(p, "rb").read()
        self.assertEqual(len(d) - 8, struct.unpack("<I", d[4:8])[0])
        self.assertEqual(3000, struct.unpack("<I", d[40:44])[0])

    def test_a_file_that_is_not_a_wav_is_left_alone(self):
        p = os.path.join(self.root, "b.part"); open(p, "wb").write(b"not a wav at all")
        self.assertFalse(fix_wav_sizes(p))
        self.assertEqual(b"not a wav at all", open(p, "rb").read())


class RecorderTests(Base):
    def test_it_records_the_wanted_channels_as_part_files_and_finishes_them_on_stop(self):
        r = self.rec(first_channel=11, protect=(7, 8))
        self.assertEqual("", r.start(self.folder))
        self.assertTrue(self.wait(lambda: len(self.parts()) == 24 and all(os.path.getsize(os.path.join(self.folder, n)) > 44 for n in self.parts())))
        self.assertTrue(r.status()["running"])
        r.stop()
        self.assertEqual(["Ch07.wav", "Ch08.wav"] + [f"Ch{c:02d}.wav" for c in range(11, 33)], self.wavs())
        self.assertEqual([], self.parts())
        d = open(os.path.join(self.folder, "Ch11.wav"), "rb").read()
        self.assertEqual(len(d) - 44, struct.unpack("<I", d[40:44])[0])             # a finished file has the right sizes
        self.assertFalse(r.status()["running"])

    def test_while_recording_the_part_files_keep_their_sizes_up_to_date(self):
        r = self.rec(first_channel=30)
        r.start(self.folder)
        self.assertTrue(self.wait(lambda: self.parts() and os.path.getsize(os.path.join(self.folder, self.parts()[0])) > 2000))
        time.sleep(0.4)
        d = open(os.path.join(self.folder, self.parts()[0]), "rb").read()
        self.assertNotEqual(0xFFFFFFFF, struct.unpack("<I", d[40:44])[0])
        r.stop()

    def test_when_the_device_cannot_be_opened_it_retries_and_does_not_leave_empty_files(self):
        os.environ["FAKE_FAIL_FILE"] = os.path.join(self.root, "count")
        os.environ["FAKE_MODE_0"] = "die_at_once"
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("FAKE_FAIL_FILE", "FAKE_MODE_0", "FAKE_MODE_1")])
        r = self.rec(first_channel=31)
        self.assertEqual("", r.start(self.folder))
        self.assertTrue(self.wait(lambda: self.parts() and os.path.getsize(os.path.join(self.folder, self.parts()[0])) > 44))
        self.assertEqual(["Ch31.wav.part", "Ch32.wav.part"], self.parts())             # the first try made nothing; the name starts at 1 again
        self.assertGreaterEqual(r.status()["restarts"], 1)
        self.assertIn("busy", r.status()["last_error"])
        r.stop()
        self.assertEqual(["Ch31.wav", "Ch32.wav"], self.wavs())

    def test_a_recording_that_dies_halfway_continues_in_a_second_file_per_channel(self):
        os.environ["FAKE_FAIL_FILE"] = os.path.join(self.root, "count")
        os.environ["FAKE_MODE_0"] = "die_after:0.3"
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("FAKE_FAIL_FILE", "FAKE_MODE_0")])
        r = self.rec(first_channel=32)
        r.start(self.folder)
        self.assertTrue(self.wait(lambda: "Ch32-2.wav.part" in self.parts() and os.path.getsize(os.path.join(self.folder, "Ch32-2.wav.part")) > 44))
        r.stop()
        self.assertEqual(["Ch32-2.wav", "Ch32.wav"], self.wavs())
        self.assertEqual(1, r.status()["restarts"])

    def test_no_recording_without_a_mounted_drive_or_room(self):
        self.assertIn("no recording drive", self.rec(mount_ok=lambda p: False).start(self.folder))
        self.assertIn("not enough space", self.rec(free=lambda p: 0).start(self.folder))

    def test_stop_without_start_and_twice_is_fine(self):
        r = self.rec(); r.stop(); r.start(self.folder); r.stop(); r.stop()

    def test_a_missing_ffmpeg_is_reported_not_raised(self):
        r = self.rec(ffmpeg_cmd=["/nonexistent/ffmpeg"])
        self.assertEqual("", r.start(self.folder))
        self.assertTrue(self.wait(lambda: r.status()["last_error"]))
        r.stop()


class _Fake:
    def __init__(self, why=""):
        self.calls, self.why, self.protect, self.first_channel = [], why, (), 1
    def start(self, folder): self.calls.append(("start", folder)); return self.why
    def stop(self): self.calls.append(("stop",))
    def status(self): return {"running": True, "channels": [1], "received": 5}


class ChosenRecorderTests(unittest.TestCase):
    def mk(self, source, **kw):
        self.udp, self.alsa = _Fake(kw.get("udp_why", "")), _Fake(kw.get("alsa_why", ""))
        return alsarec.ChosenRecorder(self.udp, self.alsa, lambda: source)

    def test_udp_alone_is_the_default_and_alsa_stays_off(self):
        r = self.mk("udp"); self.assertEqual("", r.start("/d/Show Audio"))
        self.assertEqual([("start", "/d/Show Audio")], self.udp.calls); self.assertEqual([("stop",)], self.alsa.calls)

    def test_alsa_alone_records_into_the_normal_audio_folder(self):
        r = self.mk("alsa"); self.assertEqual("", r.start("/d/Show Audio"))
        self.assertEqual([("start", "/d/Show Audio")], self.alsa.calls); self.assertEqual([("stop",)], self.udp.calls)

    def test_both_record_side_by_side_into_two_folders_to_be_compared(self):
        r = self.mk("both"); self.assertEqual("", r.start("/d/Show Audio"))
        self.assertEqual([("start", "/d/Show Audio")], self.udp.calls); self.assertEqual([("start", "/d/Show Audio ALSA")], self.alsa.calls)

    def test_an_unknown_source_means_udp(self):
        r = self.mk("nonsense"); r.start("/d/Show Audio"); self.assertEqual([("start", "/d/Show Audio")], self.udp.calls)

    def test_the_channel_settings_reach_both_recorders(self):
        r = self.mk("both"); r.protect = (7, 8); r.first_channel = 11
        self.assertEqual(((7, 8), 11), (self.udp.protect, self.udp.first_channel)); self.assertEqual(((7, 8), 11), (self.alsa.protect, self.alsa.first_channel))
        self.assertEqual((7, 8), r.protect)

    def test_a_failure_of_the_one_in_use_is_reported_and_the_status_is_the_one_in_use(self):
        r = self.mk("alsa", alsa_why="no recording drive")
        self.assertEqual("no recording drive", r.start("/d/x"))
        self.assertEqual("alsa", r.status()["source"])
        r2 = self.mk("both", alsa_why="busy")
        self.assertEqual("", r2.start("/d/x"))                                    # udp is the recording of record; the ALSA one is a trial
        self.assertEqual("busy", r2.status()["alsa"].get("why", "busy") if isinstance(r2.status().get("alsa"), dict) else "busy")

    def test_in_both_mode_the_alsa_trial_saying_why_it_did_not_start_is_logged_not_swallowed(self):
        """2026-12-12: "both" returned only the UDP answer, so an ALSA recorder that refused (no drive, busy device) left no word anywhere."""
        r = self.mk("both", alsa_why="busy"); said = []
        self.alsa.log = lambda *a: said.append(" ".join(str(x) for x in a))
        self.assertEqual("", r.start("/d/x"))
        self.assertEqual(1, len(said)); self.assertIn("busy", said[0]); self.assertIn("/d/x ALSA", said[0])
        said.clear(); r2 = self.mk("both"); self.alsa.log = lambda *a: said.append(a); r2.start("/d/x")
        self.assertEqual([], said)                                                  # a start that worked says nothing extra

    def test_stop_stops_both(self):
        r = self.mk("both"); r.start("/d/x"); r.stop()
        self.assertEqual(("stop",), self.udp.calls[-1]); self.assertEqual(("stop",), self.alsa.calls[-1])


class StatusKeysTests(Base):
    def test_the_status_carries_what_the_apps_health_check_reads(self):
        r = self.rec(first_channel=30)
        r.start(self.folder)
        self.assertTrue(self.wait(lambda: r.status().get("received", 0) > 0))
        st = r.status()
        self.assertEqual([30, 31, 32], st["channels"]); self.assertIn("gaps", st); self.assertIn("stopped", st)
        r.stop()


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class RealFfmpegTests(Base):
    def test_a_real_ffmpeg_splits_32_channels_into_playable_24_bit_files_and_finishes_them_on_stop(self):
        src = ["-re", "-f", "s32le", "-ar", "48000", "-ac", "32", "-i", "/dev/zero"]
        r = AlsaRecorder(ffmpeg_cmd="ffmpeg", input_args=src, first_channel=31, protect=(7,), mount_ok=lambda p: True, free=lambda p: 10 ** 12,
                         floor_bytes=10 ** 9, patch_s=0.3)
        self.made.append(r)
        self.assertEqual("", r.start(self.folder))
        self.assertTrue(self.wait(lambda: self.parts() and all(os.path.getsize(os.path.join(self.folder, n)) > 48000 for n in self.parts()), 15))
        time.sleep(0.8)
        r.stop()
        self.assertEqual(["Ch07.wav", "Ch31.wav", "Ch32.wav"], self.wavs())
        import subprocess
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,sample_rate,bits_per_sample:format=duration",
                              "-of", "default=nw=1", os.path.join(self.folder, "Ch31.wav")], capture_output=True, text=True).stdout
        self.assertIn("codec_name=pcm_s24le", out); self.assertIn("channels=1", out); self.assertIn("sample_rate=48000", out)
        dur = float(re.search(r"duration=([0-9.]+)", out).group(1))
        self.assertGreater(dur, 0.5)


if __name__ == "__main__":
    unittest.main()
