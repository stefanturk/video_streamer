"""The Director: the one place that decides what should be on air and which phones must stream to get it there.

Pure logic (no I/O, injected clock), driven by App a few times a second. The vsswitch Switcher only executes: it cuts to the
Director's target at that source's next keyframe and shows the band logo on silence / when nothing is live.

Rules (agreed 2026-11-16):
- auto:   cycle the available angles every `interval` s; the next one is told to stream `prewarm` s early so the cut is on time.
          A tap puts that angle on air for one interval, then cycling resumes from it.
- manual: a tap stays on air until the next tap.
- smart:  follow the SmartPicker (needs multitrack mixer levels); a tap holds for one interval; no choice -> behave like auto.
- hold:   finger down = that angle now, finger up = back to what was on before (that one stays warm meanwhile).
- feature: a phone's "Feature me" button holds its angle like a finger that stays down, in every mode,
          until the phone lets go, the iPad taps another camera, or the phone disappears. Never over the backdrop (2026-11-22):
          while it shows (the quiet, or the logo tapped) Feature me is refused (take_refused) and a feature on air ends.
          Several holders (fingers and features) alternate every interval / 4; all of them stay warm.
- logo:   with Auto-backdrop on (any mode), silence shows the backdrop. A tap always wins: that angle goes on air for one
          interval, then the backdrop comes back if it is still quiet. Manual returns to its camera when the music is back.
          Tapping "logo" puts it on until a camera is tapped; a hold shows its angle and let-go returns to the logo.
          While the logo is on the rotation freezes and one phone stays warm; when it goes, a fresh interval starts.
- zoom:   a hold on the program view zooms the on-air phone's stream (a crop, the 4K file stays wide). While zoomed, and
          until the zoom-out has eased back, nothing changes: no cut, no logo, no rotation. A tap or a Feature me ends it.
- screen shares (2026-11-22): a computer's screen, never picked by the rotation (kept out like every guest). Its role:
          "backdrop" = shown instead of the backdrop in the quiet (gone again when the band plays, back to the camera that was up);
          "playing"  = what auto/smart stay on while the band plays (a tapped camera gets one interval, then the share is back).
          A tap on a share holds it (any mode) until another camera or the logo is tapped, through the quiet too.
- make-before-break: the outgoing phone keeps streaming until the new one's picture lands, plus `overlap` s.
- an angle that has not landed `start_timeout` s after being asked is rolled back and skipped for `retry_after` s.
"""
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set

MODES = ("auto", "manual", "smart")
LOGO = "logo"          # tap("logo") = put the band logo on air
SCREEN_ROLES = ("backdrop", "playing")


@dataclass
class Decision:
    target: Optional[str]
    next: Optional[str] = None
    streaming: Set[str] = field(default_factory=set)
    held: Optional[str] = None
    logo: bool = False
    landed: bool = False
    failed: Set[str] = field(default_factory=set)


class Director:
    def __init__(self, interval: float = 6.0, prewarm: float = 2.0, start_timeout: float = 3.0, overlap: float = 1.0,
                 retry_after: float = 30.0, now: Callable[[], float] = time.monotonic):
        self.interval, self.prewarm, self.start_timeout, self.overlap, self.retry_after = interval, prewarm, start_timeout, overlap, retry_after
        self.now = now
        self.mode = "auto"
        self.target: Optional[str] = None
        self.landed = False
        self.requested_at = 0.0
        self.target_since = 0.0
        self.leaving: Optional[str] = None          # the outgoing angle, kept streaming until the cut lands + overlap
        self.leaving_until: Optional[float] = None
        self.held: Optional[str] = None              # the holder on air now
        self.holders: List[tuple] = []                # (kind, angle) in arrival order; kind = "finger" | "feature"
        self.before_hold: Optional[str] = None
        self.landed_at = 0.0
        self.wish: Optional[str] = None             # manual: the last tap, applied once that angle can stream
        self.tapped_until = 0.0                     # smart: a tap wins until then
        self.failed: Dict[str, float] = {}
        self._tap: Optional[str] = None
        self._holds: List[str] = []
        self._releases: List[tuple] = []             # (angle or None = every finger, keep)
        self._features: List[tuple] = []             # (angle, on)
        self._refused: List[str] = []                # Feature me presses turned down because the backdrop was showing
        self._was_silent = False
        self._following = False                     # smart is following the picker (no timed cut coming)
        self._lost_since: Optional[float] = None    # when the landed on-air angle stopped being what the switcher shows
        self._last: Decision = Decision(None)
        self.kept_out: Set[str] = set()             # "Keep out of the Stream": never picked by auto/smart, a tap still works
        self.logo_pinned = False                    # the operator tapped the logo
        self.auto_backdrop = True                   # the Auto-backdrop switch
        self.logo_off_until = 0.0                   # a camera tap keeps the auto logo away until then
        self._silent = False
        self.zoomed: Optional[str] = None           # the phone zoomed in from the program view
        self.frozen_until = 0.0                     # the scene holds still until then (inf while zoomed)
        self._unzoom: Optional[str] = None          # a tap or a feature ended a zoom: that phone must drop its crop
        self.screens: Dict[str, str] = {}           # screen shares on now: angle -> "backdrop" | "playing"
        self.screen_pin: Optional[str] = None       # the share tapped on: it stays until another camera or the logo is tapped
        self._pre_screen: Optional[str] = None      # the camera that was up when the quiet's share came on: back to it after

    # --- inputs from the iPad ---------------------------------------------------------------
    def set_mode(self, mode: str):
        if mode not in MODES:
            raise ValueError("bad mode")
        self.mode = mode
        self.wish = None
        self.tapped_until = 0.0
        self.target_since = self.now()

    def set_interval(self, seconds: float):
        seconds = float(seconds)
        if not 1.0 <= seconds <= 600.0:
            raise ValueError("interval must be 1-600 s")
        self.interval = seconds

    @property
    def auto_logo(self) -> bool:
        """Silence shows the backdrop by itself when the Auto-backdrop switch is on, in every mode (2026-11-19: it was auto and
        smart only). When the music is back: auto/smart pick as usual, manual returns to the camera that was up."""
        return self.auto_backdrop

    def set_auto_backdrop(self, on: bool):
        self.auto_backdrop = bool(on)

    def set_kept_out(self, angles):
        new = set(angles) - self.kept_out
        self.kept_out = set(angles)
        if self.wish in new:                       # an earlier tap on it no longer holds it on air
            self.wish = None
        if self.target in new:
            self.tapped_until = 0.0

    def set_screens(self, roles: Dict[str, str]):
        """The screen shares that may show now and their role ("backdrop" or "playing"); a share that stopped (or was blocked) is left out."""
        self.screens = {a: r for a, r in dict(roles).items() if r in SCREEN_ROLES}
        if self.screen_pin not in self.screens:
            self.screen_pin = None

    def _screen(self, role: str, avail: List[str]) -> Optional[str]:
        return next((a for a in avail if self.screens.get(a) == role), None)

    def tap(self, angle: str):
        self._tap = angle

    def unpin_logo(self):
        """Off Air is over: a backdrop tapped earlier no longer holds, so a camera comes up in every mode (manual included). And for one
        interval the quiet may not bring the logo back (as after a tap on a camera): a test show in a silent room used to stay on the logo
        with nothing to say why (2026-12-12). After that, silence shows the backdrop as ever."""
        self.logo_pinned = False
        self.logo_off_until = self.now() + self.interval

    def hold(self, angle: str):
        self._holds.append(angle)

    def release(self, angle: Optional[str] = None, keep: bool = False):
        """Finger up (angle None = every finger). keep=True: it was a quick tap, so stay on it as if it had been tapped."""
        self._releases.append((angle, bool(keep)))

    def feature(self, angle: str, on: bool):
        """A phone's Feature me button went on or off."""
        self._features.append((angle, bool(on)))

    def take_refused(self) -> List[str]:
        """The angles whose Feature me was turned down (the backdrop was showing) since the last call."""
        out, self._refused = self._refused, []
        return out

    def backdrop_rule(self) -> bool:
        """Is the backdrop on by rule right now (the quiet with Auto backdrop, or the logo tapped), so Feature me is refused? Not the
        same as "the logo is up": with nothing else to show the logo is up too, and then Feature me must still work."""
        return self._logo_on(self.now(), any(k == "finger" for k, _ in self.holders))

    def featured(self) -> List[str]:
        return [a for k, a in self.holders if k == "feature"]

    def _holder_angles(self) -> List[str]:
        out: List[str] = []
        for _, a in self.holders:
            if a not in out:
                out.append(a)
        return out

    def zoom_on(self) -> Optional[str]:
        """Freeze the scene on the angle on air now. Returns it, or None if no camera is on air (nothing to zoom)."""
        d = self._last
        if self.target is None or not self.landed or d.logo or d.target != self.target:
            return None
        self.zoomed, self.frozen_until = self.target, float("inf")
        return self.target

    def take_unzoom(self) -> Optional[str]:
        z, self._unzoom = self._unzoom, None
        return z

    def zoom_off(self, ramp_s: float = 4.0, stay_s: float = 0.0) -> Optional[str]:
        """Zoomed out: the scene stays frozen while the phone eases back out, plus stay_s more (a person was just driving the
        picture, so auto/smart wait a little longer). Returns the zoomed angle."""
        z = self.zoomed
        if z is not None and self.frozen_until == float("inf"):
            self.frozen_until = self.now() + max(0.0, float(ramp_s)) + max(0.0, float(stay_s))
        return z

    # --- the decision -----------------------------------------------------------------------
    def _go(self, angle: Optional[str], current: Optional[str]):
        if angle == self.target:
            return
        self.leaving = current if current not in (None, angle) else None
        self.leaving_until = None
        self.target, self.requested_at = angle, self.now()
        self.landed = False
        self._check_landed(current)

    def _check_landed(self, current: Optional[str]):
        if self.target is not None and not self.landed and current == self.target:
            self.landed = True
            self.landed_at = self.now()
            self.target_since = self.requested_at       # the turn counts from the ask, so start time does not stretch the cycle
            if self.leaving:
                self.leaving_until = self.now() + self.overlap

    def _fail(self, bad: str, available: List[str], avail: List[str], current: Optional[str], back_to_current: bool) -> List[str]:
        """Mark `bad` failed (skipped for retry_after s) and go somewhere sensible. Returns the new usable list."""
        t = self.now()
        self.failed[bad] = t
        self._lost_since = None
        avail = [a for a in avail if a != bad]
        if self.wish == bad:
            self.wish = None
        if self.held == bad:
            self.holders = [h for h in self.holders if h[1] != bad]
            self.held = None
            rest = self._holder_angles()
            back = rest[0] if rest else self.before_hold
        elif back_to_current:
            back = current
        else:                                   # move on to the one after it in the rotation
            order = [a for a in available if a not in self.failed or a == bad]
            back = self._after(bad, order) if bad in order else None
        if back not in avail:
            back = current if current in avail else self._after(None, avail)
        self.target = None                      # so _go treats it as a change even when going back to `current`
        self._go(back, current)
        return avail

    def _after(self, angle: Optional[str], avail: List[str]) -> Optional[str]:
        """The next angle in rotation order after `angle`, skipping kept-out ones (None if there is none)."""
        if not avail:
            return None
        i = avail.index(angle) if angle in avail else -1
        for k in range(1, len(avail) + 1):
            a = avail[(i + k) % len(avail)]
            if a not in self.kept_out:
                return a
        return None

    def update(self, available: List[str], current: Optional[str], silent: bool = False,
               smart_choice: Optional[str] = None) -> Decision:
        """available: angles that can stream right now, in rotation order. current: what the switcher shows."""
        t = self.now()
        if self.zoomed is not None:
            if self._tap is not None or self._holds or any(on for _, on in self._features):
                self._unzoom, self.zoomed, self.frozen_until = self.zoomed, None, 0.0    # a person asked for another shot
            elif t < self.frozen_until:
                self._check_landed(current)
                d = self._last
                self._last = Decision(self.target, None, set(d.streaming), d.held, d.logo, self.landed, set(d.failed))
                return self._last
            else:                                            # the zoom-out has finished: a fresh turn from here
                self.zoomed, self.frozen_until = None, 0.0
                self.target_since = self.landed_at = t
        self.failed = {a: ft for a, ft in self.failed.items() if t - ft < self.retry_after}
        for a in [self._tap] + self._holds + [a for a, on in self._features if on]:   # a person asking always gets a fresh try
            if a is not None:
                self.failed.pop(a, None)
        avail = [a for a in available if a not in self.failed]
        self._check_landed(current)
        # the angle just kept out (a camera fell over) leaves the air at once, in every mode, unless a finger holds it
        if self.screen_pin not in avail:
            self.screen_pin = None
        if self.target in self.kept_out and self.target not in self.screens and self.held is None and self.target not in self._holds \
                and self._tap != self.target and t >= self.tapped_until and self.wish != self.target:
            self._go(self._after(self.target, avail), current)

        # logo inputs first: they decide whether anything else may show
        self._silent = bool(silent)
        if self._tap == LOGO:
            self._tap, self.logo_pinned, self.screen_pin = None, True, None
            self.holders = [h for h in self.holders if h[0] != "feature"]     # the director has priority: no guest or phone stays over the logo
            if self.held is not None and self.held not in self._holder_angles():
                self.held = None                                              # (a finger still on that camera keeps it)
        elif self._tap is not None and self._tap in avail:     # a tap on a phone that is not there changes nothing
            self.logo_pinned = False
            self.logo_off_until = t + self.interval
        if any(k for _, k in self._releases) and self.held is not None:
            self.logo_pinned = False
            self.logo_off_until = t + self.interval
        self._holds = [h for h in self._holds if h != LOGO]
        fingers = bool(self._holds) or any(k == "finger" for k, _ in self.holders)
        logo = self._logo_on(t, fingers)
        if logo:                                    # the backdrop shows: no Feature me (only the iPad's fingers beat it)
            for a, on in self._features:
                if on and a not in self._refused:
                    self._refused.append(a)
            self._features = [(a, on) for a, on in self._features if not on]
            self.holders = [h for h in self.holders if h[0] != "feature"]
            if self.held is not None and self.held not in self._holder_angles():
                self.held = None
        alt = None if self.logo_pinned else self._screen("backdrop", avail)   # the quiet's share instead of the backdrop (a tapped logo is the logo)
        silent = logo and alt is None               # below, "silent" means: the logo is what the TVs show

        # under the logo a requested angle cannot show up, so its start clock waits for the music to come back
        if silent and self.target is not None and not self.landed:
            self.requested_at = t
        # a requested angle that never showed up: roll back
        if self.target is not None and not self.landed and t - self.requested_at > self.start_timeout:
            avail = self._fail(self.target, available, avail, current, back_to_current=(self.mode == "manual"))
        # the on-air phone stopped sending (app closed, Wi-Fi gone) while it still counts as reachable: move on
        if self.target is not None and self.landed and current != self.target and not silent:
            if self._lost_since is None:
                self._lost_since = t
            elif t - self._lost_since > self.start_timeout:
                avail = self._fail(self.target, available, avail, current, back_to_current=False)
        else:
            self._lost_since = None

        # iPad and phone inputs
        was = self._holder_angles()
        was_feature = bool(self.holders) and all(k == "feature" for k, _ in self.holders)   # only Feature me leaves; a finger stays
        before_shown = current if (not self.landed and current in avail) else self.target   # what the TVs show now
        keep_tap = None                              # a quick tap on the last finger: stay on it as a tap
        for angle, keep in self._releases:
            gone = [a for k, a in self.holders if k == "finger" and (angle is None or a == angle)]
            self.holders = [h for h in self.holders if not (h[0] == "finger" and (angle is None or h[1] == angle))]
            if keep and gone:
                keep_tap = angle if angle is not None else (self.held if self.held in gone else gone[-1])
        self._releases = []
        new: Optional[str] = None
        for angle, on in self._features:
            self.holders = [h for h in self.holders if h != ("feature", angle)]
            if on and angle in avail:
                self.holders.append(("feature", angle)); new = angle
        self._features = []
        for h in self._holds:
            if h in avail:
                self.holders = [x for x in self.holders if x != ("finger", h)]
                self.holders.append(("finger", h)); new = h
        self._holds = []
        tapped = None
        if self._tap is not None:
            x, self._tap = self._tap, None
            if x in avail or self.mode == "manual":
                if x != LOGO:                        # a tap on another camera ends every feature but its own
                    self.holders = [h for h in self.holders if h[0] != "feature" or h[1] == x]
                if x in avail and x in self._holder_angles():
                    new = x
                tapped = x
        self.holders = [h for h in self.holders if h[1] in avail]    # a holder whose phone died lets go
        rest = self._holder_angles()
        if rest:
            if not was:
                self.before_hold = before_shown
            if new in rest:
                pick = new
            elif self.held not in rest:
                pick = self._next_holder(self.held, was, rest)
            elif len(rest) > 1 and self.landed and self.target == self.held and t >= self.landed_at + self.interval / 4.0:
                pick = self._next_holder(self.held, rest, rest)     # several holders take turns
            else:
                pick = self.held
            self.held = pick
            self._go(pick, current)
        else:
            if was:
                self.held = None
                if keep_tap is not None:
                    self.screen_pin = keep_tap if keep_tap in self.screens and keep_tap in avail else None
                    if self.mode == "manual":
                        self.wish = keep_tap
                    else:
                        if keep_tap in avail:
                            self._go(keep_tap, current)
                        self.tapped_until = t + self.interval
                        if self.landed:
                            self.target_since = t
                elif tapped is None and self.before_hold in avail:
                    back = self.before_hold
                    if was_feature and back == self.target:    # it was on air before the press too: letting go still leaves it (2026-11-30)
                        back = self._after(back, avail) or back
                    self._go(back, current)
                    if self.landed:
                        self.target_since = t
            if tapped is not None:
                self.screen_pin = tapped if tapped in self.screens and tapped in avail else None
                if self.mode == "manual":
                    self.wish = tapped
                elif tapped in avail:
                    self._go(tapped, current)
                    self.tapped_until = t + self.interval
        silent = self._logo_on(t, self.held is not None)

        # the rules
        nxt = None
        self._following = False
        playing = self._screen("playing", avail) if self.mode != "manual" else None
        shown_alt = False
        if self.held is None:
            if silent:
                self._was_silent = True
                if alt is not None and alt in avail:           # the quiet's share instead of the backdrop (unless it just failed)
                    shown_alt = True
                    if self.target not in self.screens:
                        self._pre_screen = self.target
                    self._go(alt, current)
            else:
                if self._was_silent:
                    self._was_silent = False
                    self.target_since = t
                if self.screen_pin is not None:                # a tapped share holds
                    if self.target != self.screen_pin:
                        self._go(self.screen_pin, current)
                elif self.target in self.screens and self.target != playing and self.wish != self.target:
                    back = playing or (self._pre_screen if self._pre_screen in avail and self._pre_screen not in self.kept_out else None)
                    self._pre_screen = None                    # the quiet is over: its share goes, the camera that was up comes back
                    self._go(back or self._after(self.target, avail), current)
                elif playing is not None:                      # auto/smart stay on the share while the band plays
                    if self.target not in avail or t >= self.tapped_until:
                        if self.target != playing:
                            self._go(playing, current)
                    elif self.landed and t >= self.tapped_until - self.prewarm:
                        nxt = playing
                elif self.target not in avail:                   # nothing yet, or the on-air phone died
                    first = smart_choice if (self.mode == "smart" and smart_choice in avail and smart_choice not in self.kept_out) else self._after(self.target, avail)
                    self._go(first, current)
                elif self.mode == "manual":
                    if self.wish in avail and self.wish != self.target:
                        self._go(self.wish, current)
                elif self.mode == "smart" and t < self.tapped_until:
                    pass
                elif self.mode == "smart" and smart_choice is not None and smart_choice not in self.kept_out:
                    self._following = True
                    if smart_choice in avail and smart_choice != self.target:
                        self._go(smart_choice, current)
                else:                                          # auto (or smart with nothing to follow)
                    if self.landed and t >= self.target_since + self.interval:
                        self._go(self._after(self.target, avail), current)
                    elif self.landed and t >= self.target_since + self.interval - self.prewarm:
                        n = self._after(self.target, avail)
                        nxt = n if n != self.target else None
        self._check_landed(current)
        if shown_alt:
            silent = False                             # the share is what the TVs show, not the backdrop
        if self.target is None and self.held is None:
            silent = True                              # nothing to show (all kept out, or none live): the logo
            self.leaving, self.leaving_until = None, None   # the logo is always ready, so the old phone may stop

        streaming: Set[str] = set()
        for a in [self.target, nxt, self.before_hold if self.held else None] + (self._holder_angles() if self.held else []):
            if a:
                streaming.add(a)
        if self.leaving and (not self.landed or (self.leaving_until is not None and t < self.leaving_until)):
            streaming.add(self.leaving)
        elif self.landed and self.leaving_until is not None and t >= self.leaving_until:
            self.leaving, self.leaving_until = None, None
        streaming &= set(available) - set(self.failed)
        self._last = Decision(self.target, nxt, streaming, self.held, silent, self.landed, set(self.failed))
        return self._last

    @staticmethod
    def _next_holder(cur: Optional[str], order: List[str], rest: List[str]) -> str:
        """The holder after `cur` in `order` that is still holding (the first one if none follows)."""
        if cur in order:
            i = order.index(cur)
            for a in order[i + 1:] + order[:i]:
                if a in rest:
                    return a
        return rest[0]

    def _logo_on(self, t: float, holding: bool) -> bool:
        if holding or self.screen_pin is not None:
            return False
        return self.logo_pinned or (self.auto_logo and self._silent and t >= self.logo_off_until)

    def status(self) -> dict:
        t = self.now()
        due = None
        if self.mode != "manual" and self.landed and self.held is None and not self._was_silent and not self._following \
                and self.zoomed is None and self.target not in self.screens:
            due = max(0.0, self.target_since + self.interval - t)
        d = self._last
        back = None
        if self.auto_logo and self._silent and not self.logo_pinned and t < self.logo_off_until:
            back = self.logo_off_until - t
        return {"mode": self.mode, "interval": self.interval, "target": d.target, "next": d.next, "held": d.held,
                "streaming": sorted(d.streaming), "landed": d.landed, "failed": sorted(d.failed), "next_cut_in": due,
                "logo": d.logo, "auto_logo": self.auto_logo, "logo_pinned": self.logo_pinned, "logo_back_in": back,
                "holders": self._holder_angles(), "featured": self.featured(), "zoomed": self.zoomed}
