import unittest

import numpy as np

from vsapp import beatpulse as bp


def kick_track(bpm: float, seconds: float, rate: int = 48000) -> bytes:
    """A steady kick drum (a decaying 60 Hz thump on each beat) as 48 kHz stereo int16."""
    n = int(seconds * rate)
    x = np.zeros(n)
    t = np.arange(int(0.12 * rate)) / rate
    thump = np.sin(2 * np.pi * 60 * t) * np.exp(-t * 35) * 0.9
    step = 60.0 / bpm
    b = 0.0
    while int(b * rate) + len(thump) < n:
        i = int(b * rate)
        x[i:i + len(thump)] += thump
        b += step
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    return np.repeat(pcm, 2).tobytes()


class GateTests(unittest.TestCase):
    def run_gate(self, g, phases):
        return [i for i, p in enumerate(phases) if g.update(p)]

    @staticmethod
    def beats(n, per=10):
        out = []
        for _ in range(n):
            out += [k / per for k in range(per)]
        return out

    def test_pulses_on_every_fourth_beat(self):
        g = bp.PulseGate(4)
        ph = self.beats(13)                                # 12 wraps after the first beat
        fired = self.run_gate(g, ph)
        self.assertEqual(len(fired), 3)
        self.assertEqual([f % 40 for f in fired], [0, 0, 0])      # each begins on a beat (position wraps to 0)

    def test_it_is_every_fourth_beat_unless_told_otherwise(self):
        self.assertEqual(4, bp.PulseGate().every); self.assertEqual(4, bp.EVERY)
        self.assertEqual(len(self.run_gate(bp.PulseGate(8), self.beats(17))), 2)

    def test_no_lock_means_no_pulse_and_starts_the_count_again(self):
        g = bp.PulseGate(4)
        self.run_gate(g, self.beats(3))
        self.assertEqual(g.count, 2)
        self.assertFalse(g.update(None))
        self.assertEqual(g.count, 0)
        self.assertEqual(self.run_gate(g, self.beats(3)), [])     # three beats after a lock is not four

    def test_a_wobble_is_not_a_beat(self):
        g = bp.PulseGate(4)
        self.assertEqual(self.run_gate(g, [0.5, 0.4, 0.6, 0.5, 0.45] * 20), [])

    def test_pulse_is_about_a_beat_and_a_half_and_never_a_flicker_or_a_smear(self):
        self.assertAlmostEqual(bp.pulse_seconds(0.5), 0.8)       # 120 BPM: 1.5 beats is 0.75 s, held up to the floor
        self.assertAlmostEqual(bp.pulse_seconds(0.6), 0.9)
        self.assertEqual(bp.pulse_seconds(5.0), bp.LENGTH_MAX_S)
        self.assertEqual(bp.pulse_seconds(None), bp.LENGTH_MIN_S)


class TapTests(unittest.TestCase):
    def run_tap(self, bpm, seconds):
        got = []
        tap = bp.BeatTap(got.append)
        self.assertTrue(tap.start())
        tap.stop()
        pcm = kick_track(bpm, seconds)
        blk = 960 * 4
        for i in range(0, len(pcm) - blk, blk):
            tap.process(pcm[i:i + blk])
        return tap, got

    def test_a_steady_kick_locks_and_pulses_every_four_beats(self):
        tap, got = self.run_tap(120, 40)
        self.assertTrue(tap.locked)
        self.assertAlmostEqual(tap.bpm, 120, delta=4)
        self.assertGreaterEqual(len(got), 3)                       # 4 beats = 2 s: about one pulse every 2 s once locked
        self.assertLessEqual(len(got), 20)
        self.assertTrue(all(0.8 <= s <= 1.0 for s in got), got)

    def test_silence_never_pulses(self):
        got = []
        tap = bp.BeatTap(got.append)
        tap.start(); tap.stop()
        for _ in range(500):
            tap.process(bytes(960 * 4))
        self.assertFalse(tap.locked)
        self.assertEqual(got, [])

    def test_feed_never_waits_and_counts_what_it_drops(self):
        tap = bp.BeatTap(lambda s: None)                           # never started: nothing is taking blocks
        for _ in range(tap.MAX_QUEUE + 5):
            tap.feed(bytes(3840))
        self.assertEqual(tap.dropped, 5)


def kick_train(seconds=12.0, bpm=120, rate=48000, level=1.0):
    import numpy as np
    n = int(seconds * rate)
    x = np.zeros(n)
    period = int(rate * 60 / bpm)
    t = np.arange(int(rate * 0.12)) / rate
    thump = np.sin(2 * np.pi * (110 - 400 * t) * t) * np.exp(-t * 30)
    for i in range(0, n - len(thump), period):
        x[i:i + len(thump)] += thump
    return x * level


class AutoGainTests(unittest.TestCase):
    """The detector's kick floor is fixed and was tuned on the mixer's feed: a source a tenth as loud (a Mac mic hearing a room) never locked (measured on a real clip, 2026-12-21)."""

    def lock_time(self, x):
        from vsapp.beat.detector import BeatDetector
        d, ag, first = BeatDetector(48000), bp.AutoGain(), None
        for i in range(0, len(x), 960):
            d.feed(ag.apply(x[i:i + 960], 0.02))
            if first is None and d.beat_phase() is not None:
                first = i / 48000
        return first

    def test_a_quiet_beat_locks_as_well_as_a_loud_one(self):
        loud, quiet = self.lock_time(kick_train(level=0.9)), self.lock_time(kick_train(level=0.04))
        self.assertIsNotNone(loud); self.assertIsNotNone(quiet)
        self.assertLess(quiet, loud + 3.0)

    def test_hiss_and_silence_are_not_lifted_into_a_beat(self):
        import numpy as np
        rng = np.random.default_rng(3)
        self.assertIsNone(self.lock_time(rng.normal(0, 0.002, 48000 * 12)))
        self.assertIsNone(self.lock_time(np.zeros(48000 * 6)))

    def test_a_loud_feed_is_left_exactly_alone(self):
        import numpy as np
        ag = bp.AutoGain()
        x = np.sin(np.linspace(0, 200, 960)) * 0.9
        self.assertTrue(np.array_equal(x, ag.apply(x, 0.02)))

    def test_the_gain_is_capped(self):
        import numpy as np
        ag = bp.AutoGain()
        ag.apply(np.full(960, 0.002), 0.02)                   # a quiet block first: the source swings, so it is lifted
        out = ag.apply(np.full(960, 0.01), 0.02)
        self.assertAlmostEqual(0.01 * bp.AutoGain.MAX_GAIN, float(np.max(out)), places=6)

    def test_steady_noise_is_not_lifted_at_all(self):
        import numpy as np
        ag = bp.AutoGain()
        for _ in range(200):
            out = ag.apply(np.full(960, 0.01), 0.02)
        self.assertAlmostEqual(0.01, float(np.max(out)), places=9)


if __name__ == "__main__":
    unittest.main()
