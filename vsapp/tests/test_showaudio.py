import array
import math
import struct
import unittest

import os
import tempfile
import wave

from vsapp.showaudio import Agc, AuxTap, Relay, packet, RATE, BLOCK


def tone(db, frames, f=440.0, rate=RATE, ch=2):
    amp = 32767 * 10 ** (db / 20.0)
    a = array.array("h")
    for i in range(frames):
        v = int(amp * math.sin(2 * math.pi * f * i / rate))
        a.extend([v] * ch)
    return a.tobytes()


def rms_db(pcm):
    a = array.array("h", pcm)
    if not a:
        return -120.0
    r = math.sqrt(sum(x * x for x in a) / len(a))
    return 20 * math.log10(max(r, 1e-9) / 32767)


def peak(pcm):
    a = array.array("h", pcm)
    return max(abs(x) for x in a) if a else 0


class AgcTests(unittest.TestCase):
    """2026-11-19: a really slow AGC that brings the desk's two channels close to full scale whatever level they arrive at."""
    def run_for(self, agc, pcm_block, seconds):
        out = b""
        for _ in range(int(seconds * RATE / BLOCK)):
            out = agc.process(pcm_block)
        return out

    def test_a_quiet_band_is_brought_up_slowly(self):
        agc = Agc()
        blk = tone(-40, BLOCK)
        first = agc.process(blk)
        self.assertLess(rms_db(first) - (-43), 3)                     # no jump at the start (sine RMS = peak - 3 dB)
        after5 = self.run_for(agc, blk, 5)
        self.assertLess(rms_db(after5), -25)                          # slow: still well under after 5 s
        after60 = self.run_for(agc, blk, 60)
        self.assertGreater(rms_db(after60), -20)                      # and up by the full +30 dB after a minute

    def test_the_loudest_peaks_end_up_near_full_scale(self):
        # the owner 2026-11-22: always put out near max volume: aim the peaks at 0, not the average at -14.
        agc = Agc()
        out = self.run_for(agc, tone(-12, BLOCK), 60)
        self.assertGreater(peak(out), int(32767 * 0.85))               # within about 1.4 dB of full scale
        self.assertLessEqual(peak(out), int(32767 * 0.98))

    def test_it_never_turns_the_desk_down_and_never_clips(self):
        agc = Agc()
        blk = tone(-1, BLOCK)
        for _ in range(int(20 * RATE / BLOCK)):
            out = agc.process(blk)
            self.assertLessEqual(peak(out), int(32767 * 0.98))
        self.assertGreater(agc.gain_db, -0.01)                         # already near full scale: left as it is
        hot = tone(0, BLOCK)                                          # a mixer that clips: only that is held back
        self.assertLessEqual(peak(agc.process(hot)), int(32767 * 0.98))

    def test_between_drum_hits_the_gain_does_not_creep_up(self):
        # a hit at -7 dB once a second over a -30 dB bed: the gain settles so the hits peak near 0 and stays put between them
        agc = Agc()
        bed, hit = tone(-30, BLOCK), tone(-7, BLOCK)
        def second():
            gs = []
            for i in range(int(RATE / BLOCK)):
                agc.process(hit if i == 0 else bed); gs.append(agc.gain_db)
            return gs
        for _ in range(40):
            second()
        gs = second()
        self.assertLess(max(gs) - min(gs), 0.2, gs)                    # no pumping between the hits
        self.assertGreater(min(gs), 4.0)                              # and the hits are brought up toward 0 (about +6 dB)

    def test_silence_does_not_pump_the_gain_up(self):
        agc = Agc()
        self.run_for(agc, tone(-20, BLOCK), 30)
        g = agc.gain_db
        self.run_for(agc, b"\x00" * (BLOCK * 4), 60)
        self.assertAlmostEqual(g, agc.gain_db, delta=1.0)

    def test_the_gain_has_a_ceiling(self):
        agc = Agc()
        self.run_for(agc, tone(-70, BLOCK), 300)
        self.assertLessEqual(agc.gain_db, agc.max_gain_db + 0.01)


class RelayTests(unittest.TestCase):
    """The lights' packets become one steady 48 kHz stereo stream: silence when nothing comes, so the show never waits for sound."""
    def test_with_nothing_arriving_it_gives_silence_of_the_right_size(self):
        r = Relay(delay_ms=0)
        b = r.next_block()
        self.assertEqual(BLOCK * 4, len(b)); self.assertEqual(0, peak(b))

    def test_desk_packets_come_out_in_order_after_the_delay(self):
        r = Relay(delay_ms=140, agc=False)
        pcm = tone(-6, BLOCK)
        for i in range(10):
            r.feed(packet(i, 48000, 2, 1, pcm))
        out = [r.next_block() for _ in range(12)]
        self.assertEqual(0, peak(out[0]))                                          # the first 140 ms are the delay
        self.assertEqual(0, peak(out[1]))
        self.assertGreater(peak(out[8]), 10000)

    def test_a_half_second_burst_from_the_aux_dongle_is_kept_whole(self):
        r = Relay(delay_ms=0, agc=False)
        chunk = tone(-6, 256, rate=16000, ch=1)                     # 256 frames mono at 16 kHz
        for i in range(32):                                         # ~0.5 s at once
            r.feed(packet(i, 16000, 1, 2, chunk))
        self.assertGreater(r.buffered_ms(), 500)

    def test_the_relay_counts_exactly_how_many_packets_the_lights_sent_that_never_arrived(self):
        r = Relay(delay_ms=0, agc=False)
        chunk = b"\x01\x00" * 256
        for i in (0, 1, 2, 5, 6, 9):                       # 3, 4 and 7, 8 never came
            r.feed(packet(i, 16000, 1, 2, chunk))
        self.assertEqual(6, r.packets); self.assertEqual(4, r.lost)
        self.assertEqual(4, r.status()["lost"])
        r.feed(packet(0, 16000, 1, 2, chunk))              # the lights restarted: a new count, not 'lost' millions
        self.assertEqual(4, r.lost)

    def test_only_one_sender_is_followed_when_old_workers_are_still_sending_too(self):
        t = [0.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        pcm = tone(-6, 384)                                          # one 8 ms block, as the lights send
        for i in range(100):                                         # the real sender counts 5000..5099, fifteen strays count from elsewhere
            r.feed(packet(5000 + i, 48000, 2, 1, pcm))
            for k in range(15):
                r.feed(packet(900000 * (k + 1) + i * 3, 48000, 2, 1, pcm))
            t[0] += 0.008
        self.assertLess(r.buffered_ms(), 150 + 100 * 8 + 1)         # one sender's 800 ms (plus the cushion), not sixteen times that
        self.assertEqual(0, r.trims)
        self.assertEqual(1500, r.status()["stray_packets"])
        self.assertEqual(100, r.packets)

    def test_a_sender_that_restarts_after_a_pause_is_followed_again(self):
        t = [0.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        pcm = tone(-6, 384)
        for i in range(10):
            r.feed(packet(7000 + i, 48000, 2, 1, pcm)); t[0] += 0.008
        t[0] += 1.5                                                  # the lights quit and came back, counting from 0
        for i in range(10):
            r.feed(packet(i, 48000, 2, 1, pcm)); t[0] += 0.008
        self.assertEqual(20, r.packets)
        self.assertEqual(0, r.status()["stray_packets"])

    def test_a_sender_that_loses_a_few_packets_is_still_followed(self):
        r = Relay(delay_ms=0, agc=False)
        pcm = tone(-6, 384)
        for i in (0, 1, 2, 40, 41, 900):
            r.feed(packet(i, 48000, 2, 1, pcm))
        self.assertEqual(6, r.packets)

    def test_arrival_gaps_tell_a_sender_stall_from_a_listener_stall(self):
        r = Relay(delay_ms=0, agc=False)
        for i in range(10):                                 # the kernel saw a steady 16 ms; our thread only woke every 400 ms
            r.note_arrival(kernel_t=100 + i * 0.016, app_t=100 + (i // 25) * 0.4 + 0.4 * (1 if i == 9 else 0))
        r.note_arrival(kernel_t=100.5, app_t=100.9)          # the kernel saw a 340 ms gap: the sender stalled
        st = r.status()
        self.assertGreaterEqual(st["k_gaps"], 1)
        self.assertGreaterEqual(st["a_gap_max_ms"], 300)
        self.assertGreaterEqual(st["k_gap_max_ms"], 300)

    def test_each_pause_is_an_event_handed_to_the_app(self):
        r = Relay(delay_ms=0, agc=False); got = []
        r.on_event = got.append
        r.note_arrival(kernel_t=100.0, app_t=100.0)
        r.note_arrival(kernel_t=102.08, app_t=102.09)             # the lights' feed went quiet 2.08 s (the jam, 2026-11-29)
        r.note_arrival(kernel_t=102.1, app_t=102.5)               # here the packet was there, our thread was 0.41 s late
        self.assertEqual(["sender", "listener"], [e["kind"] for e in got])
        self.assertEqual(2080, got[0]["gap_ms"])
        self.assertEqual(2, len(r.status()["events"]))
        r.on_event = lambda e: 1 / 0                              # a failing logger never breaks the sound
        r.note_arrival(kernel_t=105.0, app_t=105.0)

    def test_a_delay_of_zero_still_keeps_a_cushion_against_late_packets(self):
        r = Relay(delay_ms=0, agc=False)
        pcm = tone(-6, BLOCK)
        r.feed(packet(0, 48000, 2, 1, pcm))
        self.assertGreaterEqual(r.buffered_ms(), Relay.JITTER_MS)

    def test_the_aux_dongle_mono_at_44k1_becomes_48k_stereo(self):
        r = Relay(delay_ms=0, agc=False)
        mono = tone(-6, 441, rate=44100, ch=1)
        for i in range(20):
            r.feed(packet(i, 44100, 1, 2, mono))
        got = sum(len(r.next_block()) for _ in range(9))
        self.assertEqual(9 * BLOCK * 4, got)
        self.assertGreater(r.buffered_ms(), 0)
        self.assertEqual("aux", r.source)

    def test_a_backlog_is_dropped_so_the_sound_stays_in_time(self):
        r = Relay(delay_ms=100, agc=False)
        pcm = tone(-6, BLOCK)
        for i in range(500):                                                       # 4 s arrive at once (a hiccup)
            r.feed(packet(i, 48000, 2, 1, pcm))
        self.assertLessEqual(r.buffered_ms(), 100 + Relay.SLACK_MS)

    def test_every_backlog_cut_is_counted_with_how_much_sound_it_threw_away(self):
        r = Relay(delay_ms=100, agc=False)
        pcm = tone(-6, BLOCK)
        for i in range(500):                                          # 10 s at once
            r.feed(packet(i, 48000, 2, 1, pcm))
        st = r.status()
        self.assertGreaterEqual(st["trims"], 1)
        self.assertGreater(st["trimmed_ms"], 5000)

    def test_silence_played_while_the_lights_are_sending_is_counted(self):
        t = [100.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        r.feed(packet(0, 48000, 2, 1, tone(-6, BLOCK)))               # 150 ms cushion + 20 ms of sound
        for _ in range(12):
            r.next_block()                                            # 240 ms asked for: 70 ms short
        st = r.status()
        self.assertGreaterEqual(st["dry"], 1); self.assertGreaterEqual(st["silence_ms"], 60)
        self.assertEqual(1, st["reprimes"])
        idle = Relay(delay_ms=0, agc=False)
        idle.next_block()                                             # no feed at all: not a dropout, not counted
        self.assertEqual(0, idle.status()["dry"])

    def test_the_level_shown_is_held_not_one_random_block(self):
        t = [100.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        r.feed(packet(0, 48000, 2, 1, tone(-6, BLOCK)))
        r.feed(packet(1, 48000, 2, 1, tone(-40, BLOCK)))              # a quiet block right after a loud one
        st = r.status()
        self.assertLess(st["level_raw"], 500)                         # the bare block peak: the quiet one
        self.assertAlmostEqual(-6, st["level_peak_db"], delta=0.5)    # the held peak: what the mixer really sent
        t[0] += 2.5
        self.assertEqual(0, r.status()["level_peak"])                 # and it lets go after a couple of seconds

    def test_a_leftover_cushion_is_caught_up_once_without_a_click(self):
        """2026-11-29: after the mux's start-up wait the cushion sat at 600-850 ms instead of 150 (the sound ~0.5 s later than needed),
        because it is under the cut line. Held over lead + 200 ms for 10 s, it is brought back to the lead once, crossfaded."""
        t = [100.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        pcm = tone(-6, BLOCK, f=500.0)                                # 10 whole cycles a packet: seamless from packet to packet
        for i in range(30):                                           # a 600 ms backlog plus the cushion
            r.feed(packet(i, 48000, 2, 1, pcm))
        self.assertGreater(r.buffered_ms(), 600)
        out = b""
        for i in range(30, 30 + 800):                                 # 16 s in step: one packet in, one block out
            r.feed(packet(i, 48000, 2, 1, pcm)); out += r.next_block(); t[0] += 0.02
        self.assertLess(abs(r.buffered_ms() - Relay.JITTER_MS), 30)
        st = r.status()
        self.assertEqual(1, st["catchups"]); self.assertGreater(st["caught_up_ms"], 400)
        p = array.array("h", pcm * 2)[::2]
        own = max(abs(p[i + 1] - p[i]) for i in range(len(p) - 1))   # the tone's own largest sample step
        a = array.array("h", out)[::2]
        start = next(i for i, v in enumerate(a) if v)                 # past the opening cushion of silence
        self.assertLessEqual(max(abs(a[i + 1] - a[i]) for i in range(start + 1, len(a) - 1)), own * 1.5)   # no click at the cut

    def test_a_cushion_at_the_lead_is_left_alone(self):
        t = [100.0]
        r = Relay(delay_ms=0, agc=False, clock=lambda: t[0])
        pcm = tone(-6, BLOCK)
        for i in range(800):
            r.feed(packet(i, 48000, 2, 1, pcm)); r.next_block(); t[0] += 0.02
        self.assertEqual(0, r.status()["catchups"])

    def test_after_a_backlog_the_sound_is_back_at_the_set_delay_not_at_the_limit(self):
        r = Relay(delay_ms=500, agc=False)
        pcm = tone(-6, BLOCK)                                         # 20 ms a packet
        i, was = 0, -1.0
        while r.buffered_ms() > was and i < 1000:                     # a start-up backlog builds up to the limit...
            was = r.buffered_ms(); r.feed(packet(i, 48000, 2, 1, pcm)); i += 1
        self.assertLess(abs(r.buffered_ms() - 500), 30)               # ...and drops straight back to the set delay
        for k in range(200):                                          # then in step with the pump it stays there
            r.feed(packet(i + k, 48000, 2, 1, pcm)); r.next_block()
        self.assertLess(abs(r.buffered_ms() - 500), 30)

    def test_junk_packets_are_ignored(self):
        r = Relay(delay_ms=0)
        for junk in (b"", b"VST1", b"XXXX" + b"\x00" * 30, packet(1, 12345678, 2, 1, b"\x00" * 8), packet(1, 48000, 9, 1, b"\x00" * 8)):
            r.feed(junk)
        self.assertEqual(0, r.buffered_ms())


class QuietGateTests(unittest.TestCase):
    """Session 3: in the quiet (the same moment the backdrop comes on) the show's sound fades to nothing, so viewers don't hear the room
    pumped up between songs; it comes back fast when the band plays. And the control room sees the level actually going out."""
    def playing(self, delay_ms=0):
        r = Relay(delay_ms=delay_ms, agc=False)
        self.i = 0
        return r

    def step(self, r, seconds):
        out = []
        for _ in range(int(seconds * RATE / BLOCK)):
            r.feed(packet(self.i, 48000, 2, 1, tone(-6, BLOCK))); self.i += 1
            out.append(r.next_block())
        return out

    def test_in_the_quiet_the_sound_fades_out_gently_then_stays_silent(self):
        r = self.playing(); self.step(r, 0.2)
        r.set_quiet(True)
        out = self.step(r, 1.5)
        self.assertGreater(peak(out[0]), 0.5 * peak(tone(-6, BLOCK)))         # no hard cut: a fade
        self.assertEqual(0, peak(out[-1]))                                    # then nothing at all
        self.assertTrue(r.status()["muted"])

    def test_when_the_band_plays_again_the_sound_is_back_within_a_quarter_second(self):
        r = self.playing(); r.set_quiet(True); self.step(r, 1.5)
        r.set_quiet(False)
        out = self.step(r, 0.25)
        self.assertGreater(peak(out[-1]), 0.9 * peak(tone(-6, BLOCK)))
        self.assertFalse(r.status()["muted"])

    def test_the_level_going_out_is_measured_after_the_gain_and_the_gate(self):
        r = self.playing(); self.step(r, 0.3)
        self.assertAlmostEqual(-6, r.status()["out_db"], delta=1.5)
        r.set_quiet(True); self.step(r, 3.0)                                  # the fade, then the meter's slow fall
        self.assertLess(r.status()["out_db"], -60)
        silent = Relay(delay_ms=0, agc=False); silent.next_block()
        self.assertLess(silent.status()["out_db"], -60)

    def test_the_gate_holds_the_auto_gain_still(self):
        r = Relay(delay_ms=0); self.i = 0
        self.step(r, 2.0); g = r.agc.gain_db
        r.set_quiet(True)
        for _ in range(int(20 * RATE / BLOCK)):                               # 20 s of room noise between songs
            r.feed(packet(self.i, 48000, 2, 1, tone(-50, BLOCK))); self.i += 1; r.next_block()
        self.assertAlmostEqual(g, r.agc.gain_db, delta=0.5)                   # not crept up on the noise while muted

    def test_a_stall_of_the_pump_is_caught_up_not_given_away(self):
        # The busy Pi stalls the pump's own thread between writes (a wait INSIDE the write is the mux's pipe being full, which is not
        # time lost: see test_a_mux_that_is_full_is_not_a_stall_to_catch_up_on).
        r = Relay(delay_ms=0, agc=False); stop = threading.Event(); n = [0]; stalled = []
        nb = r.next_block
        def slow_next_block():
            if not stalled and n[0] >= 5: stalled.append(1); time.sleep(1.0)   # the Pi was busy for a second
            return nb()
        r.next_block = slow_next_block
        def write(b):
            n[0] += len(b) // (BLOCK * 4)
        th = threading.Thread(target=r.pump, args=(write, stop)); th.start()
        time.sleep(2.5); stop.set(); th.join()
        self.assertGreaterEqual(n[0], 2.5 / 0.02 * 0.93)               # the sound ran at real time: nothing lost to the stall

    def test_a_mux_that_is_full_is_not_a_stall_to_catch_up_on(self):
        """2026-11-29, /watch heard only half the sound: one 2 s wait on the mux's full pipe read as "2 s late", the pump stuffed in 2 s
        of catch-up, which put the sound 2 s ahead so the mux stopped taking it for 2 s again... forever: 1.5 s cut and 1.3 s of silence
        every 2 s. Here a mux that takes sound at real time through a 64 kB pipe starts 2.2 s late; afterwards the sound must flow clean."""
        r = Relay(delay_ms=0, agc=False); stop = threading.Event()
        CAP = 65536; t0 = time.monotonic(); START = 2.2; taken = [0]; written = [0]; cond = threading.Condition()
        def consumer_level():                                         # bytes the mux has read by now: real time once it starts
            return max(0, int((time.monotonic() - t0 - START) * RATE)) * 4
        def write(b):
            with cond:
                while written[0] + len(b) - consumer_level() > CAP and not stop.is_set():
                    cond.wait(0.005)
                written[0] += len(b)
        def feeder():
            i = 0
            while not stop.is_set():                                   # the lights: 20 ms of mixer sound every 20 ms
                due = int((time.monotonic() - t0) / 0.02)
                while i < due:
                    r.feed(packet(i, 48000, 2, 1, tone(-6, BLOCK))); i += 1
                time.sleep(0.005)
        threads = [threading.Thread(target=r.pump, args=(write, stop)), threading.Thread(target=feeder)]
        for th in threads: th.start()
        time.sleep(START + 2.5)
        before = r.status()
        time.sleep(3.0)
        after = r.status(); stop.set()
        for th in threads: th.join()
        self.assertEqual(0, after["trims"] - before["trims"], "sound was cut after the mux caught up")
        self.assertEqual(0, after["dry"] - before["dry"], "silence was played after the mux caught up")

    def test_a_slow_writer_still_gets_sound_at_real_time(self):
        # Each wake-up costs 25 ms (a busy Pi): a pump that writes ONE block per wake-up would run at 20/25 = 80% of real time. The pump
        # treats a write over 40 ms as the mux's pipe being full (not lost time), so a Mac that is itself busy can push one 25 ms sleep over
        # that line and make this run short: a real regression fails every attempt, a loaded test machine only some (2026-12-11).
        best = 0.0
        for attempt in range(3):
            r = Relay(delay_ms=0, agc=False); stop = threading.Event(); n = [0]
            def write(b):
                n[0] += len(b) // (BLOCK * 4); time.sleep(0.025)
            t0 = time.monotonic()
            th = threading.Thread(target=r.pump, args=(write, stop)); th.start()
            time.sleep(3.0); stop.set(); th.join()
            best = max(best, n[0] / ((time.monotonic() - t0) / 0.02))        # blocks written / blocks that real time asks for
            if best >= 0.9:
                break
        self.assertGreaterEqual(best, 0.9)

    def test_a_weak_desk_lifts_itself_out_of_the_quiet_and_is_heard(self):
        r = Relay(delay_ms=0); r.floor = 5000.0; self.i = 0           # the mixer sends -35 dB: far under the quiet line, as on the owner's rig
        heard = 0
        for n in range(int(60 * RATE / BLOCK)):
            r.feed(packet(self.i, 48000, 2, 1, tone(-35, BLOCK))); self.i += 1
            r.set_quiet((r.silent_for() or 0) >= 1.7)                 # what the app does: the quiet line decides the gate
            if peak(r.next_block()) > 0.3 * 32767: heard += 1
        self.assertGreater(r.agc.gain_db, 20)                         # the gain climbed even while it was "quiet"
        self.assertGreater(heard, 100)                                # and the sound came through in the end


import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

from vsswitch.tests.test_core import FFMPEG, FFPROBE


class MuxCommandTests(unittest.TestCase):
    def test_the_mux_copies_the_video_and_adds_the_sound_as_aac_with_a_limiter(self):
        from vsapp.engine import mux_cmd
        c = mux_cmd("ffmpeg", 7)
        self.assertIn("-i pipe:0", c); self.assertIn("-f s16le -ar 48000 -ac 2 -i pipe:7", c)
        self.assertIn("-map 0:v -map 1:a", c); self.assertIn("-c:v copy", c); self.assertIn("-c:a aac", c); self.assertIn("alimiter", c)

    def test_the_webrtc_sink_turns_the_sound_into_opus(self):
        from vsapp.engine import webrtc_cmd
        c = webrtc_cmd("srt://127.0.0.1:8890")
        self.assertIn("-c:v copy", c); self.assertIn("-c:a libopus", c)


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class AudioMuxTests(unittest.TestCase):
    """The real thing on a short clip: the switcher's video in, the relay's sound in, one TS out with both."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        self.clip = os.path.join(self.dir, "v.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30", "-t", "3", "-c:v", "libx264", "-g", "30",
                        "-bf", "0", "-pix_fmt", "yuv420p", "-f", "mpegts", self.clip], check=True)

    def test_the_program_comes_out_with_video_and_sound(self):
        from vsapp.engine import AudioMux
        relay = Relay(delay_ms=0)
        out = bytearray(); lock = threading.Lock()
        def got(b):
            with lock:
                out.extend(b)
        mux = AudioMux(relay, FFMPEG, got); mux.start()
        pcm = tone(-12, BLOCK)
        data = open(self.clip, "rb").read()
        step = len(data) // 30
        for i in range(30):                                       # the clip, at about real time, with sound arriving alongside
            mux.write(data[i * step:(i + 1) * step])
            for k in range(3):
                relay.feed(packet(i * 3 + k, 48000, 2, 1, tone(-12, 1600)))
            time.sleep(0.1)
        time.sleep(1.5); mux.close()
        p = os.path.join(self.dir, "out.ts"); open(p, "wb").write(bytes(out))
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json", p], capture_output=True, text=True)
        kinds = {(s["codec_type"], s["codec_name"]) for s in json.loads(r.stdout or "{}").get("streams", [])}
        self.assertIn(("video", "h264"), kinds); self.assertIn(("audio", "aac"), kinds)

    def test_a_live_1080p_feed_gets_its_video_through_within_seconds(self):
        """The Pi's failure (2026-11-22): the program is a live 1080p feed that starts at 1.4 s. With ffmpeg's default probing the mux
        gave out only the sound for as long as the feed ran, and every viewer saw nothing. Video must be in the output within 4 s."""
        from vsapp.engine import AudioMux
        clip = os.path.join(self.dir, "live.ts")
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30,noise=alls=40:allf=t", "-t", "7",
                        "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "3000k", "-minrate", "3000k", "-maxrate", "3000k", "-bufsize", "1000k",
                        "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p", "-output_ts_offset", "1.4", "-f", "mpegts", clip], check=True)
        relay = Relay(delay_ms=0)
        out = []; lock = threading.Lock(); t0 = time.time()
        def got(b):
            with lock:
                out.append((time.time() - t0, bytes(b)))
        mux = AudioMux(relay, FFMPEG, got); mux.start()
        data = open(clip, "rb").read(); n = 140; step = len(data) // n
        for i in range(n):                                        # at real time: 7 s of picture in 7 s
            mux.write(data[i * step:(i + 1) * step]); time.sleep(0.05)
        mux.close()
        with lock:
            early = b"".join(b for t, b in out if t <= 4.0)
        p = os.path.join(self.dir, "early.ts")
        with open(p, "wb") as fh:
            fh.write(early)
        r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", p], capture_output=True, text=True)
        kinds = {s["codec_type"] for s in json.loads(r.stdout or "{}").get("streams", [])}
        self.assertIn("video", kinds, "no video in the first 4 s of the mux output")

    def _fake_ffmpeg(self, body):
        path = os.path.join(self.dir, "fake_ffmpeg.sh")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def test_a_mux_that_swallows_the_video_is_bypassed_so_the_picture_survives(self):
        """Sound is optional, the picture is not: if the mux takes the video in and gives (almost) nothing out, the engine sends the
        switcher's video straight to the sinks instead."""
        from vsapp.engine import AudioMux
        fake = self._fake_ffmpeg("exec python3 -c \"import sys,threading,time\n"            # eats its input, gives out a trickle: one process, so kill() ends it
                                 "def eat():\n    while sys.stdin.buffer.read(65536): pass\n"
                                 "threading.Thread(target=eat, daemon=True).start()\n"
                                 "while True:\n    sys.stdout.buffer.write(b'x'); sys.stdout.buffer.flush(); time.sleep(0.2)\"\n")
        mux = AudioMux(Relay(delay_ms=0), fake, lambda b: None, window_s=1.0, min_in_bytes=100_000, startup_grace_s=0); mux.start()
        flips = []
        mux.on_bypass = flips.append
        try:
            for _ in range(30):
                mux.write(b"v" * 20_000); time.sleep(0.05)
            self.assertTrue(mux.bypassed)
            self.assertEqual([True], flips)                        # the engine is told, so it can restart the outputs
        finally:
            mux.close()

    def test_a_mux_still_starting_up_is_not_bypassed(self):
        """2026-11-29, no sound after a boot: the first window judged a slow-starting ffmpeg broken and the outputs opened video-only."""
        from vsapp.engine import AudioMux
        fake = self._fake_ffmpeg("exec python3 -c \"import sys,threading,time\n"
                                 "def eat():\n    while sys.stdin.buffer.read(65536): pass\n"
                                 "threading.Thread(target=eat, daemon=True).start()\n"
                                 "while True:\n    sys.stdout.buffer.write(b'x'); sys.stdout.buffer.flush(); time.sleep(0.2)\"\n")
        mux = AudioMux(Relay(delay_ms=0), fake, lambda b: None, window_s=1.0, min_in_bytes=100_000, startup_grace_s=10.0); mux.start()
        try:
            for _ in range(30):
                mux.write(b"v" * 20_000); time.sleep(0.05)
            self.assertFalse(mux.bypassed)
        finally:
            mux.close()

    def test_outputs_start_again_when_the_sound_leaves_or_rejoins_the_program(self):
        from vsapp.engine import Engine
        e = Engine(hold=1.0, show_audio=Relay(delay_ms=0))
        class P:
            killed = False
            def poll(self): return None if not self.killed else -9
            def kill(self): self.killed = True
        s = e.sinks["stream"]; s.thread = object(); s.proc = P()
        idle = e.sinks["hdmi"]; idle.thread = None; idle.proc = P()          # an output that is off is left alone
        e.mux.on_bypass(False)
        self.assertTrue(s.proc.killed); self.assertFalse(idle.proc.killed)

    def test_a_working_mux_is_not_bypassed_and_a_bypassed_one_comes_back(self):
        from vsapp.engine import AudioMux
        fake = self._fake_ffmpeg("cat\n")                         # copies everything it is given: a healthy mux
        outs = []
        mux = AudioMux(Relay(delay_ms=0), fake, lambda b: outs.append(len(b)), window_s=1.0, min_in_bytes=100_000, startup_grace_s=0); mux.start()
        try:
            mux.bypassed = True                                    # as if it had failed before
            for _ in range(40):
                mux.write(b"v" * 20_000); time.sleep(0.05)
            self.assertFalse(mux.bypassed)
        finally:
            mux.close()

    def test_the_engine_sends_video_straight_through_while_the_mux_is_bypassed(self):
        from vsapp.engine import Engine
        e = Engine(hold=1.0, show_audio=Relay(delay_ms=0))
        seen = []
        e._fan = lambda d: seen.append(d)
        e.mux.write = lambda d: None                              # the mux's own output would arrive through _fan; here it is off
        e.mux.bypassed = True
        e._emit(b"video"); self.assertEqual(seen, [b"video"])
        e.mux.bypassed = False; seen.clear()
        e._emit(b"video"); self.assertEqual(seen, [])             # not bypassed: the mux owns the output


class QuietClockTests(unittest.TestCase):
    """2026-11-23: the quiet is measured on the sound coming in (mixer 7+8), before the AGC and the gate, so the gate can't hide it."""
    def setUp(self):
        self.t = [100.0]
        self.r = Relay(delay_ms=0, agc=False, clock=lambda: self.t[0])
        self.r.floor = 5000

    def send(self, db, frames=960):
        self.n = getattr(self, "n", 0) + 1                  # the lights count their packets
        self.r.feed(packet(self.n, RATE, 2, 1, tone(db, frames)))

    def test_no_packets_means_unknown(self):
        self.assertIsNone(self.r.silent_for())

    def test_loud_sound_keeps_the_clock_at_zero(self):
        self.send(-6)
        self.t[0] += 0.2
        self.assertLess(self.r.silent_for(), 0.3 + 1e-9)
        self.send(-6)
        self.assertEqual(self.r.silent_for(), 0.0)

    def test_the_clock_counts_up_while_the_sound_stays_under_the_line(self):
        self.send(-6)
        for _ in range(10):
            self.t[0] += 0.1
            self.send(-60)                                  # peak ~33, far under 5000
        self.assertAlmostEqual(self.r.silent_for(), 1.0, places=3)

    def test_a_feed_that_went_away_is_unknown_again(self):
        self.send(-6)
        self.t[0] += 2.5
        self.assertIsNone(self.r.silent_for())

    def test_it_measures_before_the_quiet_gate(self):
        self.r.set_quiet(True)
        self.send(-6)
        self.assertEqual(self.r.silent_for(), 0.0)

    def test_status_carries_the_raw_level(self):
        self.send(-6)
        st = self.r.status()
        self.assertGreater(st["level_raw"], 10000)
        self.assertEqual(st["silent_for"], 0.0)


class AuxTapTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = [0.0]
        self.tap = AuxTap(self.d, clock=lambda: self.t[0])

    def stereo(self, seconds, left, right):
        a = array.array("h")
        for _ in range(int(seconds * RATE)):
            a.extend([left, right])
        return a.tobytes()

    def test_two_mono_files_follow_the_clock_and_keep_their_sides(self):
        self.assertEqual("", self.tap.start())
        self.t[0] = 2.0; self.tap.write(self.stereo(1.0, 1000, -1000))        # a second of sound arrives at 2 s: it began at 1 s, after a silence
        self.assertTrue(self.tap.finish(True))
        for n, v in (("aux-L.wav", 1000), ("aux-R.wav", -1000)):
            with wave.open(os.path.join(self.d, n)) as w:
                self.assertEqual((1, 2, RATE), (w.getnchannels(), w.getsampwidth(), w.getframerate()))
                self.assertAlmostEqual(2.0, w.getnframes() / RATE, delta=0.05)
                pcm = array.array("h", w.readframes(w.getnframes()))
                self.assertEqual(0, pcm[100]); self.assertEqual(v, pcm[int(1.5 * RATE)])
        self.assertFalse(any(f.endswith(".part") for f in os.listdir(self.d)))

    def test_a_gap_in_the_arrivals_becomes_silence_not_a_shorter_file(self):
        self.tap.start()
        self.t[0] = 1.0; self.tap.write(self.stereo(1.0, 500, 500))
        self.t[0] = 5.0; self.tap.write(self.stereo(1.0, 500, 500))           # nothing from 1 s to 4 s
        self.t[0] = 6.0
        self.tap.finish(True)
        with wave.open(os.path.join(self.d, "aux-L.wav")) as w:
            self.assertAlmostEqual(6.0, w.getnframes() / RATE, delta=0.05)

    def test_nothing_heard_or_not_wanted_leaves_no_files(self):
        self.tap.start(); self.t[0] = 30.0
        self.assertFalse(self.tap.finish(True))                               # a silent show: nothing to keep
        self.assertEqual([], os.listdir(self.d))
        tap = AuxTap(self.d, clock=lambda: self.t[0]); tap.start(); tap.write(self.stereo(2.0, 100, 100))
        self.assertFalse(tap.finish(False))                                   # the mixer was recorded: the stand-in goes
        self.assertEqual([], os.listdir(self.d))

    def test_the_relay_hands_every_incoming_block_to_the_tap(self):
        relay = Relay(agc=False); self.tap.start(); relay.aux_tap = self.tap
        relay.feed(packet(0, RATE, 2, 2, self.stereo(0.5, 700, -700)))
        self.assertGreaterEqual(self.tap.heard, int(0.5 * RATE))
        self.tap.finish(False)
