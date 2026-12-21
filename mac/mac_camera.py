"""This Mac's own camera as an angle (2026-12-08).

The Mac app opens the camera itself (ffmpeg + AVFoundation + the hardware encoder), so there is no browser tab, no window to keep in
front and no "hidden page" timeout. To the show it is an ordinary phone-class angle: it reports to /api/phone/report like a phone,
is told when to stream and when to record, sends its picture over SRT to the port the show gave it, and records its own file on
this Mac (a Mac keeps its own camera's files: nothing is sent anywhere and back). A small picture goes to the angle's tile.

It runs only while switched on (Camera menu in the Mac app, remembered in the data folder). Everything that touches the world
(HTTP, processes, the clock) is injected, so the tests run without a camera.
"""
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, List, Optional

POLL_S = 2.0
POLL_WAIT_S = 2           # how long the show may hold our poll when nothing changed (it answers at once on a change)
SNAP_EVERY_S = 2
SIZE, FPS = "1920x1080", 30            # a MacBook camera is 1080p: the best it offers


LOOPBACK = ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def reachable_target(target: str, origin: str, resolve=socket.gethostbyname) -> str:
    """The show says where to send ("ip:port") as it sees its own address. Asked through a name that a proxy on the Pi answers (pi.example),
    that address is 127.0.0.1, which is this Mac, so the stream never connected and the angle "didn't start" (2026-12-20). A loopback
    address is replaced by the address the Pi was reached on (resolved once, or the name itself when it cannot be)."""
    host, sep, port = str(target or "").rpartition(":")
    if not sep or host.strip("[]") not in LOOPBACK:
        return target
    name = re.sub(r"^https?://", "", str(origin or "")).split("/")[0].rsplit(":", 1)[0]
    if not name or name in LOOPBACK:
        return target
    try:
        name = resolve(name)
    except OSError:
        pass
    return f"{name}:{port}"


def camera_id(host: Optional[str] = None) -> str:
    """"mac-" + this computer's name: stable, and the show knows from the prefix that it is a Mac that also watches."""
    host = host if host is not None else socket.gethostname()
    return "mac-" + (re.sub(r"[^a-z0-9]+", "-", host.lower().split(".")[0]).strip("-")[:30] or "this-mac")



def battery_pct(run=subprocess.run) -> int:
    """The Mac's battery percentage (100 for a desktop with none)."""
    try:
        out = run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"(\d+)%", out)
        return int(m.group(1)) if m else 100
    except Exception:
        return 100


def _input(ffmpeg: str, device: str) -> List[str]:
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-framerate", str(FPS), "-video_size", SIZE,
            "-pixel_format", "nv12", "-i", device]


def _encode() -> List[str]:
    return ["-c:v", "h264_videotoolbox", "-b:v", "12M", "-g", str(FPS), "-bf", "0", "-pix_fmt", "yuv420p"]


def _snap(path: str) -> List[str]:
    # a second output: one small picture every SNAP_EVERY_S seconds, overwritten, for the angle's tile
    return ["-map", "0:v", "-an", "-vf", f"fps=1/{SNAP_EVERY_S},scale=640:-2", "-q:v", "6", "-update", "1", "-y", path]


def stream_cmd(ffmpeg: str, device: str, target: str, snap: str, latency_ms: int = 120) -> List[str]:
    """The picture to the show over SRT (the show listens, we call). `target` is "ip:port" as the show gave it."""
    return (_input(ffmpeg, device) + ["-map", "0:v"] + _encode() +
            ["-f", "mpegts", f"srt://{target}?mode=caller&latency={latency_ms}&pkt_size=1316"] + _snap(snap))


def record_cmd(ffmpeg: str, device: str, path: str, snap: str, audio: bool = True) -> List[str]:
    """This Mac's own recording: fragmented, so a crash or a pulled plug still leaves a playable file. With the Mac's own sound (2026-12-11) so it can
    be lined up with the other cameras later; `audio=False` is the picture alone (the microphone was refused)."""
    if not audio:
        return (_input(ffmpeg, device) + ["-map", "0:v"] + _encode() +
                ["-f", "mov", "-movflags", "frag_keyframe+empty_moov", path] + _snap(snap))
    cmd = _input(ffmpeg, device + ":default")
    return (cmd + ["-map", "0:v", "-map", "0:a"] + _encode() + ["-c:a", "aac", "-b:a", "128k", "-ar", "48000"] +
            ["-f", "mov", "-movflags", "frag_keyframe+empty_moov", path] + _snap(snap))


def watch_cmd(ffmpeg: str, device: str, snap: str) -> List[str]:
    """Holds the camera open the whole time the switch is on and gives a small picture every SNAP_EVERY_S seconds for the tile. Opening and closing the
    camera for each picture, or for each stream, made the Mac's camera light blink; with this running it stays on, steadily, and streaming/recording
    only add and remove their own readers."""
    return _input(ffmpeg, device) + _snap(snap)


def _post(url: str, body: bytes, ctype: str = "application/json", timeout: float = 5.0) -> dict:
    req = urllib.request.Request(url, body, {"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def reaper_cmd(parent_pid: int, child_pid: int) -> List[str]:
    """A tiny shell that waits until this app (parent) or the camera process (child) is gone, then stops the camera. The app may be force-quit
    or crash, so it cannot be relied on to clean up: 2026-12-08, a watcher ffmpeg outlived a closed app by 1.5 hours and the Mac's camera light
    stayed on. TERM (not KILL) so a recording is finished properly."""
    return ["/bin/sh", "-c", "while kill -0 $0 2>/dev/null && kill -0 $1 2>/dev/null; do sleep 1; done; kill $1 2>/dev/null",
            str(parent_pid), str(child_pid)]


def start_reaper(child_pid: int, parent_pid: Optional[int] = None) -> None:
    try:
        subprocess.Popen(reaper_cmd(parent_pid or os.getpid(), child_pid), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        pass


def leftover_cameras(ps_out: str) -> List[int]:
    """Process ids from `ps -axo pid=,ppid=,command=` of camera ffmpegs (-f avfoundation) whose parent is gone (parent 1): an earlier run's."""
    out: List[int] = []
    for line in ps_out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[1] == "1" and parts[0].isdigit() and re.search(r"ffmpeg\s.*-f avfoundation", parts[2]):
            out.append(int(parts[0]))
    return out


def stop_leftover_cameras(run=subprocess.run, kill=os.kill) -> int:
    """Stop any camera left running by an earlier run of the app. Returns how many were stopped."""
    try:
        ps = run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    n = 0
    for pid in leftover_cameras(ps):
        try:
            kill(pid, 15); n += 1
        except OSError:
            pass
    return n


class MacCamera:
    def __init__(self, origin: Callable[[], str], ffmpeg: str, rec_dir: str, post=_post, spawn=subprocess.Popen, now=time.time,
                 host: Optional[str] = None, device: str = "0", battery=battery_pct, reaper=start_reaper):
        self.origin, self.ffmpeg, self.rec_dir = origin, ffmpeg, rec_dir
        self.post, self.spawn, self.now, self.device, self.battery, self.reaper = post, spawn, now, device, battery, reaper
        self.id = camera_id(host)
        self.model = (host or socket.gethostname()).split(".")[0][:60] or "This Mac"
        self.snap = os.path.join(tempfile.gettempdir(), f"{self.id}.jpg")
        self.stream_p = None
        self.stream_target = ""
        self.use_poll = True
        self.rec_p = None
        self.rec_path = ""
        self.watch_p = None
        self.snap_idle = os.path.join(tempfile.gettempdir(), f"{self.id}-idle.jpg")
        self.snap_sent = 0.0
        self.snap_every = 0
        self.last_ok = 0.0
        self.error = ""
        self.rec_audio, self.rec_at, self.audio_ok = True, 0.0, True       # sound in the recording; off for good if the microphone is refused

    # --- what we are doing now -----------------------------------------------------------------------------------------------
    AUDIO_TRY_S = 8.0
    STOP_GRACE_S = 3.0
    _unwanted_at = 0.0

    @staticmethod
    def _alive(p) -> bool:
        return p is not None and p.poll() is None

    def report(self) -> dict:
        streaming = self._alive(self.stream_p)
        return {"id": self.id, "model": self.model, "app": "Mac camera", "battery_pct": self.battery(), "recording": self._alive(self.rec_p),
                "streaming": streaming, "stream_ok": streaming, "follows_record": True, "camera": True, "error": self.error or None,
                "stream_size": "1080p", "files": [], "audio": self.audio_ok}

    def tick(self) -> Optional[dict]:
        """One round: tell the show what we are doing, do what it wants. Returns its reply (None when it cannot be reached)."""
        origin = self.origin()
        if not origin:
            self._stop_all()
            return None
        try:
            if self.use_poll:
                # 2026-12-20: asked like a phone does, by long-poll: the show's "stream now" reaches this Mac the moment it is decided, not at
                # the next 2 s look (a cut to the Mac angle took 5+ s to land, and the director gave up on it before the picture came)
                reply = self.post(origin + f"/api/phone/poll?wait={POLL_WAIT_S}", json.dumps(self.report()).encode(), timeout=POLL_WAIT_S + 6)
            else:
                reply = self.post(origin + "/api/phone/report", json.dumps(self.report()).encode())
        except urllib.error.HTTPError as e:
            if e.code == 404 and self.use_poll:
                self.use_poll = False                  # an older show without the long-poll: the plain report, as before
            self.error = ""
            return None
        except Exception as e:
            self.error = ""
            if self.now() - self.last_ok > 20:         # the show has been out of reach a while: stop sending, keep recording
                self._stop_stream()
            return None
        self.last_ok = self.now()
        if not reply.get("ok", True):
            self._stop_all()
            return reply
        self.snap_every = int(reply.get("snapshot_every") or 0)
        want_stream = bool(reply.get("stream")) and bool(reply.get("stream_to"))
        self._want(want_stream, reachable_target(str(reply.get("stream_to") or ""), origin), bool(reply.get("record")))
        self._send_snapshot(origin)
        return reply

    def _want(self, stream: bool, target: str, record: bool) -> None:
        if stream and (not self._alive(self.stream_p) or self.stream_target != target):
            self._stop_stream()
            self.stream_target = target
            self.stream_p = self._start(stream_cmd(self.ffmpeg, self.device, target, self.snap))
        elif not stream:
            # 2026-12-20: the show's "stream" can drop for half a second and come back (a hold being set or released); stopping the camera for
            # that cost a restart (1-3 s with no picture). Stopped only after it has stayed unwanted for STOP_GRACE_S.
            if self.stream_p is not None:
                self._unwanted_at = self._unwanted_at or self.now()
                if self.now() - self._unwanted_at >= self.STOP_GRACE_S:
                    self._stop_stream()
        if stream:
            self._unwanted_at = 0.0
        if record and not self._alive(self.rec_p):
            if self.rec_p is not None and self.rec_audio and self.now() - self.rec_at < self.AUDIO_TRY_S:
                self.audio_ok = False                  # it ended almost at once with sound: the microphone is refused, so the picture alone
            os.makedirs(self.rec_dir, exist_ok=True)
            self.rec_path = os.path.join(self.rec_dir, time.strftime("Mac camera %Y-%m-%d %H.%M.%S", time.localtime(self.now())) + ".mov")
            self.rec_audio, self.rec_at = self.audio_ok, self.now()
            self.rec_p = self._start(record_cmd(self.ffmpeg, self.device, self.rec_path, self.snap, audio=self.audio_ok))
        elif not record:
            self._stop_rec()

    LOG_PATH = os.path.expanduser("~/Library/Logs/video_streamer_camera.log")
    LOG_MAX = 1_000_000

    def _log_file(self, cmd: List[str]):
        """Where a camera process's own error output goes (2026-12-20: it was thrown away, so "didn't start" could not be explained). One
        line says what started and when; the file is cut back when it gets large. None when it cannot be opened."""
        try:
            os.makedirs(os.path.dirname(self.LOG_PATH), exist_ok=True)
            if os.path.exists(self.LOG_PATH) and os.path.getsize(self.LOG_PATH) > self.LOG_MAX:
                os.replace(self.LOG_PATH, self.LOG_PATH + ".old")
            fh = open(self.LOG_PATH, "ab")
            what = "stream" if "srt" in " ".join(cmd) else "record" if cmd and str(cmd[-1]).endswith(".mov") else "snapshot"
            fh.write(f"--- {time.strftime('%F %T', time.localtime(self.now()))} {what} starts\n".encode()); fh.flush()
            return fh
        except OSError:
            return None

    def _start(self, cmd: List[str]):
        log = self._log_file(cmd)
        try:
            self.error = ""
            p = self.spawn(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log if log is not None else subprocess.DEVNULL)
            if getattr(p, "pid", None):
                self.reaper(p.pid)                  # ends it even if this app is force-quit or crashes
            return p
        except OSError as e:
            self.error = "camera: " + str(e)[:60]
            return None
        finally:
            if log is not None:
                log.close()                         # the child has its own copy of the file

    def _hold(self) -> None:
        if not self._alive(self.watch_p):
            self.watch_p = self._start(watch_cmd(self.ffmpeg, self.device, self.snap_idle))

    def _send_snapshot(self, origin: str) -> None:
        self._hold()
        try:
            path = max((x for x in (self.snap, self.snap_idle) if os.path.exists(x)), key=os.path.getmtime)
            m = os.path.getmtime(path)
            if m <= self.snap_sent:
                return
            with open(path, "rb") as f:
                data = f.read()
            if data.startswith(b"\xff\xd8"):
                self.post(origin + "/api/phone/snapshot?id=" + self.id, data, "image/jpeg")
                self.snap_sent = m
        except Exception:
            pass

    # --- stopping ------------------------------------------------------------------------------------------------------------
    @staticmethod
    def _end(p) -> None:
        if p is None or p.poll() is not None:
            return
        try:
            p.terminate()
            p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def _stop_stream(self) -> None:
        self._end(self.stream_p); self.stream_p = None; self.stream_target = ""

    def _stop_rec(self) -> None:
        self._end(self.rec_p); self.rec_p = None

    def _stop_all(self) -> None:
        self._stop_stream(); self._stop_rec(); self._end(self.watch_p); self.watch_p = None

    def stop(self) -> None:
        self._stop_all()

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:                     # never let the thread die: the camera is a bonus, the show goes on
                print("mac camera:", e, flush=True)
            stop.wait(0.2 if self.use_poll else POLL_S)
        self.stop()
