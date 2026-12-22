"""The band's corner logo on the program (2026-11-23): a transparent white logo in the bottom-left, on live cameras only.

`LogoStage` sits in the program path (switcher -> LogoStage -> show-sound mux -> sinks) only while a band's Logo switch is on. It is one
long-running ffmpeg that re-encodes the picture with the logo laid over it. The logo comes and goes without restarting ffmpeg: the overlay
starts disabled and `set_visible` types ffmpeg's own interactive command ("c", then `overlay@lg -1 enable 1`) into its stdin, so the stream
the sinks see never breaks. The picture goes in through a second pipe (stdin is for those commands). It is opened as `/dev/fd/N`: ffmpeg switches its
typed-command listening off when an input is called `pipe:` (or `fd:`, which also cannot take a number in the URL).

With the switch off the stage does not exist and the video is copied untouched, as before. If the stage ever stops giving out picture, the
engine sends the video straight to the sinks (like the show-sound mux): the picture never depends on the logo."""
import os
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Callable, List, Optional

from vsswitch import ts as tsmod
from .lagprobe import FrameCounter, stage_lag_s

CORNER_LOGO = "corner-logo.png"
LOGO_WIDTH = {"1080p": 330, "720p": 220}          # the logo's width in pixels at each stream size (margin = 6% of it: tight in the corner)


def corner_logo_path(assets_dir: str, band: Optional[str]) -> Optional[str]:
    """assets/<band>/corner-logo.png (a transparent PNG), or None: a band without one has no Logo switch."""
    if not band:
        return None
    p = os.path.join(assets_dir, band, CORNER_LOGO)
    return p if os.path.isfile(p) else None


def default_encoder(platform: Optional[str] = None) -> str:
    """The Mac encodes in hardware (VideoToolbox), the Pi 4 with its V4L2 H.264 encoder (the CPU is busy with everything else)."""
    return "h264_videotoolbox" if (platform or sys.platform) == "darwin" else "h264_v4l2m2m"


def encoder_args(encoder: str, rate: str = "8M") -> List[str]:
    if encoder == "libx264":                          # tests / a machine with neither hardware encoder
        return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "30", "-bf", "0", "-b:v", rate]
    return ["-c:v", encoder, "-b:v", rate, "-g", "30"]


def logo_cmd(ffmpeg: str, video_fd: int, logo: Optional[str], width: int = LOGO_WIDTH["1080p"], encoder: Optional[str] = None,
             rate: str = "8M", filters_size: Optional[tuple] = None, gs: Optional[dict] = None, aux_fd: Optional[int] = None,
             fade: bool = False, filter_only: Optional[str] = None, filter_saved: Optional[dict] = None, look_fds: Optional[tuple] = None) -> List[str]:
    """ffmpeg argv: the program TS from fd `video_fd`, then (in this order) green screen (`gs`: {"bg": "aux"|"0xRRGGBB", "key", "similarity", "blend"}; "aux" is a second
    TS on fd `aux_fd`), the filter (if `filters_size` is given: only `filter_only`'s branch, off until told) and the logo (if there is one: disabled until told), the TS back out on stdout.
    No `-fflags nobuffer`: with it the overlay stopped after the first second of picture (checked with ffmpeg 8 on the Mac).
    The logo is scaled and converted once, then repeated, so each frame costs only the blend (measured on the Pi 4: 34 fps with it
    against 39 without; looping the decoded PNG as it came cost 7 fps).
    With a filter or green screen, ffmpeg is told to look for typed commands every 0.02 s (`-stats_period`, default 0.5 s: four commands then took two seconds).
    With a second picture input the inputs get the same time base (`-copyts`: the stage re-stamps the second to the program's, see feed_aux).
    A look (Soft glow, Sparks: `filter_only` is one and `look_fds` = (fd ffmpeg writes its small picture to, fd it reads the layer from)) adds a raw RGBA input (480x270, 15 a second:
    the layer vsapp/looks.py's feeder makes from each small picture) and a second output, that small picture (raw RGB, one for each layer that comes back)."""
    from .filters import LOOK_FPS, LOOK_H, LOOK_IDS, LOOK_TAP, LOOK_W, filters_graph
    from . import greenscreen as gsm
    parts, last = [], "0:v"
    inputs = ["-f", "mpegts", "-i", f"/dev/fd/{video_fd}"]
    n_in = 1
    probe = ["-fflags", "+genpts", "-probesize", "32768", "-analyzeduration", "0"]
    gs_aux = bool(gs) and gs.get("bg") == "aux"
    aux = (gs_aux or fade) and aux_fd is not None
    if aux:
        inputs += probe + ["-f", "mpegts", "-i", f"/dev/fd/{aux_fd}"]; n_in = 2
        if gs_aux and fade:
            parts.append("[1:v]split[ax_g][ax_f]")               # both want the second picture: the background and the outgoing camera
    look_idx = None
    if look_fds and filters_size and filter_only in LOOK_IDS:
        look_idx = n_in
        inputs += ["-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{LOOK_W}x{LOOK_H}", "-framerate", str(LOOK_FPS), "-i", f"/dev/fd/{look_fds[1]}"]
        n_in += 1
    gl, fl = ("ax_g", "ax_f") if (gs_aux and fade) else ("1:v", "1:v")
    if gs:
        parts.append(gsm.gs_graph(last, "gs", gs.get("bg", "0x203040"), gs.get("key", "0x00FF00"), gs.get("similarity", 0.2), gs.get("blend", 0.1), aux_label=gl)); last = "gs"
    if fade and aux:
        # the new picture (first input; blend's all_opacity is ITS weight) against the outgoing camera (second input): the stage steps it from 0 (all outgoing) to 1 over ~1 s after a cut; off, the picture passes untouched
        parts.append(f"[{fl}][{last}]scale2ref=flags=bilinear[fd_x][fd_p];[fd_p][fd_x]blend@fade=all_mode=normal:all_opacity=0:enable=0[fd]"); last = "fd"
    if filters_size:
        parts.append(filters_graph(last, "lk", filters_size, only=filter_only, saved=filter_saved, look_in=None if look_idx is None else f"{look_idx}:v")); last = "lk"
    if logo:
        m = round(width * 0.06)                       # 2026-11-25 (the owner): fully in the bottom-left corner (was 30%: 99 px in)
        parts.append(f"[{n_in}:v]scale={width}:-1:flags=lanczos,format=yuva420p,loop=loop=-1:size=1:start=0[lg];"
                     f"[{last}][lg]overlay@lg=x={m}:y=H-h-{m}:format=yuv420:enable=0:shortest=1[o]")
        inputs += ["-loop", "1", "-framerate", "30", "-i", logo]
    else:
        parts.append(f"[{last}]null[o]")
    graph = ";".join(parts)
    fast = bool(filters_size) or bool(gs) or bool(fade)
    return ([ffmpeg, "-hide_banner", "-loglevel", "error"] + (["-stats_period", "0.02"] if fast else []) + (["-copyts"] if aux else []) +
            probe + inputs +
            ["-filter_complex", graph, "-map", "[o]"] + encoder_args(encoder or default_encoder(), rate) +
            # the rate is said, not guessed: from a 32 KB probe ffmpeg often can't tell it, and the Pi's encoder then refuses to start
            # ("Failed enabling i/p port, ret -3", 2026-11-24). Not passthrough: with it the Mac's ffmpeg 8 gave out no picture.
            ["-r", "30", "-pix_fmt", "yuv420p", "-an", "-muxdelay", "0", "-muxpreload", "0", "-flush_packets", "1", "-f", "mpegts", "pipe:1"] +
            ([] if look_idx is None else ["-map", f"[{LOOK_TAP}]", "-an", "-f", "rawvideo", "-pix_fmt", "rgb24", "-fps_mode", "passthrough", "-flush_packets", "1", f"pipe:{look_fds[0]}"]))


def enable_command(visible: bool, at: Optional[float] = None) -> bytes:
    """What ffmpeg's interactive prompt takes: the key `c`, then `<target> <time> <command> <argument>`. `at` is the picture's own time in
    seconds (the stage's first frame is 0): ffmpeg holds the command until the picture reaches it, so the logo changes on the very frame
    of a cut however far ffmpeg's input is running behind. None (-1) = now. They go in one write: ffmpeg reads the key byte alone, then
    the rest of the line."""
    key = b"c" if at is None else b"C"                  # `c` only sends now; queuing for a time needs the capital
    return key + b"overlay@lg " + (b"-1" if at is None else b"%.3f" % max(0.0, at)) + b" enable " + (b"1" if visible else b"0") + b"\n"


MASK33 = (1 << 33) - 1
AUX_LEAD = 18000                                   # 0.2 s: the background is stamped this far ahead of the program (the overlay never waits for it)


STALL_WINDOWS = 3                                  # unhealthy judge windows (6 s each) in a row before a stalled stage ffmpeg is killed


class LogoStage:   # also the home of the filters (vsapp/filters.py): the stage's name stays for the tests; `ProgramStage` is the same class
    """Video in (`write`), the same video with the logo out through `out`. Restarts its ffmpeg if it dies; never blocks the switcher
    (a full queue drops). `bypassed` goes true when picture goes in and little comes out: the engine then skips the stage."""

    def __init__(self, ffmpeg: str, logo: str, out: Callable[[bytes], None], width: int = LOGO_WIDTH["1080p"], encoder: Optional[str] = None,
                 window_s: float = 6.0, min_in_bytes: int = 300_000, log: Callable = lambda *a: None,
                 filters_size: Optional[tuple] = None, gs: Optional[dict] = None, black_key: Optional[Callable] = None, fade: bool = False,
                 filter_only: Optional[str] = None, filter_saved: Optional[dict] = None, look_beat: Optional[Callable] = None):
        self.ffmpeg, self.logo, self.out, self.width, self.encoder = ffmpeg, logo, out, width, encoder
        from .filters import LOOK_IDS
        self.look_fid = filter_only if (filters_size and filter_only in LOOK_IDS) else None     # Soft glow / Sparks: the stage has a feeder thread for its light (vsapp/looks.py)
        self.look_beat = look_beat or (lambda: (None, 0.0))   # () -> (the beat's position 0..1 or None, how loud 0..1)
        self.look_feed = None                          # the running feeder
        self.filters_size = filters_size                   # (w, h) when a filter is in the graph (Mac), else None
        self.filter_saved = filter_saved               # that filter's settings (the ones baked into its graph)
        self.filter_only = filter_only                 # the one filter whose branch is in the graph (nothing is computed for the others)
        self.gs = gs                                   # green screen in the graph: {"bg": "aux"|"0xRRGGBB", "key", "similarity", "blend"} (Mac), else None
        self.fade = bool(fade)                         # the crossfade is in the graph: the outgoing camera comes in on the second input
        self.aux = (bool(gs) and gs.get("bg") == "aux") or self.fade  # a second picture input: a source's frames, re-stamped to the program's clock
        self._fade_t0: Optional[float] = None
        self._fade_secs = 1.0
        self.gap_s = 0.05 if (filters_size or gs or fade) else 0.25      # between typed commands (see logo_cmd: -stats_period)
        self.key_on = False                            # the key is switched on in ffmpeg (the green camera is on air and green screen is on)
        self._black_key = black_key                    # () -> a Frame: a black keyframe to hold the second input open until its source sends one
        self.qa: "queue.Queue" = queue.Queue(maxsize=200)
        self._alock = threading.Lock()
        self._a_need = True                            # the second input starts (again) from a keyframe
        self._a_delta = 0
        self._a_prev: Optional[int] = None             # the background source's last PTS
        self._a_last_out: Optional[int] = None
        self._a_seen = 0.0
        self._a_key = None                             # the latest keyframe (Frame) of the background source: what the filler repeats
        self.a_dropped = 0
        self.a_filled = 0
        self._a_cc: dict = {}
        self.on_filter_end: Optional[Callable] = None    # told (from this stage's own thread) when a pulsing filter has run its course
        self.filter: Optional[str] = None                # the filter chosen (a finished pulse stays chosen, but is off)
        self.filter_params: dict = {}                  # its settings (filters.params)
        self.filter_on = False                           # its filters are switched on in ffmpeg
        self._swell_t0: Optional[float] = None           # when the last beat pulse reached a swelling steady effect (Cartoon, Wash with Beat Bounce); None: none yet
        self._swell_sent: Optional[float] = None         # the level last typed in for it
        self._pulse_s: Optional[float] = None            # the length of the pulse now (a beat pulse is as long as the beat says; None: the filter's own setting)
        self._filter_t0 = 0.0                            # monotonic time its pulse began
        self._last_pts: Optional[int] = None
        self.window_s, self.min_in_bytes, self.log = window_s, min_in_bytes, log
        self.q: "queue.Queue" = queue.Queue(maxsize=400)
        self.cmds: "queue.Queue" = queue.Queue()
        self._ready = threading.Event()
        self.stop = threading.Event()
        self.proc: Optional[subprocess.Popen] = None
        self.visible = False                           # what the picture on air wants: the logo over a live camera
        self._base: Optional[int] = None               # PTS (90 kHz) of the first frame this ffmpeg was given: its time 0
        self._need_key = True                          # a fresh ffmpeg is fed from a keyframe, so its time 0 is that frame
        self.restarts = 0
        self.dropped = 0
        self.bypassed = False
        self._bad_windows = 0                          # judge windows in a row where the stage took picture and gave almost none
        self.q_bytes = 0
        self.frames_in, self.frames_out = FrameCounter(), FrameCounter()     # health: picture held inside the stage
        self._base_in = self._base_out = 0
        self.errors: "deque" = deque(maxlen=20)    # ffmpeg's last error lines (they used to go nowhere: the Pi's encoder refusals were invisible)
        self._in = self._out = 0
        self._w0 = time.monotonic()
        self._lock = threading.Lock()

    def start(self):
        self.stop.clear()
        threading.Thread(target=self._run, daemon=True).start()
        threading.Thread(target=self._commander, daemon=True).start()
        threading.Thread(target=self._curve_loop, daemon=True).start()
        if self.aux:
            threading.Thread(target=self._aux_filler, daemon=True).start()

    def close(self):
        self.stop.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.kill()
                p.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                pass

    def set_visible(self, on: bool, at_pts: Optional[int] = None):
        """The logo on/off from the frame with this PTS (the cut's first frame); None = from now (ffmpeg may be a little behind)."""
        on = bool(on)
        with self._lock:
            if not self.logo:
                return                                 # filters only: there is no logo overlay to tell
            if on == self.visible:
                return
            self.visible = on
        at = None
        if at_pts is not None and self.aux and not self.look_fid:
            at = (at_pts & MASK33) / 90000.0                    # -copyts: ffmpeg's time is the program's own PTS (a look re-times the picture to start at 0: it uses the base like the stage without a second input)
        elif at_pts is not None and self._base is not None:
            d = (at_pts - self._base) & MASK33
            at = d / 90000.0 if d < (1 << 32) else None        # a PTS before its time 0 means "already"
        self._send(on, at)

    def _send(self, on: bool, at: Optional[float] = None):
        self.cmds.put(enable_command(on, at))

    def _commander(self):
        """Types the commands into ffmpeg one at a time, 0.25 s apart: ffmpeg reads a typed line through a buffer, so a second command
        arriving with the first would be swallowed with it and never run (seen: the logo came on and never went off)."""
        while not self.stop.is_set():
            if not self._ready.wait(0.5):              # ffmpeg only takes a command once its filters are built (its first picture is out)
                continue
            try:
                cmd = self.cmds.get(timeout=0.5)
            except queue.Empty:
                continue
            p = self.proc
            if p is None or p.poll() is not None:
                continue                               # a restarted ffmpeg is told the current state when it starts
            try:
                p.stdin.write(cmd); p.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass
            time.sleep(self.gap_s)

    def write(self, data: bytes, pts: Optional[int] = None, key: bool = True):
        """One frame of the program. A fresh ffmpeg is only fed from a keyframe (`key`), whose `pts` becomes its time 0."""
        if self._need_key:
            if not key:
                return
            self._need_key, self._base = False, pts
        if pts is not None:
            self._last_pts = pts
        self._in += len(data)
        if time.monotonic() - self._w0 >= self.window_s:
            self._judge()
        try:
            self.q.put_nowait(data)
            self.q_bytes += len(data)
        except queue.Full:
            self.dropped += 1

    def lag_s(self) -> Optional[float]:
        if self.proc is None or self.proc.poll() is not None:
            return None
        return stage_lag_s(self.frames_in.frames - self._base_in, self.frames_out.frames - self._base_out)

    def last_error(self) -> Optional[str]:
        return self.errors[-1] if self.errors else None

    def _errors(self, proc):
        for line in proc.stderr:
            t = line.decode("utf-8", "replace").strip()
            if t:
                self.errors.append(t[:300])

    def _judge(self):
        got_in, got_out = self._in, self._out
        self._in = self._out = 0; self._w0 = time.monotonic()
        if got_in < self.min_in_bytes:
            return
        healthy = got_out >= 0.1 * got_in             # it re-encodes at its own rate, so only "almost nothing out" is a failure
        self._bad_windows = 0 if healthy else self._bad_windows + 1
        if self._bad_windows >= STALL_WINDOWS and self.proc and self.proc.poll() is None:
            self._bad_windows = 0
            self.log("logo: the stage stopped giving picture: stopping it so a fresh one starts")
            try:
                self.proc.kill()                       # the run loop sees it exit and starts a new ffmpeg (restarts += 1)
            except OSError:
                pass
        if not healthy and not self.bypassed:
            self.bypassed = True
            self.log(f"logo: the stage took {got_in // 1000} kB of picture and gave {got_out // 1000} kB: sending the video straight, without the logo")
        elif healthy and self.bypassed:
            self.bypassed = False
            self.log("logo: the stage works again")

    def _run(self):
        while not self.stop.is_set():
            r, w = os.pipe()
            ar = aw = None
            tap_r = tap_w = lay_r = lay_w = None
            if self.look_fid:
                tap_r, tap_w = os.pipe()                # ffmpeg writes its small picture to tap_w; the feeder reads tap_r
                lay_r, lay_w = os.pipe()                # the feeder writes the layer to lay_w; ffmpeg reads lay_r
            if self.aux:
                ar, aw = os.pipe()
                self._a_need, self._a_last_out, self._a_prev, self._a_cc = True, None, None, {}
                while True:
                    try:
                        self.qa.get_nowait()
                    except queue.Empty:
                        break
            self._need_key, self._base = True, None
            self._ready.clear()
            for qq in (self.q, self.cmds):             # what was queued for the last ffmpeg: frames start mid-group, commands use its clock
                while True:
                    try:
                        qq.get_nowait()
                    except queue.Empty:
                        break
            fds = (r,) + (() if ar is None else (ar,)) + (() if tap_w is None else (tap_w, lay_r))
            try:
                self.proc = subprocess.Popen(logo_cmd(self.ffmpeg, r, self.logo, self.width, self.encoder, filters_size=self.filters_size,
                                                       gs=self.gs, aux_fd=ar, fade=self.fade, filter_only=self.filter_only, filter_saved=self.filter_saved,
                                                       look_fds=None if tap_w is None else (tap_w, lay_r)), stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=fds)
            except OSError:
                for fd in (r, w, ar, aw, tap_r, tap_w, lay_r, lay_w):
                    if fd is not None:
                        os.close(fd)
                time.sleep(1.0); continue
            os.close(r)
            if ar is not None:
                os.close(ar)
            if tap_w is not None:
                os.close(tap_w); os.close(lay_r)             # ffmpeg has its ends; ours go to the feeder
                from .looks import LookFeed
                self.look_feed = LookFeed(self.look_fid, tap_r, lay_w, self.look_beat, self._look_params, log=self.log).start()
            self._base_in, self._base_out = self.frames_in.frames, self.frames_out.frames
            done = threading.Event()
            threading.Thread(target=self._errors, args=(self.proc,), daemon=True).start()
            threading.Thread(target=self._read, args=(self.proc, done), daemon=True).start()
            if aw is not None:
                threading.Thread(target=self._aux_writer, args=(aw, done), daemon=True).start()
            try:
                with os.fdopen(w, "wb", buffering=0) as video:
                    while not self.stop.is_set() and not done.is_set() and self.proc.poll() is None:
                        try:
                            data = self.q.get(timeout=0.5)
                        except queue.Empty:
                            continue
                        self.q_bytes = max(0, self.q_bytes - len(data))
                        video.write(data)
                        self.frames_in.feed(data)
            except (BrokenPipeError, OSError, ValueError):
                pass
            done.set()
            if self.proc.poll() is None:
                self.proc.kill()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            if self.look_feed is not None:
                self.look_feed.close()                       # (it also ends when ffmpeg's end of the pipe closes)
            if self.stop.is_set():
                return
            self.restarts += 1
            self.log(f"logo: ffmpeg stopped (restart {self.restarts}): {self.last_error() or 'no error given'}")
            time.sleep(1.0)

    def _read(self, proc, done: threading.Event):
        while True:
            chunk = proc.stdout.read1(65536) if hasattr(proc.stdout, "read1") else proc.stdout.read(65536)
            if not chunk:
                break
            if not self._ready.is_set():
                if self.visible and self.logo:
                    self.cmds.put(enable_command(True))             # a fresh ffmpeg starts with the logo hidden
                if self.filter and self.filter_on:
                    self._send_filter_on()                            # ... and with every filter off
                if self.gs and self.key_on:
                    from . import greenscreen as gsm
                    self.cmds.put(gsm.enable_command(True, self.gs["key"]))         # ... and with the key off
                self._ready.set()
            self._out += len(chunk)
            self.frames_out.feed(chunk)
            if not self.bypassed:
                self.out(chunk)
        done.set()

    # --- green screen ---------------------------------------------------------------------
    def set_key(self, on: bool):
        """The key on/off (the green camera is on air). Told now, not on the frame of the cut."""
        from . import greenscreen as gsm
        on = bool(on) and bool(self.gs)
        with self._lock:
            if on == self.key_on:
                return
            self.key_on = on
        self.cmds.put(gsm.enable_command(on, self.gs["key"]))

    def set_key_params(self, key: str, similarity: float, blend: float):
        from . import greenscreen as gsm
        if not self.gs:
            return
        self.gs.update(key=key, similarity=similarity, blend=blend)
        for c in gsm.param_commands(key, similarity, blend):
            self.cmds.put(c)

    def aux_changed(self):
        """The second input's source changed: its next keyframe starts a new stretch (re-stamped afresh)."""
        with self._alock:
            self._a_need = True

    def start_fade(self, seconds: float = 1.0):
        """After a cut: the outgoing camera (on the second input) is over the new one and fades away over `seconds`. A fade in progress begins again."""
        if not self.fade:
            return
        self._fade_secs = seconds
        again = self._fade_t0 is not None
        self._fade_t0 = time.monotonic()
        if not again:
            self.cmds.put(b"cblend@fade -1 all_opacity 0\n"); self.cmds.put(b"cblend@fade -1 enable 1\n")

    def feed_aux(self, frame):
        """One frame of the background source (a vsswitch Frame). It is re-stamped to the program's clock + 0.2 s (like the switcher's rebase: two live
        sources' own clocks cannot be matched by an overlay, and the time the background starts arriving would become permanent lag), continuity counters
        rewritten, from a keyframe on. A forward or backward jump in the source, or drift of more than 0.7 s, rebases at its next keyframe."""
        if not self.aux or self._last_pts is None:
            return
        with self._alock:
            self._a_seen = time.monotonic()
            if frame.key:
                self._a_key = frame
            if frame.pts is not None:
                if self._a_prev is not None and abs(frame.pts - self._a_prev) > 2 * 90000:
                    self._a_need = True
                self._a_prev = frame.pts
                if frame.key and not self._a_need and self._a_last_out is not None:
                    want = (self._last_pts + AUX_LEAD) & MASK33
                    off = ((frame.pts + self._a_delta) - want + (1 << 32)) % (1 << 33) - (1 << 32)
                    if abs(off) > 63000:
                        self._a_need = True
            if self._a_need:
                if not frame.key or frame.pts is None:
                    return
                self._a_delta = (self._last_pts + AUX_LEAD - frame.pts) & MASK33
                self._a_need = False
            data = self._a_emit(frame, self._a_delta)
        self._a_put(data)

    def _a_emit(self, frame, delta: int) -> bytes:
        out = []
        for p in (frame.psi if frame.key else []) + frame.packets:
            pid = tsmod.parse(p).pid
            if tsmod.has_payload(p):
                self._a_cc[pid] = (self._a_cc.get(pid, -1) + 1) & 15
            out.append(tsmod.rewrite(p, delta, self._a_cc.get(pid, 0)))
        if frame.pts is not None:
            self._a_last_out = tsmod.shift33(frame.pts, delta)
        return b"".join(out)

    def _a_put(self, data: bytes):
        try:
            self.qa.put_nowait(data)
        except queue.Full:
            self.a_dropped += 1

    def _aux_filler(self):
        """Once the second input exists every program frame waits for a background frame, so a silent background would freeze the picture (measured: 4 s of
        silence = 4 s frozen). After 0.1 s without one this repeats the background's last keyframe (a black one before any), stamped at the program's clock."""
        while not self.stop.wait(0.1):
            if self._last_pts is None or time.monotonic() - self._a_seen < 0.1:
                continue
            with self._alock:
                key = self._a_key
                if key is None and self._black_key is not None:
                    try:
                        key = self._a_key = self._black_key()
                    except Exception:
                        key = None
                if key is None or key.pts is None:
                    continue
                want = (self._last_pts + AUX_LEAD) & MASK33
                if self._a_last_out is not None and ((want - self._a_last_out) & MASK33) >= (1 << 32):
                    want = (self._a_last_out + 3000) & MASK33      # never backwards
                data = self._a_emit(key, (want - key.pts) & MASK33)
                self._a_need = True                              # the real source rebases at its next keyframe
                self.a_filled += 1
            self._a_put(data)

    def _aux_writer(self, w: int, done: threading.Event):
        try:
            with os.fdopen(w, "wb", buffering=0) as aux:
                while not self.stop.is_set() and not done.is_set():
                    try:
                        data = self.qa.get(timeout=0.5)
                    except queue.Empty:
                        continue
                    aux.write(data)
        except (BrokenPipeError, OSError, ValueError):
            pass

    def pic_now(self) -> float:
        """The picture time (s) of the newest frame given to this ffmpeg: its own clock, which its `t` formulas use (0 before the first)."""
        if self.aux:
            return (self._last_pts & MASK33) / 90000.0 if self._last_pts is not None else 0.0
        if self._base is None or self._last_pts is None:
            return 0.0
        d = (self._last_pts - self._base) & MASK33
        return d / 90000.0 if d < (1 << 32) else 0.0

    def _look_params(self) -> Optional[dict]:
        """For the look's feeder: the look's settings while it is switched on, None while it is idle (then the feeder sends a blank layer and spends nothing on finding people)."""
        with self._lock:
            return dict(self.filter_params) if (self.filter == self.look_fid and self.filter_on) else None

    def _pulse_params(self) -> dict:
        """The filter's settings with this pulse's own length, when a beat pulse set one."""
        return {**self.filter_params, "seconds": self._pulse_s} if self._pulse_s else self.filter_params

    def _send_filter_on(self):
        from .filters import on_commands
        elapsed = time.monotonic() - self._filter_t0
        for c in on_commands(self.filter, self._pulse_params(), self.pic_now() - elapsed):
            self.cmds.put(c)

    def _send_filter_off(self, fid: str):
        from .filters import off_commands
        for c in off_commands(fid):
            self.cmds.put(c)

    def pulse(self, seconds: float):
        """Begin one pulse of the chosen filter now, `seconds` long (a pulse on the music's beat). Nothing happens when no pulsing filter is chosen or it is "Always on"."""
        from .filters import BY_ID, SWELL_IDS
        with self._lock:
            l = self.filter
            if l in SWELL_IDS and self.filter_on and self.filter_params.get("bounce", True):
                self._pulse_s, self._swell_t0 = float(seconds), time.monotonic()      # a steady effect with Beat Bounce swells on the beat (see _curve_loop)
                return
            if not l or BY_ID[l]["kind"] != "curve" or self.filter_params.get("hold"):
                return
            self._pulse_s, self._filter_t0, self.filter_on = float(seconds), time.monotonic(), True
            self._send_filter_on()

    def set_filter(self, fid: Optional[str], p: Optional[dict] = None, idle: bool = False):
        """Put filter `fid` on the picture with settings `p` (None = none). Another filter replaces the one on; the same one again begins its pulse again. (Turning a filter off
        by tapping it is the engine's job.) `idle`: choose it without pulsing (a beat pulse begins it later; see `pulse`). A stage built for another filter leaves the choice
        alone: the engine is replacing it."""
        from .filters import BY_ID, params
        if fid is not None and (fid not in BY_ID or not self.filters_size):
            raise ValueError("no such filter")
        with self._lock:
            if fid is not None and self.filter_only is not None and fid != self.filter_only:
                return
            prev, was_on = self.filter, self.filter_on
            if prev is not None and was_on and prev != fid:
                self._send_filter_off(prev)
            self.filter, self._filter_t0, self.filter_on = fid, time.monotonic(), fid is not None and not idle
            self._pulse_s, self._swell_t0, self._swell_sent = None, None, None
            self.filter_params = (p or params(fid)) if fid is not None else {}
            if fid is not None and not idle:
                self._send_filter_on()

    def set_filter_params(self, fid: str, p: dict):
        """A slider, "Always on" or the colour changed for `fid`: while it is the filter on, the running ffmpeg is told at once; a pulse that was just made a hold stays on,
        a hold that was made a pulse pulses once more and ends."""
        from .filters import BY_ID, param_commands
        with self._lock:
            if self.filter != fid:
                return
            was_hold = bool(self.filter_params.get("hold"))
            self.filter_params = p
            self._swell_sent = None
            if not p.get("bounce", True):
                self._swell_t0 = None
            if not self.filter_on:
                if p.get("hold") and BY_ID[fid]["kind"] == "curve":      # Beat Bounce turned off while it waited for a beat: it is just on now
                    self.filter_on, self._filter_t0 = True, time.monotonic()
                    self._send_filter_on()
                return
            if was_hold and not p.get("hold") and BY_ID[fid]["kind"] == "curve":
                self._filter_t0 = time.monotonic()
            elapsed = time.monotonic() - self._filter_t0
            for c in param_commands(fid, self._pulse_params(), self.pic_now() - elapsed):
                self.cmds.put(c)

    def _swell_step(self):
        """Beat Bounce on a steady effect (Cartoon, Wash): its strength swells on each beat pulse and sits at full when the beat is lost. Called with the lock held, ten times a second;
        types the new level in only when it has moved (and only when no other command is waiting)."""
        from .filters import SWELL_IDLE_S, SWELL_IDS, swell, swell_commands
        l = self.filter
        if l not in SWELL_IDS or not self.filter_on or not self.filter_params.get("bounce", True) or self._swell_t0 is None or not self.cmds.empty():
            return
        x = time.monotonic() - self._swell_t0
        lvl = swell(x, self._pulse_s or 1.0) if x <= SWELL_IDLE_S else 1.0
        if self._swell_sent is None or abs(lvl - self._swell_sent) >= 0.02:
            self._swell_sent = lvl
            for c in swell_commands(l, self.filter_params, lvl):
                self.cmds.put(c)

    def _curve_loop(self):
        """Steps the running pulse: a crossfade's opacity ten times a second (only when no other command is waiting: the logo's
        frame-exact commands go first), then switches the filter off when its pulse has run. A held filter is never stepped or ended."""
        from .filters import BY_ID, STEP_S, seconds, step_commands
        while not self.stop.wait(STEP_S):
            f0 = self._fade_t0
            if f0 is not None:                                  # the crossfade after a cut
                x = time.monotonic() - f0
                if x >= self._fade_secs:
                    self._fade_t0 = None
                    self.cmds.put(b"cblend@fade -1 all_opacity 0.999\n"); self.cmds.put(b"cblend@fade -1 enable 0\n")
                elif self.cmds.empty():
                    self.cmds.put(("cblend@fade -1 all_opacity %.3f\n" % min(0.999, max(0.0, x / self._fade_secs))).encode())
            with self._lock:
                l = self.filter
                self._swell_step()
                if not l or not self.filter_on or BY_ID[l]["kind"] != "curve":
                    continue
                hold = bool(self.filter_params.get("hold"))
                x = time.monotonic() - self._filter_t0
                if not hold and x >= seconds(l, self._pulse_params()):
                    self.filter_on = False                     # over: plain picture again (the filter stays chosen, idle)
                    self._send_filter_off(l)
                    if self.on_filter_end is not None:
                        threading.Thread(target=self.on_filter_end, daemon=True).start()
                    continue
                if self.cmds.empty():                          # a held filter has no crossfade to step, but what moves by itself (Warp's bend) still does
                    for c in step_commands(l, x, self._pulse_params(), time.monotonic()):
                        self.cmds.put(c)

    def status(self) -> dict:
        return {"on": True, "visible": self.visible, "key": self.key_on, "aux_dropped": self.a_dropped, "aux_filled": self.a_filled, "filter": self.filter if self.filter_on else None, "bypassed": self.bypassed, "restarts": self.restarts, "dropped": self.dropped,
                "last_error": self.last_error(), **({"look": self.look_feed.status()} if self.look_feed is not None else {})}


ProgramStage = LogoStage


def make_black_key(ffmpeg: str, encoder: Optional[str] = None):
    """A black keyframe (a vsswitch Frame) to hold the stage's second input open before its source has sent one. None if ffmpeg cannot make it."""
    from vsswitch.core import Splitter
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=30", "-t", "1"] +
                           encoder_args(encoder or default_encoder(), "1M") + ["-pix_fmt", "yuv420p", "-an", "-f", "mpegts", "pipe:1"],
                           capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    sp = Splitter()
    for f in sp.feed(r.stdout) + sp.flush():
        if f.key and f.pts is not None:
            return f
    return None
