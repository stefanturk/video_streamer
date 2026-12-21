"""The show's sound (2026-11-19): stage_lighting owns the desk's USB audio and hands channels 1+2 (or its aux dongle) to us as UDP
packets on 127.0.0.1:9410. The Relay turns them into one steady 48 kHz stereo stream, paced by our clock, with silence when
nothing comes (so the program never waits for sound), a delay to line the sound up with the cameras' lag, and a slow, turn-up-only AGC
so its peaks sit near full scale whatever level the mixer sends. Stdlib only: audioop does the per-sample work in C (fine on the Pi)."""
import audioop
import collections
import math
import os
import socket
import struct
import threading
import time
from typing import Callable, Optional

RATE = 48000
BLOCK = 960                 # frames per output block: 20 ms
FRAME_BYTES = 4             # stereo int16
HEADER = struct.Struct("<4sIIBB")
PORT = 9410
SOURCES = {1: "desk", 2: "aux"}


class WindowMax:
    """The largest value seen in the last `window_s` to 2 x `window_s` (two windows kept), so a status read shows recent trouble
    and forgets it again, instead of a max-since-boot that one bad moment pins forever (diagnostics, 2026-11-29)."""

    def __init__(self, window_s: float = 5.0, clock: Callable[[], float] = time.monotonic):
        self.window_s, self.clock = window_s, clock
        self._t0 = clock()
        self._cur = self._prev = 0.0

    def _roll(self):
        now = self.clock()
        if now - self._t0 >= 2 * self.window_s:
            self._cur = self._prev = 0.0; self._t0 = now
        elif now - self._t0 >= self.window_s:
            self._prev, self._cur = self._cur, 0.0; self._t0 = now

    def add(self, v: float):
        self._roll()
        if v > self._cur:
            self._cur = v

    def value(self) -> float:
        self._roll()
        return max(self._cur, self._prev)


def packet(seq: int, rate: int, ch: int, src: int, pcm: bytes) -> bytes:
    """What stage_lighting's VideoTap sends (used by the tests)."""
    return HEADER.pack(b"VST1", seq & 0xFFFFFFFF, rate, ch, src) + pcm


class Agc:
    """A slow automatic gain that only turns UP (the owner, 2026-11-22: always put out near max volume). It aims the loudest peak
    of the last `hold_s` at `target_peak_db` (just under 0), creeping up by at most `up_db_s` a second, never past
    `max_gain_db` and never below `min_gain_db` (0: the desk's own level is never turned down). It holds still in silence
    (below `gate_db` RMS) so the room noise between songs is not pumped up. The peak hold keeps it from creeping up between
    drum hits. A block that would clip is turned down at once (and the gain with it), so nothing ever passes `ceiling`."""

    def __init__(self, target_peak_db: float = -1.0, max_gain_db: float = 30.0, min_gain_db: float = 0.0, up_db_s: float = 0.5,
                 hold_s: float = 3.0, gate_db: float = -55.0, ceiling: float = 0.97):
        self.target_peak_db, self.max_gain_db, self.min_gain_db = target_peak_db, max_gain_db, min_gain_db
        self.up_db_s, self.hold_s, self.gate_db, self.ceiling = up_db_s, hold_s, gate_db, ceiling
        self.gain_db = 0.0
        self._t = 0.0
        self._peaks = collections.deque()           # (seconds of sound so far, block peak) for the last hold_s

    def process(self, pcm: bytes, adapt: bool = True) -> bytes:
        """`adapt=False` (the quiet gate is closing or shut): apply the gain as it is, without learning from the room noise."""
        if not pcm:
            return pcm
        frames = len(pcm) // FRAME_BYTES
        dt = frames / RATE
        rms = audioop.rms(pcm, 2)
        level = 20 * math.log10(rms / 32767.0) if rms > 0 else -120.0
        pk = audioop.max(pcm, 2)
        if adapt and level > self.gate_db:
            self._t += dt
            self._peaks.append((self._t, pk))
            while self._peaks and self._peaks[0][0] <= self._t - self.hold_s:
                self._peaks.popleft()
            held = max(p for _, p in self._peaks)
            want = max(self.min_gain_db, min(self.max_gain_db, self.target_peak_db - 20 * math.log10(max(held, 1) / 32767.0)))
            if want > self.gain_db:
                self.gain_db = min(want, self.gain_db + self.up_db_s * dt)
        g = 10 ** (self.gain_db / 20.0)
        if pk * g > self.ceiling * 32767:
            g = self.ceiling * 32767 / pk
            self.gain_db = 20 * math.log10(g)
        if abs(g - 1.0) < 1e-4:
            return pcm
        return audioop.mul(pcm, 2, g)


class AuxTap:
    """The show sound the Pi itself heard (the USB aux input), kept as two mono 16-bit files `aux-L.wav` and `aux-R.wav` in the show's audio
    folder (2026-12-20, the owner: a show with no mixer recording left both USB cameras silent, and the cameras always need sound to be lined
    up later). Written as `.part` files that follow the clock (a gap in the arrivals becomes silence), so they start with the show like the
    mixer's channels do. Only a stand-in: the app keeps them when no mixer channel was recorded and throws them away otherwise.
    Cheap on purpose: no encoding, 192 KB/s written."""
    NAMES = ("aux-L.wav", "aux-R.wav")
    PAD_AFTER_S = 0.1           # a gap in the arrivals longer than this is filled with silence, so the file stays as long as the show

    def __init__(self, folder: str, clock: Callable[[], float] = time.monotonic):
        self.folder, self.clock = folder, clock
        self.lock = threading.Lock()
        self.fhs: list = []
        self.frames = 0                      # per channel, as written (silence included)
        self.heard = 0                       # per channel, real sound frames only
        self.t0 = 0.0
        self.error = ""

    def start(self) -> str:
        """'' when it runs, else why not."""
        try:
            os.makedirs(self.folder, exist_ok=True)
            for n in self.NAMES:
                fh = open(os.path.join(self.folder, n + ".part"), "wb")
                fh.write(self._header(0))
                self.fhs.append(fh)
        except OSError as e:
            self.error = f"no aux copy: {e}"
            self._close()
            return self.error
        self.t0 = self.clock()
        return ""

    @staticmethod
    def _header(data_bytes: int) -> bytes:
        return (b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, RATE, RATE * 2, 2, 16)
                + b"data" + struct.pack("<I", data_bytes))

    def _pad_to(self, want: int):
        gap = want - self.frames
        while gap > 0:
            n = min(gap, RATE)
            for fh in self.fhs:
                fh.write(bytes(2 * n))
            self.frames += n; gap -= n

    def write(self, pcm: bytes):
        """Stereo 48 kHz int16 as the relay holds it."""
        if not self.fhs or not pcm:
            return
        left, right = audioop.tomono(pcm, 2, 1, 0), audioop.tomono(pcm, 2, 0, 1)
        with self.lock:
            if not self.fhs:
                return
            try:
                late = int((self.clock() - self.t0) * RATE) - self.frames - len(left) // 2
                if late > self.PAD_AFTER_S * RATE:
                    self._pad_to(self.frames + late)
                self.fhs[0].write(left); self.fhs[1].write(right)
                self.frames += len(left) // 2; self.heard += len(left) // 2
            except OSError as e:
                self.error = f"aux copy stopped: {e}"
                self._close()

    def _close(self):
        for fh in self.fhs:
            try:
                fh.close()
            except OSError:
                pass
        self.fhs = []

    def finish(self, keep: bool) -> bool:
        """Close. `keep`: the files get their final names (True when there was sound to keep); otherwise they are removed (they were a
        stand-in). Returns whether the aux files exist afterwards."""
        with self.lock:
            if self.fhs and keep and self.heard >= RATE:
                self._pad_to(int((self.clock() - self.t0) * RATE))
                for fh in self.fhs:
                    fh.flush(); end = fh.tell(); fh.seek(0); fh.write(self._header(end - 44)); fh.flush(); os.fsync(fh.fileno())
            else:
                keep = False
            self._close()
        for n in self.NAMES:
            part = os.path.join(self.folder, n + ".part")
            try:
                if keep:
                    os.replace(part, os.path.join(self.folder, n))
                elif os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
        return keep


class Relay:
    """Packets in (feed), steady 20 ms blocks out (next_block). Holds `delay_ms` of sound before playing, drops any backlog past
    delay + 250 ms (a hiccup must not leave the sound late for the rest of the night), and plays silence when it runs dry.
    The quiet gate (set_quiet, from the same quiet as the backdrop): fades the sound out over FADE_OUT_S and back in over FADE_IN_S.
    The quiet is decided on the live sound and this plays `delay_ms` behind it, so the band's first notes arrive after the gate opened."""

    SLACK_MS = 1500             # a late or bunched-up arrival (the aux dongle's 0.5 s bursts, a busy Pi) must not be cut: trimmed at 740 ms the sound dropped out 2026-11-28
    FOLLOW_GAP_S = 1.0         # a sender silent this long is let go: the next packet may be another one (or the same, restarted)
    JITTER_MS = 150            # always hold at least this much: with a delay of 0 any late packet ran the buffer dry and the sound stuttered (aux, 2026-11-28)
    FADE_OUT_S, FADE_IN_S = 1.0, 0.15
    STEPS = 8                   # the fade moves in 8 small steps a block, not one jump (no zipper noise)
    QUIET_LEARN_PEAK = int(32767 * 10 ** (-40 / 20.0))   # the AGC keeps learning in the quiet from sound louder than this
    # A busy Pi stalls this thread for a moment now and then. Giving up the time lost (the old 0.5 s) made the sound run ~0.25% slow, and the
    # mux that waits for the sound then held the picture back more and more: a delay that crept up to 10+ s (seen 2026-11-26). So catch up
    # (the sound is a few small blocks, it bursts through the pipe in no time) and only resync after a stall this long.
    PUMP_RESYNC_S = 5.0
    LIGHTS_GAIN_DB = 20.0       # the lights' ui24 input gain (its limit), applied before their quiet line is judged
    METER_FALL_DB_S = 30.0      # the out meter's peak falls this fast

    def __init__(self, delay_ms: int = 0, agc: bool = True, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.floor = 5000.0     # the quiet line (raw int16 peak), pushed in by the app from the lights' sound_floor
        self.level_raw = 0      # the last incoming block's peak, before the AGC and the gate
        self._loud_at = None    # when an incoming block last peaked over the line
        self.delay_ms = max(0, int(delay_ms))
        self.agc = Agc(up_db_s=2.0) if agc else None
        self.buf = bytearray()
        self.primed = False
        self.lock = threading.Lock()
        self._ratecv = {}
        self.source = ""
        self.last_packet = 0.0
        self.packets = 0
        self._k_last: Optional[float] = None       # arrival gaps (2026-11-29, diagnosing the aux stutter): the kernel's stamp on each packet
        self._a_last: Optional[float] = None       # against the time our listener thread got it. Gaps in the kernel's = the sender stalled;
        self.k_gaps = self.a_gaps = 0              # gaps only in ours = this thread was starved.
        self.k_gap_max = self.a_gap_max = 0.0
        self.lost = 0                 # packets the lights sent that never arrived (gaps in their sequence numbers)
        self._seq: Optional[int] = None
        self.stray = 0                # packets from any other sender than the one followed (old workers still running)
        self._followed_at = 0.0       # when the followed sender's last packet was taken
        self.quiet = False
        self._g = 1.0           # the gate's gain now: 1 open, 0 shut
        self.out_db = -120.0    # the peak level going out (after the gain and the gate), falling slowly
        # Diagnostics (2026-11-29, the /watch dropouts): every way the relay itself loses or invents sound, counted. Nothing here
        # changes what is played.
        self.trims = 0                # backlog cuts in feed (sound thrown away)
        self.trimmed_ms = 0.0
        self.dry = 0                  # blocks that came out short (padded with silence) while sound was arriving
        self.silence_ms = 0.0         # silence padded into those blocks
        self.reprimes = 0             # times a dry run made the next sound wait a fresh cushion
        self.pump_writes = 0
        self.pump_write_ms = WindowMax(clock=clock)   # how long one write into the mux's pipe took (the mux not taking sound)
        self.pump_late_ms = WindowMax(clock=clock)    # how far behind real time the pump had fallen before a write
        self.buf_max_ms = WindowMax(clock=clock)      # the cushion's high and low marks
        self._buf_min = None
        self.level_peak = WindowMax(window_s=1.0, clock=clock)   # incoming peak held 1-2 s (level_raw is one 8 ms block: reads 5-10x low)
        self.catchups = 0             # a leftover cushion brought back to the lead (see _catch_up)
        self.caught_up_ms = 0.0
        self._over_since: Optional[float] = None
        self.events = collections.deque(maxlen=50)    # each pause over GAP_S: {t (wall), kind sender|listener, gap_ms}
        self.on_event: Optional[Callable[[dict], None]] = None   # the app logs each one with the Pi's state at that moment
        self.beat_tap = None                          # a vsapp.beatpulse.BeatTap: a copy of the incoming sound goes to the beat detector (pulses on the music's beat; never waits)
        self.aux_tap: Optional["AuxTap"] = None                      # while a show records: a copy of the incoming sound goes to the show's folder

    def set_quiet(self, on: bool):
        self.quiet = bool(on)

    def _gate(self, pcm: bytes) -> bytes:
        want = 0.0 if self.quiet else 1.0
        if self._g == want:
            return pcm if want == 1.0 else bytes(len(pcm))
        step = (BLOCK / RATE) / (self.FADE_OUT_S if want < self._g else self.FADE_IN_S) / self.STEPS
        n = len(pcm) // FRAME_BYTES // self.STEPS * FRAME_BYTES
        parts = []
        for k in range(self.STEPS):
            self._g = max(want, self._g - step) if want < self._g else min(want, self._g + step)
            chunk = pcm[k * n:(k + 1) * n] if k < self.STEPS - 1 else pcm[k * n:]
            parts.append(audioop.mul(chunk, 2, self._g) if self._g < 1.0 else chunk)
        return b"".join(parts)

    def _meter(self, pcm: bytes):
        pk = audioop.max(pcm, 2) if pcm else 0
        db = 20 * math.log10(pk / 32767.0) if pk > 0 else -120.0
        self.out_db = max(db, self.out_db - self.METER_FALL_DB_S * BLOCK / RATE)

    def _bytes(self, ms: float) -> int:
        return int(RATE * ms / 1000.0) * FRAME_BYTES

    def buffered_ms(self) -> float:
        return len(self.buf) / FRAME_BYTES / RATE * 1000.0

    def set_delay(self, ms: int):
        ms = max(0, min(3000, int(ms)))
        with self.lock:
            d = self._bytes(ms) - self._bytes(self.delay_ms)
            if d > 0:
                self.buf[:0] = bytes(d)                     # later: a little silence now
            elif d < 0:
                del self.buf[:min(-d, len(self.buf))]       # sooner: skip ahead
            self.delay_ms = ms

    GAP_S = 0.2

    def _event(self, kind: str, gap_s: float):
        ev = {"t": round(time.time(), 2), "kind": kind, "gap_ms": round(gap_s * 1000)}
        self.events.append(ev)
        cb = self.on_event
        if cb is not None:
            try:
                cb(ev)
            except Exception:
                pass

    def note_arrival(self, kernel_t: Optional[float], app_t: float):
        if kernel_t is not None:
            if self._k_last is not None and kernel_t - self._k_last > self.GAP_S:
                self.k_gaps += 1
                self._event("sender", kernel_t - self._k_last)      # the lights' feed paused (the kernel saw nothing arrive)
            elif self._a_last is not None and self._k_last is not None and app_t - self._a_last > self.GAP_S:
                self._event("listener", app_t - self._a_last)       # packets were there, our thread was late to take them
            if self._k_last is not None:
                self.k_gap_max = max(self.k_gap_max, kernel_t - self._k_last)
            self._k_last = kernel_t
        if self._a_last is not None and app_t - self._a_last > self.GAP_S:
            self.a_gaps += 1
        if self._a_last is not None:
            self.a_gap_max = max(self.a_gap_max, app_t - self._a_last)
        self._a_last = app_t

    def feed(self, data: bytes):
        if len(data) < HEADER.size:
            return
        magic, seq, rate, ch, src = HEADER.unpack(data[:HEADER.size])
        pcm = data[HEADER.size:]
        if magic != b"VST1" or not (8000 <= rate <= 96000) or ch not in (1, 2) or len(pcm) % (2 * ch):
            return
        # One sender only (2026-12-08, a Mac with 15 old lights workers still running: 16 senders at once, 16 times the sound, ~10
        # cuts a second, all glitches). The sender counts its packets; follow the one whose count carries on, throw away the rest.
        # The followed sender going quiet for FOLLOW_GAP_S (the lights quit and came back, counting from 0) lets the next one in.
        now0 = self.clock()
        if self._seq is not None and now0 - self._followed_at < self.FOLLOW_GAP_S and not 0 < ((seq - self._seq) & 0xFFFFFFFF) <= 1000:
            self.stray += 1
            return
        self._followed_at = now0
        if self._seq is not None and now0 - self.last_packet >= self.FOLLOW_GAP_S:
            self._seq = None                           # a new sender: its count starts again
        if ch == 1:
            pcm = audioop.tostereo(pcm, 2, 1, 1)
        if rate != RATE:
            pcm, self._ratecv[rate] = audioop.ratecv(pcm, 2, 2, rate, RATE, self._ratecv.get(rate))
        now = self.clock()
        tap = self.aux_tap
        if tap is not None:
            tap.write(pcm)                             # the unprocessed sound of the show, for the cameras that have none of their own
        bt = self.beat_tap
        if bt is not None:
            bt.feed(pcm)
        pk = audioop.max(pcm, 2) if pcm else 0
        self.level_raw = pk
        self.level_peak.add(pk)
        # the quiet is judged AFTER the AGC's gain: a mixer sending -35 dB would otherwise never pass the line, stay "quiet", get muted
        # and (because the AGC stood still in the quiet) never be turned up: a lock that only "always play" broke (2026-11-26)
        # and at least as loud as the lights hear it: they lift the mixer by their input gain (+20 dB) before they judge it (2026-11-28)
        eff = pk * (10 ** (max(self.agc.gain_db, self.LIGHTS_GAIN_DB) / 20.0)) if self.agc else pk
        if eff > self.floor or self._loud_at is None:
            self._loud_at = now
        with self.lock:
            if not self.primed:
                self.buf += bytes(self._bytes(max(self.delay_ms, self.JITTER_MS)))
                self.primed = True
            self.buf += pcm
            lead = max(self.delay_ms, self.JITTER_MS)
            if len(self.buf) > self._bytes(lead + self.SLACK_MS):
                over = len(self.buf) - self._bytes(lead)        # a backlog: skip back to the set delay in one jump
                over -= over % FRAME_BYTES
                del self.buf[:over]
                self.trims += 1
                self.trimmed_ms += over / FRAME_BYTES / RATE * 1000.0
            self.buf_max_ms.add(self.buffered_ms())
            if self._seq is not None and 0 < seq - self._seq <= 1000:
                self.lost += seq - self._seq - 1
            self._seq = seq
            self.source = SOURCES.get(src, "")
            self.last_packet = now
            self.packets += 1

    CATCHUP_OVER_MS = 200      # a cushion this far over the lead...
    CATCHUP_HOLD_S = 10.0      # ...for this long (not a passing bunch of packets) is brought back to the lead, once
    CATCHUP_FADE = 480         # frames (10 ms) crossfaded across the skip, so it does not click

    def _catch_up(self):
        """With the lock held. The mux's start-up wait (and any long hiccup under the cut line) leaves extra sound queued: the sound
        then plays that much later than it needs to, for good (2026-11-29: 600-850 ms instead of 150). Skip the excess in one go,
        crossfading the sound before the skip into the sound after it."""
        lead = max(self.delay_ms, self.JITTER_MS)
        now = self.clock()
        if self.buffered_ms() <= lead + self.CATCHUP_OVER_MS:
            self._over_since = None
            return
        if self._over_since is None:
            self._over_since = now
            return
        if now - self._over_since < self.CATCHUP_HOLD_S:
            return
        self._over_since = None
        fb = self.CATCHUP_FADE * FRAME_BYTES
        skip = len(self.buf) - self._bytes(lead) - fb
        skip -= skip % FRAME_BYTES
        if skip <= fb:
            return
        a, b = bytes(self.buf[:fb]), bytes(self.buf[skip:skip + fb])
        n = fb // self.STEPS // FRAME_BYTES * FRAME_BYTES
        parts = []
        for k in range(self.STEPS):
            g = (k + 0.5) / self.STEPS
            lo, hi = k * n, ((k + 1) * n if k < self.STEPS - 1 else fb)
            parts.append(audioop.add(audioop.mul(a[lo:hi], 2, 1.0 - g), audioop.mul(b[lo:hi], 2, g), 2))
        self.buf[:skip + fb] = b"".join(parts)
        self.catchups += 1
        self.caught_up_ms += skip / FRAME_BYTES / RATE * 1000.0

    def next_block(self) -> bytes:
        need = BLOCK * FRAME_BYTES
        with self.lock:
            self._catch_up()
            out = bytes(self.buf[:need]); del self.buf[:need]
            if len(out) < need:
                if self.last_packet and self.clock() - self.last_packet < 2.0:     # dry while the lights are sending (not: no feed at all)
                    self.dry += 1
                    self.silence_ms += (need - len(out)) / FRAME_BYTES / RATE * 1000.0
                    if self.primed:
                        self.reprimes += 1
                self.primed = False                         # ran dry: the next sound waits its delay again
                out += bytes(need - len(out))
            b = self.buffered_ms()
            if self._buf_min is None or b < self._buf_min[0] or self.clock() - self._buf_min[1] > 5.0:
                self._buf_min = (b, self.clock())
        if self.agc:
            # In the quiet the gain still learns, but only from a real signal (peak over -40 dB): a weak mixer (-35 dB) must be able to lift itself
            # out of the quiet, while room noise between songs (-50 dB) must not be pumped up.
            shut = self.quiet or self._g < 1.0
            out = self.agc.process(out, adapt=(not shut) or audioop.max(out, 2) > self.QUIET_LEARN_PEAK)
        out = self._gate(out)
        self._meter(out)
        return out

    def silent_for(self) -> Optional[float]:
        """Seconds since the incoming sound last peaked over the quiet line (the clock Auto backdrop's quiet follows), or None when no sound
        is arriving (then the app falls back to the lights' own clock)."""
        if not self.last_packet or self._loud_at is None or self.clock() - self.last_packet > 2.0:
            return None
        return max(0.0, self.last_packet - self._loud_at) if self._loud_at <= self.last_packet else 0.0

    def status(self) -> dict:
        age = self.clock() - self.last_packet if self.last_packet else None
        return {"source": self.source if age is not None and age < 2.0 else "", "buffered_ms": round(self.buffered_ms()),
                "delay_ms": self.delay_ms, "gain_db": round(self.agc.gain_db, 1) if self.agc else 0.0,
                "packets": self.packets, "stray_packets": self.stray, "lost": self.lost, "k_gaps": self.k_gaps, "a_gaps": self.a_gaps, "k_gap_max_ms": round(self.k_gap_max * 1000), "a_gap_max_ms": round(self.a_gap_max * 1000), "out_db": round(self.out_db, 1), "level_raw": self.level_raw, "silent_for": self.silent_for(), "muted": self.quiet and self._g <= 0.0,
                "level_peak": int(self.level_peak.value()),
                "level_peak_db": round(20 * math.log10(self.level_peak.value() / 32767.0), 1) if self.level_peak.value() > 0 else None,
                "trims": self.trims, "trimmed_ms": round(self.trimmed_ms), "dry": self.dry, "silence_ms": round(self.silence_ms),
                "reprimes": self.reprimes, "pump_writes": self.pump_writes, "pump_write_max_ms": round(self.pump_write_ms.value()),
                "pump_late_max_ms": round(self.pump_late_ms.value()), "buf_max_ms": round(self.buf_max_ms.value()),
                "buf_min_ms": round(self._buf_min[0]) if self._buf_min else None,
                "catchups": self.catchups, "caught_up_ms": round(self.caught_up_ms), "events": list(self.events)[-10:]}

    # --- threads (the Pi) ---------------------------------------------------------------------
    def listen(self, port: int = PORT, stop: Optional[threading.Event] = None):
        """Receive the lights' packets until `stop`."""
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)     # a bunch of the dongle's chunks must never overflow it
        except OSError:
            pass
        stamps = False
        try:
            s.setsockopt(socket.SOL_SOCKET, 35, 1)             # SO_TIMESTAMPNS (Linux): the kernel stamps each packet as it arrives
            stamps = True
        except OSError:
            pass
        s.bind(("127.0.0.1", port)); s.settimeout(0.5)
        while stop is None or not stop.is_set():
            try:
                if stamps:
                    data, anc, _fl, _ad = s.recvmsg(65536, 64)
                    kt = None
                    for lvl, typ, val in anc:
                        if lvl == socket.SOL_SOCKET and typ == 35 and len(val) >= 16:
                            sec, nsec = struct.unpack("ll", val[:16]); kt = sec + nsec / 1e9
                    self.note_arrival(kt, time.time())
                else:
                    data = s.recv(65536)
                self.feed(data)
            except socket.timeout:
                continue
            except OSError:
                time.sleep(0.2)

    def pump(self, write: Callable[[bytes], None], stop: threading.Event):
        """Keep the sound at real time by our own clock, until `stop` or `write` fails. Each pass writes every 20 ms block that is due
        in ONE write: on the busy Pi the app's other threads make each wake-up of this one slow (the GIL), so one block per wake-up
        ran only ~92% of real time and the mux, waiting on the sound, held the picture back (a standing 10-16 s delay, dropped video,
        green glitches; seen 2026-11-26). A stall is caught up in one go; only a stall past PUMP_RESYNC_S starts again from now."""
        t = time.monotonic()
        while not stop.is_set():
            now = time.monotonic()
            if now - t > self.PUMP_RESYNC_S:
                t = now
            due = min(100, max(1, int((now - t) / (BLOCK / RATE)) + 1))
            self.pump_late_ms.add(max(0.0, now - t) * 1000.0)
            data = b"".join(self.next_block() for _ in range(due))
            w0 = time.monotonic()
            write(data)
            w1 = time.monotonic()
            self.pump_write_ms.add((w1 - w0) * 1000.0)
            self.pump_writes += 1
            t += due * BLOCK / RATE
            # A write that waited means the mux's pipe was full: it has plenty of sound and simply is not ready for more. That time was
            # not lost, so it is not caught up (2026-11-29: catching up a 2 s wait put the sound 2 s ahead, the mux then waited 2 s
            # again, and /watch heard a 1.5 s cut plus 1.3 s of silence every 2 s, for good). Only our own slow wake-ups are caught up.
            if w1 - w0 > 2 * BLOCK / RATE:
                t = max(t, w1)
            ahead = t - time.monotonic()
            if ahead > 0:
                time.sleep(ahead)
