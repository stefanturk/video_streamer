"""Pulses on the music's beat (2026-12-21): the pulsing filters (Warp, RGB split, Melt) fire by themselves every 4th beat of the music, as a slow rise and fall
over about 1.5 beats, instead of one pulse per tap.

The beat comes from the detector copied from Stage Lighting (vsapp/beat: kick/snare onsets steer a phase lock and a tempo estimate). It is fed with the show sound the Relay
(vsapp/showaudio.py) already receives. No lock, no pulses: there is no timer to fall back on.

`PulseGate` is the pure part (a beat position in, "pulse now, this long" out). `BeatTap` runs the detector on its own thread so the relay's packet thread never waits for it."""
import queue
import threading
import time
from typing import Callable, Optional

EVERY = 4                     # one pulse every 4 beats (a setting of 4 or 8 was tried and dropped: fewer things to fiddle with)
LENGTH_BEATS = 1.5            # a pulse rises and falls over this many beats
LENGTH_MIN_S, LENGTH_MAX_S = 0.8, 4.0


def pulse_seconds(period: Optional[float]) -> float:
    """How long one pulse lasts at a beat `period` seconds long: LENGTH_BEATS beats, never a flicker and never a long smear."""
    if not period or period <= 0:
        return LENGTH_MIN_S
    return min(LENGTH_MAX_S, max(LENGTH_MIN_S, LENGTH_BEATS * period))


class AutoGain:
    """A quiet source (the Mac's microphone hearing music in the room, a low line) lifted to a level the detector can use. The detector's kick floor is fixed and was tuned on
    the mixer's feed: measured on a real clip, it locks at full volume and never at a tenth of it. The gain follows a slow peak (about 4 s), is never below 1 (a loud feed is
    left alone) and never above MAX_GAIN. Steady noise is not lifted: this Mac's microphone sits at about 0.008 in a silent room and lifting that 40 times would make a "beat"
    out of hiss, so the source must also swing in loudness the way music does (its loudest recent block at least SWING times its quietest) before it is lifted at all."""
    TARGET = 0.5
    MAX_GAIN = 40.0
    HISS = 0.004                                         # a peak under this is silence
    SWING = 1.8
    DECAY_S = 4.0
    FLOOR_CREEP_S = 8.0                                  # the quiet floor drifts up this slowly (it is a minimum, so a quieter block pulls it down at once)

    def __init__(self):
        self.env = 0.0                                   # slow peak
        self.loud = 0.0                                  # slow maximum of the block loudness (rms)
        self.floor = None                                # slow minimum of it

    def apply(self, x, seconds: float):
        """`x`: a block of floats -1..1 lasting `seconds`; returns it scaled (a new array when it is scaled)."""
        import math
        import numpy as np
        if not len(x):
            return x
        pk = float(np.max(np.abs(x)))
        rms = float(np.sqrt(np.mean(np.square(x))))
        self.env = max(pk, self.env * math.exp(-seconds / self.DECAY_S))
        self.loud = max(rms, self.loud * math.exp(-seconds / self.DECAY_S))
        self.floor = rms if self.floor is None else min(rms, self.floor * math.exp(seconds / self.FLOOR_CREEP_S))
        if self.env < self.HISS or self.loud < self.SWING * max(self.floor, 1e-6):
            return x
        g = min(self.MAX_GAIN, max(1.0, self.TARGET / self.env))
        return np.clip(x * g, -1.0, 1.0) if g > 1.0 else x


class PulseGate:
    """Counts beats from the detector's position in the beat (0..1, 0 = on the beat; None = no lock) and says when to pulse: every `every`th beat of an unbroken lock. Losing
    the lock starts the count again, so a pulse never fires from a guess."""

    def __init__(self, every: int = EVERY):
        self.every = every
        self.count = 0
        self._prev: Optional[float] = None

    def update(self, phase: Optional[float]) -> bool:
        """Call with each new beat position, in time order. True when a pulse should begin now."""
        if phase is None:
            self.count, self._prev = 0, None
            return False
        prev, self._prev = self._prev, phase
        if prev is None or not (prev - phase > 0.5):      # the position runs 0..1 and wraps to 0 on each beat
            return False
        self.count += 1
        if self.count >= self.every:
            self.count = 0
            return True
        return False


class BeatTap:
    """The show sound (48 kHz stereo int16 blocks, `feed`) through the beat detector; each pulse is told to `on_pulse(seconds)`. `status()` says whether the beat is locked.
    A busy machine drops sound rather than fall behind (a missed block only delays the lock)."""

    MAX_QUEUE = 100                                      # blocks (about 2 s of 20 ms): more than that and the newest are dropped

    def __init__(self, on_pulse: Callable[[float], None], every: int = EVERY, rate: int = 48000, clock: Callable[[], float] = time.monotonic):
        self.on_pulse, self.rate, self.clock = on_pulse, rate, clock
        self.gate = PulseGate(every)
        self.q: "queue.Queue" = queue.Queue(self.MAX_QUEUE)
        self.dropped = 0
        self.pulses = 0
        self.det = None
        self.agc = AutoGain()
        self.locked = False
        self.bpm: Optional[float] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.error: Optional[str] = None

    @staticmethod
    def available() -> bool:
        try:
            import numpy  # noqa: F401
            return True
        except Exception:
            return False

    def start(self) -> bool:
        if not self.available():
            self.error = "numpy is not installed"
            return False
        from .beat.detector import BeatDetector
        self.det = BeatDetector(self.rate)
        self._thread = threading.Thread(target=self._run, daemon=True, name="beat-tap")
        self._thread.start()
        return True

    def stop(self):
        self._stop.set()

    def feed(self, pcm: bytes):
        """From the relay's packet thread: never waits."""
        try:
            self.q.put_nowait(pcm)
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while not self._stop.is_set():
            try:
                pcm = self.q.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self.process(pcm)
            except Exception as e:                       # a bad block must not end the tap
                self.error = repr(e)

    def process(self, pcm: bytes):
        import numpy as np
        a = np.frombuffer(pcm[: len(pcm) - len(pcm) % 4], dtype="<i2").reshape(-1, 2).astype(np.float64) / 32768.0
        m = a.mean(axis=1)
        self.det.feed(self.agc.apply(m, len(m) / self.rate))
        ph = self.det.beat_phase()
        self.locked = ph is not None
        self.bpm = self.det.bpm if self.locked else None
        if self.gate.update(ph):
            self.pulses += 1
            self.on_pulse(pulse_seconds(self.det.pll.period))

    def status(self) -> dict:
        return {"locked": self.locked, "bpm": round(self.bpm, 1) if self.bpm else None, "every": self.gate.every, "pulses": self.pulses, "dropped": self.dropped}
