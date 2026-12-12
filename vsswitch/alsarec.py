"""Record the mixer's channels from the shared ALSA capture, one 24-bit WAV per channel, with ffmpeg as a child process (2026-12-11).

The lights used to send every channel to the video app over UDP (stage_lighting's VST2 tap), which cost the lights about a fifth of a core
and tied the recording to the lights being up. With ALSA's dsnoop (`desk_shared`, set up in /etc/asound.conf) both programs read the
same USB capture, so the recording needs nothing from the lights. One ffmpeg reads the 32 channels and writes the wanted ones to their own
files, all from the same samples, so the channels stay lined up. Python only starts, watches and stops it.

  - files are `ChNN.wav.part` while recording and `ChNN.wav` after Stop, like vsswitch/multitrack.py, so everything after it (the Files
    sheet, the show-mix mux, the Mac) sees the same names. ffmpeg writes WAV sizes only when it ends cleanly, so a thread rewrites them
    every `patch_s` seconds: a pulled plug leaves files that play up to the last patch.
  - when ffmpeg ends by itself (the USB card was unplugged, the device is busy) it is started again after `retry_s`. A run that
    recorded something is closed as it is and the next one writes `ChNN-2.wav`, `ChNN-3.wav` ... (a run that made nothing leaves no files).
  - it never opens the plain hardware device: that is single-reader and the lights hold it. Only the shared one."""
import os
import queue
import re
import shlex
import shutil
import struct
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional

from vsswitch import record as _record
from vsswitch.multitrack import default_name

CHECK_S = 5.0
HEADER_PROBE = 512                       # bytes read to find the WAV's "data" chunk


def wanted_channels(channels: int, first_channel: int = 1, protect=()) -> List[int]:
    """The 1-based mixer channels to record: from `first_channel` up, plus the protected ones (the show mix), none beyond the card."""
    return sorted({c for c in range(max(1, int(first_channel)), channels + 1)} | {int(c) for c in protect if 1 <= int(c) <= channels})


def build_args(device: str, channels: int, rate: int, wanted: List[int], outputs: Dict[int, str], input_args: Optional[List[str]] = None) -> List[str]:
    """ffmpeg's arguments (after the program): the shared device in, one mono 24-bit WAV out per wanted channel."""
    fc = ";".join(f"[0:a]pan=mono|c0=c{c - 1}[o{c}]" for c in wanted)
    src = input_args if input_args is not None else ["-f", "alsa", "-acodec", "pcm_s32le", "-sample_rate", str(rate), "-channels", str(channels), "-i", device]
    args = ["-hide_banner", "-loglevel", "error"] + src + ["-filter_complex", fc]
    for c in wanted:
        args += ["-map", f"[o{c}]", "-c:a", "pcm_s24le", "-f", "wav", outputs[c]]
    return args


def fix_wav_sizes(path: str) -> bool:
    """Write the RIFF and data sizes of a WAV whose writer has not finished it yet. False when it is not a WAV (nothing is changed)."""
    try:
        with open(path, "r+b") as fh:
            head = fh.read(HEADER_PROBE)
            if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return False
            i = head.find(b"data", 12)
            if i < 0:
                return False
            total = os.fstat(fh.fileno()).st_size
            fh.seek(4); fh.write(struct.pack("<I", min(0xFFFFFFFF, total - 8)))
            fh.seek(i + 4); fh.write(struct.pack("<I", min(0xFFFFFFFF, max(0, total - (i + 8)))))
        return True
    except OSError:
        return False


def _data_bytes(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            head = fh.read(HEADER_PROBE)
        i = head.find(b"data", 12)
        return max(0, os.path.getsize(path) - (i + 8)) if i >= 0 else 0
    except OSError:
        return 0


class AlsaRecorder:
    def __init__(self, device: str = "desk_shared", ffmpeg_cmd="ffmpeg", rate: int = 48000, channels: int = 32, protect=(), first_channel: int = 1,
                 mount_ok: Optional[Callable[[str], bool]] = None, free: Callable[[str], int] = lambda p: shutil.disk_usage(p).free,
                 floor_bytes: int = 20 * 10 ** 9, allow_root: bool = False, retry_s: float = 2.0, patch_s: float = 2.0, input_args: Optional[List[str]] = None,
                 log: Callable = lambda *a: None, name: Callable[[int, int], str] = default_name):
        self.device, self.rate, self.channels = device, rate, channels
        self.ffmpeg_cmd = shlex.split(ffmpeg_cmd) if isinstance(ffmpeg_cmd, str) else list(ffmpeg_cmd)
        self.protect, self.first_channel = tuple(protect), first_channel
        self.allow_root = allow_root
        self.mount_ok = mount_ok or (lambda p: _record.mount_ok(p, self.allow_root))
        self.free, self.floor, self.retry_s, self.patch_s, self.log, self.name = free, floor_bytes, retry_s, patch_s, log, name
        self.input_args = input_args                         # tests and trials: another source in place of the shared device
        self.lock = threading.Lock()
        self.folder, self.running = "", False
        self.restarts, self.last_error, self.segments = 0, "", 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._outs: Dict[int, str] = {}
        self._banked, self._stopped_why = 0, ""

    # --- control ------------------------------------------------------------------------------------------------------------------
    def start(self, folder: str) -> str:
        """Record into `folder`. "" = recording, else why not."""
        self.stop()
        parent = os.path.dirname(os.path.abspath(folder))
        if not os.path.isdir(parent):
            return "recording folder not found: is the drive plugged in and mounted?"
        if not self.mount_ok(parent):
            return "no recording drive: the audio is not recording"
        try:
            if self.free(parent) < self.floor:
                return "not enough space on the recording drive"
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            return f"cannot create the audio folder: {e}"
        with self.lock:
            self.folder, self.running = folder, True
            self.restarts, self.last_error, self.segments = 0, "", 0
            self._outs, self._banked, self._stopped_why = {}, 0, ""
            self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="alsarec")
        self._thread.start()
        self.log("alsa audio: recording from", self.device, "into", folder)
        return ""

    def stop(self):
        with self.lock:
            th, was = self._thread, self.running
            self._stop.set()
        if th is not None:
            th.join(timeout=20)
        with self.lock:
            self.running = False
            self._thread = None
        if was:
            try:
                if os.path.isdir(self.folder) and not os.listdir(self.folder):
                    os.rmdir(self.folder)                              # nothing arrived: no empty folder left to explain
            except OSError:
                pass

    def status(self) -> dict:
        """The same keys the UDP recorder gives, so the app's health check reads either: `received` grows while sound is being written."""
        with self.lock:
            outs = list(self._outs.values())
            banked = self._banked
            out = {"running": self.running, "folder": self.folder, "source": "alsa", "device": self.device, "restarts": self.restarts,
                   "segments": self.segments, "last_error": self.last_error, "gaps": self.restarts, "stopped": self._stopped_why,
                   "channels": wanted_channels(self.channels, self.first_channel, self.protect)}
        size = 0
        for f in outs:
            try:
                size += os.path.getsize(f)
            except OSError:
                pass
        out["received"] = banked + size
        return out

    # --- the child ----------------------------------------------------------------------------------------------------------------
    def _run(self):
        part = 1
        wanted = wanted_channels(self.channels, self.first_channel, self.protect)
        while not self._stop.is_set():
            outs = {c: os.path.join(self.folder, self.name(c, part) + ".part") for c in wanted}
            with self.lock:
                self._outs = outs
            try:
                p = subprocess.Popen(self.ffmpeg_cmd + build_args(self.device, self.channels, self.rate, wanted, outs, self.input_args), stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
            except OSError as e:
                self._note(f"cannot start ffmpeg: {e}")
                if self._stop.wait(self.retry_s):
                    break
                continue
            self._proc = p
            err: "queue.Queue" = queue.Queue()
            threading.Thread(target=lambda: [err.put(l) for l in iter(p.stderr.readline, b"")], daemon=True).start()
            last_patch = last_check = time.monotonic()
            while p.poll() is None and not self._stop.is_set():
                time.sleep(0.05)
                now = time.monotonic()
                if now - last_patch >= self.patch_s:
                    last_patch = now
                    for f in outs.values():
                        fix_wav_sizes(f)
                if now - last_check >= CHECK_S:
                    last_check = now
                    try:
                        if self.free(os.path.dirname(os.path.abspath(self.folder))) < self.floor:
                            self._note("stopped: not enough space on the recording drive")
                            self._stopped_why = "not enough space on the recording drive"
                            self._stop.set()
                    except OSError:
                        pass
            self._end(p)
            self._proc = None
            lines = []
            while not err.empty():
                lines.append(err.get().decode("utf-8", "replace").strip())
            with self.lock:
                self._banked += sum(os.path.getsize(f) for f in outs.values() if os.path.exists(f))
            recorded = self._finish(outs)
            with self.lock:
                self._outs = {}
            if self._stop.is_set():
                break
            with self.lock:
                self.restarts += 1
            self._note((lines[-1] if lines else f"ffmpeg ended ({p.returncode})")[:200])
            if recorded:
                part += 1
                with self.lock:
                    self.segments += 1
            if self._stop.wait(self.retry_s):
                break
        with self.lock:
            self.running = False

    def _note(self, why: str):
        with self.lock:
            self.last_error = why
        self.log("alsa audio:", why)

    def _end(self, p: subprocess.Popen):
        """Let ffmpeg finish its files (a q on its input), then insist."""
        if p.poll() is None:
            try:
                p.stdin.write(b"q\n"); p.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    p.kill(); p.wait()
        for s in (p.stdin, p.stderr):
            try:
                s.close()
            except OSError:
                pass

    def _finish(self, outs: Dict[int, str]) -> bool:
        """Close one run's files: fix the sizes, rename `.part` away, delete the empty ones. True when any held sound."""
        got = False
        for part_path in outs.values():
            if not os.path.exists(part_path):
                continue
            if _data_bytes(part_path) <= 0:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
                continue
            fix_wav_sizes(part_path)
            try:
                os.replace(part_path, part_path[:-len(".part")])
                got = True
            except OSError:
                pass
        return got


class ChosenRecorder:
    """What the app holds as `multitrack`: the UDP recorder and the ALSA one, the first `source()` says is in use for each show
    ("udp" the default, "alsa", or "both" to record side by side and compare: the ALSA files then go to "<show> Audio ALSA").
    It answers like either: start/stop/status, and `protect` / `first_channel` reach both."""

    def __init__(self, udp, alsa, source: Callable[[], str] = lambda: "udp"):
        self.udp, self.alsa, self.source = udp, alsa, source
        self._src = "udp"

    @property
    def protect(self):
        return self.udp.protect

    @protect.setter
    def protect(self, v):
        self.udp.protect = v; self.alsa.protect = v

    @property
    def first_channel(self):
        return self.udp.first_channel

    @first_channel.setter
    def first_channel(self, v):
        self.udp.first_channel = v; self.alsa.first_channel = v

    def start(self, folder: str) -> str:
        src = str(self.source() or "udp")
        self._src = src if src in ("udp", "alsa", "both") else "udp"
        if self._src == "alsa":
            self.udp.stop()
            return self.alsa.start(folder)
        why = self.udp.start(folder)
        if self._src == "both":
            why_alsa = self.alsa.start(folder + " ALSA")             # a trial beside the recording of record: its trouble is in its own status
            if why_alsa:
                log = getattr(self.alsa, "log", None)
                if log is not None:
                    log("alsa audio: did not start (" + folder + " ALSA):", why_alsa)
        else:
            self.alsa.stop()
        return why

    def stop(self):
        self.udp.stop(); self.alsa.stop()

    def status(self) -> dict:
        st = dict((self.alsa if self._src == "alsa" else self.udp).status())
        st["source"] = self._src
        if self._src == "both":
            st["alsa"] = self.alsa.status()
        return st
