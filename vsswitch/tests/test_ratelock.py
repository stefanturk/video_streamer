"""The picture clock must not outrun real time (2026-11-30: the USB camera's did, the picture queued up in front of the sound-paced mux
and lagged the music by another 12 ms every second it was on air). The simulation: a mux that eats picture at real time, a source
whose clock runs `rate` times real time, and the switcher told how much picture waits in front of the mux (`lead_s`)."""
import unittest

from vsswitch import ts
from vsswitch.core import Frame, Switcher
from vsswitch.tests.test_ts import video_packet

FPS, TICK = 30, 3000


class Sim:
    def __init__(self, rate=1.0, report_lead=True, hold=1e9, sound_late=0.0):
        self.wall = 1000.0
        self.sw = Switcher(hold=hold, now=lambda: self.wall)
        self.rate, self.report = rate, report_lead
        self.sound_late = sound_late           # the sound's clock starts this far behind the picture's: the mux holds the picture that long
        self.i = 0
        self.src_pts = 90000
        self.queue = []                    # output PTS of every frame waiting in front of the mux
        self.mux_pos = None                # where the real-time mux has eaten up to (ticks)
        self.max_lead = 0.0
        self.out_steps = []
        self._last_out = None

    def lead_s(self):
        return len(self.queue) * self.sw.dur / 90000.0

    def step(self, src="usb", rate=None, key_every=FPS):
        self.wall += 1.0 / FPS
        if self.mux_pos is not None:
            self.mux_pos += 90000.0 / FPS
            self.queue = [p for p in self.queue if p > self.mux_pos]
        key = self.i % key_every == 0
        self.src_pts += int(TICK * (rate or self.rate)); self.i += 1
        if self.report:
            self.sw.lead_s = self.lead_s()
        f = Frame([video_packet(True, pts=self.src_pts, rai=True)], key, self.src_pts)
        out = self.sw.on_frame(src, f)
        if out:
            pts = ts.parse(out[0]).pts
            if self.mux_pos is None:
                self.mux_pos = pts - self.sound_late * 90000
            if self._last_out is not None:
                self.out_steps.append((pts - self._last_out) & ts.MASK33)
            self._last_out = pts
            self.queue.append(pts)
        self.max_lead = max(self.max_lead, (self._last_out - self.mux_pos) / 90000.0 if self.mux_pos is not None and self._last_out else 0)

    def run(self, seconds, **kw):
        for _ in range(int(seconds * FPS)):
            self.step(**kw)

    def lead_now(self):
        return (self._last_out - self.mux_pos) / 90000.0


class RateLockTests(unittest.TestCase):
    def test_without_the_lock_a_fast_clock_piles_up_picture(self):
        s = Sim(rate=1.012, report_lead=False)               # what the Pi did
        s.run(300)
        self.assertGreater(s.lead_now(), 3.0)                # 12 ms a second for 5 minutes

    def test_a_fast_clock_no_longer_builds_a_queue(self):
        s = Sim(rate=1.012)
        s.run(20 * 60)
        self.assertLess(s.lead_now(), 0.6)
        self.assertLess(s.max_lead, 0.8)

    def test_the_lock_aims_low_so_the_picture_waits_about_a_twentieth_of_a_second(self):
        s = Sim(rate=1.002)                                  # a real phone clock is within ~0.1% (a 1.2% one settles higher: proportional lock)
        s.run(5 * 60)
        self.assertLess(s.lead_now(), 0.12)                  # the target is 0.05 s; one frame of slack each way
        self.assertGreater(s.lead_now(), 0.0)

    def test_a_steady_source_is_never_stretched(self):
        s = Sim(rate=1.0)
        s.run(120)
        self.assertEqual({TICK}, set(s.out_steps))           # every output step is the source's own, untouched

    def test_no_lead_information_means_no_stretch(self):
        s = Sim(rate=1.012, report_lead=False)
        s.sw.lead_s = None
        s.run(60)
        self.assertEqual({int(TICK * 1.012)}, set(s.out_steps))

    def test_the_stretch_is_never_more_than_five_percent_and_never_a_speed_up(self):
        s = Sim(rate=1.10)
        s.run(120)
        self.assertGreaterEqual(min(s.out_steps), int(TICK * 1.10 * 0.95) - 2)
        self.assertLessEqual(max(s.out_steps), int(TICK * 1.10) + 1)

    def test_a_sound_clock_that_starts_late_is_caught_up_within_a_minute(self):
        """The Pi, 2026-11-30: the mux held the picture ~0.5 s for whole runs because the sound's timestamps started behind."""
        s = Sim(rate=1.0, sound_late=1.2)
        s.run(60)
        self.assertLess(s.lead_now(), 0.3)
        self.assertEqual(0, s.sw.catchups)                           # squeezed away, no skip

    def test_the_old_two_percent_ceiling_is_gone(self):
        s = Sim(rate=1.05)
        s.run(120)
        self.assertGreaterEqual(min(s.out_steps), int(TICK * 1.05 * 0.95) - 2)
        self.assertLessEqual(max(s.out_steps), int(TICK * 1.05) + 1)

    def test_a_cut_to_a_steady_phone_leaves_the_lock_and_the_picture_stays_continuous(self):
        s = Sim(rate=1.012, hold=0.0)
        s.sw.manual = None
        s.run(120, src="usb")
        before = s._last_out
        s.sw.set_mode("manual"); s.sw.pick("pixel")
        s.run(1, src="usb")                                   # the phone's first keyframe arrives, the cut happens
        s.run(120, src="pixel", rate=1.0, key_every=FPS)
        self.assertGreater(s._last_out, before)
        self.assertLess(s.lead_now(), 0.6)
        self.assertTrue(all(0 < d < 90000 for d in s.out_steps))

    def test_a_clock_too_fast_for_the_stretch_is_caught_up_by_skipping_to_a_keyframe(self):
        s = Sim(rate=1.08)                                    # 3% more than the 5% stretch can take
        s.run(10 * 60)
        self.assertGreaterEqual(s.sw.catchups, 1)
        self.assertLess(s.max_lead, 3.0)             # bounded (it grew without limit before)

    def test_a_catch_up_is_told_to_whoever_listens(self):
        s = Sim(rate=1.08)
        told = []
        s.sw.on_catchup = lambda lead: told.append(lead)
        s.run(5 * 60)
        self.assertTrue(told and all(x > 1.4 for x in told))

    def test_no_catch_up_for_a_healthy_show(self):
        s = Sim(rate=1.012)
        s.run(20 * 60)
        self.assertEqual(0, s.sw.catchups)


if __name__ == "__main__":
    unittest.main()
