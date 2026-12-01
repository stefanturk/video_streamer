"""How late the picture is, stage by stage (2026-11-24).

No wall clock travels with our video and ffmpeg rewrites timestamps freely (the logo stage restarts its clock at 0, the mux shifts
it after a jump), so a stage's delay is measured by COUNTING: video frames handed to a stage minus frames that came out of it are
the frames it is holding; at 30 fps that is its delay in seconds. Frames out of an ffmpeg we only feed (HLS, WebRTC) come from its
own `-progress` report. A source's own lateness is the drift between when its frames arrive and the picture time they carry."""
from collections import deque
from typing import Optional

PKT = 188
MASK33 = (1 << 33) - 1


class FrameCounter:
    """Counts video frames (packets that start a video PES: PUSI + 00 00 01 E0..EF) in TS bytes cut anywhere."""

    def __init__(self):
        self.frames = 0
        self.last_pts: Optional[int] = None
        self._buf = b""

    def feed(self, data: bytes):
        buf = self._buf + data if self._buf else data
        i, n = 0, len(buf)
        while i + PKT <= n:
            if buf[i] != 0x47:
                j = buf.find(b"\x47", i + 1)
                if j < 0:
                    i = n; break
                i = j; continue
            if buf[i + 1] & 0x40:                                    # PUSI
                afc = (buf[i + 3] >> 4) & 3
                off = i + 4 + (1 + buf[i + 4] if afc in (2, 3) else 0)
                if afc & 1 and off + 4 <= i + PKT and buf[off] == 0 and buf[off + 1] == 0 and buf[off + 2] == 1 \
                        and 0xE0 <= buf[off + 3] <= 0xEF:
                    self.frames += 1
                    if off + 14 <= i + PKT and buf[off + 7] & 0x80:      # the frame's PTS (diagnostics: does the picture run at real time?)
                        p = buf[off + 9:off + 14]
                        self.last_pts = ((p[0] >> 1) & 7) << 30 | p[1] << 22 | (p[2] >> 1) << 15 | p[3] << 7 | p[4] >> 1
            i += PKT
        self._buf = buf[i:] if i < n else b""


AAC_SHIFT = 1920       # 1024 samples at 48 kHz in 90 kHz ticks: the mux's output picture time runs this far ahead of (input - first input)


def pts_hold_s(first_in: Optional[int], last_in: Optional[int], last_out: Optional[int], shift: int = AAC_SHIFT) -> Optional[float]:
    """Seconds of picture inside an ffmpeg that copies it and rebases its clock to the first frame it was given (the show-sound mux):
    newest picture time in minus newest out, both on the output's clock. Unlike counting frames, frames ffmpeg threw away while starting
    do not count as held (2026-11-30: they made lag_mux_s read ~1 s high for whole runs)."""
    if first_in is None or last_in is None or last_out is None:
        return None
    d = (last_in - first_in + shift - last_out) & MASK33
    if d >= 1 << 32:
        return 0.0                         # out slightly ahead (the shift): nothing held
    return round(d / 90000.0, 3)


def stage_lag_s(frames_in: Optional[int], frames_out: Optional[int], fps: float = 30.0) -> Optional[float]:
    if frames_in is None or frames_out is None:
        return None
    return round(max(0, frames_in - frames_out) / fps, 3)


def parse_progress(line: bytes) -> Optional[int]:
    """`frame=N` from ffmpeg's -progress output, else None."""
    if line.startswith(b"frame="):
        try:
            return int(line[6:].strip())
        except ValueError:
            return None
    return None


class ArrivalBacklog:
    """For one source: how far behind its own picture clock its frames are arriving now, against the best it did lately.
    offset = arrival wall time - picture time; the smallest offset in the window is "on time", so now - smallest = backlog."""

    def __init__(self, window_s: float = 120.0):
        self.window_s = window_s
        self._pts0: Optional[int] = None
        self._last_pts: Optional[int] = None
        self._offs: "deque" = deque()         # (wall, offset), with offsets kept increasing for a sliding minimum
        self._now_off: Optional[float] = None
        # the picture clock's speed against the wall clock: one (wall, picture seconds so far) sample a second, a jump starts it over
        self._rate: "deque" = deque()
        self._psum = 0.0

    RATE_WINDOW_S, RATE_MIN_S = 60.0, 10.0

    def add(self, wall: float, pts: Optional[int]):
        if pts is None:
            return
        if self._last_pts is not None:
            step = ((pts - self._last_pts + (1 << 32)) & MASK33) - (1 << 32)
            if abs(step) > 2 * 90000:
                self._rate.clear()           # a reconnect or a new clock: the speed is measured again from here
            else:
                self._psum += step / 90000.0
        if not self._rate or wall - self._rate[-1][0] >= 1.0:
            self._rate.append((wall, self._psum))
            while self._rate and wall - self._rate[0][0] > self.RATE_WINDOW_S:
                self._rate.popleft()
        if self._last_pts is not None and abs(((pts - self._last_pts + (1 << 32)) & MASK33) - (1 << 32)) > 2 * 90000:
            self._pts0 = None                # the source's clock jumped (reconnect): start over
        if self._pts0 is None:
            self._pts0, self._offs = pts, deque()
        self._last_pts = pts
        off = wall - ((pts - self._pts0) & MASK33) / 90000.0
        self._now_off = off
        while self._offs and self._offs[-1][1] >= off:
            self._offs.pop()
        self._offs.append((wall, off))
        while self._offs and wall - self._offs[0][0] > self.window_s:
            self._offs.popleft()

    def rate(self) -> Optional[float]:
        """Picture seconds per wall second over the last minute (least squares, so lumpy arrival averages out). 1.0 is a clock that
        keeps real time; above 1 it outruns it. None until there are RATE_MIN_S of samples."""
        r = self._rate
        if len(r) < 3 or r[-1][0] - r[0][0] < self.RATE_MIN_S:
            return None
        n = len(r); mw = sum(w for w, _ in r) / n; mp = sum(p for _, p in r) / n
        den = sum((w - mw) ** 2 for w, _ in r)
        return round(sum((w - mw) * (p - mp) for w, p in r) / den, 4) if den > 0 else None

    def backlog_s(self) -> Optional[float]:
        if self._now_off is None or not self._offs:
            return None
        return round(max(0.0, self._now_off - self._offs[0][1]), 3)


class GapCounter:
    """For one source: is its video stuttering? Counts frames that arrived more than `gap_s` after the one before (but under `restart_s`,
    which is a reconnect, not a stutter): `count` of them within `window_s` is stuttering."""

    def __init__(self, gap_s: float = 0.4, restart_s: float = 3.0, count: int = 3, window_s: float = 10.0):
        self.gap_s, self.restart_s, self.count, self.window_s = gap_s, restart_s, count, window_s
        self._last: Optional[float] = None
        self._gaps: "deque" = deque()

    def add(self, wall: float):
        if self._last is not None and self.gap_s < wall - self._last < self.restart_s:
            self._gaps.append(wall)
        self._last = wall

    def stuttering(self, now: float) -> bool:
        while self._gaps and now - self._gaps[0] > self.window_s:
            self._gaps.popleft()
        return len(self._gaps) >= self.count
