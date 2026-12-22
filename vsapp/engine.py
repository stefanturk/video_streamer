"""Engine: receives the angles (phones over SRT, looping clips), runs the vsswitch Switcher, fans the single MPEG-TS out to sinks
(HDMI player, optional stream-out command). Output mode `neither` stops all receiving: pure diagnostics, almost no CPU."""
import collections
import glob
import os
import queue
import shlex
import socket
import subprocess
import sys
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Set

from vsswitch.core import Switcher
from .lagprobe import ArrivalBacklog, FrameCounter, GapCounter, parse_progress, pts_hold_s, stage_lag_s
from vsswitch.run import file_reader, listener_cmd, pull_reader, srt_reader, webcam_reader

OUTPUTS = ("hdmi", "stream", "both", "neither")
FILTERS_SIZE = (1920, 1080)  # looks adapt to the picture's own size; this only says "looks are in the graph"
MUX_FLOOR_S = 0.1          # the mux's own hold with picture and sound aligned (Pi lab, 2026-11-30: 0.077 s)


class Sink:
    """Pipes TS bytes to a subprocess (or discards them). Never blocks the switcher: if the consumer is slow, packets are dropped."""

    def __init__(self, name: str, cmd: Optional[str], ready: Optional[Callable[[], bool]] = None, ready_every: float = 2.0):
        self.name, self.cmd = name, cmd
        self.ready, self.ready_every = ready, ready_every      # e.g. "is a TV plugged in?"; not ready = discard, no player
        self._ready_at, self._ready_ok = 0.0, True
        self.q: "queue.Queue" = queue.Queue(maxsize=400)
        self.dropped = 0
        self.bytes = 0
        self.q_bytes = 0                       # bytes waiting in q (health: how far behind the player's queue is)
        self.respawns = 0                      # the player died and was started again (not its first start)
        self.on_respawn: Callable[[str], None] = lambda name: None
        self.frames = FrameCounter()           # video frames handed to the player (health)
        self.frames_out: Optional[int] = None  # frames the player says it has written (-progress), this process
        self._frames_base = 0                  # self.frames.frames when this process started
        self._spawned = 0
        self.proc: Optional[subprocess.Popen] = None
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None

    def start(self):
        self.stop.clear()
        self.thread = threading.Thread(target=self._run, daemon=True); self.thread.start()

    def close(self):
        self.stop.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def write(self, data: bytes):
        try:
            self.q.put_nowait(data)
            self.q_bytes += len(data)
        except queue.Full:
            self.dropped += 1

    @property
    def reports_progress(self) -> bool:
        return bool(self.cmd) and "-progress pipe:1" in self.cmd

    def lag_s(self) -> Optional[float]:
        """Seconds of picture inside the player process (given to it, not yet written out). None if it does not report."""
        if self.frames_out is None or self.proc is None:
            return None
        return stage_lag_s(self.frames.frames - self._frames_base, self.frames_out)

    def _spawn(self):
        prog = self.reports_progress
        self._frames_base, self.frames_out = self.frames.frames, None
        self.proc = subprocess.Popen(shlex.split(self.cmd), stdin=subprocess.PIPE, stdout=subprocess.PIPE if prog else subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self._spawned += 1
        if self._spawned > 1:
            self.respawns += 1
            self.on_respawn(self.name)
        if prog:
            threading.Thread(target=self._progress, args=(self.proc,), daemon=True).start()

    def _progress(self, proc):
        for line in proc.stdout:
            n = parse_progress(line)
            if n is not None and proc is self.proc:
                self.frames_out = n

    def _run(self):
        while not self.stop.is_set():
            try:
                data = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            self.q_bytes = max(0, self.q_bytes - len(data))
            self.bytes += len(data)
            if not self.cmd:
                continue
            if not self._is_ready():
                if self.proc is not None and self.proc.poll() is None:      # switched off (or the TV went): stop the player, free its CPU
                    self.proc.kill()
                    self.proc = None
                continue
            try:
                if self.proc is None or self.proc.poll() is not None:
                    self._spawn()
                self.proc.stdin.write(data); self.proc.stdin.flush()
                self.frames.feed(data)
            except (BrokenPipeError, OSError, ValueError):
                self.proc = None
                time.sleep(1.0)          # player died (or was closed): restart it a second later


    def _is_ready(self) -> bool:
        if self.ready is None:
            return True
        now = time.monotonic()
        if now >= self._ready_at:
            self._ready_at = now + self.ready_every
            try:
                self._ready_ok = bool(self.ready())
            except Exception:
                self._ready_ok = True
        return self._ready_ok


def hdmi_connected(drm_dir: str = "/sys/class/drm") -> bool:
    """True if any HDMI connector reports a TV. With no DRM (the Mac) always True, so mpv opens its window.
    Without this, mpv on a Pi with nothing plugged in dies at once and was restarted every second (~90% CPU bursts)."""
    try:
        names = [n for n in os.listdir(drm_dir) if "HDMI" in n]
    except OSError:
        return True
    if not names:
        return True
    for n in names:
        try:
            with open(os.path.join(drm_dir, n, "status")) as fh:
                if fh.read().strip() == "connected":
                    return True
        except OSError:
            pass
    return False


# health: the player reports how many frames it has written, twice a second, on stdout (Sink reads it); frames given minus frames
# written = the picture it is holding
PROGRESS = "-stats_period 0.5 -progress pipe:1"


def hls_cmd(hls_dir: str, ffmpeg: str = "ffmpeg") -> str:
    """Program TS on stdin -> live HLS (1 s segments, no re-encode) for /watch and the iPad program view."""
    d = shlex.quote(hls_dir.rstrip("/"))
    return (f"{ffmpeg} -hide_banner -nostdin -loglevel error {PROGRESS} -fflags +genpts -f mpegts -i - -c copy -f hls -hls_time 1 "
            f"-hls_list_size 6 -hls_flags delete_segments+omit_endlist+independent_segments+temp_file+program_date_time "
            f"-hls_segment_filename {d}/seg%06d.ts {d}/index.m3u8")


def webrtc_cmd(srt_base: str, path: str = "program", ffmpeg: str = "ffmpeg") -> str:
    """Program TS on stdin -> MediaMTX over local SRT (no re-encode). MediaMTX serves it as WebRTC (WHEP) for the iPad's
    near-live preview (~0.3 s, vs 2-3 s for HLS)."""
    if srt_base.startswith("udp://"):            # the Mac: no libsrt in Homebrew ffmpeg, MediaMTX listens for UDP MPEG-TS
        url = shlex.quote(f"{srt_base.rstrip('/')}?pkt_size=1316")
    else:
        url = shlex.quote(f"{srt_base.rstrip('/')}?streamid=publish:{path}&pkt_size=1316&latency=20000")
    # WebRTC has no AAC: the show's sound goes on as Opus (a program without sound just has nothing to convert). -muxdelay 0 and
    # -flush_packets 1: ffmpeg's default 0.7 s mux delay sent the sound in ~0.1 s lumps, and a browser playing with sound holds the
    # picture back to match it (Pi lab 2026-11-30: sound held 0.245 s -> 0.148 s; the picture's 0.145 s is unchanged).
    return (f"{ffmpeg} -hide_banner -nostdin -loglevel error {PROGRESS} -fflags +genpts -f mpegts -i - -c:v copy -c:a libopus -b:a 128k "
            f"-ar 48000 -flush_packets 1 -muxdelay 0 -f mpegts {url}")


def mux_cmd(ffmpeg: str, audio_fd: int) -> str:
    """The switcher's program (video only, continuous timestamps) on stdin + the show's sound (48 kHz stereo s16, paced by the
    Relay) on `audio_fd` -> one TS with both on stdout. The video is copied; the sound becomes AAC behind a safety limiter.
    Interleaving is capped at 0.5 s so a hiccup on one side never holds the other back for long."""
    # -probesize/-analyzeduration: the video is a live feed. With ffmpeg's default probing (5 MB / 5 s) the mux sat waiting to
    # identify it and gave out only the sound, so the program had no picture (seen on the Pi, 2026-11-22). The stream's own
    # PAT/PMT and in-band SPS/PPS say all a stream copy needs, so look at the first few packets only.
    return (f"{ffmpeg} -hide_banner -nostdin -loglevel error -fflags +genpts+nobuffer -probesize 32768 -analyzeduration 0 -f mpegts -i pipe:0 "
            f"-f s16le -ar 48000 -ac 2 -i pipe:{audio_fd} -map 0:v -map 1:a -c:v copy "
            f"-af alimiter=limit=0.97:level=false -c:a aac -b:a 160k -max_interleave_delta 500000 -flush_packets 1 "
            f"-muxdelay 0 -muxpreload 0 -f mpegts pipe:1")


class AudioMux:
    """Sits between the switcher and the sinks when the show has sound: video in (write), the Relay's sound in through a pipe,
    the muxed TS out to `out`. Restarts its ffmpeg if it dies; never blocks the switcher (a full queue drops)."""

    def __init__(self, relay, ffmpeg: str, out: Callable[[bytes], None], window_s: float = 6.0, min_in_bytes: int = 300_000,
                 log: Callable = lambda *a: None, startup_grace_s: float = 15.0):
        self.relay, self.ffmpeg, self.out = relay, ffmpeg, out
        # 2026-11-29, no sound after a boot: a busy Pi's ffmpeg takes a few seconds to give out its first bytes, the first window judged
        # it broken, and the outputs opened on the bypassed, video-only stream (they never pick up a sound track that appears later).
        # So no judging in a fresh mux's first startup_grace_s, and on_bypass(state) is told whenever bypass flips (the engine then
        # restarts the outputs, so they open again on the stream as it now is).
        self.startup_grace_s = startup_grace_s
        self._proc_t0 = time.monotonic()
        self.on_bypass: Callable[[bool], None] = lambda on: None
        self.q: "queue.Queue" = queue.Queue(maxsize=400)
        self.stop = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.restarts = 0
        self.dropped = 0
        self.q_bytes = 0
        self.frames_in, self.frames_out = FrameCounter(), FrameCounter()     # health: picture held inside the mux
        self._base_in = self._base_out = 0
        self._first_in_pts: Optional[int] = None    # this process's first picture time: its output clock starts there (lag_s)
        # The picture must never depend on the sound. Every window_s we compare what went in with what came out: video in (at least
        # min_in_bytes of it) but little out means the mux is swallowing the picture, so `bypassed` is set and the engine sends the
        # video straight to the sinks. The mux keeps running (its output is dropped) and takes over again once it is healthy.
        self.window_s, self.min_in_bytes, self.log = window_s, min_in_bytes, log
        self.bypassed = False
        self._in = self._out = 0
        self._w0 = time.monotonic()
        # Diagnostics (2026-11-29, the /watch dropouts): how unevenly the picture reaches the mux and how long the mux makes us wait
        # to take it. The mux paces the sound by the picture's timing, so a gap here is where the sound backs up.
        from .showaudio import WindowMax
        self.bypasses = 0
        self.in_gap_ms = WindowMax()       # longest wait between two pieces of picture handed to the mux
        self.in_write_ms = WindowMax()     # longest time one write into the mux's stdin took
        self.out_gap_ms = WindowMax()      # longest wait between two pieces of muxed output
        self._last_in = None
        # Does the picture handed to the mux run at real time? (2026-11-29: in Off Air the video queued in front of the mux kept growing.)
        # Every ~1 s: (wall clock, picture seconds so far, summed from the frames' PTS steps). A step over 5 s or backwards is a jump,
        # counted and not added. rate = picture seconds / real seconds over the last ~30 s; above 1 the sound (real time) can't keep up.
        self._pts_hist: "collections.deque" = collections.deque(maxlen=40)
        self._pts_prev: Optional[int] = None
        self._pts_sum = 0.0
        self.pts_jumps = 0

    def _note_pts(self):
        pts = self.frames_in.last_pts
        if pts is None:
            return
        now = time.monotonic()
        if self._pts_hist and now - self._pts_hist[-1][0] < 1.0:
            return
        if self._pts_prev is not None:
            d = ((pts - self._pts_prev) & ((1 << 33) - 1)) / 90000.0
            if d > 5.0:
                self.pts_jumps += 1
            else:
                self._pts_sum += d
        self._pts_prev = pts
        self._pts_hist.append((now, self._pts_sum))

    def pts_rate(self) -> Optional[float]:
        h = list(self._pts_hist)
        if len(h) < 10:
            return None
        (t0, p0), (t1, p1) = h[0], h[-1]
        return round((p1 - p0) / (t1 - t0), 4) if t1 > t0 else None

    def status(self) -> dict:
        return {"bypassed": self.bypassed, "bypasses": self.bypasses, "restarts": self.restarts, "dropped": self.dropped,
                "q_bytes": self.q_bytes, "q_items": self.q.qsize(), "in_gap_max_ms": round(self.in_gap_ms.value()),
                "in_write_max_ms": round(self.in_write_ms.value()), "out_gap_max_ms": round(self.out_gap_ms.value()),
                "pts_rate": self.pts_rate(), "pts_jumps": self.pts_jumps, "frames_in": self.frames_in.frames - self._base_in,
                "frames_out": self.frames_out.frames - self._base_out}

    def start(self):
        self.stop.clear()
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        self.stop.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()

    def write(self, data: bytes):
        self._in += len(data)
        if time.monotonic() - self._w0 >= self.window_s:
            self._judge()
        try:
            self.q.put_nowait(data)
            self.q_bytes += len(data)
        except queue.Full:
            self.dropped += 1

    def lag_s(self) -> Optional[float]:
        """Picture held inside the mux (s). From the timestamps when known: counting frames also counted the ~1 s ffmpeg throws away
        while starting, for the whole run (2026-11-30)."""
        if self.proc is None:
            return None
        h = pts_hold_s(self._first_in_pts, self.frames_in.last_pts, self.frames_out.last_pts)
        if h is not None:
            return h
        return stage_lag_s(self.frames_in.frames - self._base_in, self.frames_out.frames - self._base_out)

    def _judge(self):
        """End of a window: is the mux giving out about as much as it was given? (Video is ~all of the input; the sound is a few %.)"""
        got_in, got_out = self._in, self._out
        self._in = self._out = 0; self._w0 = time.monotonic()
        if got_in < self.min_in_bytes:
            return                                          # no picture coming in: nothing to judge
        healthy = got_out >= 0.4 * got_in
        if not healthy and not self.bypassed:
            if time.monotonic() - self._proc_t0 < self.startup_grace_s:
                return                                      # a fresh mux still starting up: not broken yet
            self.bypassed = True
            self.bypasses += 1
            self.log(f"show sound: the mux took {got_in // 1000} kB of picture and gave {got_out // 1000} kB: sending the video straight, without the sound")
            self._tell_bypass(True)
        elif healthy and self.bypassed:
            self.bypassed = False
            self.log("show sound: the mux works again: the sound is back in the program")
            self._tell_bypass(False)

    def _tell_bypass(self, on: bool):
        try:
            self.on_bypass(on)
        except Exception:
            pass

    def _run(self):
        while not self.stop.is_set():
            r, w = os.pipe()
            try:
                self.proc = subprocess.Popen(shlex.split(mux_cmd(self.ffmpeg, r)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, pass_fds=(r,))
            except OSError:
                os.close(r); os.close(w); time.sleep(1.0); continue
            os.close(r)
            self._proc_t0 = time.monotonic()
            self._base_in, self._base_out = self.frames_in.frames, self.frames_out.frames
            self._first_in_pts = None; self.frames_out.last_pts = None
            done = threading.Event()
            threading.Thread(target=self._read, args=(self.proc, done), daemon=True).start()
            threading.Thread(target=self._sound, args=(w, done), daemon=True).start()
            try:
                while not self.stop.is_set() and not done.is_set() and self.proc.poll() is None:
                    try:
                        data = self.q.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    self.q_bytes = max(0, self.q_bytes - len(data))
                    t0 = time.monotonic()
                    if self._last_in is not None:
                        self.in_gap_ms.add((t0 - self._last_in) * 1000.0)
                    self.proc.stdin.write(data); self.proc.stdin.flush()
                    self._last_in = time.monotonic()
                    self.in_write_ms.add((self._last_in - t0) * 1000.0)
                    self.frames_in.feed(data)
                    if self._first_in_pts is None:
                        self._first_in_pts = self.frames_in.last_pts
                    self._note_pts()
            except (BrokenPipeError, OSError, ValueError):
                pass
            done.set()
            if self.stop.is_set():
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                return
            if self.proc.poll() is None:
                self.proc.kill()
            self.restarts += 1
            time.sleep(1.0)

    def _read(self, proc, done: threading.Event):
        last = None
        while True:
            chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(65536)
            if not chunk:
                break
            now = time.monotonic()
            if last is not None:
                self.out_gap_ms.add((now - last) * 1000.0)
            last = now
            self._out += len(chunk)
            self.frames_out.feed(chunk)
            if not self.bypassed:
                self.out(chunk)
        done.set()

    def _sound(self, w: int, done: threading.Event):
        def write(b):
            if done.is_set():
                raise BrokenPipeError
            os.write(w, b)
        try:
            self.relay.pump(write, done)
        except OSError:
            pass
        finally:
            try:
                os.close(w)
            except OSError:
                pass


def port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class _Gated:
    """A reader's view of the frame queue: once its stop event is set, its frames are dropped, so a restarted source never
    mixes frames from the old reader (the old logo) with the new one."""

    def __init__(self, q, stop: threading.Event):
        self.q, self.stop = q, stop

    def put(self, item):
        if not self.stop.is_set():
            self.q.put(item)


class Engine:
    def __init__(self, ffmpeg_cmd: str = "ffmpeg", hold: float = 6.0, hdmi_cmd: Optional[str] = None,
                 stream_cmd: Optional[str] = None, dead_after: float = 2.0, log: Callable = lambda *a: None,
                 sim_files: Optional[Dict[str, str]] = None, sim_start_delay: float = 0.4, srt_latency_ms: int = 80,
                 hls_dir: Optional[str] = None, hls_ffmpeg: str = "ffmpeg", webrtc_srt: Optional[str] = None,
                 webrtc_ready: Optional[Callable[[], bool]] = None, recorder=None, show_audio=None):
        self.ffmpeg_cmd, self.log = ffmpeg_cmd, log
        self.sim_files = sim_files or {}            # dev: a phone angle that replays a .ts file instead of listening on SRT
        self.sim_start_delay = sim_start_delay      # dev: how long a sim phone takes to start sending once told
        self.srt_latency_ms = srt_latency_ms
        self.usb_controls = {}                      # {"default": {...}, "<camera serial>": {...}}: the app fills it from settings.json
        self._tap_hold = False                      # while True the USB cameras' bytes do not reach the recorder (a size change is being settled)
        self.streaming: Set[str] = set()            # phones the Director wants sending (real phones are told via the uplink)
        self.sw = Switcher(hold=hold, dead_after=dead_after)
        self.sw.on_catchup = lambda lead: log(f"picture: {lead:.1f} s of it had piled up in front of the show sound; skipped ahead to the next keyframe to catch up")
        self.lock = threading.Lock()
        self.q: "queue.Queue" = queue.Queue(maxsize=3000)
        self.sources: Dict[str, dict] = {}          # name -> {kind, port|path}
        self.output = "neither"
        self.hdmi_mode = "auto"                   # "auto": the player runs when a TV is detected; "on": always; "off": never (2026-11-28)
        self.hdmi_force = False                    # 2026-11-26: run the HDMI player even when no TV is detected (the owner's setup never reads as a TV)
        self.hls_dir = hls_dir
        self.pull_ffmpeg = hls_ffmpeg               # guests are read with the local ffmpeg (RTSP from MediaMTX), not the SRT one
        self.sinks: Dict[str, Sink] = {"hdmi": Sink("hdmi", hdmi_cmd, ready=lambda: self.hdmi_mode == "on" or self.hdmi_force or (self.hdmi_mode == "auto" and hdmi_connected())), "stream": Sink("stream", stream_cmd)}
        if hls_dir:
            os.makedirs(hls_dir, exist_ok=True)
            self.sinks["hls"] = Sink("hls", hls_cmd(hls_dir, hls_ffmpeg))
        if webrtc_srt:                               # only while MediaMTX answers (its API port), so a missing one costs nothing
            self.sinks["webrtc"] = Sink("webrtc", webrtc_cmd(webrtc_srt, ffmpeg=hls_ffmpeg),
                                        ready=webrtc_ready or (lambda: port_open("127.0.0.1", 8889)), ready_every=5.0)
        self.hdmi_cmd, self.stream_cmd = hdmi_cmd, stream_cmd
        self._stops: Dict[str, threading.Event] = {}
        self._running = threading.Event()
        self._main: Optional[threading.Thread] = None
        self.frames_in = 0
        self.gaps: Dict[str, GapCounter] = {}          # each source's late frames: the phone card's "video is stuttering"
        self.arrival: Dict[str, ArrivalBacklog] = {}   # health: each source's frames arriving late against their own picture clock
        self.prog_bytes = 0                          # health: program bytes out of the switcher (its rate turns queued bytes into seconds)
        self.last_key: Dict[str, bytes] = {}        # usb / screen angle -> its latest keyframe (PAT/PMT + packets): the tile photo is decoded from it
        self.show_audio = show_audio                # showaudio.Relay or None: the show's sound, muxed into the program
        self.mux = AudioMux(show_audio, hls_ffmpeg, self._fan, log=log) if show_audio is not None else None
        if self.mux is not None:
            self.mux.on_bypass = lambda on: self.restart_outputs("the show sound " + ("left" if on else "came back to") + " the program")
        self.logo = None                            # overlay.LogoStage while a band's Logo switch is on: the corner logo on live cameras
        self._logo_key = None
        self._stage_lock = threading.RLock()         # the stage changes (new one beside the old, the switch) come from several threads
        self._disarm_timer = None
        self._next = None                            # a new stage being built beside the running one: it takes over at its first picture (no gap in the program)
        self._next_key = None
        self._logo_want = (None, None)               # the corner logo asked for (path, width)
        self.filter_sig: tuple = ()                   # the armed filter's settings that are baked into its graph (a change builds a new stage)
        self.filter_armed: Optional[str] = None       # the filter whose branch is in the stage's graph (nothing is computed for the others); None: no filter in the stage
        self.look_beat = lambda: (None, 0.0)           # () -> (the music's beat position 0..1 or None, how loud 0..1): the app sets it once the beat detector runs (the looks glow on the beat)
        self._beat_mode = False                       # the last choice was made while the app listens for the beat
        self.beat_filter: Optional[str] = None        # the pulsing filter waiting for the music's beat (chosen, but pulsing only when `pulse_filter` says); None: pulses are by tap
        self._f_on_id: Optional[str] = None           # the filter that is on now (a pulse that has run its course is no longer on)
        self.filter_want: tuple = (None, {})          # the latest filter asked for and its settings: a rebuilt stage starts with it
        self.gs_cfg: Optional[dict] = None           # green screen: {"on", "camera", "bg_source"|None, "bg_color", "key", "similarity", "blend"} (None: never used)
        self.fade_on = False                         # Fade cuts: a cut crossfades from the outgoing camera over ~1 s (Mac only)
        self.fade_armed = False                      # the stage has been built with the crossfade: it stays for the run
        self._gop: Dict[str, list] = {}              # per source, its frames since its last keyframe (what a fade starts the outgoing camera from)
        self._aux_override: Optional[str] = None     # the outgoing camera, while it is the second input
        self._gs_armed = False                       # the stage has been built with the green screen: it stays for the run
        self.aux_name: Optional[str] = None          # the source whose frames are also copied to the stage's second input (the green screen's background)
        self._black = None
        if recorder is not None:
            recorder.is_usb = lambda n: (self.sources.get(n) or {}).get("kind") == "usb"     # a plugged-in USB camera is known by what it is, not by its name
        self.recorder = recorder                    # vsswitch.record.Recorder or None: the bytes of every GUEST stream are tapped to it (phones are not: their 4K stays on the phone)

    def set_logo(self, path: Optional[str], width: Optional[int] = None):
        """The band's corner logo on live cameras: a transparent PNG, or None for no logo. The same path and width again changes nothing."""
        from .overlay import LOGO_WIDTH
        self._logo_want = (path, width or LOGO_WIDTH["1080p"])
        self._sync_stage()

    DISARM_S = 30.0                                  # an effect that has been off this long leaves the stage's graph (it costs picture-copying even when idle)

    def _schedule_disarm(self):
        with self._stage_lock:
            if self._disarm_timer is not None:
                self._disarm_timer.cancel()
            self._disarm_timer = threading.Timer(self.DISARM_S, self._disarm)
            self._disarm_timer.daemon = True
            self._disarm_timer.start()

    def _disarm(self):
        """Only the effects in use are in the stage: a filter that has finished or been switched off, a green screen that is off and a fade that is off leave the graph
        (a new, lighter stage is built beside the running one and takes over; with nothing left the plain copy does)."""
        with self._stage_lock:
            self.filter_armed = self._f_on_id
            if self._f_on_id is None:
                self.filter_sig = ()
            self._gs_armed = bool(self.gs_cfg and self.gs_cfg.get("on"))
            self.fade_armed = bool(self.fade_on)
            self._sync_stage()

    def pulse_filter(self, seconds: float):
        """A beat of the music: the pulsing filter chosen "on the beat" pulses once, `seconds` long. Nothing else is touched."""
        with self._stage_lock:
            fid = self._f_on_id
            if fid is None or not (self.beat_filter == fid or self.swell_on()):
                return
            for st in self._stages():
                if st.filters_size and getattr(st, "filter", None) == fid:
                    st.pulse(seconds)

    def set_filter(self, fid: Optional[str], p: Optional[dict] = None, beat: bool = False):
        """A filter (vsapp/filters.py) on the program with its settings `p`, or None for none. Tapping the one that is on turns it off if it is steady or held ("Always on"); a pulse
        tapped again begins again, unless it is `beat` (a pulsing filter that waits for the music: it is chosen without pulsing, `pulse_filter` begins each pulse, and a tap again
        turns it off). A new filter is built into a new stage beside the running one (the picture never stops; it appears when that stage has picture). Never touches
        what is recorded."""
        from .filters import BY_ID, graph_sig
        p = p or {}
        with self._stage_lock:
            self._beat_mode = bool(beat)
            beat = bool(beat) and fid is not None and BY_ID[fid]["kind"] == "curve" and not p.get("hold")
            if fid is not None and self._f_on_id == fid and (BY_ID[fid]["kind"] == "steady" or p.get("hold") or (beat and self.beat_filter == fid)):
                fid = None
            self.beat_filter = fid if beat else None
            if fid is None:
                self._f_on_id = None
                for st in self._stages():
                    if st.filters_size:
                        st.set_filter(None)
            else:
                self._f_on_id, self.filter_want = fid, (fid, p)
                fresh = None
                sig = graph_sig(fid, p)
                if self.filter_armed != fid or self.filter_sig != sig:
                    self.filter_armed, self.filter_sig = fid, sig
                    before = self._next
                    self._sync_stage()
                    fresh = self._next if self._next is not before else None     # it was built with the filter already on
                for st in self._stages():
                    if st.filters_size and st is not fresh:   # (the running stage may be one without the filter while the one with it is being built)
                        st.set_filter(fid, p, idle=beat)
            self._schedule_disarm()

    def set_filter_params(self, fid: str, p: dict):
        """A slider, "Always on", the colour or another option changed: the stages that carry `fid` are told at once; an option baked into the graph (its speed, colours, trail
        length...) builds a new stage beside the running one."""
        from .filters import graph_sig
        with self._stage_lock:
            if self._f_on_id == fid:
                self.filter_want = (fid, p)
                from .filters import BY_ID
                if self._beat_mode and BY_ID[fid]["kind"] == "curve":
                    self.beat_filter = None if p.get("hold") else fid      # Beat Bounce turned off / on while it is on
                sig = graph_sig(fid, p)
                if self.filter_armed == fid and self.filter_sig != sig:
                    self.filter_sig = sig
                    self._sync_stage()                         # the new stage is built with the filter already on and these settings
            for st in self._stages():
                if st.filters_size:
                    st.set_filter_params(fid, p)

    def _filter_ended(self):
        """A pulse has run its course: the plain picture is back, and the filter leaves the stage after a while."""
        if self.beat_filter is not None and self.beat_filter == self._f_on_id:
            return                                       # waiting for the next beat: it stays chosen and in the stage
        self._f_on_id = None
        self._schedule_disarm()

    def filter_status(self) -> Optional[str]:
        return self._f_on_id

    def look_on(self) -> bool:
        """A look (Soft, Sparks...) is the effect that is on with Beat Bounce: it wants the music's beat, as a pulsing effect does."""
        from .filters import LOOK_IDS
        return self._f_on_id in LOOK_IDS and bool((self.filter_want[1] or {}).get("bounce", True))

    def swell_on(self) -> bool:
        """Cartoon or Wash is on with Beat Bounce: it swells on the beat."""
        from .filters import SWELL_IDS
        return self._f_on_id in SWELL_IDS and bool((self.filter_want[1] or {}).get("bounce", True))

    def _gs_build(self) -> Optional[dict]:
        """What the stage's graph needs of the green screen (its background kind is built in: changing it restarts the stage), or None before it has been used."""
        c = self.gs_cfg
        if not c:
            return None
        return {"bg": "aux" if c.get("bg_source") else c["bg_color"], "key": c["key"], "similarity": c["similarity"], "blend": c["blend"]}

    def set_greenscreen(self, cfg: dict):
        """Green screen: the camera `camera` is keyed over the source `bg_source` (or the flat colour `bg_color`) while `on` and that camera is on air. The first
        time it is switched on the stage is built with it (one restart, at a moment the director chose); changing the background's kind restarts it again."""
        first = self.gs_cfg is None
        with self.lock:
            self.gs_cfg = dict(cfg)
            self.aux_name = cfg.get("bg_source") or None
        if cfg.get("on") or not first:
            self._sync_stage()
        if not cfg.get("on"):
            self._schedule_disarm()
        for lg in self._stages():
            if lg.gs:
                lg.set_key_params(cfg["key"], cfg["similarity"], cfg["blend"])
        self._gs_follow()

    def set_fade(self, on: bool):
        """Fade cuts on/off. The first time it is switched on the stage is built with the crossfade (one restart); it stays for the run."""
        self.fade_on = bool(on)
        if on and not self.fade_armed:
            self.fade_armed = True
            self._sync_stage()
        if not on:
            self._schedule_disarm()

    def _fade_from(self, outgoing: str):
        """The switcher has just cut away from `outgoing`: start that camera on the stage's second input from its last keyframe (so the crossfade has picture
        at once), then step the crossfade down over a second."""
        lg = self.logo
        if lg is None or not lg.fade:
            return
        frames = list(self._gop.get(outgoing) or [])
        if not frames or not frames[0].key:
            return
        self._aux_override = outgoing
        lg.aux_changed()
        for fr in frames:
            lg.feed_aux(fr)
        lg.start_fade(1.0)
        def restore():
            if self._aux_override == outgoing:
                self._aux_override = None
                lg.aux_changed()
        threading.Timer(1.3, restore).start()

    def _gs_follow(self):
        c = self.gs_cfg
        if not c:
            return
        cur = self.sw.current
        cam = c.get("camera")
        mine = cur == cam if cam != "*" else (self.sources.get(cur) or {}).get("kind") in self.LIVE_CAMERAS      # "*" = every live camera, not the backdrop or a screen share
        want = bool(c.get("on")) and cur is not None and mine and cur != c.get("bg_source")
        for lg in self._stages():
            if lg.gs:
                lg.set_key(want)

    def _stages(self) -> list:
        """The running stage and the one being built beside it (either may be absent): both are told what is on air, so the new one starts in step."""
        return [s for s in (self.logo, self._next) if s is not None]

    SWAP_TIMEOUT_S = 12.0                            # a new stage that gives no picture in this long is dropped (the old one keeps going)

    def _sync_stage(self):
        with self._stage_lock:
            self._sync_stage_locked()

    def _sync_stage_locked(self):
        """The stage (one ffmpeg) is in the program path while the corner logo is on, a look is chosen, or the green screen / fade is in use: otherwise the video is
        copied untouched. When what it must do changes, the new stage is built BESIDE the running one, which keeps feeding the program until the new one
        gives its first picture (then the output switches, `_stage_out`): the picture never stops for a change of effects."""
        from .overlay import LOGO_WIDTH, LogoStage, make_black_key
        from . import greenscreen as gsm
        path, width = self._logo_want
        width = width or LOGO_WIDTH["1080p"]
        gs = self._gs_build() if (self.gs_cfg and (self.gs_cfg.get("on") or self._gs_armed)) else None
        if gs:
            self._gs_armed = True
        key = (path, width, (self.filter_armed, self.filter_sig), gs["bg"] if gs else None, self.fade_armed, gsm.key_kind(gs["key"]) if gs else None)   # a coloured and a black/white key use different filters
        if key == (self._next_key if self._next is not None else self._logo_key):
            return
        if self._next is not None:                   # a newer wish than the one being built: drop that one
            nx, self._next, self._next_key = self._next, None, None
            nx.close()
        if key == self._logo_key:
            return                                   # back to what is running
        if not (path or self.filter_armed or gs or self.fade_armed):
            old, self.logo, self._logo_key = self.logo, None, None         # nothing needs a stage: the plain copy takes over at once
            if old is not None:
                old.close()
            return
        def black():
            if self._black is None:
                self._black = make_black_key(self.pull_ffmpeg)
            return self._black
        holder = []
        st = LogoStage(self.pull_ffmpeg, path, lambda c: self._stage_out(holder[0], c), width=width, log=self.log,
                       filters_size=FILTERS_SIZE if self.filter_armed else None, gs=gs, black_key=black, fade=self.fade_armed,
                       filter_only=self.filter_armed, filter_saved=self.filter_want[1] if self.filter_want[0] == self.filter_armed else None,
                       look_beat=lambda: self.look_beat())
        holder.append(st)
        st.on_filter_end = self._filter_ended
        if self.filter_armed and self._f_on_id == self.filter_armed:
            st.set_filter(self._f_on_id, self.filter_want[1], idle=self.beat_filter == self._f_on_id)      # the filter that is on carries over into a rebuilt stage
        self._next, self._next_key = st, key
        st.start()
        self._logo_follow()
        threading.Timer(self.SWAP_TIMEOUT_S, self._swap_timeout, args=(st,)).start()

    def _stage_out(self, st, chunk: bytes):
        """What a stage's ffmpeg gives out. The running stage's goes on to the mux. The first picture from the stage being built makes it the running one
        (the old one is closed, its output stops here), so the program passes from one stage to the next without a gap."""
        if st is self.logo:
            self._emit_mux(chunk)
            return
        with self._stage_lock:
            if st is not self._next:
                return                               # a stage that has been replaced
            old, self.logo, self._logo_key, self._next, self._next_key = self.logo, st, self._next_key, None, None
        if old is not None:
            threading.Thread(target=old.close, daemon=True).start()
        self._logo_follow()
        self._emit_mux(chunk)

    def _swap_timeout(self, st):
        with self._stage_lock:
            if st is not self._next:
                return
            self._next, self._next_key = None, None
        self.log("logo: the new stage gave no picture: keeping the one that is running")
        st.close()

    LIVE_CAMERAS = ("phone", "guest", "usb")        # the logo shows over these; never over the backdrop (clip) or a screen share

    def _logo_follow(self):
        """The logo follows what is on air: on over a live camera, off over the backdrop or a screen share. Told as the cut's first frame
        goes out, with that frame's time, so it changes on the very frame of the cut."""
        self._gs_follow()
        cur = self.sw.current
        on = bool(cur) and (self.sources.get(cur) or {}).get("kind") in self.LIVE_CAMERAS
        for lg in self._stages():
            lg.set_visible(on, self.sw.last_out_pts)

    def record_start(self, show_id: str) -> str:
        """Start recording what we receive for this show. "" = recording; otherwise the reason it is not."""
        return self.recorder.start(show_id) if self.recorder else "no recording drive set (start vsapp with --record-dir)"

    def record_stop(self):
        if self.recorder:
            self.recorder.stop()

    def key_frame(self, name: str):
        return self.last_key.get(name)

    def record_status(self) -> dict:
        return self.recorder.status() if self.recorder else {"recording": False, "stopped": None, "sources": {}}

    # --- configuration ----------------------------------------------------------------------
    def define(self, name: str, kind: str, port: Optional[int] = None, path: Optional[str] = None, size: Optional[tuple] = None):
        """Declare an angle. kind: phone (SRT on `port`), clip (looping TS `path`), guest (read from the URL `path`), screen (a computer's
        screen share, read like a guest but never recorded) or usb (the v4l2
        camera `path`, at `size`: a new size restarts it)."""
        new = {"kind": kind, "port": port, "path": path}
        if size is not None:
            new["size"] = tuple(size)
        with self.lock:
            old, self.sources[name] = self.sources.get(name), new
            self.sw.set_kind(name, "clip" if kind == "clip" else "phone")
        if old is not None and old != new and name in self._stops:
            self._stop_source(name)              # a new file (the logo became the video) or port: the old reader must go
        if self._receiving() and name not in self._stops and self._wanted(name):
            self._start_source(name)

    def _wanted(self, name: str) -> bool:
        """Real SRT listeners and clips always run while receiving (an idle listener costs nothing; the phone decides when to
        send). A sim phone only 'sends' while the Director wants it, like a real one would."""
        return name not in self.sim_files or name in self.streaming

    def set_streaming(self, names: Iterable[str]):
        names = set(names)
        with self.lock:
            old, self.streaming = self.streaming, names
        for n in self.sim_files:
            if n in names and n not in old and n in self.sources and self._receiving():
                t = threading.Timer(self.sim_start_delay, self._sim_start, args=(n,)); t.daemon = True; t.start()
            elif n not in names and n in old:
                self._stop_source(n)

    def _sim_start(self, name: str):
        if name in self.streaming and name not in self._stops and name in self.sources and self._receiving():
            self._start_source(name)

    def undefine(self, name: str):
        self._stop_source(name)
        with self.lock:
            gone = self.sources.pop(name, None)
        if gone and gone["kind"] == "guest" and self.recorder:
            self.recorder.close(name)                # a guest's visit ends here: if it comes back, that is a new video file

    def set_output(self, mode: str):
        assert mode in OUTPUTS
        self.output = mode
        if self._receiving():
            for name in list(self.sources):
                if name not in self._stops and self._wanted(name):
                    self._start_source(name)
        else:
            for name in list(self._stops):
                self._stop_source(name)
        wants = [("hdmi", mode in ("hdmi", "both")), ("stream", mode in ("stream", "both"))]
        if "hls" in self.sinks:
            wants.append(("hls", mode != "neither"))     # web viewers + the iPad program view: on whenever we receive
        if "webrtc" in self.sinks:
            wants.append(("webrtc", mode != "neither"))
        for key, want in wants:
            s = self.sinks[key]
            if key == "hls" and want and s.thread is None:
                for old in glob.glob(os.path.join(self.hls_dir, "*.ts")) + glob.glob(os.path.join(self.hls_dir, "*.m3u8")):
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            if want and s.thread is None:
                s.start()
            elif not want and s.thread is not None:
                s.close(); s.thread = None; s.proc = None

    def _receiving(self) -> bool:
        return self._running.is_set() and self.output != "neither"

    # --- control (thin wrappers, thread safe) -----------------------------------------------
    def set_control(self, mode: str):
        with self.lock:
            self.sw.set_mode(mode)

    def pick(self, name: Optional[str]):
        with self.lock:
            self.sw.pick(name)

    def set_override(self, name: Optional[str]):
        with self.lock:
            self.sw.set_override(name)

    def set_fallback(self, name: Optional[str]):
        with self.lock:
            self.sw.set_fallback(name)

    def status(self) -> dict:
        with self.lock:
            st = self.sw.status()
        now = time.monotonic()
        st.update(output=self.output, frames_in=self.frames_in, streaming=sorted(self.streaming),
                  stutter=sorted(n for n, g in list(self.gaps.items()) if g.stuttering(now)), rates=self._src_rates(),
                  stretch=round(self.sw.stretch, 4), catchups=self.sw.catchups, lead_s=self._mux_lead_s(),
                  logo=self.logo.status() if self.logo else {"on": False},
                  show_sound={"mux": self.mux is not None, "bypassed": bool(self.mux and self.mux.bypassed)},
                  sinks={k: {"on": s.thread is not None, "bytes": s.bytes, "dropped": s.dropped, "configured": bool(s.cmd)}
                         for k, s in self.sinks.items()})
        return st

    # --- running ----------------------------------------------------------------------------
    def start(self):
        self._running.set()
        if self.mux:
            self.mux.start()
        self._main = threading.Thread(target=self._loop, daemon=True); self._main.start()
        self.set_output(self.output)

    def stop(self):
        self._running.clear()
        if self.mux:
            self.mux.close()
        for lg in self._stages():
            lg.close()
        for n in list(self._stops):
            self._stop_source(n)
        for s in self.sinks.values():
            s.close()
        # Docker listeners on the Mac are named containers: remove them now, not from a daemon thread the exit may cut short.
        for src in list(self.sources.values()):
            if src.get("port") and src["kind"] != "clip":
                cleanup = listener_cmd(src["port"], self.ffmpeg_cmd, self.srt_latency_ms)[1]
                if cleanup:
                    subprocess.run(cleanup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _start_source(self, name: str):
        src = self.sources[name]
        ev = threading.Event(); self._stops[name] = ev
        kwargs = {}
        if src["kind"] == "clip" or name in self.sim_files:
            target, args = file_reader, (name, src["path"] or self.sim_files[name], _Gated(self.q, ev), ev)
        elif src["kind"] == "guest":
            target, args = pull_reader, (name, src["path"], self.pull_ffmpeg, _Gated(self.q, ev), ev, 1.0, self.recorder.tap if self.recorder else None)
        elif src["kind"] == "screen":                # the owner, 2026-11-22: a screen share is just for streaming fun, never recorded
            target, args = pull_reader, (name, src["path"], self.pull_ffmpeg, _Gated(self.q, ev), ev, 1.0, None)
        elif src["kind"] == "usb":
            target, args = webcam_reader, (name, src["path"], src.get("size") or (1920, 1080), self.pull_ffmpeg, _Gated(self.q, ev), ev, 1.0,
                                           self._usb_tap(ev),
                                           getattr(self.recorder, "note_lost", None))     # the Pi has no copy of it anywhere else: it is recorded like a guest
            kwargs = {"controls": lambda: self.usb_controls}     # zoom / fixed frame rate, put back each time the camera starts (settings.json usb_controls)
        elif src["port"] is None:
            return                                   # a phone with no port has nothing to listen on (it used to spin, leaking a pipe per pass)
        else:
            target, args = srt_reader, (name, src["port"], self.ffmpeg_cmd, _Gated(self.q, ev), ev, self.srt_latency_ms, None)     # a phone's 4K on the phone is its copy: the Pi records guests only
        threading.Thread(target=target, args=args, kwargs=kwargs, daemon=True).start()

    def _usb_tap(self, ev: threading.Event):
        """The recorder's tap behind a gate for ONE camera reader (2026-12-11: a 4K recording began with 5 frames of 1080p; the reader being
        replaced was still heard). The gate is shut once that reader is stopped, and while the app holds the cameras back (hold_usb_taps)
        until the new size is settled, so a recorded file never holds a size change."""
        rec = self.recorder
        if rec is None:
            return None
        tap = rec.tap

        def gated(name, data):
            if ev.is_set() or self._tap_hold:
                return
            tap(name, data)
        return gated

    def hold_usb_taps(self):
        """Nothing from the USB cameras reaches the recorder until release_usb_taps(): called before a recording starts, because the cameras
        change size when it does."""
        self._tap_hold = True

    def release_usb_taps(self):
        self._tap_hold = False

    def _stop_source(self, name: str):
        ev = self._stops.pop(name, None)
        if ev:
            ev.set()

    def _loop(self):
        while self._running.is_set():
            try:
                name, f = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if name not in self._stops:        # a source we have since stopped
                continue
            self.frames_in += 1
            ab = self.arrival.get(name)
            if ab is None:
                ab = self.arrival[name] = ArrivalBacklog()
            ab.add(time.monotonic(), f.pts)
            gc = self.gaps.get(name)
            if gc is None:
                gc = self.gaps[name] = GapCounter()
            gc.add(time.monotonic())
            if f.key and (self.sources.get(name) or {}).get("kind") in ("usb", "screen"):     # their tile photo is made here
                self.last_key[name] = b"".join(f.psi + f.packets)
            if self.fade_armed:
                g = self._gop.get(name)
                if f.key or g is None:
                    g = self._gop[name] = []
                if len(g) < 240:
                    g.append(f)
            with self.lock:
                self.sw.lead_s = self._mux_lead_s()
                before = self.sw.current
                pkts = self.sw.on_frame(name, f)
                after = self.sw.current
            if self.fade_on and before and after and after != before and pkts:
                self._fade_from(before)
            if name == (self._aux_override or self.aux_name):
                for lg in self._stages():
                    lg.feed_aux(f)                           # the green screen's background / the outgoing camera: a copy, the switcher is not involved
            if pkts:
                data = b"".join(pkts)
                self._logo_follow()
                self._emit(data, f.key)

    def _emit(self, data: bytes, key: bool = True):
        """The switcher's program out. With the corner logo on it goes through the logo stage first (which then feeds the rest itself);
        if the stage is failing to pass the picture, the video goes straight on instead and the stage just keeps being measured."""
        nx = self._next
        if nx is not None:
            nx.write(data, self.sw.last_out_pts, key)              # the stage being built is fed too, from its first keyframe
        lg = self.logo
        if lg is not None:
            lg.write(data, self.sw.last_out_pts, key)
            if not lg.bypassed:
                return
        self._emit_mux(data)

    def _mux_lead_s(self) -> Optional[float]:
        """Seconds the picture is ahead of the show sound at the mux (None when the mux is not in the way): what the switcher's rate
        lock keeps small. The picture waiting in front of it (each write into that queue is one frame) plus the picture it holds inside
        past its own floor: it holds each frame until the sound's timestamps reach it, so a sound clock that started behind the
        picture's kept the picture ~0.5 s late for the whole run (2026-11-30, measured on the Pi)."""
        m = self.mux
        if m is None or m.bypassed:
            return None
        lead = m.q.qsize() * self.sw.dur / 90000.0
        hold = m.lag_s()
        if hold is not None and hold > MUX_FLOOR_S:
            lead += hold - MUX_FLOOR_S
        return lead

    def _src_rates(self) -> dict:
        """Each source's picture clock against the wall clock (1.0 keeps real time; above 1 it outruns it and the picture piles up in
        front of the sound-paced mux). 2026-11-30: the USB camera's did, and the picture lagged the music more every minute."""
        out = {}
        for n, ab in list(self.arrival.items()):
            r = ab.rate()
            if r is not None:
                out[n] = r
        return out

    def health(self) -> dict:
        """Numbers for the health history: per stage the picture it holds (s) and the bytes queued in front of it."""
        cur = self.sw.current
        ab = self.arrival.get(cur) if cur else None
        h = {"engine_q_frames": self.q.qsize(), "in_backlog_s": ab.backlog_s() if ab else None, "prog_bytes": self.prog_bytes,
             "current": cur, "src_rate": self._src_rates()}
        lg = self.logo
        h["logo"] = None if lg is None else {"lag_s": lg.lag_s(), "q_bytes": lg.q_bytes, "restarts": lg.restarts,
                                              "bypassed": lg.bypassed, "last_error": lg.last_error()}
        m = self.mux
        h["mux"] = None if m is None else {"lag_s": m.lag_s(), "q_bytes": m.q_bytes, "restarts": m.restarts, "bypassed": m.bypassed}
        h["sinks"] = {k: {"lag_s": s.lag_s(), "q_bytes": s.q_bytes, "respawns": s.respawns, "dropped": s.dropped,
                          "pid": s.proc.pid if s.proc and s.proc.poll() is None else None}
                      for k, s in self.sinks.items() if s.thread is not None}
        return h

    def _emit_mux(self, data: bytes):
        """With show sound the picture goes through the mux (which feeds the sinks itself); if the
        mux is failing to pass the picture, the video goes straight out instead and the mux just keeps being measured."""
        self.prog_bytes += len(data)
        if self.mux:
            self.mux.write(data)                      # the sound joins in the mux, which then feeds the sinks
            if self.mux.bypassed:
                self._fan(data)
        else:
            self._fan(data)

    def restart_outputs(self, why: str = ""):
        """Make every running output (HLS for /watch, WebRTC for the iPad, the HDMI player) start its process again on the next bytes.
        An ffmpeg that copies streams decides its tracks when it opens: one opened on the video-only (bypassed) program never adds
        the sound when it comes back (2026-11-29, no sound after a boot until the app was restarted)."""
        n = 0
        for s in self.sinks.values():
            p = s.proc
            if s.thread is not None and p is not None and p.poll() is None:
                try:
                    p.kill(); n += 1
                except OSError:
                    pass
        if n:
            self.log(f"outputs restarted ({n}): {why}")

    def set_stream_out(self, cmd: Optional[str]):
        """Stream out (vsapp/streamout.py): its ffmpeg command while a destination is live, None when none is. Off = no "rtmp" sink
        and no ffmpeg. The sinks dict is replaced, never changed in place, so _fan/status/health never see it change mid-loop."""
        old = self.sinks.get("rtmp")
        if old is not None and old.cmd == cmd:
            return
        sinks = {k: v for k, v in self.sinks.items() if k != "rtmp"}
        if cmd:
            s = Sink("rtmp", cmd); s.start()
            sinks["rtmp"] = s
        self.sinks = sinks
        if old is not None:
            old.close(); old.thread = None

    def _fan(self, data: bytes):
        for key, s in self.sinks.items():
            if s.thread is not None:
                s.write(data)
