"""A sound input of the Mac's own for the beat (2026-12-21), so the pulses work without the lights app: when no show sound arrives from the lights, the pulsing effects listen
to the best sound input the Mac has. Order (copied from itunes_visualizer/audio.py): a mixer, an aux USB card, a loopback device (BlackHole and the like: macOS cannot record its
own output without one), the Mac's microphone. The microphone only hears music playing in the room.

`rank`/`pick` are pure (tested without hardware). `MacInput` opens the chosen input as 48 kHz stereo int16 and hands blocks to `on_block`; it is opened only while an effect is
waiting for a beat and no lights sound is coming, never at launch (macOS asks for microphone permission the first time)."""
import os
import subprocess
import sys
import threading
import time
from typing import Callable, List, Optional

_MIXERS = ("ui24", "xr18", "x32", "l-12", "scarlett", "motu", "behringer", "presonus", "mixer")
_LOOPBACK = ("blackhole", "loopback", "soundflower", "aggregate", "multi-output")
ORDER = ("mixer", "aux", "mac-output", "mac-mic", "other")
TAP_NAME = "Computer output (what this Mac plays)"
RATE = 48000


def classify(name: str, channels: int) -> str:
    n = name.lower()
    if any(k in n for k in _LOOPBACK):
        return "mac-output"
    if ("macbook" in n and "microphone" in n) or n.strip() in ("built-in microphone",):
        return "mac-mic"
    if any(k in n for k in _MIXERS) or channels >= 8:
        return "mixer"
    if "usb" in n:
        return "aux"
    return "other"


def rank(devices: List[dict]) -> List[dict]:
    """devices: dicts with index, name, channels (in). Those with an input, tagged with their kind, best first."""
    out = [dict(d, kind=classify(d["name"], d["channels"])) for d in devices if d["channels"] >= 1]
    out.sort(key=lambda d: (ORDER.index(d["kind"]), d["index"]))
    return out


def list_inputs() -> List[dict]:
    import sounddevice as sd
    return rank([{"index": i, "name": d["name"], "channels": d["max_input_channels"]} for i, d in enumerate(sd.query_devices())])


class MacInput:
    """The best sound input, as 48 kHz stereo int16 blocks to `on_block(bytes)` (called from the audio thread: it must not wait)."""

    def __init__(self, on_block: Callable[[bytes], None]):
        self.on_block = on_block
        self.name: Optional[str] = None
        self.error: Optional[str] = None
        self._stream = None

    def start(self) -> bool:
        try:
            import numpy as np
            import sounddevice as sd
            devs = list_inputs()
            if not devs:
                self.error = "this Mac has no sound input"
                return False
            d = devs[0]
            ch = min(2, d["channels"])

            def cb(indata, frames, t, status):
                a = indata if ch == 2 else np.repeat(indata, 2, axis=1)
                self.on_block(np.ascontiguousarray(a).tobytes())

            self._stream = sd.InputStream(device=d["index"], channels=ch, samplerate=RATE, blocksize=960, dtype="int16", callback=cb)
            self._stream.start()
            self.name, self.error = d["name"], None
            return True
        except Exception as e:                         # no permission, no device, a busy device: the effect just waits
            self.error = str(e) or e.__class__.__name__
            self._stream = None
            return False

    def stop(self):
        s, self._stream, self.name = self._stream, None, None
        if s is not None:
            try:
                s.stop(); s.close()
            except Exception:
                pass


def tap_helper_path() -> Optional[str]:
    """The app's Computer output helper (Contents/MacOS/steezy-tap, built by make_app.sh: what this Mac plays, no cable and no microphone), or None. STEEZY_TAP overrides (tests)."""
    env = os.environ.get("STEEZY_TAP")
    if env:
        return env if os.access(env, os.X_OK) else None
    if sys.platform != "darwin":
        return None
    here = os.path.dirname(os.path.abspath(sys.executable))
    for d in (here, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "MacOS"), os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "MacOS")):
        cand = os.path.join(d, "steezy-tap")
        if os.access(cand, os.X_OK):
            return cand
    return None


class TapInput:
    """What this Mac plays, from the app's helper: float32 stereo on its stdout after one header line, handed on as 48 kHz stereo int16 blocks like MacInput. If the helper
    runs but only ever delivers silence (macOS has not been told to allow System Audio Recording) `heard` stays False; the caller then falls back to the microphone."""

    def __init__(self, on_block: Callable[[bytes], None], path: Optional[str] = None):
        self.on_block = on_block
        self.path = path or tap_helper_path()
        self.name: Optional[str] = None
        self.error: Optional[str] = None
        self.heard = False
        self.started_at = 0.0
        self._proc: Optional[subprocess.Popen] = None

    def start(self) -> bool:
        if not self.path:
            self.error = "this Mac cannot share what it plays"
            return False
        try:
            self._proc = subprocess.Popen([self.path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            head = self._proc.stdout.readline().decode("ascii", "replace")
            if not head.startswith("STEEZYTAP"):
                raise RuntimeError("the output helper did not start")
            rate = int(dict(kv.split("=") for kv in head.split()[1:] if "=" in kv).get("rate", "48000"))
        except Exception as e:
            self.error = str(e) or e.__class__.__name__
            self.stop()
            return False
        self.name, self.error, self.started_at = TAP_NAME, None, time.monotonic()
        threading.Thread(target=self._pump, args=(self._proc, rate), daemon=True, name="beat-tap-input").start()
        return True

    def _pump(self, proc, rate: int):
        import numpy as np
        want = 960 * 8                                    # bytes of float32 stereo per 960 frames
        buf = b""
        try:
            while proc.poll() is None:
                chunk = proc.stdout.read(want - len(buf))
                if not chunk:
                    break
                buf += chunk
                if len(buf) < want:
                    continue
                a = np.frombuffer(buf, dtype="<f4").reshape(-1, 2)
                buf = b""
                if float(np.max(np.abs(a))) > 1e-4:
                    self.heard = True
                if rate != 48000:
                    n = int(len(a) * 48000 / rate)
                    a = np.stack([np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a[:, c]) for c in (0, 1)], axis=1)
                self.on_block((np.clip(a, -1.0, 1.0) * 32767).astype("<i2").tobytes())
        except Exception as e:
            self.error = str(e) or e.__class__.__name__

    def silent_for_good(self, after_s: float = 5.0) -> bool:
        """Running for a while and never heard a thing: it is being refused, not just quiet."""
        return self._proc is not None and not self.heard and time.monotonic() - self.started_at > after_s

    def stop(self):
        p, self._proc, self.name = self._proc, None, None
        if p is not None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
