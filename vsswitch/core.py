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


class Splitter:
    """Feed arbitrary byte chunks of one source's TS; get whole video frames (keyed by PUSI on the video PID)."""

    def __init__(self):
        self.buf = bytearray()
        self.video_pid: Optional[int] = None
        self.pmt_pid: Optional[int] = None
        self.pending_psi: Dict[int, bytes] = {}
        self.cur: Optional[Frame] = None

    def feed(self, data: bytes) -> List[Frame]:
        self.buf += data
        out: List[Frame] = []
        while True:
            # resync: need 0x47 here and (if possible) at +188
            i = self.buf.find(b"\x47")
            if i < 0:
                self.buf.clear(); break
            if i:
                del self.buf[:i]
            if len(self.buf) < ts.PKT:
                break
            if len(self.buf) >= 2 * ts.PKT and self.buf[ts.PKT] != 0x47:
                del self.buf[:1]; continue
            p = bytes(self.buf[:ts.PKT]); del self.buf[:ts.PKT]
            f = self._packet(p)
            if f:
                out.append(f)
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

    def _emit(self, frame: Frame) -> List[bytes]:
        out: List[bytes] = []
        pkts = (frame.psi if frame.key else []) + frame.packets
        for p in pkts:
            pid = ts.parse(p).pid
            if ts.has_payload(p):
                self.out_cc[pid] = (self.out_cc.get(pid, -1) + 1) & 15
            out.append(ts.rewrite(p, self.delta, self.out_cc.get(pid, 0)))
        if frame.pts is not None:
            new_pts = ts.shift33(frame.pts, self.delta)
            if self.last_out_pts is not None:
                d = (new_pts - self.last_out_pts) & ts.MASK33
                if 0 < d < 90000:
                    self.dur = d
            self.last_out_pts = new_pts
        return out
