"""The pure 'brain' pieces that decide what should be on screen from audio. No I/O, injectable time, fully tested."""
import math
from typing import Dict, List, Optional, Tuple


def parse_lights_state(obj) -> Tuple[List[float], Optional[bool]]:
    """stage_lighting /state -> (channel levels, audio_no_signal). Anything unusable means 'unknown' ([] / None)."""
    if not isinstance(obj, dict):
        return [], None
    try:
        levels = [float(v) for v in (obj.get("channel_levels") or [])]
    except (TypeError, ValueError):
        levels = []
    ns = obj.get("audio_no_signal")
    return levels, (bool(ns) if ns is not None else None)


def silent_for_from_state(obj) -> Optional[float]:
    """stage_lighting /state -> `audio_silent_for` (seconds since the lights' level gate last heard anything), or None when
    this lights build doesn't publish it."""
    if not isinstance(obj, dict):
        return None
    v = obj.get("audio_silent_for")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


METER_MAX = 20000     # the lights' LEVEL_METER_MAX: the same scale, so the two iPads draw the same picture


def meter_from_state(obj) -> Optional[dict]:
    """stage_lighting /state -> what its kick/snare meter shows: the two levels and the silence line (sound_floor, the one
    threshold Auto Dim and our auto backdrop both use), in raw int16 peak units. None when this lights build doesn't say."""
    if not isinstance(obj, dict):
        return None
    try:
        kick, floor = obj.get("audio_kick_level_raw"), obj.get("audio_sound_floor", obj.get("audio_gate"))
        if kick is None or floor is None or isinstance(kick, (bool, str)) or isinstance(floor, (bool, str)):
            return None
        snare = obj.get("audio_snare_level_raw") or 0
        sf = silent_for_from_state(obj)
        return {"kick": int(round(float(kick))), "snare": int(round(float(snare))), "floor": int(round(float(floor))),
                "source": str(obj.get("audio_source") or ""), "silent_for": sf, "max": METER_MAX}
    except (TypeError, ValueError):
        return None


class AutoDim:
    """The quiet logo, timed exactly like the lights' Auto Dim (stage_lighting parts/01_tap_tempo.py AUDIO_DIM_*), from the
    same `audio_silent_for` number, so the logo comes up with the lights' Pulse and leaves when they wake.
    - quiet: silent_for >= QUIET_S + ENTER_S (about 1.7 s after the last sound);
    - wake: silent_for < SOUND_S for EXIT_S; between SOUND_S and QUIET_S nothing changes (the lights' dead band);
    - after a wake, a new quiet spell is ignored for COOLDOWN_S (fills and stop-hits don't flap the logo).
    `silent` is the sound's quiet (the show sound opens on the first note). `picture` is the backdrop's: it comes with the quiet but
    leaves only once the sound has kept going for PICTURE_WAKE_S (no gap of QUIET_S), so a word, a hit or a tuning note between songs
    doesn't flash a camera for the 4 s cooldown (2026-11-22, the owner: "the occasional view of the band even when there is silence")."""

    QUIET_S, ENTER_S, SOUND_S, EXIT_S, COOLDOWN_S = 0.55, 1.15, 0.25, 0.1, 4.0
    PICTURE_WAKE_S = 2.0

    def __init__(self):
        self.silent = False
        self.picture = False
        self._sound_since: Optional[float] = None
        self._run_since: Optional[float] = None       # the picture's count: sound with no real gap since then
        self._cool_until = 0.0

    def update(self, silent_for: Optional[float], now: float) -> bool:
        if silent_for is None:                       # no information: never claim silence
            self.silent, self.picture, self._sound_since, self._run_since = False, False, None, None
            return False
        if self.picture:
            if silent_for >= self.QUIET_S:
                self._run_since = None
            elif silent_for < self.SOUND_S and self._run_since is None:
                self._run_since = now
            if self._run_since is not None and now - self._run_since >= self.PICTURE_WAKE_S - 1e-6:
                self.picture, self._run_since = False, None
        if not self.silent:
            if now >= self._cool_until and silent_for >= self.QUIET_S + self.ENTER_S:
                self.silent = self.picture = True
                self._run_since = None
        elif silent_for < self.SOUND_S:
            if self._sound_since is None:
                self._sound_since = now
            if now - self._sound_since >= self.EXIT_S - 1e-6:
                self.silent, self._sound_since = False, None
                self._cool_until = now + self.COOLDOWN_S
        elif silent_for >= self.QUIET_S:
            self._sound_since = None                  # positive evidence of quiet again
        return self.silent


class SilenceDetector:
    """True once the mixer has been quiet for `quiet_s`; leaves silence only after `back_s` of real sound (a click is not music)."""

    def __init__(self, quiet_s: float = 4.0, back_s: float = 0.5):
        self.quiet_s, self.back_s = quiet_s, back_s
        self.silent = False
        self._quiet_since: Optional[float] = None
        self._sound_since: Optional[float] = None

    def update(self, no_signal: Optional[bool], now: float) -> bool:
        if no_signal is None:                       # no information: never claim silence
            self.silent, self._quiet_since, self._sound_since = False, None, None
            return False
        if no_signal:
            self._sound_since = None
            if self._quiet_since is None:
                self._quiet_since = now
            if now - self._quiet_since >= self.quiet_s:
                self.silent = True
        else:
            self._quiet_since = None
            if self.silent:
                if self._sound_since is None:
                    self._sound_since = now
                if now - self._sound_since >= self.back_s:
                    self.silent, self._sound_since = False, None
        return self.silent


class SmartPicker:
    """Pick the angle whose mixer channels are loudest *for them* (each channel is scaled by its own recent peak, so a quiet
    flute can win against loud drums). Sticky: needs `margin` x the current angle's score and `min_hold` seconds."""

    FLOOR = 0.01        # raw level below this everywhere = quiet room, no opinion
    MIN_PEAK = 0.05
    HALF_LIFE = 60.0

    def __init__(self, angles: Dict[str, List[int]], min_hold: float = 3.0, margin: float = 1.3):
        self.angles, self.min_hold, self.margin = angles, min_hold, margin
        self.peak: Dict[int, float] = {}
        self.current: Optional[str] = None
        self._since = 0.0
        self._last_t: Optional[float] = None

    def scores(self, levels: List[float]) -> Dict[str, float]:
        out = {}
        loudest = max(levels) if levels else 0.0        # a channel is never boosted past 2x relative to the loudest one right now
        for name, chans in self.angles.items():
            vals = [levels[c] / max(self.peak.get(c, 0.0), self.MIN_PEAK, 0.5 * loudest) for c in chans if 0 <= c < len(levels)]
            out[name] = max(vals) if vals else 0.0
        return out

    def update(self, levels: List[float], now: float) -> Optional[str]:
        dt = 0.0 if self._last_t is None else max(0.0, now - self._last_t)
        self._last_t = now
        decay = math.pow(0.5, dt / self.HALF_LIFE)
        for c in {c for ch in self.angles.values() for c in ch if 0 <= c < len(levels)}:
            self.peak[c] = max(levels[c], self.peak.get(c, 0.0) * decay)
        if not levels or max(levels) < self.FLOOR:
            return self.current if self.current in self.angles else None   # keep what we had, no new opinion
        sc = self.scores(levels)
        best = max(sc, key=lambda k: (sc[k], -list(sc).index(k)))
        if self.current is None:
            self.current, self._since = best, now
        elif best != self.current and now - self._since >= self.min_hold \
                and sc[best] >= self.margin * max(sc.get(self.current, 0.0), 1e-9):
            self.current, self._since = best, now
        return self.current
