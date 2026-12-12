"""The copy watchdog (2026-12-12). A copy to the Mac once sat at "2.1 GB left, done in 1 minute" while nothing moved, because the Pi's name
for the Mac pointed at an address the Mac had left. Two small pieces keep that from happening quietly again:

- `Meter` watches the bytes the Mac says it has received (its own running total) and knows the recent rate and how long nothing has landed;
- `diagnose` turns what is known about the link into one plain sentence of WHY a copy is not moving.

No network or app code in here: the app feeds it and shows what it says."""
import collections
from typing import Deque, List, Optional, Tuple

STALL_S = 20.0           # nothing landed for this long while a copy is wanted = stalled
WINDOW_S = 30.0          # the speed (and the time left) come from this much recent history, never from an old average
MOVING_BPS = 20_000      # under this, bytes are not really arriving (20 KB/s)


class Meter:
    def __init__(self, now, window: float = WINDOW_S):
        self.now, self.window = now, window
        self._s: Deque[Tuple[float, int]] = collections.deque()
        self._grew_at: Optional[float] = None
        self._last: Optional[int] = None

    def feed(self, total: Optional[int]) -> None:
        """The Mac's running total of received bytes. A total that goes down means the Mac restarted: start counting again."""
        if total is None:
            return
        t = self.now()
        if self._last is not None and total < self._last:
            self._s.clear(); self._grew_at = t
        if self._last is None or total > self._last:
            self._grew_at = t
        self._last = total
        self._s.append((t, total))
        while self._s and t - self._s[0][0] > self.window:
            self._s.popleft()

    def reset(self) -> None:
        """A copy is starting (or nothing is wanted): the quiet time counts from now, not from the last copy."""
        self._s.clear(); self._grew_at = self.now(); self._last = None

    def rate(self) -> Optional[float]:
        """Bytes per second over the recent window; None until there is at least a few seconds of history."""
        if len(self._s) < 2:
            return None
        (t0, b0), (t1, b1) = self._s[0], self._s[-1]
        if t1 - t0 < 3.0:
            return None
        return max(0.0, (b1 - b0) / (t1 - t0))

    def idle_s(self) -> float:
        """How long since the total last grew (0 before anything has been seen)."""
        return 0.0 if self._grew_at is None else max(0.0, self.now() - self._grew_at)

    def stalled(self, wanted: bool, after: float = STALL_S) -> bool:
        return bool(wanted) and self.idle_s() >= after


def eta_s(left_bytes: int, rate: Optional[float], stalled: bool) -> Optional[float]:
    """Seconds left from the MEASURED recent rate. None (say "stalled" or nothing) when stalled or the rate is not known: never a guess."""
    if stalled or left_bytes <= 0 or rate is None or rate < MOVING_BPS:
        return None
    return left_bytes / rate


def diagnose(*, reachable: bool, ready: bool, free_gb: Optional[float], floor_gb: Optional[float], host: str, resolves_to: str,
             known_ips: List[str], retry_in_s: Optional[float], failed_why: str, rtt_s: Optional[float], busy_other: bool,
             rate: Optional[float]) -> Tuple[str, str]:
    """(code, one plain sentence) for a copy that is not moving. The order is the order of likelihood and of what you can DO about it."""
    if not reachable:
        if resolves_to and known_ips and resolves_to not in known_ips:
            return "stale_name", (f"The name {host} points to {resolves_to}, an address the Mac no longer has. "
                                  f"Trying the Mac's other addresses ({', '.join(known_ips[:3])}).")
        if known_ips:
            return "unreachable", (f"The Mac is not answering at {host}. It may be asleep or on another network; "
                                   f"trying its other addresses ({', '.join(known_ips[:3])}).")
        return "unreachable", f"The Mac is not answering at {host}. It may be asleep, off, or on another network."
    if not ready:
        return "drive_away", "The Mac's drive is not there: plug it in (nothing can be copied until it is)."
    if free_gb is not None and floor_gb is not None and free_gb <= floor_gb:
        return "drive_full", f"The Mac's drive is full ({free_gb:g} GB free): free some space and it carries on."
    if retry_in_s is not None and retry_in_s > 0:
        why = f" ({failed_why})" if failed_why else ""
        return "retry_wait", f"A file failed{why}; trying again in {int(round(retry_in_s))} s."
    if busy_other:
        return "busy", "The Mac is busy taking another phone's file: this one goes next."
    if rtt_s is not None and rtt_s > 0.8:
        return "slow_link", f"The Wi-Fi to the Mac is very slow (each answer takes {rtt_s:.1f} s) so almost nothing gets through."
    if failed_why:
        return "failed", f"The last try failed: {failed_why}."
    if rate is not None and rate < MOVING_BPS:
        return "no_data", "Connected, but nothing has arrived for a while."
    return "no_data", "Connected, but nothing is arriving yet."
