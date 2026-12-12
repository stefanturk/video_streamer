import json
import os
import queue
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
import wave

from vsswitch import multitrack as mt
from vsswitch.multitrack import MultitrackRecorder, decode_s24, encode_s24, parse_vst2

FRAMES = 384


def pkt(seq, first, chans, frames=FRAMES, rate=48000, bits=24, magic=b"VST2"):
    """A VST2 packet whose sample k of channel c is the int value chans[c](k) (or a constant)."""
    n = len(chans)
    vals = []
    for k in range(frames):
        for c in chans:
            vals.append(c(k) if callable(c) else c)
    return struct.pack("<4sIIBBBB", magic, seq, rate, n, bits, 1, first) + encode_s24(vals)


class FakeSock:
    """Packets in, timeouts when empty, like a UDP socket with settimeout()."""

    def __init__(self):
        self.q: "queue.Queue" = queue.Queue()
        self.closed = False

    def feed(self, *packets):
        for p in packets:
            self.q.put(p)

    def recv(self, n):
        if self.closed:
            raise OSError("closed")
        try:
            return self.q.get(timeout=0.02)
        except queue.Empty:
            raise socket.timeout()

    def drained(self, timeout=5.0):
        end = time.time() + timeout
        while not self.q.empty() and time.time() < end:
            time.sleep(0.005)
        time.sleep(0.05)
        return self.q.empty()

    def close(self):
        self.closed = True


def wav_info(path):
    with wave.open(path, "rb") as w:
        return w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes(), w.readframes(w.getnframes())


class ParseTests(unittest.TestCase):
    def test_24_bit_round_trip_and_known_bytes(self):
        self.assertEqual(bytes([0, 0, 0x20, 0, 0, 0xE0, 0xFF, 0xFF, 0x7F, 0x01, 0x00, 0x80]),
                         encode_s24([2097152, -2097152, 8388607, -8388607]))
        vals = [0, 1, -1, 8388607, -8388608, 123456, -654321]
        self.assertEqual(vals, decode_s24(encode_s24(vals)))

    def test_parse_reads_the_header_and_keeps_the_samples(self):
        p = pkt(7, 11, [1, 2, 3], frames=4)
        h = parse_vst2(p)
        self.assertEqual((7, 48000, 3, 11, 4), (h.seq, h.rate, h.channels, h.first, h.frames))
        self.assertEqual([1, 2, 3] * 4, decode_s24(h.pcm))

    def test_parse_rejects_what_is_not_a_whole_vst2_packet(self):
        good = pkt(0, 1, [0, 0], frames=4)
        self.assertIsNone(parse_vst2(b"VST1" + good[4:]))                 # the stereo stream is not ours
        self.assertIsNone(parse_vst2(good[:-1]))                          # a torn sample
        self.assertIsNone(parse_vst2(good[:16]))                          # no samples
        self.assertIsNone(parse_vst2(pkt(0, 1, [0], bits=16, frames=4)))  # only 24-bit
        self.assertIsNone(parse_vst2(pkt(0, 0, [0], frames=4)))           # channels are 1-based
        self.assertIsNone(parse_vst2(pkt(0, 255, [0, 0], frames=4)))      # past channel 255
        self.assertIsNone(parse_vst2(b""))

    def test_split_channels_pulls_one_channel_out_of_interleaved_samples(self):
        h = parse_vst2(pkt(0, 5, [lambda k: k, lambda k: -k, 9], frames=3))
        a, b, c = mt.split_channels(h.pcm, 3)
        self.assertEqual(([0, 1, 2], [0, -1, -2], [9, 9, 9]), (decode_s24(a), decode_s24(b), decode_s24(c)))

    def test_default_names(self):
        self.assertEqual("Ch01.wav", mt.default_name(1, 1))
        self.assertEqual("Ch32.wav", mt.default_name(32, 1))
        self.assertEqual("Ch05-2.wav", mt.default_name(5, 2))


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.folder = os.path.join(self.root, "Show Audio")
        self.free = 10 ** 12
        self.made = []
        self.logs = []

    def tearDown(self):
        for r in self.made:
            r.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def rec(self, **kw):
        self.sock = kw.pop("sock", None) or FakeSock()
        kw.setdefault("mount_ok", lambda p: True)
        kw.setdefault("free", lambda p: self.free)
        kw.setdefault("floor_bytes", 10 ** 9)
        r = MultitrackRecorder(sock_factory=lambda: self.sock, log=lambda *a: self.logs.append(a), **kw)
        self.made.append(r)
        return r

    def path(self, name):
        return os.path.join(self.folder, name)

    def test_channels_below_the_first_one_to_record_are_not_written(self):
        """2026-12-11 (the owner): channels 1-10 are the mixer's own mixes, used in the programs but not recorded; 11-32 are the inputs."""
        r = self.rec(first_channel=11)
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(pkt(0, 9, [100, 200, 300, 400]), pkt(1, 9, [100, 200, 300, 400]))     # channels 9, 10, 11, 12 in one packet
        self.assertTrue(self.sock.drained())
        r.stop()
        names = sorted(os.listdir(self.folder))
        self.assertEqual(["Ch11.wav", "Ch12.wav"], [n for n in names if n.endswith(".wav")])
        with wave.open(self.path("Ch11.wav")) as w:
            self.assertEqual(2 * FRAMES, w.getnframes())

    def test_a_gap_is_filled_only_for_the_channels_that_are_recorded(self):
        r = self.rec(first_channel=11)
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(pkt(0, 9, [1, 2, 3, 4]), pkt(3, 9, [1, 2, 3, 4]))                     # two blocks missing in between
        self.assertTrue(self.sock.drained())
        r.stop()
        self.assertEqual(["Ch11.wav", "Ch12.wav"], sorted(n for n in os.listdir(self.folder) if n.endswith(".wav")))
        with wave.open(self.path("Ch12.wav")) as w:
            self.assertEqual(4 * FRAMES, w.getnframes())

    def test_a_tap_that_sends_only_channels_11_to_32_is_filed_under_the_right_names(self):
        """The lights may send just the inputs (header: first channel 11, 22 channels): channel 11 must be Ch11.wav, not Ch01.wav, and each
        file must hold ITS channel's samples (channel c carries the constant c * 1000)."""
        r = self.rec(first_channel=11)
        self.assertEqual("", r.start(self.folder))
        chans = [c * 1000 for c in range(11, 33)]
        self.sock.feed(pkt(0, 11, chans), pkt(1, 11, chans), pkt(2, 11, chans))
        self.assertTrue(self.sock.drained())
        r.stop()
        wavs = sorted(n for n in os.listdir(self.folder) if n.endswith(".wav"))
        self.assertEqual([f"Ch{c:02d}.wav" for c in range(11, 33)], wavs)
        for c in (11, 20, 32):
            with wave.open(self.path(f"Ch{c:02d}.wav")) as w:
                self.assertEqual(3 * FRAMES, w.getnframes())
                self.assertEqual(c * 1000, decode_s24(w.readframes(1))[0])

    def test_a_tap_of_channels_11_to_32_and_a_tap_of_all_32_give_the_same_files(self):
        full = self.rec(first_channel=11)
        self.assertEqual("", full.start(self.folder))
        self.sock.feed(*[pkt(i, 1, [c * 1000 for c in range(1, 33)]) for i in range(3)])
        self.assertTrue(self.sock.drained())
        full.stop()
        a = {n: open(self.path(n), "rb").read() for n in os.listdir(self.folder) if n.endswith(".wav")}
        shutil.rmtree(self.folder)
        small = self.rec(first_channel=11)
        self.assertEqual("", small.start(self.folder))
        self.sock.feed(*[pkt(i, 11, [c * 1000 for c in range(11, 33)]) for i in range(3)])
        self.assertTrue(self.sock.drained())
        small.stop()
        b = {n: open(self.path(n), "rb").read() for n in os.listdir(self.folder) if n.endswith(".wav")}
        self.assertEqual(sorted(a), sorted(b))
        self.assertEqual(a, b)

    def test_the_show_mix_channels_are_still_recorded_when_the_rest_of_1_to_10_are_skipped(self):
        """The Pi puts the show mix (channels 7 and 8) on the USB camera's file after Stop (vsapp/deskmux.py), so those two files must exist."""
        r = self.rec(first_channel=11, protect=(7, 8))
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(*[pkt(i, 1, [c * 1000 for c in range(1, 13)]) for i in range(2)])      # channels 1..12 in one packet
        self.assertTrue(self.sock.drained())
        r.stop()
        self.assertEqual(["Ch07.wav", "Ch08.wav", "Ch11.wav", "Ch12.wav"], sorted(n for n in os.listdir(self.folder) if n.endswith(".wav")))
        for c in (7, 8, 11, 12):
            with wave.open(self.path(f"Ch{c:02d}.wav")) as w:
                self.assertEqual(2 * FRAMES, w.getnframes())
                self.assertEqual(c * 1000, decode_s24(w.readframes(1))[0])

    def test_a_gap_is_filled_for_the_show_mix_channels_too(self):
        r = self.rec(first_channel=11, protect=(7, 8))
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(pkt(0, 1, [5] * 12), pkt(3, 1, [5] * 12))
        self.assertTrue(self.sock.drained())
        r.stop()
        with wave.open(self.path("Ch08.wav")) as w:
            self.assertEqual(4 * FRAMES, w.getnframes())

    def test_by_default_every_channel_is_recorded(self):
        r = self.rec()
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(pkt(0, 1, [1, 2]))
        self.assertTrue(self.sock.drained())
        r.stop()
        self.assertEqual(["Ch01.wav", "Ch02.wav"], sorted(n for n in os.listdir(self.folder) if n.endswith(".wav")))

    def test_a_show_where_nothing_arrived_leaves_no_empty_audio_folder(self):
        """2026-12-03 (recording follows what is plugged in): no audio interface = no audio, and nothing left behind to explain."""
        r = self.rec()
        self.assertEqual("", r.start(self.folder))
        self.assertTrue(os.path.isdir(self.folder))
        r.stop()
        self.assertFalse(os.path.exists(self.folder))

    def test_a_folder_with_something_in_it_stays(self):
        r = self.rec()
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(pkt(0, 11, [lambda k: k]))
        self.assertTrue(self.sock.drained())
        r.stop()
        self.assertTrue(os.path.isdir(self.folder))

    def test_one_mono_24_bit_wav_per_channel_renamed_from_part_on_stop(self):
        r = self.rec()
        self.assertEqual("", r.start(self.folder))
        self.sock.feed(*[pkt(s, 11, [lambda k, s=s: s * 1000 + k, lambda k: -k, 77]) for s in range(5)])
        self.assertTrue(self.sock.drained())
        self.assertTrue(os.path.exists(self.path("Ch11.wav.part")))
        r.stop()
        self.assertEqual(["Ch11.wav", "Ch12.wav", "Ch13.wav"], sorted(f for f in os.listdir(self.folder) if f.endswith(".wav")))
        self.assertFalse([f for f in os.listdir(self.folder) if f.endswith(".part")])
        nch, width, rate, nframes, data = wav_info(self.path("Ch11.wav"))
        self.assertEqual((1, 3, 48000, 5 * FRAMES), (nch, width, rate, nframes))
        self.assertEqual([s * 1000 + k for s in range(5) for k in range(FRAMES)], decode_s24(data))
        self.assertEqual([-k for k in range(FRAMES)] * 5, decode_s24(wav_info(self.path("Ch12.wav"))[4]))
        self.assertEqual([77] * 5 * FRAMES, decode_s24(wav_info(self.path("Ch13.wav"))[4]))
        st = r.status()
        self.assertFalse(st["running"])
        self.assertEqual([11, 12, 13], st["channels"])
        self.assertEqual(3 * 5 * FRAMES * 3, st["bytes"])
        self.assertEqual((0, 0), (st["drops"], st["gaps"]))
        self.assertTrue(self.sock.closed)

    def test_mix_and_inputs_in_separate_packets_of_one_block_stay_aligned(self):
        r = self.rec(); r.start(self.folder)
        for s in range(3):
            self.sock.feed(pkt(s, 1, [s, s]), pkt(s, 11, [s] * 22))
        self.assertTrue(self.sock.drained()); r.stop()
        self.assertEqual(24, len([f for f in os.listdir(self.folder) if f.endswith(".wav")]))
        for name in ("Ch01.wav", "Ch02.wav", "Ch11.wav", "Ch32.wav"):
            self.assertEqual([0] * FRAMES + [1] * FRAMES + [2] * FRAMES, decode_s24(wav_info(self.path(name))[4]), name)

    def test_header_is_right_while_still_recording_so_a_pulled_plug_leaves_a_playable_file(self):
        r = self.rec(sync_s=0.05); r.start(self.folder)
        self.sock.feed(*[pkt(s, 3, [lambda k, s=s: s - k]) for s in range(4)])
        self.assertTrue(self.sock.drained())
        part = self.path("Ch03.wav.part")
        end = time.time() + 3
        while time.time() < end:
            try:
                if wav_info(part)[3] == 4 * FRAMES:
                    break
            except (wave.Error, EOFError, struct.error):
                pass
            time.sleep(0.02)
        # never stopped: this is what is on the disk if the power went now
        nch, width, rate, nframes, data = wav_info(part)
        self.assertEqual((1, 3, 48000, 4 * FRAMES), (nch, width, rate, nframes))
        self.assertEqual([s - k for s in range(4) for k in range(FRAMES)], decode_s24(data))
        raw = open(part, "rb").read()
        riff, = struct.unpack("<I", raw[4:8]); dsize, = struct.unpack("<I", raw[40:44])
        self.assertEqual((len(raw) - 8, len(raw) - 44), (riff, dsize))
        self.assertGreaterEqual(r.status()["syncs"], 1)

    def test_a_missing_block_is_logged_and_filled_with_silence(self):
        r = self.rec(); r.start(self.folder)
        self.sock.feed(pkt(0, 1, [5, 6]), pkt(1, 1, [5, 6]), pkt(4, 1, [5, 6]), pkt(5, 1, [5, 6]))
        self.assertTrue(self.sock.drained()); r.stop()
        got = decode_s24(wav_info(self.path("Ch01.wav"))[4])
        self.assertEqual([5] * 2 * FRAMES + [0] * 2 * FRAMES + [5] * 2 * FRAMES, got)
        self.assertEqual(6 * FRAMES, wav_info(self.path("Ch02.wav"))[3])
        st = r.status()
        self.assertEqual((1, 2), (st["gaps"], st["lost"]))
        lines = open(self.path("gaps.log")).read().strip().splitlines()
        self.assertEqual(1, len(lines))
        self.assertIn("expected 2", lines[0]); self.assertIn("got 4", lines[0]); self.assertIn("lost 2", lines[0])
        self.assertIn("ch 1-2", lines[0])

    def test_a_channel_that_starts_late_is_padded_to_line_up(self):
        r = self.rec(); r.start(self.folder)
        # block 0 of channels 11-12 was lost before the recorder ever saw that run
        self.sock.feed(pkt(0, 1, [1]), pkt(1, 1, [1]), pkt(1, 11, [2, 2]), pkt(2, 1, [1]), pkt(2, 11, [2, 2]))
        self.assertTrue(self.sock.drained()); r.stop()
        self.assertEqual([0] * FRAMES + [2] * 2 * FRAMES, decode_s24(wav_info(self.path("Ch11.wav"))[4]))
        self.assertEqual(3 * FRAMES, wav_info(self.path("Ch01.wav"))[3])

    def test_a_late_duplicate_is_dropped_and_a_sender_restart_does_not_add_hours_of_silence(self):
        r = self.rec(); r.start(self.folder)
        self.sock.feed(pkt(1000, 1, [1]), pkt(1001, 1, [1]), pkt(1001, 1, [9]), pkt(0, 1, [3]), pkt(1, 1, [3]))
        self.assertTrue(self.sock.drained()); r.stop()
        got = decode_s24(wav_info(self.path("Ch01.wav"))[4])
        self.assertEqual([1] * 2 * FRAMES, got[:2 * FRAMES])
        self.assertEqual([3] * 2 * FRAMES, got[-2 * FRAMES:])
        self.assertLess(len(got), 10 * FRAMES)                       # no 4-billion-block fill
        self.assertIn("restart", open(self.path("gaps.log")).read())
        self.assertEqual(1, r.status()["late"])

    def test_bad_packets_are_counted_not_written(self):
        r = self.rec(); r.start(self.folder)
        self.sock.feed(b"junk", pkt(0, 1, [4]), b"VST1" + b"\0" * 100)
        self.assertTrue(self.sock.drained()); r.stop()
        self.assertEqual(2, r.status()["bad"])
        self.assertEqual(FRAMES, wav_info(self.path("Ch01.wav"))[3])

    def test_rotates_to_a_numbered_file_before_the_wav_size_limit(self):
        r = self.rec(rotate_bytes=FRAMES * 3 * 2 + 10); r.start(self.folder)
        self.sock.feed(*[pkt(s, 1, [s]) for s in range(5)])
        self.assertTrue(self.sock.drained()); r.stop()
        self.assertEqual(["Ch01-2.wav", "Ch01-3.wav", "Ch01.wav"], sorted(f for f in os.listdir(self.folder) if f.endswith(".wav")))
        self.assertEqual([0] * FRAMES + [1] * FRAMES, decode_s24(wav_info(self.path("Ch01.wav"))[4]))
        self.assertEqual([2] * FRAMES + [3] * FRAMES, decode_s24(wav_info(self.path("Ch01-2.wav"))[4]))
        self.assertEqual([4] * FRAMES, decode_s24(wav_info(self.path("Ch01-3.wav"))[4]))
        self.assertEqual(5 * FRAMES * 3, r.status()["bytes"])

    def test_names_come_from_the_callable(self):
        r = self.rec(name=lambda ch, part: f"Input {ch}.wav"); r.start(self.folder)
        self.sock.feed(pkt(0, 21, [1]))
        self.assertTrue(self.sock.drained()); r.stop()
        self.assertTrue(os.path.exists(self.path("Input 21.wav")))

    def test_refuses_to_start_without_a_mounted_drive_with_room(self):
        r = self.rec(mount_ok=lambda p: False)
        self.assertIn("drive", r.start(self.folder))
        self.assertFalse(os.path.exists(self.folder)); self.assertFalse(r.status()["running"])
        self.free = 10
        r2 = self.rec()
        self.assertIn("space", r2.start(self.folder))
        r3 = self.rec()
        self.assertIn("not found", r3.start(os.path.join(self.root, "nope", "Show Audio")))

    def test_default_mount_check_is_record_mount_ok(self):
        from vsswitch import record
        seen = []
        orig = record.mount_ok
        record.mount_ok = lambda p, allow_root=False: seen.append((p, allow_root)) or False
        try:
            r = MultitrackRecorder(sock_factory=FakeSock, free=lambda p: 10 ** 12, allow_root=True)
            self.made.append(r)
            self.assertNotEqual("", r.start(self.folder))
        finally:
            record.mount_ok = orig
        self.assertEqual([(self.root, True)], seen)

    def test_stops_by_itself_at_the_disk_floor_and_keeps_what_it_has(self):
        r = self.rec(check_s=0.0); r.start(self.folder)
        self.sock.feed(pkt(0, 1, [1]), pkt(1, 1, [1]))
        self.assertTrue(self.sock.drained())
        self.free = 10
        self.sock.feed(pkt(2, 1, [1]))
        end = time.time() + 3
        while r.status()["running"] and time.time() < end:
            time.sleep(0.01)
        st = r.status()
        self.assertFalse(st["running"]); self.assertEqual("disk floor", st["stopped"])
        self.assertTrue(os.path.exists(self.path("Ch01.wav")))      # finished and renamed, not left as .part
        self.assertLessEqual(wav_info(self.path("Ch01.wav"))[3], 3 * FRAMES)
        self.sock.feed(pkt(3, 1, [1]))
        time.sleep(0.1)
        self.assertLessEqual(wav_info(self.path("Ch01.wav"))[3], 3 * FRAMES)

    def test_a_write_error_stops_and_is_reported(self):
        class Broken:
            def __init__(self, path): self.f = open(path, "w+b"); self.n = 0
            def write(self, b):
                self.n += 1
                if self.n > 3:
                    raise OSError(5, "I/O error")
                return self.f.write(b)
            def __getattr__(self, k): return getattr(self.f, k)
        r = self.rec(opener=Broken); r.start(self.folder)
        self.sock.feed(*[pkt(s, 1, [1]) for s in range(5)])
        end = time.time() + 3
        while r.status()["running"] and time.time() < end:
            time.sleep(0.01)
        st = r.status()
        self.assertFalse(st["running"]); self.assertIn("I/O error", st["last_error"])

    def test_a_slow_disk_never_blocks_receiving_overflow_is_counted(self):
        gate = threading.Event()

        class Slow:
            def __init__(self, path): self.f = open(path, "w+b")
            def write(self, b):
                gate.wait(5)
                return self.f.write(b)
            def __getattr__(self, k): return getattr(self.f, k)

        r = self.rec(opener=Slow, max_packets=8); r.start(self.folder)
        t0 = time.time()
        self.sock.feed(*[pkt(s, 1, [1]) for s in range(200)])
        self.assertTrue(self.sock.drained(timeout=3))                # the reader kept up although the writer is stuck
        self.assertLess(time.time() - t0, 3)
        st = r.status()
        self.assertGreater(st["drops"], 150)
        self.assertEqual(200, st["received"])
        gate.set(); r.stop()

    # --- the 50 dB check: channels nothing was plugged into are not kept (2026-11-30) ---------------------------------------------
    def fake_trash(self):
        """What the app's Trash does, in miniature: moves the files into a folder beside the show and remembers the call."""
        calls = []
        def put(paths, reason):
            calls.append((sorted(os.path.basename(p) for p in paths), reason))
            os.makedirs(os.path.join(self.root, "trash"), exist_ok=True)
            for p in paths:
                shutil.move(p, os.path.join(self.root, "trash", os.path.basename(p)))
            return "t1"
        return put, calls

    def test_find_dead_is_the_ableton_loader_rule_more_than_50_db_below_the_loudest_or_silent(self):
        full = 2 ** 23
        peaks = {1: full // 2, 2: int(full * 10 ** (-70 / 20)), 3: 0, 4: int(full * 10 ** (-40 / 20)), 5: int(full * 10 ** (-55 / 20))}
        self.assertEqual([2, 3], mt.find_dead(peaks))                          # loudest -6 dBFS: 2 is 64 down, 3 silent; 5 is -55 = 49 down: kept
        self.assertEqual([2, 3, 5], mt.find_dead(peaks, limit_db=45))
        self.assertEqual([3], mt.find_dead(peaks, limit_db=65))
        self.assertEqual([3], mt.find_dead({1: full // 2, 3: 0, 4: int(full * 10 ** (-40 / 20))}))     # 40 dB down is a real, quiet channel

    def test_find_dead_keeps_the_mix_and_everything_when_nothing_is_loud(self):
        full = 2 ** 23
        self.assertEqual([], mt.find_dead({7: 0, 8: 0, 1: full // 4}, protect=(7, 8)))           # a silent mix is kept
        self.assertEqual([], mt.find_dead({1: 0, 2: 0, 3: 0}))                 # all silent: nothing to compare against, keep it all
        quiet = {1: int(full * 10 ** (-60 / 20)), 2: 0}
        self.assertEqual([], mt.find_dead(quiet))                              # nothing above -40 dBFS: a mixer that was muted, keep it all
        self.assertEqual([], mt.find_dead({}))

    def feed_show(self, r, chans, blocks=4):
        """chans: {channel: constant sample value}; one VST2 packet per block carries them all (first channel = lowest)."""
        first = min(chans)
        vals = [chans[c] for c in range(first, first + len(chans))]
        self.sock.feed(*[pkt(s, first, vals) for s in range(blocks)])
        self.assertTrue(self.sock.drained())

    def test_dead_channels_go_to_the_trash_at_a_normal_stop_and_the_rest_stay(self):
        put, calls = self.fake_trash()
        r = self.rec(trash=put, protect=(7, 8)); r.start(self.folder)
        self.feed_show(r, {1: 1_000_000, 2: 500, 3: 0, 4: 20_000})            # -18 dBFS, -84 (66 down), silent, -52 (34 down)
        r.stop()
        self.assertEqual([(["Ch02.wav", "Ch03.wav"], "dead channel")], calls)
        self.assertEqual(["Ch01.wav", "Ch04.wav"], sorted(f for f in os.listdir(self.folder) if f.endswith(".wav")))
        self.assertEqual([2, 3], r.status()["dropped"])
        note = json.load(open(self.path("audio-dropped.json")))
        self.assertEqual([2, 3], [d["channel"] for d in note["dropped"]])
        self.assertEqual("silent", note["dropped"][1]["why"]); self.assertIn("below", note["dropped"][0]["why"])

    def test_the_two_mix_channels_are_never_dropped(self):
        put, calls = self.fake_trash()
        r = self.rec(trash=put, protect=(7, 8)); r.start(self.folder)
        self.feed_show(r, {6: 1_000_000, 7: 0, 8: 0})
        r.stop()
        self.assertEqual([], calls)
        self.assertEqual(["Ch06.wav", "Ch07.wav", "Ch08.wav"], sorted(f for f in os.listdir(self.folder) if f.endswith(".wav")))

    def test_a_quiet_show_keeps_every_channel(self):
        put, calls = self.fake_trash()
        r = self.rec(trash=put); r.start(self.folder)
        self.feed_show(r, {1: 300, 2: 0, 3: 5})                                # nothing above -40 dBFS
        r.stop()
        self.assertEqual([], calls); self.assertEqual([], r.status()["dropped"])
        self.assertFalse(os.path.exists(self.path("audio-dropped.json")))

    def test_without_a_trash_nothing_is_ever_dropped(self):
        r = self.rec(); r.start(self.folder)
        self.feed_show(r, {1: 1_000_000, 2: 0})
        r.stop()
        self.assertEqual(["Ch01.wav", "Ch02.wav"], sorted(f for f in os.listdir(self.folder) if f.endswith(".wav")))

    def test_a_recording_that_stopped_by_itself_is_not_pruned(self):
        put, calls = self.fake_trash()
        self.free = 10 ** 12
        r = self.rec(trash=put, floor_bytes=10 ** 9, check_s=0.05); r.start(self.folder)
        self.feed_show(r, {1: 1_000_000, 2: 0})
        self.free = 0                                                          # the disk fills: the recorder stops itself
        deadline = time.time() + 5
        while r.status()["stopped"] is None and time.time() < deadline:
            time.sleep(0.05)
        r.stop()
        self.assertEqual([], calls)                                            # a cut-off recording keeps every channel

    def test_a_dead_channel_with_several_parts_takes_all_its_files(self):
        put, calls = self.fake_trash()
        r = self.rec(trash=put, rotate_bytes=3 * FRAMES * 2); r.start(self.folder)
        self.feed_show(r, {1: 1_000_000, 2: 0}, blocks=5)
        r.stop()
        self.assertEqual("dead channel", calls[0][1])
        self.assertTrue(all(n.startswith("Ch02") for n in calls[0][0]) and len(calls[0][0]) > 1)

    def left_over(self, show, ch="Ch05", data=b"RIFFxxxx", audio=True):
        folder = os.path.join(self.root, show, f"{show} Audio" if audio else "Elsewhere")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ch + ".wav.part"), "wb") as fh:
            fh.write(data)
        return folder

    def test_a_show_that_was_cut_off_is_finished_when_the_next_show_starts(self):
        """2026-11-29: the service stopped during a show and 32 x 488 MB stayed `.wav.part`: the Files sheet said 'No multitrack audio recorded'."""
        old = self.left_over("20261129-170835", data=b"the sound")
        other = self.left_over("20261129-180000", ch="Ch01", audio=False)         # not an Audio folder: never touched
        new = os.path.join(self.root, "20261130-100000", "20261130-100000 Audio"); os.makedirs(os.path.dirname(new))
        r = self.rec(); self.assertEqual("", r.start(new))
        self.assertEqual(["Ch05.wav"], os.listdir(old))
        self.assertEqual(b"the sound", open(os.path.join(old, "Ch05.wav"), "rb").read())
        self.assertEqual(["Ch01.wav.part"], os.listdir(other))
        self.assertTrue(any("finished" in " ".join(map(str, a)) for a in self.logs))

    def test_finishing_a_cut_off_show_never_replaces_a_wav_that_is_already_there(self):
        old = self.left_over("20261129-170835", data=b"new")
        open(os.path.join(old, "Ch05.wav"), "wb").write(b"kept")
        new = os.path.join(self.root, "20261130-100000", "20261130-100000 Audio"); os.makedirs(os.path.dirname(new))
        self.rec().start(new)
        self.assertEqual(b"kept", open(os.path.join(old, "Ch05.wav"), "rb").read())
        self.assertEqual(b"new", open(os.path.join(old, "Ch05-recovered.wav"), "rb").read())

    def test_a_show_resumed_after_a_restart_finishes_its_own_leftovers_first_and_never_truncates_them(self):
        """2026-11-30 (the owner): a Pi that restarts mid-show resumes recording into the same folders. The old run's ChNN.wav.part must not be
        opened again with 'w+b' (that would empty it): they are finished first, and the new run's file takes a -r2 name."""
        mine = self.left_over("20261130-100000", data=b"RIFF-the-first-half")           # the same folder the resumed recording uses
        r = self.rec(); self.assertEqual("", r.start(mine))
        self.sock.feed(pkt(0, 5, [321])); self.assertTrue(self.sock.drained())
        r.stop()
        self.assertEqual(b"RIFF-the-first-half", open(os.path.join(mine, "Ch05.wav"), "rb").read())
        self.assertTrue(os.path.exists(os.path.join(mine, "Ch05-r2.wav")))
        self.assertFalse([f for f in os.listdir(mine) if f.endswith(".part")])

    def test_start_again_after_stop_and_stop_twice_is_harmless(self):
        r = self.rec(); r.start(self.folder)
        self.sock.feed(pkt(0, 1, [1])); self.assertTrue(self.sock.drained()); r.stop(); r.stop()
        self.sock = FakeSock()
        other = os.path.join(self.root, "Show 2 Audio")
        self.assertEqual("", r.start(other))
        self.sock.feed(pkt(50, 1, [2])); self.assertTrue(self.sock.drained()); r.stop()
        self.assertEqual([2] * FRAMES, decode_s24(wav_info(os.path.join(other, "Ch01.wav"))[4]))
        self.assertEqual(0, r.status()["gaps"])

    def test_real_loopback_socket(self):
        r = MultitrackRecorder(port=0, free=lambda p: 10 ** 12, mount_ok=lambda p: True)
        self.made.append(r)
        self.assertEqual("", r.start(self.folder))
        port = r.port
        tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        for s in range(3):
            tx.sendto(pkt(s, 1, [s, -s], frames=100), ("127.0.0.1", port))
        end = time.time() + 3
        while r.status()["received"] < 3 and time.time() < end:
            time.sleep(0.01)
        tx.close(); r.stop()
        self.assertEqual([0] * 100 + [-1] * 100 + [-2] * 100, decode_s24(wav_info(self.path("Ch02.wav"))[4]))


if __name__ == "__main__":
    unittest.main()
