import os
import threading
import time
import unittest

import numpy as np

from vsapp import looks
from vsapp.looks import LOOK_H, LOOK_W, Envelope, Look, LookFeed, Sparks


def blob(cx=240, cy=135, r=40):
    yy, xx = np.mgrid[0:LOOK_H, 0:LOOK_W]
    return (((xx - cx) ** 2 + (yy - cy) ** 2) < r * r).astype(np.float32)


class EnvelopeTests(unittest.TestCase):
    def test_a_beat_lights_the_person_first_then_the_halo_then_the_wide_glow(self):
        e = Envelope()
        for _ in range(30):
            e.step(0.9, 0.8, 1 / 15)                             # long after a beat: dark
        low = (e.p, e.h, e.o)
        order = []
        for k in range(8):
            p, h, o, new = e.step(0.0 if k == 0 else 0.02 * k, 0.8, 1 / 15)
            order.append((p, h, o))
        self.assertGreater(order[1][0], low[0] + 0.1)             # the person comes up first ...
        self.assertGreater(order[1][0], order[1][1])              # ... ahead of the halo ...
        self.assertGreaterEqual(order[1][1], order[1][2])         # ... which is ahead of the wide glow
        self.assertGreater(order[-1][2], low[2])

    def test_the_hue_steps_on_each_beat_and_only_a_wrap_of_the_position_counts_as_one(self):
        e = Envelope(); h0 = e.hue
        self.assertFalse(e.step(0.8, 0.5, 0.05)[3]); self.assertEqual(h0, e.hue)
        self.assertFalse(e.step(0.9, 0.5, 0.05)[3])                # still rising
        self.assertTrue(e.step(0.05, 0.5, 0.05)[3]); self.assertAlmostEqual((h0 + 47) % 360, e.hue)
        self.assertFalse(e.step(0.1, 0.5, 0.05)[3])

    def test_without_a_beat_the_glow_idles_gently_and_never_pulses(self):
        e = Envelope()
        vals = [e.step(None, 0.9, 1 / 15)[0] for _ in range(60)]
        self.assertLess(max(vals), 0.2); self.assertGreater(vals[-1], 0.05)
        self.assertEqual(47 * 0, (e.hue - 200) % 360)              # and the colour does not step by itself

    def test_a_louder_beat_hits_harder(self):
        quiet, loud = Envelope(), Envelope()
        for _ in range(3):
            q = quiet.step(0.0, 0.0, 1 / 15)[0]; l = loud.step(0.0, 1.0, 1 / 15)[0]
        self.assertGreater(l, q)


class LookRenderTests(unittest.TestCase):
    def test_a_layer_is_a_picture_of_light_with_the_people_as_its_alpha(self):
        L = Look("softglow")
        for _ in range(6):
            out = L.render(blob(), 0.0, 0.8, 0.7, 1 / 15)             # a few pictures on the beat: the light has come up
        self.assertEqual((LOOK_H, LOOK_W, 4), out.shape); self.assertEqual(np.uint8, out.dtype)
        self.assertGreater(out[135, 240, 3], 240)                  # inside the person: opaque
        self.assertEqual(0, out[5, 5, 3])                          # far away: see-through
        self.assertGreater(int(out[135, 240 + 50, :3].max()), 8)   # light around the person, outside the mask
        self.assertEqual(0, int(out[5, 5, :3].max()))              # none far from it

    def test_nobody_in_the_picture_means_no_light_and_no_people(self):
        for kind in looks.LOOKS:
            out = Look(kind).render(None, 0.0, 0.9, 0.7, 1 / 15)
            self.assertEqual(0, int(out[:, :, 3].max()), kind)                       # nobody: no people in the alpha ...
            if kind != "bloom":                                                      # ... and no light (the flares are light leaks at the edges: they need nobody)
                self.assertEqual(0, int(out.max()), kind)
            out = Look(kind).render(np.zeros((LOOK_H, LOOK_W), np.float32), 0.0, 0.9, 0.7, 1 / 15)
            self.assertEqual(0, int(out[:, :, 3].max()), kind)
            if kind != "bloom":
                self.assertEqual(0, int(out.max()), kind)

    def test_the_strength_slider_makes_the_light_brighter(self):
        def light(s):
            return int(Look("softglow").render(blob(), 0.0, 0.8, s, 1 / 15)[:, :, :3].sum())
        self.assertGreater(light(1.0), light(0.7)); self.assertGreater(light(0.7), light(0.0))
        self.assertGreater(light(0.0), 0)                           # never completely out while the look is on

    def test_the_light_has_the_colour_of_the_beat_and_the_colour_changes_on_the_next_beat(self):
        L = Look("softglow")
        for _ in range(8):
            a = L.render(blob(), 0.05, 0.8, 1.0, 1 / 15)
        L.render(blob(), 0.9, 0.8, 1.0, 1 / 15)
        for _ in range(8):
            b = L.render(blob(), 0.05, 0.8, 1.0, 1 / 15)             # the position wrapped once: a new beat, a new colour
        ca = a[135, 240 + 48, :3].astype(int); cb = b[135, 240 + 48, :3].astype(int)
        self.assertGreater(int(ca.sum()), 30)
        self.assertGreater(int(np.abs(ca - cb).sum()), 30)

    def test_a_person_that_moves_does_not_flicker_the_edge_jumps_only_part_of_the_way(self):
        L = Look("softglow")
        L.render(blob(cx=200), 0.9, 0.5, 0.7, 1 / 15)
        out = L.render(blob(cx=300), 0.9, 0.5, 0.7, 1 / 15)
        self.assertGreater(out[135, 300, 3], 100); self.assertLess(out[135, 300, 3], 250)     # the new place is only part opaque for one picture
        self.assertGreater(out[135, 200, 3], 40)                                               # the old place is not gone at once

    def test_an_unknown_look_is_refused(self):
        with self.assertRaises(ValueError):
            Look("nope")


class SparksTests(unittest.TestCase):
    def test_sparks_are_born_inside_the_people_and_only_there(self):
        sp = Sparks(np.random.default_rng(1)); m = blob()
        sp.spawn(m, 300, 100.0, 260.0)
        self.assertEqual(300, sp.count())
        inside = m[sp.y.astype(int).clip(0, LOOK_H - 1), sp.x.astype(int).clip(0, LOOK_W - 1)] > 0.5
        self.assertTrue(inside.all())
        sp.spawn(np.zeros_like(m), 50, 0.0, 260.0); self.assertEqual(300, sp.count())         # nobody: nothing born

    def test_sparks_drift_up_fade_and_leave_and_there_is_a_limit_to_how_many(self):
        sp = Sparks(np.random.default_rng(2)); sp.spawn(blob(), 100, 0.0, 260.0)
        y0 = float(sp.y.mean())
        for _ in range(6):
            sp.step(1 / 15)
        self.assertLess(float(sp.y.mean()), y0)                    # up
        for _ in range(60):
            sp.step(1 / 15)
        self.assertEqual(0, sp.count())                            # all gone after their lives (at most 2.2 s)
        sp.spawn(blob(), looks.MAX_SPARKS + 500, 0.0, 260.0); self.assertEqual(looks.MAX_SPARKS, sp.count())
        self.assertEqual(0, int(Sparks().draw().max()))

    def test_the_sparks_look_adds_light_a_beat_throws_more_sparks_than_a_quiet_moment(self):
        L = Look("sparks"); L.sparks = Sparks(np.random.default_rng(3))
        L.render(blob(), 0.5, 0.8, 0.7, 1 / 15)
        quiet = L.sparks.count()
        L.render(blob(), 0.95, 0.8, 0.7, 1 / 15)
        out = L.render(blob(), 0.02, 0.8, 0.7, 1 / 15)             # the beat
        self.assertGreater(L.sparks.count(), quiet + 80)
        self.assertGreater(int(out[:, :, :3].max()), 30)

    def test_the_how_many_slider_changes_the_burst(self):
        def burst(amount):
            L = Look("sparks"); L.sparks = Sparks(np.random.default_rng(4))
            L.render(blob(), 0.95, 0.8, 0.7, 1 / 15); L.render(blob(), 0.02, 0.8, 0.7, 1 / 15, amount)
            return L.sparks.count()
        self.assertGreater(burst(1.0), burst(0.0) * 2)


class FeedTests(unittest.TestCase):
    def _pipes(self):
        tap_r, tap_w = os.pipe(); lay_r, lay_w = os.pipe()
        self.addCleanup(lambda: [self._close(fd) for fd in (tap_w, lay_r)])
        return tap_r, tap_w, lay_r, lay_w

    @staticmethod
    def _close(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def _read_layer(self, fd):
        return looks._read_exact(fd, looks.LAYER_BYTES)

    def test_it_starts_with_blank_layers_then_answers_each_small_picture_with_one_layer(self):
        from vsapp.filters import LOOK_PRIME
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        seen = []
        feed = LookFeed("softglow", tap_r, lay_w, lambda: (0.0, 0.8), lambda: {"strength": 0.7}, mask_fn=lambda f: seen.append(f.shape) or blob(), stall_s=30).start()
        for _ in range(LOOK_PRIME):
            self.assertEqual(looks.blank_layer(), self._read_layer(lay_r))           # what ffmpeg needs to build its graph
        os.write(tap_w, bytes(looks.TAP_BYTES))
        layer = np.frombuffer(self._read_layer(lay_r), np.uint8).reshape(LOOK_H, LOOK_W, 4)
        self.assertGreater(layer[135, 240, 3], 200)                                   # the people from the mask the function gave
        self.assertEqual([(LOOK_H, LOOK_W, 3)], seen)
        os.write(tap_w, bytes(looks.TAP_BYTES)); self._read_layer(lay_r)
        self.assertEqual(2, feed.frames); self.assertEqual(0, feed.no_people)
        os.close(tap_w)                                                                # ffmpeg ended: so does the feed
        feed.thread.join(3); self.assertFalse(feed.thread.is_alive())

    def test_with_beat_bounce_off_the_look_never_asks_the_beat_and_glows_steadily(self):
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        asked = []
        feed = LookFeed("softglow", tap_r, lay_w, lambda: asked.append(1) or (0.0, 1.0), lambda: {"strength": 0.7, "bounce": False}, mask_fn=lambda f: blob(), stall_s=30).start()
        for _ in range(looks.LOOK_PRIME):
            self._read_layer(lay_r)
        for _ in range(3):
            os.write(tap_w, bytes(looks.TAP_BYTES)); self._read_layer(lay_r)
        self.assertEqual([], asked)                                                    # Beat Bounce off: the beat is not looked at, the glow stays calm
        os.close(tap_w); feed.thread.join(3)

    def test_while_the_look_is_off_it_sends_blank_layers_and_spends_nothing_on_finding_people(self):
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        called = []
        feed = LookFeed("sparks", tap_r, lay_w, lambda: (0.0, 0.8), lambda: None, mask_fn=lambda f: called.append(1) or blob(), stall_s=30).start()
        for _ in range(looks.LOOK_PRIME):
            self._read_layer(lay_r)
        for _ in range(3):
            os.write(tap_w, bytes(looks.TAP_BYTES))
            self.assertEqual(looks.blank_layer(), self._read_layer(lay_r))
        self.assertEqual([], called)
        os.close(tap_w); feed.thread.join(3)

    def test_a_picture_vision_cannot_read_still_gets_a_layer_and_is_counted(self):
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        feed = LookFeed("softglow", tap_r, lay_w, lambda: (None, 0.0), lambda: {"strength": 0.7}, mask_fn=lambda f: None, stall_s=30).start()
        for _ in range(looks.LOOK_PRIME):
            self._read_layer(lay_r)
        os.write(tap_w, bytes(looks.TAP_BYTES))
        self.assertEqual(looks.LAYER_BYTES, len(self._read_layer(lay_r)))
        self.assertEqual(1, feed.no_people)
        os.close(tap_w); feed.thread.join(3)

    def test_a_failure_in_the_look_does_not_end_the_feed(self):
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        logged = []
        def boom():
            raise RuntimeError("beat gone")
        feed = LookFeed("softglow", tap_r, lay_w, boom, lambda: {"strength": 0.7}, mask_fn=lambda f: blob(), log=lambda *a: logged.append(a), stall_s=30).start()
        for _ in range(looks.LOOK_PRIME):
            self._read_layer(lay_r)
        for _ in range(2):
            os.write(tap_w, bytes(looks.TAP_BYTES))
            self.assertEqual(looks.blank_layer(), self._read_layer(lay_r))
        self.assertEqual(2, len(logged)); self.assertTrue(feed.thread.is_alive())
        os.close(tap_w); feed.thread.join(3)

    def test_when_ffmpeg_goes_away_the_feed_ends_even_while_waiting_to_write(self):
        tap_r, tap_w, lay_r, lay_w = self._pipes()
        feed = LookFeed("softglow", tap_r, lay_w, lambda: (0.0, 0.5), lambda: {"strength": 0.7}, mask_fn=lambda f: blob(), stall_s=0.05).start()
        os.close(lay_r)                                                                # ffmpeg died: nobody reads the layers
        feed.thread.join(3); self.assertFalse(feed.thread.is_alive())


class PeopleTests(unittest.TestCase):
    def test_the_mask_is_the_size_of_the_picture_or_none_and_never_an_error(self):
        from vsapp import people
        m = people.mask(np.zeros((90, 160, 3), np.uint8))
        self.assertTrue(m is None or (m.shape == (90, 160) and 0.0 <= float(m.min()) and float(m.max()) <= 1.0))
        self.assertEqual((40, 60), people.resize(np.ones((10, 15), np.float32) * 0.5, 60, 40).shape)

    def test_without_vision_there_is_no_mask(self):
        from unittest import mock
        from vsapp import people
        with mock.patch.object(people, "_vision", return_value=None):
            self.assertIsNone(people.mask(np.zeros((9, 16, 3), np.uint8))); self.assertFalse(people.available())


if __name__ == "__main__":
    unittest.main()


def settle(look, mask, phase, level=0.8, n=8, strength=0.7, frame=None):
    out = None
    for _ in range(n):
        out = look.render(mask, phase, level, strength, 1 / 15, frame=frame)
    return out


class NewLooksTests(unittest.TestCase):
    """Ripple, Ring, Aura and Flares (2026-12-22: Classic glow was dropped, the other three remade): each is light with the people as the alpha."""
    KINDS = ("ripple", "ring", "aura", "bloom")

    def test_classic_glow_is_gone(self):
        self.assertNotIn("classic", looks.LOOKS)
        with self.assertRaises(ValueError):
            Look("classic")

    def test_every_look_makes_a_layer_of_light_around_a_person_and_nothing_without_one(self):
        m = blob()
        for kind in self.KINDS:
            out = settle(Look(kind), m, 0.02)
            self.assertEqual((LOOK_H, LOOK_W, 4), out.shape, kind); self.assertEqual("uint8", str(out.dtype), kind)
            self.assertGreater(int(out[:, :, :3].max()), 40, kind)                                  # there is light
            self.assertGreater(int(out[135, 240, 3]), 200, kind)                                    # the person is the alpha
            self.assertEqual(0, int(out[5, 5, 3]), kind)
            if kind != "bloom":                                                                      # (flares are light leaks at the edges: they need nobody)
                self.assertEqual(0, int(settle(Look(kind), None, 0.02)[:, :, :3].max()), kind)      # nobody: no light

    def test_a_hit_on_the_beat_is_brighter_than_the_quiet_between_beats(self):
        m = blob()
        for kind in ("ring", "bloom"):                                                             # (not Aura: its smoke piles up the longer it runs)
            hit, quiet = settle(Look(kind), m, 0.0, n=3), settle(Look(kind), m, 0.9, n=30)
            self.assertGreater(float(hit[:, :, :3].mean()), float(quiet[:, :, :3].mean()), kind)

    def test_ripples_spread_outward_after_the_beat(self):
        m = blob(r=20)
        near = settle(Look("ripple"), m, 0.1, n=2)[:, :, :3].astype(float).sum(axis=2)
        far = settle(Look("ripple"), m, 0.6, n=2)[:, :, :3].astype(float).sum(axis=2)
        d = lambda a: float((a * np.hypot(*(np.mgrid[0:LOOK_H, 0:LOOK_W] - np.array([135, 240])[:, None, None]))).sum() / max(1.0, a.sum()))
        self.assertGreater(d(far), d(near))                                                        # the light's average distance from the person grows

    def test_neon_ring_hugs_the_person_outside_the_body_not_inside_and_shoots_rings_outward_on_each_beat(self):
        look = Look("ring")
        m = blob(r=50)
        for ph in (0.9, 0.95, 0.02):                                                               # the beat comes (the position wraps round)
            out = look.render(m, ph, 0.8, 0.7, 1 / 15)
        self.assertLess(int(out[135, 240, :3].max()), 20)                                          # inside the body: no light (the person is drawn there)
        self.assertEqual(1, len(look.rings))                                                       # a ring left on the beat
        first = []
        for k in range(14):
            out = look.render(m, 0.1 + 0.05 * k, 0.8, 0.7, 1 / 15)
            lit = out[135, 291:480, :3].astype(float).sum(axis=1)                                  # along a line out to the right of the person
            first.append(int(np.argmax(lit)))
        self.assertGreater(first[-1], first[0] + 15)                                               # the brightest ring travels outward as time passes
        self.assertGreater(int(out[:, :, :3].max()), 40)

    def test_aura_light_keeps_rising_off_the_person_above_them_more_than_below(self):
        out = settle(Look("aura"), blob(r=30), 0.1, n=20)
        above, below = int(out[40:80, 200:280, :3].max()), int(out[190:230, 200:280, :3].max())
        self.assertGreater(above, 25)                                                              # light has climbed to well above the head (the head is at row 105)
        self.assertGreater(above, below)

    def test_flares_are_light_leaks_that_come_in_from_the_edges_and_need_nobody(self):
        out = settle(Look("bloom", np.random.default_rng(5)), None, 0.0, n=12)[:, :, :3].astype(float).sum(axis=2)
        edges, middle = float(out[:, :60].mean() + out[:, -60:].mean()), float(out[:, 200:280].mean())
        self.assertGreater(edges, 5 * middle + 1.0)                                                # the light sits at the sides of the picture, not in the middle
        look = Look("bloom", np.random.default_rng(5))
        for ph in (0.9, 0.95, 0.02):
            look.render(None, ph, 0.8, 0.7, 1 / 15)
        self.assertEqual(1, len(look.flares))                                                      # a new flare on each beat

    def test_the_darker_looks_dim_the_world_more_and_the_others_are_as_before(self):
        self.assertAlmostEqual(0.5, looks.dim(0.7), places=6); self.assertAlmostEqual(0.5, looks.dim(0.7, "softglow"), places=6)
        self.assertAlmostEqual(0.5, looks.dim(0.7, "sparks"), places=6)
        self.assertLess(looks.dim(0.7, "ring"), looks.dim(0.7, "aura")); self.assertLess(looks.dim(0.7, "aura"), looks.dim(0.7, "softglow"))

    def test_the_feed_gives_the_look_the_picture_it_is_working_on(self):
        seen = []
        orig = looks.Look.render
        def spy(self, *a, **k):
            seen.append(a[-1] if a and isinstance(a[-1], np.ndarray) and a[-1].ndim == 3 else k.get("frame"))
            return orig(self, *a, **k)
        looks.Look.render = spy
        self.addCleanup(lambda: setattr(looks.Look, "render", orig))
        tap_r, tap_w = os.pipe(); lay_r, lay_w = os.pipe()
        self.addCleanup(lambda: [FeedTests._close(fd) for fd in (tap_w, lay_r)])
        feed = LookFeed("bloom", tap_r, lay_w, lambda: (0.0, 0.8), lambda: {"strength": 0.7}, mask_fn=lambda f: blob(), stall_s=30).start()
        for _ in range(looks.LOOK_PRIME):
            looks._read_exact(lay_r, looks.LAYER_BYTES)
        os.write(tap_w, bytes([77]) * looks.TAP_BYTES)
        looks._read_exact(lay_r, looks.LAYER_BYTES)
        os.close(tap_w); feed.thread.join(3)
        self.assertEqual(1, len(seen)); self.assertEqual(77, int(seen[0][0, 0, 0]))


class StallTests(unittest.TestCase):
    """The camera dropped frames: the small pictures stop coming. ffmpeg's blend then waits for a layer, so the feed sends one in place of each missing picture and skips the same
    number of later pictures (found by review, 2026-12-21: three lost frames in a row froze the program for good)."""

    def test_when_the_pictures_stop_extra_layers_go_out_and_the_same_number_of_later_pictures_are_skipped(self):
        tap_r, tap_w = os.pipe(); lay_r, lay_w = os.pipe()
        self.addCleanup(lambda: [FeedTests._close(fd) for fd in (tap_w, lay_r)])
        rendered, layers = [], []
        feed = LookFeed("softglow", tap_r, lay_w, lambda: (0.0, 0.5), lambda: {"strength": 0.7}, mask_fn=lambda f: rendered.append(1) or blob(), stall_s=0.25).start()
        def drain():                                                                  # the stage's side: takes every layer
            while True:
                b = looks._read_exact(lay_r, looks.LAYER_BYTES)
                if b is None:
                    return
                layers.append(1)
        threading.Thread(target=drain, daemon=True).start()
        time.sleep(0.9)                                                               # nothing comes
        n = len(layers) - looks.LOOK_PRIME
        self.assertGreaterEqual(n, 3)                                                 # extra layers went out
        for _ in range(n):                                                            # the pictures that were stuck arrive: they get no layer (it was sent)
            os.write(tap_w, bytes(looks.TAP_BYTES))
        time.sleep(0.05)
        self.assertEqual([], rendered)
        sent = len(layers)
        os.write(tap_w, bytes(looks.TAP_BYTES))                                       # back in step: one picture, one layer
        deadline = time.time() + 3
        while len(layers) == sent and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(sent + 1, len(layers)); self.assertEqual([1], rendered)
        os.close(tap_w); feed.thread.join(3)

    def test_a_stage_that_has_stopped_for_good_gets_only_a_few_extra_layers(self):
        self.assertLessEqual(looks.MAX_OWED * looks.LAYER_BYTES, 20_000_000)          # what could sit in the pipe's reader: bounded
