"""Video switcher core: split source TS streams into frames, cut between live sources at keyframes, and
rewrite timestamps so the output is one continuous stream. No re-encoding. Stdlib only."""
import random
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import ts


@dataclass
class Frame:
    packets: List[bytes]
    key: bool
    pts: Optional[int]
    psi: List[bytes] = field(default_factory=list)   # PAT/PMT seen just before this frame


class FrameWatch:
    """Counts the frames that never arrived from one camera, from the gaps between frame timestamps (2026-12-01). On a Pi with no CPU to
    spare the camera's buffers overflow BEFORE the recorder sees any bytes, so its own drop counter stays at 0 while the file is full of
    holes. The normal frame interval is learned (median of the recent ones); a gap of more than 1.5 intervals is that many lost frames.
    A silence over MAX_GAP_S, or a timestamp that goes backwards, is a restart, not lost frames."""
    WRAP = 1 << 33
    MAX_GAP_S = 10.0
    WARM = 10                      # intervals seen before anything is counted
    KEEP = 31

    def __init__(self):
        self.last: Optional[int] = None
        self.hist: List[int] = []
        self.lost = 0
        self.worst_gap_s = 0.0
        self.last_gap_s = 0.0

    def interval(self) -> Optional[float]:
        if len(self.hist) < self.WARM:
            return None
        return float(sorted(self.hist)[len(self.hist) // 2])

    def feed(self, pts: Optional[int]) -> int:
        """One frame's timestamp (90 kHz). Returns how many frames were missing just before it."""
        if pts is None:
            return 0
        last, self.last = self.last, pts
        if last is None:
            return 0
        d = (pts - last) % self.WRAP
        if d > self.WRAP // 2 or d > self.MAX_GAP_S * 90000 or d == 0:
            return 0                                           # backwards, a restart, or a duplicate
        iv = self.interval()
        if iv is None or d <= 1.5 * iv:
            if d < 90000:
                self.hist.append(d); del self.hist[:-self.KEEP]
            return 0
        n = max(1, int(round(d / iv)) - 1)
        self.lost += n
        self.last_gap_s = d / 90000.0
        self.worst_gap_s = max(self.worst_gap_s, self.last_gap_s)
        return n


class Splitter:
    """Feed arbitrary byte chunks of one source's TS; get whole video frames (keyed by PUSI on the video PID)."""

    def __init__(self):
        self.buf = bytearray()
        self.video_pid: Optional[int] = None
        self.pmt_pid: Optional[int] = None
        self.pending_psi: Dict[int, bytes] = {}
        self.cur: Optional[Frame] = None

    def feed(self, data: bytes) -> List[Frame]:
        """Every byte of every camera passes here (pure Python: about one core on the Pi during a show), so the common packet, a continuation
        of the video frame being built, is handled right here; everything else still goes through _packet() as before (2026-12-01)."""
        buf = self.buf
        buf += data
        out: List[Frame] = []
        PKT = ts.PKT
        pos, n = 0, len(buf)
        vpid, pmt = self.video_pid, self.pmt_pid
        while True:
            # resync: need 0x47 here and (if possible) at +188
            if pos >= n:
                break
            if buf[pos] != 0x47:
                i = buf.find(b"\x47", pos)
                if i < 0:
                    buf.clear(); pos = n = 0; break
                pos = i
            if n - pos < PKT:
                break
            if n - pos >= 2 * PKT and buf[pos + PKT] != 0x47:
                pos += 1; continue
            p = bytes(buf[pos:pos + PKT]); pos += PKT
            if vpid is not None:
                pid = ((p[1] & 0x1F) << 8) | p[2]
                if pid == vpid:
                    if not p[1] & 0x40 and self.cur is not None:      # no payload-unit-start: more of the current frame
                        self.cur.packets.append(p); continue
                elif pid != 0 and pid != pmt:                          # sound, data: nothing to do with the picture
                    continue
            f = self._packet(p)
            if f:
                out.append(f)
            vpid, pmt = self.video_pid, self.pmt_pid
        if pos:
            del buf[:pos]
        return out

    def flush(self) -> List[Frame]:
        f, self.cur = self.cur, None
        return [f] if f else []

    def _packet(self, p: bytes) -> Optional[Frame]:
        info = ts.parse(p)
        if info.pid == ts.PID_PAT:
            self.pending_psi[0] = p
            if self.pmt_pid is None and ts.has_payload(p):
                o = info.payload_off + 1 + p[info.payload_off]   # skip pointer_field
                sec = p[o:]
                if len(sec) >= 12 and sec[0] == 0:
                    self.pmt_pid = ((sec[10] & 0x1F) << 8) | sec[11]
            return None
        if self.pmt_pid is not None and info.pid == self.pmt_pid:
            self.pending_psi[self.pmt_pid] = p
            return None
        if self.video_pid is None and info.pusi and ts.has_payload(p) and p[info.payload_off:info.payload_off + 3] == b"\x00\x00\x01" \
                and 0xE0 <= p[info.payload_off + 3] <= 0xEF:
            self.video_pid = info.pid
        if info.pid != self.video_pid:
            return None
        if info.pusi:
            done = self.cur
            self.cur = Frame([p], ts.is_keyframe_start(info, p), info.pts, list(self.pending_psi.values()))
            self.pending_psi = {}
            return done
        if self.cur is not None:
            self.cur.packets.append(p)
            if info.pcr is not None and self.cur.pts is None:
                pass
        return None


LEAD_TARGET_S, LEAD_GAIN, MAX_STRETCH = 0.05, 0.1, 0.05    # stretch = clamp((lead - target) * gain, 0, max)
HARD_LEAD_S, CATCHUP_EVERY_S = 1.5, 10.0


class Switcher:
    """Pick one live source at a time and switch to a random other live one every `hold` seconds, only on a keyframe."""

    def __init__(self, hold: float = 6.0, now: Callable[[], float] = time.monotonic,
                 rng: Optional[random.Random] = None, dead_after: float = 2.0, stall_after: float = 0.5):
        self.hold, self.now, self.rng, self.dead_after = hold, now, rng or random.Random(), dead_after
        self.stall_after = min(stall_after, dead_after)   # the ON-AIR source is given up on sooner: a frozen picture is worse than a cut
        self.last_seen: Dict[str, float] = {}
        self.last_src_pts: Dict[str, int] = {}
        self.current: Optional[str] = None
        self.pending: Optional[str] = None
        self.next_switch_at = 0.0
        self.delta = 0
        self.need_rebase = True
        self.last_out_pts: Optional[int] = None
        self.dur = 3000
        self.out_cc: Dict[int, int] = {}
        self.mode = "auto"                      # auto | manual | hold
        self.manual: Optional[str] = None       # angle chosen on the iPad
        self.override: Optional[str] = None     # wins over everything while it is live (silence logo)
        self.fallback: Optional[str] = None     # shown when no phone is live
        self.kinds: Dict[str, str] = {}         # name -> phone | clip (default phone); clips never join auto rotation
        # Rate lock (2026-11-30). The sound-paced mux eats picture at real time, so a source whose picture clock runs fast (the USB
        # camera's did, +1.2%) piled up in front of it and the picture lagged the music by 12 ms more every second. The engine tells us
        # how much picture waits there (lead_s); above LEAD_TARGET_S we stretch the timestamps we hand on, by up to MAX_STRETCH (5%: the
        # picture plays up to 31.5 fps for a while, unseen), so
        # the picture clock cannot outrun real time. Never a speed-up. If even that is not enough (lead_s above HARD_LEAD_S) the
        # current source's frames are dropped up to its next keyframe, once per CATCHUP_EVERY_S: the queue then drains by the time skipped.
        self.lead_s: Optional[float] = None
        self.stretch = 0.0
        self.catchups = 0
        self.on_catchup: Callable[[float], None] = lambda lead: None
        self._acc = 0.0                         # ticks taken off the output clock since the last rebase
        self._max_src_pts: Optional[int] = None
        self._catchup_at = -1e9

    # --- control ----------------------------------------------------------------------------
    def set_mode(self, mode: str):
        assert mode in ("auto", "manual", "hold")
        self.mode = mode
        if mode == "auto":
            self._hold_from_now()

    def pick(self, name: Optional[str]):
        self.manual = name

    def set_override(self, name: Optional[str]):
        self.override = name

    def set_fallback(self, name: Optional[str]):
        self.fallback = name

    def set_kind(self, name: str, kind: str):
        self.kinds[name] = kind

    def _phones(self, live: List[str]) -> List[str]:
        return [s for s in live if self.kinds.get(s, "phone") == "phone"]

    def _forced(self, live: List[str]) -> Optional[str]:
        """The source the control state insists on right now, or None to let auto rotation decide."""
        if self.override in live:
            return self.override
        if self.mode == "manual" and self.manual in live:
            return self.manual
        if self.mode == "hold" and self.current in live:
            return self.current
        if self.fallback in live and not self._phones(live):
            return self.fallback
        return None

    # --- state ------------------------------------------------------------------------------
    def live(self) -> List[str]:
        t = self.now()
        return [s for s, seen in self.last_seen.items()
                if t - seen <= (self.stall_after if s == self.current else self.dead_after)]

    def status(self) -> dict:
        return {"current": self.current, "pending": self.pending, "live": self.live(), "mode": self.mode,
                "manual": self.manual, "override": self.override, "kinds": dict(self.kinds)}

    def _choose_pending(self):
        others = [s for s in self._phones(self.live()) if s != self.current]
        self.pending = self.rng.choice(sorted(others)) if others else None

    def _hold_from_now(self):
        self.pending = None
        self.next_switch_at = self.now() + self.hold

    # --- main entry -------------------------------------------------------------------------
    def on_frame(self, src: str, frame: Frame) -> List[bytes]:
        t = self.now()
        self.last_seen[src] = t
        live = self.live()
        forced = self._forced(live)
        if self.current is None and frame.key and (forced == src or (forced is None and self.kinds.get(src, "phone") == "phone")):
            self.current = src; self.need_rebase = True; self._hold_from_now()
        if self.current is not None:
            if forced is not None:
                self.pending = forced if forced != self.current else None
            elif self.mode != "auto" and self.current in live:
                self.pending = None                  # manual/hold: stay unless the source dies
            elif self.current not in live:
                self._choose_pending()               # current is gone: go to another live one at its next keyframe
            elif self.pending is not None and self.pending not in live:
                self._choose_pending()
            elif self.pending is None and t >= self.next_switch_at:
                self._choose_pending()
                if self.pending is None:
                    self._hold_from_now()            # nobody else is live: keep this one, ask again later
        # a keyframe from the wanted source switches to it
        if src == self.pending and frame.key:
            self.current = src
            self.need_rebase = True
            self._hold_from_now()
        if src != self.current:
            return []
        # timestamp jump inside the current source (reconnect): re-base on the next keyframe
        prev = self.last_src_pts.get(src)
        if frame.pts is not None:
            if prev is not None and abs(frame.pts - prev) > 2 * 90000:
                self.need_rebase = True
            self.last_src_pts[src] = frame.pts
        if self.lead_s is not None and self.lead_s > HARD_LEAD_S and not self.need_rebase and not frame.key \
                and t - self._catchup_at >= CATCHUP_EVERY_S:
            self._catchup_at = t; self.catchups += 1; self.need_rebase = True     # drop up to the next keyframe, then carry on from there
            try:
                self.on_catchup(self.lead_s)
            except Exception:
                pass
        if self.need_rebase:
            if not frame.key:
                return []
            self._rebase(frame)
        return self._emit(frame)

    def _rebase(self, frame: Frame):
        if self.last_out_pts is None or frame.pts is None:
            self.delta = 0
        else:
            self.delta = (self.last_out_pts + self.dur - frame.pts)
        self.need_rebase = False
        self._acc = 0.0
        self._max_src_pts = frame.pts

    def _delta_for(self, frame: Frame) -> int:
        """This frame's shift: the rebase's, less the stretch taken so far. The source's own progress (its furthest picture time, so
        B-frame reordering cannot run it backwards) is what the stretch is a fraction of."""
        if frame.pts is not None and self._max_src_pts is not None:
            step = (frame.pts - self._max_src_pts) & ts.MASK33
            if 0 < step < 90000:
                self._max_src_pts = frame.pts
                lead = self.lead_s
                self.stretch = 0.0 if lead is None else min(MAX_STRETCH, max(0.0, (lead - LEAD_TARGET_S) * LEAD_GAIN))
                self._acc += step * self.stretch
            elif step >= 90000 and step < (1 << 32):
                self._max_src_pts = frame.pts          # a jump forward inside a source: carry on from there, no stretch for the gap
        return self.delta - int(self._acc)

    def _emit(self, frame: Frame) -> List[bytes]:
        out: List[bytes] = []
        delta = self._delta_for(frame)
        pkts = (frame.psi if frame.key else []) + frame.packets
        for p in pkts:
            pid = ts.parse(p).pid
            if ts.has_payload(p):
                self.out_cc[pid] = (self.out_cc.get(pid, -1) + 1) & 15
            out.append(ts.rewrite(p, delta, self.out_cc.get(pid, 0)))
        if frame.pts is not None:
            new_pts = ts.shift33(frame.pts, delta)
            if self.last_out_pts is not None:
                d = (new_pts - self.last_out_pts) & ts.MASK33
                if 0 < d < 90000:
                    self.dur = d
            self.last_out_pts = new_pts
        return out
