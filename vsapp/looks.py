"""The looks that glow around the people (2026-12-21): Soft glow and Sparks, brought over from itunes_visualizer, live, on the program picture (Mac only, stream only).

How it fits the program stage (vsapp/overlay.py, vsapp/filters.py `_look`): the stage's ffmpeg hands out a small copy of the picture it is about to send (480x270, 15 a second, raw RGB), this
file's `LookFeed` finds the people in it (vsapp/people.py, Apple Vision) and sends back one 480x270 RGBA picture per copy: RGB = the light to ADD (the glow, the sparks) and A = the people.
The stage's ffmpeg dims the real picture, adds the light, then draws the real people over it through that mask, so the dancers stay sharp and the world around them glows.
Nothing here touches the program's own picture: the glow is a small layer the stage scales up.

Everything that depends on the music is the beat position (0..1, 0 = on the beat; None = no beat found) and the recent loudness, taken from the beat detector (vsapp/beatpulse.py).
The looks: Glow (itunes_visualizer's soft glow: a tight rim, a mid halo and a wide halo that follow one another on each beat, centre outwards), Ripple (soft rings leave each person), Ring (a dark world,
a light-tube hugging each person, and thin neon rings shot outward from them on each beat), Aura (the glow keeps RISING off the people like smoke or a halo, its colour drifting as it climbs),
Flares (light leaks: big soft coloured lights drift in from the edges of the picture, a new flare on each beat) and Sparks (born inside the people on each beat, drifting up behind them). One colour
per beat, the hue stepping 47 degrees each time. The people themselves are laid back sharp and untouched on top. (Classic glow was dropped 2026-12-22: too like Glow. Ring, Aura and Bloom were
remade the same day because they looked like Glow too; Bloom is now Flares.)"""
import colorsys
import math
import os
import select
import threading
import time
from typing import Callable, Dict, Optional, Tuple

import numpy as np

from .filters import LOOK_FPS, LOOK_H, LOOK_PRIME, LOOK_W      # the small picture the stage hands out and takes back (16:9), how often, and how many blank layers it starts with
TAP_BYTES = LOOK_W * LOOK_H * 3
LAYER_BYTES = LOOK_W * LOOK_H * 4
LOOKS = ("softglow", "ripple", "ring", "aura", "bloom", "sparks")
DIM_SCALE = {"ring": 0.6, "aura": 0.8, "bloom": 0.85, "ripple": 0.95}      # the world is darker under some looks (itunes_visualizer: neon ring 0.30, aura 0.42, bloom ducks); Glow and Sparks as before
S = LOOK_W / 1280.0                           # itunes_visualizer's pixel sizes were for a 1280-wide picture
MAX_SPARKS = 1500
STALL_S = 0.15                                # no small picture for this long: send a layer in its place (see LookFeed._run)
MAX_OWED = 30                                 # ... but never more than this many (a stage that has stopped for good must not fill the pipe)


def gain(strength: float) -> float:
    """How bright the light is: 0.3 at 0, 1.0 at the default 0.7, 1.3 at 1."""
    return 0.3 + 1.0 * max(0.0, min(1.0, strength))


def dim(strength: float, kind: str = "softglow") -> float:
    """What the real picture is multiplied by (the world ducks as the light comes up): 0.85 at 0, 0.5 at the default 0.7, 0.35 at 1; darker for the looks in DIM_SCALE."""
    return (0.85 - 0.5 * max(0.0, min(1.0, strength))) * DIM_SCALE.get(kind, 1.0)


def hue_rgb(h: float, light: float = 0.6) -> np.ndarray:
    r, g, b = colorsys.hls_to_rgb((h % 360.0) / 360.0, light, 1.0)
    return np.array([r, g, b], np.float32)


class Envelope:
    """The beat as three smooth levels, like itunes_visualizer: the person lights first (`p`), the halo follows (`h`), then the wide outer glow (`o`). Each is a one-pole stage (quick
    attack, slower release) fed by the one before it. `step(phase, level, dt)` returns (p, h, o, new_beat). With no beat found the glow idles gently."""

    def __init__(self):
        self.p = self.h = self.o = self.raw = 0.0
        self.prev: Optional[float] = None
        self.hue = 200.0

    def step(self, phase: Optional[float], level: float, dt: float) -> Tuple[float, float, float, bool]:
        new = False
        if phase is None:
            raw, self.prev = 0.12, None
        else:
            raw = math.exp(-phase * 4.5) * (0.35 + 0.65 * max(0.0, min(1.0, level)))
            if self.prev is not None and self.prev - phase > 0.5:        # the position runs 0..1 and wraps on each beat
                new = True
            self.prev = phase
        if new:
            self.hue = (self.hue + 47.0) % 360.0
        def st(e, x, ta, tr):
            return e + (x - e) * (1 - math.exp(-dt / (ta if x > e else tr)))
        self.raw = raw                                # the beat's own shape, before the smoothing (Classic glow hits sharp)
        self.p = st(self.p, raw, 0.045, 0.30)
        self.h = st(self.h, self.p, 0.10, 0.42)
        self.o = st(self.o, self.h, 0.17, 0.60)
        return self.p, self.h, self.o, new


def _blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of a float 0..1 array (PIL's blur on an 8-bit copy: fast at any radius)."""
    from PIL import Image, ImageFilter
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(max(0.1, sigma)))
    return np.asarray(im, dtype=np.float32) / 255.0


RING_LIFE_S = 1.6                             # Ring: how long a ring takes to reach its full size and fade
FLARE_LIFE_S = 1.8                            # Flares: how long a flare that came in on a beat lasts


def _outside_distance(m: np.ndarray) -> Optional[np.ndarray]:
    """For every pixel, how far (in small-picture pixels) it is from the nearest person (0 inside them), or None when scipy is not there or nobody is in the picture."""
    try:
        from scipy import ndimage
    except Exception:
        return None
    people = m > 0.5
    if not people.any():
        return None
    return ndimage.distance_transform_edt(~people).astype(np.float32)


class Sparks:
    """Particles born inside the people on each beat that drift up and fade (itunes_visualizer look 7). Vectorised: one set of arrays, drawn as points then blurred into soft blobs."""

    def __init__(self, rng: Optional[np.random.Generator] = None):
        self.rng = rng or np.random.default_rng()
        self.x = self.y = self.vx = self.vy = self.l = self.life = self.h = self.sz = np.zeros(0, np.float32)

    def count(self) -> int:
        return int(self.x.size)

    def spawn(self, m: np.ndarray, n: int, hue: float, speed: float):
        ys, xs = np.nonzero(m > 0.55)
        if n <= 0 or ys.size == 0 or self.count() >= MAX_SPARKS:
            return
        n = min(n, MAX_SPARKS - self.count())
        pick = self.rng.integers(0, ys.size, n)
        x = xs[pick].astype(np.float32) + self.rng.random(n, dtype=np.float32)
        y = ys[pick].astype(np.float32) + self.rng.random(n, dtype=np.float32)
        a = (-math.pi / 2 + (self.rng.random(n, dtype=np.float32) - 0.5) * 1.8).astype(np.float32)
        v = (speed * S * (0.4 + self.rng.random(n, dtype=np.float32))).astype(np.float32)
        cat = lambda old, new: np.concatenate([old, new.astype(np.float32)])
        self.x, self.y = cat(self.x, x), cat(self.y, y)
        self.vx, self.vy = cat(self.vx, np.cos(a) * v), cat(self.vy, np.sin(a) * v)
        self.l = cat(self.l, np.zeros(n))
        self.life = cat(self.life, 0.8 + self.rng.random(n, dtype=np.float32) * 1.4)
        self.h = cat(self.h, hue + self.rng.random(n, dtype=np.float32) * 50.0)
        self.sz = cat(self.sz, (6 + self.rng.random(n, dtype=np.float32) * 14) * S)

    def step(self, dt: float):
        if not self.count():
            return
        self.l = self.l + dt
        keep = self.l <= self.life
        self.vy = self.vy - 40.0 * S * dt
        self.vx = self.vx * (1 - 0.6 * dt)
        self.x, self.y = self.x + self.vx * dt, self.y + self.vy * dt
        if not keep.all():
            for k in ("x", "y", "vx", "vy", "l", "life", "h", "sz"):
                setattr(self, k, getattr(self, k)[keep])

    def draw(self) -> np.ndarray:
        """The light of every spark as H x W x 3 float (0..~1)."""
        out = np.zeros((LOOK_H, LOOK_W, 3), np.float32)
        if not self.count():
            return out
        k = np.clip(1 - self.l / self.life, 0, 1)
        w = np.minimum(1.0, k * 1.2)
        ix, iy = np.clip(self.x.astype(np.int32), 0, LOOK_W - 1), np.clip(self.y.astype(np.int32), 0, LOOK_H - 1)
        # colour per spark from its hue (12 steps, like itunes_visualizer's sprites)
        table = np.stack([hue_rgb(i * 30.0, 0.62) for i in range(12)])
        col = table[((self.h / 30.0).astype(np.int32)) % 12]
        for big, sigma in ((self.sz * (0.5 + k) < 5.0, 1.3), (self.sz * (0.5 + k) >= 5.0, 3.0)):
            if not big.any():
                continue
            layer = np.zeros((LOOK_H, LOOK_W, 3), np.float32)
            for c in range(3):
                np.add.at(layer[:, :, c], (iy[big], ix[big]), (w * col[:, c])[big])
            mx = float(layer.max())
            if mx <= 0:
                continue
            for c in range(3):
                out[:, :, c] += _blur(np.clip(layer[:, :, c], 0, 1), sigma) * (1.0 + 7.0 * sigma / 3.0)
        return out


class Look:
    """One look's state and renderer: `render(mask, phase, level, strength, dt)` -> RGBA uint8 (LOOK_H x LOOK_W x 4): RGB the light to add, A the people."""

    def __init__(self, kind: str, rng: Optional[np.random.Generator] = None):
        if kind not in LOOKS:
            raise ValueError("no such look")
        self.kind = kind
        self.env = Envelope()
        self.sparks = Sparks(rng) if kind == "sparks" else None
        self._mask: Optional[np.ndarray] = None
        self.t = 0.0                                              # free-running time for the looks that move without a beat (the ripples)
        self.rng = rng or np.random.default_rng()
        self.rings: list = []                                    # Ring: [birth time, hue] of each ring in flight
        self.rise: Optional[np.ndarray] = None                   # Aura: the light that is rising (H x W x 3 float), carried from one picture to the next
        self._rise_px = 0.0                                      # ... and the part of a row it still owes
        self.flares: list = []                                   # Flares: [x, y, radius, hue, birth time] of each flare that came in on a beat
        self._spawn_t = -9.0                                     # when a ring / flare last came without a beat (the idle ones)
        self._yy, self._xx = np.mgrid[0:LOOK_H, 0:LOOK_W].astype(np.float32)

    def render(self, mask: Optional[np.ndarray], phase: Optional[float], level: float, strength: float, dt: float, amount: float = 0.5, frame: Optional[np.ndarray] = None) -> np.ndarray:
        dt = max(0.001, min(0.2, dt))
        p, h, o, new = self.env.step(phase, level, dt)
        if mask is None:
            m = np.zeros((LOOK_H, LOOK_W), np.float32)
        else:
            m = mask.astype(np.float32)
            if self._mask is not None and self._mask.shape == m.shape:
                m = 0.65 * m + 0.35 * self._mask               # a person's edge does not flicker from picture to picture
        self._mask = m
        g = gain(strength)
        col = hue_rgb(self.env.hue, 0.6)
        self.t += dt
        I = 0.15 + 0.85 * max(0.0, min(1.0, level))                 # how hard the music is hitting scales every look
        if self.kind == "ripple":                                 # soft rings leave each person on the beat and spread outward
            fr0 = phase if phase is not None else (self.t * 0.5) % 1.0
            sharp = _blur(m, 1.0 * S)
            halo = np.zeros_like(m)
            for j in (0, 1):
                fr = (fr0 + j * 0.5) % 1.0
                r = (4 + 90 * fr ** 0.8) * S
                a = min(1.0, (1 - fr) ** 1.3 * (0.4 + 1.1 * I) * (0.7 if j else 1.2))
                halo += a * _blur(m, r) * (1.0 - sharp)
            light = halo[:, :, None] * col[None, None, :] * g
        elif self.kind == "ring":                                   # a dark world, a light-tube hugging each person, and thin neon rings shot outward from them on each beat
            sharp = _blur(m, 1.0 * S)
            inner = _blur(_blur(m, 5 * S) * (1.0 - m), 2 * S)
            light = (0.25 * _blur(m, 10 * S) * (1.0 - sharp))[:, :, None] * hue_rgb(self.env.hue, 0.58)[None, None, :] * g \
                + ((0.35 + 0.4 * p) * inner)[:, :, None] * hue_rgb(self.env.hue + 40.0, 0.75)[None, None, :] * g
            if new or self.t - self._spawn_t > 1.4 and phase is None:      # a ring on each beat (a slow one every so often when there is no beat to follow)
                self.rings.append([self.t, self.env.hue])
                self._spawn_t = self.t
            self.rings = [r for r in self.rings if self.t - r[0] < RING_LIFE_S][-6:]
            d = _outside_distance(m)
            if d is not None:
                for born, hue in self.rings:
                    age = (self.t - born) / RING_LIFE_S
                    radius, width = (3 + 105 * age ** 0.75) * S, (2.2 + 2.0 * age) * S
                    band = np.exp(-((d - radius) / width) ** 2) * (d > 0.5) * ((1.0 - age) ** 1.2) * (0.5 + 0.8 * I)      # (outside the people only: they are drawn over it anyway)
                    light += band[:, :, None] * hue_rgb(hue, 0.62)[None, None, :] * g * 2.0
        elif self.kind == "aura":                                   # the glow keeps rising off the people, like a halo or smoke, its colour drifting as it climbs
            if self.rise is None:
                self.rise = np.zeros((LOOK_H, LOOK_W, 3), np.float32)
            self._rise_px += 62.0 * S * dt * 2.0
            k = int(self._rise_px)
            self._rise_px -= k
            if k > 0:
                self.rise = np.concatenate([self.rise[k:], np.zeros((min(k, LOOK_H), LOOK_W, 3), np.float32)])[:LOOK_H]
            self.rise *= math.exp(-dt / 0.85)
            for c in range(3):                                      # a little spread each picture, so it thins out like smoke
                self.rise[:, :, c] = _blur(self.rise[:, :, c], 1.2)
            inject = (0.35 + 0.6 * p) * _blur(m, 9 * S)
            self.rise += inject[:, :, None] * hue_rgb(self.t * 42.0 + self.env.hue, 0.6)[None, None, :] * 0.55
            np.clip(self.rise, 0.0, 1.0, out=self.rise)
            light = self.rise * g + ((0.2 + 0.4 * p) * _blur(m, 16 * S))[:, :, None] * col[None, None, :] * g
        elif self.kind == "bloom":                                  # Flares: light leaks. Big soft coloured lights drift in from the edges, a new one flares up on each beat
            if new or self.t - self._spawn_t > 2.5 and phase is None:
                edge = int(self.rng.integers(0, 4))
                u = float(self.rng.random())
                x, y = ((-0.02, u), (1.02, u), (u, -0.02), (u, 1.02))[edge]
                self.flares.append([x * LOOK_W, y * LOOK_H, (60 + 50 * float(self.rng.random())) * S * 2.0, self.env.hue + 30.0 * float(self.rng.random()), self.t])
                self._spawn_t = self.t
            self.flares = [f for f in self.flares if self.t - f[4] < FLARE_LIFE_S][-6:]
            light = np.zeros((LOOK_H, LOOK_W, 3), np.float32)
            drift = [(0.5 + 0.5 * math.sin(self.t * 0.21 + j * 2.1), 0.5 + 0.5 * math.sin(self.t * 0.17 + j * 1.3 + 1.0), j) for j in range(3)]      # three slow ambient leaks along the edges
            blobs = [((-0.05 if j % 2 == 0 else 1.05) * LOOK_W, (0.15 + 0.7 * v) * LOOK_H, 85 * S * 2.0, self.env.hue + 70.0 * j, 0.22 + 0.35 * p) for u_, v, j in drift] \
                + [(f[0], f[1], f[2] * (0.8 + 0.5 * ((self.t - f[4]) / FLARE_LIFE_S)), f[3], (min(1.0, (self.t - f[4]) / 0.18)) * (1.0 - (self.t - f[4]) / FLARE_LIFE_S) ** 1.5 * (0.5 + 0.7 * I)) for f in self.flares]
            for bx, by, rad, hue, amp in blobs:
                blob = np.exp(-(((self._xx - bx) ** 2 + (self._yy - by) ** 2) / (2.0 * rad * rad))).astype(np.float32)
                tint = hue_rgb(hue, 0.58) * 0.85 + 0.15
                light += (amp * blob)[:, :, None] * tint[None, None, :]
            light *= g * 0.9
        elif self.kind == "softglow":
            a_o, a_h, a_p = 0.05 + 0.75 * o, 0.15 + 0.7 * h, 0.35 * p
            halo = a_o * _blur(m, 60 * S) + a_h * _blur(m, 26 * S) + a_p * _blur(m, 8 * S)
            light = halo[:, :, None] * col[None, None, :] * g
        else:
            sp = self.sparks
            n_burst = int((120 + 260 * level) * (0.4 + amount * 1.2)) if new else int((level * 10 + 1) * (0.4 + amount * 1.2))
            sp.spawn(m, n_burst, self.env.hue, 260.0)
            sp.step(dt)
            halo = (0.2 + 0.5 * p) * _blur(m, 24 * S)
            light = halo[:, :, None] * col[None, None, :] * g + sp.draw() * g
        rgb = (np.clip(light, 0, 1) * 255).astype(np.uint8)
        a = (np.clip(_blur(m, 1.5), 0, 1) * 255).astype(np.uint8)       # Vision's mask is coarse: a soft edge hides its steps when the picture is scaled up
        return np.dstack([rgb, a])


def _scaled(a: np.ndarray, sc: float, cx: float, cy: float) -> np.ndarray:
    """A float 0..1 picture scaled by `sc` about (cx, cy) (a ghost spreading out from the dancers' feet)."""
    from PIL import Image
    im = Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L")
    coeffs = (1.0 / sc, 0.0, cx - cx / sc, 0.0, 1.0 / sc, cy - cy / sc)
    return np.asarray(im.transform(im.size, Image.AFFINE, coeffs, Image.BILINEAR), dtype=np.float32) / 255.0


def blank_layer() -> bytes:
    return bytes(LAYER_BYTES)


def _read_exact(fd: int, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        chunk = os.read(fd, n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


class LookFeed:
    """The thread that serves one stage's look: reads each small picture from `tap_fd`, finds the people, renders the look and writes the layer to `layer_fd`, one for one, so the stage's
    two inputs stay in step for ever. `beat()` -> (phase or None, level 0..1); `params()` -> the filter's settings ({"strength", "amount"...}). When the stage's ffmpeg ends the read ends and so does this.
    `mask_fn` is people.mask unless a test gives its own. `stats` keeps the average milliseconds and CPU per picture (what the look costs the Mac)."""

    def __init__(self, kind: str, tap_fd: int, layer_fd: int, beat: Callable[[], Tuple[Optional[float], float]], params: Callable[[], dict],
                 mask_fn: Optional[Callable] = None, log: Callable = lambda *a: None, stall_s: float = STALL_S):
        from . import people
        self.look = Look(kind)
        self.tap_fd, self.layer_fd, self.beat, self.params = tap_fd, layer_fd, beat, params
        self.mask_fn = mask_fn or people.mask
        self.log = log
        self.stall_s = stall_s
        self.frames = 0
        self.ms = 0.0
        self.cpu_ms = 0.0
        self.no_people = 0                              # pictures where Vision gave nothing
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="look-feed")

    def start(self):
        self.thread.start()
        return self

    def _write(self, layer: bytes):
        view = memoryview(layer)
        while len(view):
            n = os.write(self.layer_fd, view)
            view = view[n:]

    def _run(self):
        """One layer for each small picture, so the stage's two inputs stay in step. If the small pictures stop for STALL_S (the camera dropped frames: ffmpeg's blend then waits
        for a layer whose picture is stuck behind it, and the program froze in testing) an extra layer goes out in its place and the same number of later pictures are skipped, which
        puts the two back in step."""
        last = time.monotonic()
        owed = 0
        prev = blank_layer()
        try:
            for _ in range(LOOK_PRIME):                 # ffmpeg builds its graph only when every input has had a first picture, and the small pictures come out of that graph (see filters.LOOK_PRIME)
                self._write(blank_layer())
            while not self.stop.is_set():
                ready, _, _ = select.select([self.tap_fd], [], [], self.stall_s)
                if not ready:
                    if owed < MAX_OWED:
                        self._write(prev)
                        owed += 1
                    continue
                raw = _read_exact(self.tap_fd, TAP_BYTES)
                if raw is None:
                    break
                if owed:
                    owed -= 1                           # its layer was sent already
                    continue
                t0, c0 = time.monotonic(), time.thread_time()
                try:
                    p = self.params()
                    if p is None:                       # the look is switched off: a blank layer, nothing spent on finding people
                        layer = blank_layer()
                        last = time.monotonic()
                    else:
                        pic = np.frombuffer(raw, np.uint8).reshape(LOOK_H, LOOK_W, 3)
                        m = self.mask_fn(pic)
                        if m is None:
                            self.no_people += 1
                        phase, level = self.beat() if p.get("bounce", True) else (0.18, 0.6)      # Beat Bounce off: a calm steady glow, no beat to follow
                        now = time.monotonic()
                        layer = self.look.render(m, phase, level, float(p.get("strength", 0.7)), now - last, float(p.get("amount", 0.5)), pic).tobytes()
                        last = now
                except Exception as e:                  # a bad picture must not end the look: send the people-less layer
                    try:
                        self.log("look: a picture failed: %r" % (e,))        # (one plain string: the app's logger takes no keywords)
                    except Exception:
                        pass
                    layer = blank_layer()
                prev = layer
                self.frames += 1                        # (counted before the write: whoever reads the layer may look at the count at once)
                self.ms += ((time.monotonic() - t0) * 1000 - self.ms) * 0.1 if self.frames > 1 else (time.monotonic() - t0) * 1000
                self.cpu_ms += ((time.thread_time() - c0) * 1000 - self.cpu_ms) * 0.1 if self.frames > 1 else (time.thread_time() - c0) * 1000
                self._write(layer)
        except (OSError, ValueError):
            pass
        finally:
            for fd in (self.tap_fd, self.layer_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def close(self):
        self.stop.set()

    def status(self) -> Dict[str, float]:
        return {"frames": self.frames, "ms": round(self.ms, 1), "cpu_ms": round(self.cpu_ms, 1), "no_people": self.no_people}
