"""BeatDetector: feeds audio blocks through the copied Stage Lighting chain.

The chain is the same as Stage Lighting's _capture_loop minus the router-only parts (snare
dongle, mixer gain, backlog shedding, Auto Dim): block-average decimate to ~1 kHz, two-stage
kick low-pass, fixed-floor edge-triggered kick onset -> _BeatPLL.update_kick, and the
autocorrelation _TempoEstimator polled once a second whose result steers the PLL.
Snare/high-band extras are left out on purpose (first cut).

Time is sample-counted (t = samples_seen / rate), so feeding a file faster than real time
works and gives the same answer as live.
"""
import numpy as np

from .constants import (AUDIO_DECIMATED_RATE, AUDIO_KICK_ABS_THRESH, AUDIO_KICK_ABS_THRESH_LOW,
                        AUDIO_KICK_REFRACTORY_S, AUDIO_ODF_INTERVAL_S, AUDIO_PLL_HINT_PULL_BOUND,
                        AUDIO_PLL_HINT_PULL_GAIN, AUDIO_TEMPO_ADOPT_TOL,
                        AUDIO_TEMPO_CONFIRM_SOUND_S, AUDIO_LOCK_DROP_BEATS, AUDIO_LOCK_DROP_MIN_S,
                        AUDIO_LOCK_DROP_MAX_S, AUDIO_LOCK_DROP_CONF_SCALE, AUDIO_CONF_MID,
                        AUDIO_SOUND_FLOOR, AUDIO_ODF_RATE, AUDIO_SNARE_ENABLED, AUDIO_SNARE_ODF_WEIGHT,
                        AUDIO_SNARE_NORM_SLOW_S, AUDIO_SNARE_ONSET_ABS_THRESH,
                        AUDIO_SNARE_ONSET_ABS_THRESH_LOW, AUDIO_SNARE_ONSET_REFRACTORY_S)
from .dsp import _BandFilter, _BeatPLL, _TempoEstimator


class BeatDetector:
    def __init__(self, sample_rate, stereo=False):
        """stereo=True: feed() takes (n, 2) with kick on the left channel and snare on the right,
        like Stage Lighting's two-dongle rig (the snare channel then also feeds the tempo
        estimator). Otherwise mono: snare hits are taken from the same signal."""
        self.stereo = stereo
        self.sample_rate = float(sample_rate)
        self.decim = max(1, int(round(self.sample_rate / AUDIO_DECIMATED_RATE)))
        self.rate = self.sample_rate / self.decim
        self.pll = _BeatPLL()
        self._kick = _BandFilter(self.rate, "lp")
        self._tempo = _TempoEstimator(self.rate)
        self._alpha = self._kick.stages[0].alpha
        self._y1 = self._y2 = 0.0
        self._fast_alpha = (1.0 / self.rate) / (0.008 + 1.0 / self.rate)   # AUDIO_ENV_FAST_S
        self._fast = 0.0
        self._armed = True
        self._last_onset = -1e9
        self._carry = np.zeros(0, dtype=np.float64)
        self.samples_seen = 0          # decimated samples consumed
        self.locked = False
        self.confirm_count = 0         # bumps on every confirmed beat
        self.last_confirmed = 0.0
        self.last_sound_t = -1e9
        self._last_est = 0.0
        self.level = 0.0               # 0..1 recent peak of the input
        self._snare_per_bin = max(1, int(round(self.rate / AUDIO_ODF_RATE)))
        self._snare_raw = self._snare_per_bin * self.decim
        self._snare_last = 0.0
        self._snare_carry = np.zeros(0)
        self._so_armed = True
        self._so_last = -1e9
        self._ts_snare_prev = 0.0
        self._kick_flux = self._snare_flux = 0.0
        self._ts_bin_dt = 1.0 / self._tempo.odf_rate
        self._ts_norm_alpha = self._ts_bin_dt / (AUDIO_SNARE_NORM_SLOW_S + self._ts_bin_dt)
        self._ts_i = self._ts_k = 0
        self._ts_acc = self._ts_prev = 0.0
        self._snare_bins = []          # (t_bin, peak) not yet consumed by the tempo merge
        self.events = []               # (t, kind) since last drain_events(); kind: "kick"

    @property
    def now(self):
        return self.samples_seen / self.rate

    @property
    def bpm(self):
        return self.pll.bpm if self.locked else None

    @property
    def confidence(self):
        return self.pll.confidence if self.locked else 0.0

    def _snare_bins_from(self, raw):
        """Peak |first difference| of the raw snare signal per bin (a snare's crack, not a kick)."""
        x = np.concatenate([self._snare_carry, raw])
        n = (len(x) // self._snare_raw) * self._snare_raw
        self._snare_carry = x[n:]
        if n == 0:
            return []
        d = np.abs(np.diff(np.concatenate([[self._snare_last], x[:n]])))
        self._snare_last = x[n - 1]
        peaks = d.reshape(-1, self._snare_raw).max(axis=1)
        t0 = self._snare_t
        out = []
        for v in peaks.tolist():
            t0 += self._snare_raw / self.sample_rate
            out.append((t0, v))
        self._snare_t = t0
        return out

    _snare_t = 0.0

    def feed(self, block):
        """block: float samples in -1..1 at sample_rate, mono (n,) or stereo (n, 2) when
        stereo=True. Returns True if a beat was confirmed."""
        blk = np.asarray(block, dtype=np.float64) * 32767.0
        if self.stereo:
            kick_raw, snare_raw = blk[:, 0], blk[:, 1]
        else:
            kick_raw = snare_raw = (blk if blk.ndim == 1 else blk.mean(axis=1))
        x = np.concatenate([self._carry, kick_raw])
        n = (len(x) // self.decim) * self.decim
        self._carry = x[n:]
        beat = False
        sbins = self._snare_bins_from(snare_raw) if AUDIO_SNARE_ENABLED else []
        # snare-hit beat confirmation (Stage Lighting: runs for both mono and stereo)
        for tb, v in sbins:
            fired = False
            if not self._so_armed:
                if v < AUDIO_SNARE_ONSET_ABS_THRESH_LOW:
                    self._so_armed = True
            elif v > AUDIO_SNARE_ONSET_ABS_THRESH and tb - self._so_last >= AUDIO_SNARE_ONSET_REFRACTORY_S:
                self._so_last = tb
                self._so_armed = False
                fired = True
            if fired:
                self.events.append((tb, "snare"))
                if self.pll.update_kick(tb, source="snare"):
                    beat = True
                    self.last_confirmed = tb
                    self.confirm_count += 1
                    self.locked = True
        if n == 0:
            return beat
        buf = x[:n].reshape(-1, self.decim).mean(axis=1)
        peak = float(np.abs(buf).max())
        self.level = max(peak / 32767.0, self.level * 0.9)
        a, rate, tempo, pll = self._alpha, self.rate, self._tempo, self.pll
        y1, y2, fast = self._y1, self._y2, self._fast
        stride, per_bin, tbuf = tempo.stride, tempo.per_bin, tempo.buf
        ts_i, ts_k, ts_acc, ts_prev = self._ts_i, self._ts_k, self._ts_acc, self._ts_prev
        sb, si = sbins, 0
        last_sb = self._snare_bins[-1][1] if self._snare_bins else None
        for s in buf.tolist():
            t = self.samples_seen / rate
            self.samples_seen += 1
            if s > AUDIO_SOUND_FLOOR or -s > AUDIO_SOUND_FLOOR:
                self.last_sound_t = t
            y1 += a * (s - y1)
            y2 += a * (y1 - y2)
            ts_i += 1
            if ts_i >= stride:
                ts_i = 0
                tv = s - y2
                tv = tv if tv >= 0 else -tv
                if tv > ts_acc:
                    ts_acc = tv
                ts_k += 1
                if ts_k >= per_bin:
                    ts_k = 0
                    td = ts_acc - ts_prev
                    td = td if td > 0.0 else 0.0
                    self._kick_flux += self._ts_norm_alpha * (td - self._kick_flux)
                    if self.stereo:
                        while si < len(sb) and sb[si][0] <= t:
                            last_sb = sb[si][1]
                            si += 1
                        if last_sb is not None:
                            sd = max(0.0, (last_sb - self._ts_snare_prev) * AUDIO_SNARE_ODF_WEIGHT)
                            self._ts_snare_prev = last_sb
                            self._snare_flux += self._ts_norm_alpha * (sd - self._snare_flux)
                            td_n = td / self._kick_flux if self._kick_flux > 1e-9 else 0.0
                            sd_n = sd / self._snare_flux if self._snare_flux > 1e-9 else 0.0
                            if sd_n > td_n:
                                td = sd
                    tbuf.append(td)
                    ts_prev = ts_acc
                    ts_acc = 0.0
            fast += self._fast_alpha * ((y2 if y2 >= 0 else -y2) - fast)
            if not self._armed:
                if fast < AUDIO_KICK_ABS_THRESH_LOW:
                    self._armed = True
            elif fast > AUDIO_KICK_ABS_THRESH and t - self._last_onset >= AUDIO_KICK_REFRACTORY_S:
                self._last_onset = t
                self._armed = False
                self.events.append((t, "kick"))
                if pll.update_kick(t):
                    beat = True
                    self.last_confirmed = t
                    self.confirm_count += 1
                    self.locked = True
        self._y1, self._y2, self._fast = y1, y2, fast
        self._ts_i, self._ts_k, self._ts_acc, self._ts_prev = ts_i, ts_k, ts_acc, ts_prev
        self._snare_bins = [(0.0, last_sb)] if last_sb is not None else []
        self._housekeeping(self.now)
        return beat

    def _housekeeping(self, t_now):
        pll = self.pll
        if tempo_ready(self._tempo) and t_now - self._last_est >= AUDIO_ODF_INTERVAL_S:
            self._last_est = t_now
            est = self._tempo.estimate()
            pll.apply_tempo_estimate(est)
            if pll.locked and pll.hint_period and pll.period:
                if abs(pll.period / pll.hint_period - 1.0) < AUDIO_PLL_HINT_PULL_BOUND:
                    pll.period += AUDIO_PLL_HINT_PULL_GAIN * (pll.hint_period - pll.period)
            if (est and pll.locked and pll.period
                    and abs(pll.period / est - 1.0) <= AUDIO_TEMPO_ADOPT_TOL
                    and t_now - self.last_sound_t < AUDIO_TEMPO_CONFIRM_SOUND_S):
                self.last_confirmed = t_now
        if self.locked:
            slack = 1.0
            if pll.confidence >= AUDIO_CONF_MID:
                slack += AUDIO_LOCK_DROP_CONF_SCALE * min(1.0, pll.confidence)
            drop = min(AUDIO_LOCK_DROP_MAX_S * slack,
                       max(AUDIO_LOCK_DROP_MIN_S, AUDIO_LOCK_DROP_BEATS * (pll.period or 0.5) * slack))
            if t_now - self.last_confirmed > drop:
                self.locked = False

    def beat_phase(self, t=None):
        """0..1 position within the current beat on the PLL grid (0 = on the beat), or None."""
        pll = self.pll
        if not (self.locked and pll.period and pll.phase is not None):
            return None
        t = self.now if t is None else t
        return ((t - pll.phase) / pll.period) % 1.0

    def drain_events(self):
        ev, self.events = self.events, []
        return ev


def tempo_ready(est):
    return est.ready()
