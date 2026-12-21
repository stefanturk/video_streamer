#!/usr/bin/env python3
"""Video Streamer as a Mac app: a window around the same control room the Pi runs (the Video Streamer server).

It opens on the shared Steezy start page (pi_or_mac.py, the same one Stage Lighting uses): it looks for
a Pi running Video Streamer (the address used last, then the Video Streamer server and the Video Streamer server:9200).
  - "Use the Pi" shows the Pi's control room in the window and runs nothing on this Mac.
  - "Run on this Mac" runs the show here: the phones stream SRT to this Mac (ports 9100+), the
    control room is on http://localhost:9200 (other devices: http://<this Mac's address>:9200).
  - No Pi found: run here, or "Connect to my Pi..." with your own Pi's address (remembered).

Running here is tools/mac_show.sh without Terminal or Docker: the Steezy Studio engine's ffmpeg has
SRT built in. MediaMTX (bundled by make_app.sh when it could fetch it) gives the near-live preview and
lets guests film from their phones' browsers; without it the preview falls back to HLS and guests can't
film. The Mac stays awake while the show runs here (caffeinate). Nothing in vsapp/ is Mac-specific.

Settings, band logos and loops (assets/), the guests' certificate and the HLS segments live in
~/Library/Application Support/Video Streamer, never in the app (a signed bundle is read-only).
Log: ~/Library/Logs/video_streamer.log.

    python3 launcher.py               the window (what the app runs)
    python3 launcher.py --serve       only the server (the window starts this itself)
"""
from __future__ import annotations

import json
from typing import Optional
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

APP_NAME = "Video Streamer"
ADVERTISE_NAME = "videostreamer-mac"      # the phone app only keeps names starting "videostreamer-"
HOST = "127.0.0.1"
PORT = 9200                     # the Pi answers on 80 (and 9200): the Mac never pretends to be the Video Streamer server
SRT_BASE = 9100                 # phones stream here, one UDP port per phone
TLS_PORT = 443                  # the guests' camera page (https; 443 on the Pi too, so the link has no port number)
TLS_FALLBACK = 9443             # used instead if 443 is taken or refused (the health line says so)
LIGHTS = "http://127.0.0.1:9100/state"      # Stage Lighting's Mac app, when it runs on this Mac too
PI_ADDRESSES = []               # no built-in Pi name: the Pi is the address saved in pi.json (picked once on the start page)
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.expanduser("~/Library/Logs/video_streamer.log")
ENGINE_BIN = os.path.expanduser("~/Library/Application Support/Steezy Studio/engine/bin")
HELPER_PORT = 9300              # the helper that writes the phones' files to the chosen drive (tools/mac_helper.py)
HELPER_STATE = os.path.expanduser("~/.video_streamer_helper")      # the same place tools/mac_helper.sh uses: one key, one history
DEFAULT_DEST = os.path.expanduser("~/Movies/VideoStreamer")


def data_dir() -> str:
    return os.environ.get("VIDEO_STREAMER_DATA") or os.path.expanduser("~/Library/Application Support/Video Streamer")


def with_engine_path(env: dict, engine_bin: str = ENGINE_BIN) -> dict:
    """The Studio engine's ffmpeg/ffprobe first (they have SRT; Homebrew's don't), then Homebrew, then the rest."""
    env = dict(env)
    env["PATH"] = ":".join([engine_bin, "/opt/homebrew/bin", "/usr/local/bin", env.get("PATH") or "/usr/bin:/bin"])
    return env


def mediamtx_paths(res: str = HERE) -> tuple:
    return os.path.join(res, "mediamtx", "mediamtx"), os.path.join(res, "mediamtx", "mediamtx-mac.yml")


def server_args(data: str, mediamtx: bool, store: str = "") -> list:
    a = ["--port", str(PORT), "--srt-base", str(SRT_BASE), "--settings", os.path.join(data, "settings.json"),
         "--assets", os.path.join(data, "assets"), "--hls-dir", os.path.join(data, "hls"), "--lights", LIGHTS,
         "--show-audio", "9410"]        # the lights app's sound tap (UDP 127.0.0.1:9410) is muxed into the program
    if mediamtx:                # MediaMTX relays the program (WebRTC preview) and the guests' cameras
        a += ["--webrtc-srt", "udp://127.0.0.1:8891", "--tls-port", str(TLS_PORT), "--tls-fallback", str(TLS_FALLBACK)]
    if store:                   # where the phones' files go: the helper below, with its key file (no Pi needed)
        a += ["--store", "mac=http://127.0.0.1:%d,%s" % (HELPER_PORT, store)]
    return a


# --- phones only: this Mac collects their files --------------------------------------------------------------------------------
def ensure_key(state_dir: str) -> str:
    """The helper's key, made once (the server reads this file at start, so it must exist before the server starts)."""
    os.makedirs(state_dir, exist_ok=True)
    p = os.path.join(state_dir, "key")
    try:
        k = open(p).read().strip()
        if k:
            return k
    except OSError:
        pass
    k = secrets.token_urlsafe(12)
    with open(p, "w") as fh:
        fh.write(k)
    os.chmod(p, 0o600)
    return k


def collect_dest(data: str) -> str:
    """Where this Mac puts the phones' files (the 2TB, any drive, or the Movies folder). A damaged file never blocks starting."""
    try:
        d = json.load(open(os.path.join(data, "collect.json"))).get("dest")
        if isinstance(d, str) and d:
            return d
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_DEST


def set_collect_dest(data: str, dest: str) -> None:
    os.makedirs(data, exist_ok=True)
    tmp = os.path.join(data, "collect.json.tmp")
    with open(tmp, "w") as fh:
        json.dump({"dest": dest}, fh)
    os.replace(tmp, os.path.join(data, "collect.json"))


def helper_args(dest: str, state: str, port: int = HELPER_PORT) -> list:
    a = ["--dest", dest, "--state", state, "--port", str(port), "--label", os.path.basename(dest.rstrip("/")) or dest, "--kind", "mac"]
    if dest.startswith("/Volumes/"):          # an external drive: if it is unplugged, write nothing (never fill this Mac's own disk instead)
        a.append("--require-mount")
    return a


def advertise_cmd(port: int = PORT) -> list:
    """Tell phones on this Wi-Fi where the control room is, by name (macOS' own dns-sd; the Android app browses for the same service).
    The name MUST start with "videostreamer-": the phone's NsdFinder (NSD_PREFIX in ControlRoomLogic.kt) ignores every other name,
    so a plain "Video Streamer" was never found (2026-11-25, the 8A on the home network)."""
    return ["dns-sd", "-R", ADVERTISE_NAME, "_videostreamer._tcp", "local", str(port)]


def helper_script(res: str = HERE) -> str:
    for p in (os.path.join(res, "mac_helper.py"), os.path.join(res, "..", "tools", "mac_helper.py")):
        if os.path.isfile(p):
            return os.path.abspath(p)
    return os.path.abspath(os.path.join(res, "mac_helper.py"))


class Services:
    """The helper that receives the phones' files and the announcement of this Mac, started once, stopped with the show."""

    def __init__(self, data: str, popen=subprocess.Popen, helper_script=helper_script, state: str = HELPER_STATE,
                 helper_busy=lambda: port_busy(HELPER_PORT)):
        self.data, self.popen, self.state, self.helper_busy = data, popen, state, helper_busy
        self.script = helper_script() if callable(helper_script) else helper_script
        self.procs = []

    def start(self) -> None:
        if self.procs:
            return
        ensure_key(self.state)
        quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cmds = [advertise_cmd()]
        if not self.helper_busy():                  # the background receiver (started at login) already answers: use it, never a second
            cmds.insert(0, [sys.executable, "-u", self.script] + helper_args(collect_dest(self.data), self.state))
        for cmd in cmds:
            try:
                self.procs.append(self.popen(cmd, **quiet))
            except OSError as e:
                print("could not start %s (%s)" % (cmd[0], e), flush=True)

    def stop(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
        self.procs = []


# --- 2026-11-25: started at login, quietly receiving and filing every set (the owner: "wake up with everything on the drive") ----------
ARCHIVE_VOL = "/Volumes/2TB Storage"
AGENT = os.path.expanduser("~/Library/LaunchAgents/com.stefan.videostreamer.background.plist")
AGENT_LABEL = "com.stefan.videostreamer.background"


def background_plan(vol_present: bool, vol: str = ARCHIVE_VOL, home: str = os.path.expanduser("~"), state: str = HELPER_STATE):
    """(receiving folder, helper state folder, helper arguments): the 2TB when it is plugged in, else this Mac's disk, same layout.
    Both count as safe for the Pi to clear (2026-11-25); each has its own state so a half-received file never crosses drives."""
    if vol_present:
        root = vol
        dest = os.path.join(vol, "video_streamer", "inbox")
        st = os.path.join(state, "2tb")
        extra = ["--require-mount", "--label", "2TB",
                 "--adopt-from", os.path.join(state, "mac"), "--adopt-root", os.path.join(home, "Movies", "VideoStreamer")]   # what the mover brought over is ours now
    else:
        root = os.path.join(home, "Movies", "VideoStreamer")
        dest = os.path.join(root, ".incoming")          # hidden staging: files are filed into <Band> Shows/<date> <Where>/ as they verify
        st = os.path.join(state, "mac")
        extra = ["--label", "Mac disk"]
    cam = os.path.join(home, "Movies", "Video Streamer", "Mac camera")     # where mac_camera records (2026-12-11: the helper files them into their shows)
    return dest, st, ["--dest", dest, "--state", st, "--port", str(HELPER_PORT), "--kind", "mac", "--archive", "--file-into", root,
                      "--mac-camera-dir", cam] + extra


def share_key(state: str = HELPER_STATE) -> str:
    """One key for both places (the Pi knows only one)."""
    k = ensure_key(state)
    for sub in ("2tb", "mac"):
        os.makedirs(os.path.join(state, sub), exist_ok=True)
        p = os.path.join(state, sub, "key")
        with open(p, "w") as fh:
            fh.write(k)
        os.chmod(p, 0o600)
    return k


BG_REL = os.path.join("Contents", "Library", "LoginItems", APP_NAME + " Background.app")


def background_app(app: str) -> str:
    """The small receiver app inside the bundle (its own bundle id, so the Dock icon still opens a window); the app itself on an old build."""
    h = os.path.join(app, BG_REL)
    return h if os.path.isdir(h) else app


def login_plist(app: str) -> str:
    """The login agent: it opens the background receiver app (a new instance, no window) so macOS asks an APP for the 2TB, once."""
    args = ["/usr/bin/open", "-n", "-g", "-j", "-a", background_app(app), "--args", "--background"]
    arr = "".join(f"<string>{a}</string>" for a in args)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n'
            f"  <key>Label</key><string>{AGENT_LABEL}</string>\n  <key>ProgramArguments</key><array>{arr}</array>\n"
            "  <key>RunAtLoad</key><true/>\n</dict></plist>\n")


def app_path() -> str:
    """This app's bundle (…/Video Streamer.app), when running from one."""
    p = os.path.abspath(os.path.join(HERE, "..", ".."))
    return p if p.endswith(".app") else ""


def set_login(on: bool, app: str = "") -> str:
    """Start at login (default on): write or remove the agent. Returns what happened."""
    app = app or app_path()
    if on:
        if not app:
            return "not running from the app: nothing to start at login"
        os.makedirs(os.path.dirname(AGENT), exist_ok=True)
        want = login_plist(app)
        try:
            have = open(AGENT).read()
        except OSError:
            have = ""
        if have != want:
            with open(AGENT, "w") as fh:
                fh.write(want)
            subprocess.run(["launchctl", "unload", AGENT], capture_output=True)
            subprocess.run(["launchctl", "load", "-w", AGENT], capture_output=True)
        return "starts at login"
    subprocess.run(["launchctl", "unload", "-w", AGENT], capture_output=True)
    try:
        os.remove(AGENT)
    except OSError:
        pass
    return "no longer starts at login"


def login_wanted(data: str) -> bool:
    try:
        return bool(json.load(open(os.path.join(data, "login.json"))).get("start_at_login", True))
    except (OSError, ValueError, AttributeError):
        return True


def single_instance(path: str):
    """An open, locked file while this is the only background copy; None when another already holds it (that copy exits)."""
    import fcntl
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fh = open(path, "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def background(poll_s: float = 5.0) -> None:
    """The receiver (with the filer) on the 2TB or this Mac's disk, switching within seconds when the 2TB comes or goes; the Mac
    kept awake only while files arrive; sets that waited on the Mac's disk moved to the 2TB once it is back."""
    lock = single_instance(os.path.join(HELPER_STATE, "background.lock"))
    if lock is None:
        print("another Video Streamer is already receiving in the background", flush=True)
        return
    os.environ.update(with_engine_path(os.environ))
    share_key()
    script = helper_script()
    cur, cur_args, proc, awake = None, None, None, None
    sys.path.insert(0, os.path.dirname(script))
    mover = None
    while True:
        want = os.path.isdir(ARCHIVE_VOL)
        # 2026-12-20: also when the receiver's arguments changed (a rebuilt app adds one): the old receiver kept running without the Mac
        # camera folder and never filed the Mac's own recording into its show
        if want != cur or background_plan(want)[2] != cur_args or proc is None or proc.poll() is not None:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            dest, st, args = background_plan(want)
            cur_args = args
            os.makedirs(dest, exist_ok=True)
            os.makedirs(st, exist_ok=True)
            proc = subprocess.Popen([sys.executable, "-u", script] + args, stdout=open(os.path.join(st, "helper.out"), "ab"),
                                    stderr=subprocess.STDOUT)
            cur = want
            print(time.strftime("%F %T"), "receiver on", "the 2TB" if want else "this Mac's disk", flush=True)
        if want and (mover is None or not mover.is_alive()):
            src = os.path.join(os.path.expanduser("~"), "Movies", "VideoStreamer")
            def move(src=src):
                try:
                    import mac_filer
                    n = mac_filer.migrate(src, ARCHIVE_VOL, log=lambda *m: print(*m, flush=True))
                    if n:
                        print(time.strftime("%F %T"), "moved", n, "files from this Mac's disk to the 2TB", flush=True)
                except Exception as e:
                    print("moving to the 2TB:", e, flush=True)
            mover = threading.Thread(target=move, daemon=True); mover.start()
        busy = _helper_busy()                       # keep the Mac awake while something arrives (a whole night's sets)
        if busy and (awake is None or awake.poll() is not None):
            awake = subprocess.Popen(["caffeinate", "-i", "-t", "300"])
        time.sleep(poll_s if not busy else 2.0)


def _helper_busy() -> bool:
    """Is the receiver taking a file right now (its /status 'busy' or an active upload)? Needs the key."""
    try:
        key = open(os.path.join(HELPER_STATE, "key")).read().strip()
        req = urllib.request.Request("http://127.0.0.1:%d/status" % HELPER_PORT, headers={"X-Helper-Key": key})
        st = json.load(urllib.request.urlopen(req, timeout=3))
        return bool(st.get("busy") or st.get("active"))
    except Exception:
        return False


def _exit_with_parent(parent_pid: int) -> None:
    """The show must not outlive its window: SIGTERM ourselves (vsapp shuts down cleanly on it)."""
    def watch():
        while True:
            time.sleep(1.0)
            if os.getppid() != parent_pid:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(8)
                os._exit(0)
    threading.Thread(target=watch, daemon=True).start()


def serve() -> None:
    """The child: MediaMTX (if bundled), then vsapp's own main() with the Mac's arguments."""
    data = data_dir()
    for sub in ("assets", "hls"):
        os.makedirs(os.path.join(data, sub), exist_ok=True)
    sys.pycache_prefix = os.path.join(data, "pycache")         # the bundle stays untouched
    os.environ.update(with_engine_path(os.environ))
    _exit_with_parent(os.getppid())
    services = Services(data)
    services.start()
    mtx_bin, mtx_conf = mediamtx_paths()
    mtx = None
    if os.access(mtx_bin, os.X_OK):
        try:
            mtx = subprocess.Popen([mtx_bin, mtx_conf], stdout=open(os.path.join(data, "mediamtx.log"), "ab"),
                                   stderr=subprocess.STDOUT, cwd=data)
        except OSError as e:
            print("MediaMTX could not start (%s): no near-live preview, guests can't film" % e, flush=True)
    sys.path.insert(0, HERE)
    os.chdir(data)
    try:
        from vsapp.__main__ import main as vsapp_main
        vsapp_main(server_args(data, mediamtx=mtx is not None, store=os.path.join(HELPER_STATE, "key")))
    finally:
        services.stop()
        if mtx is not None and mtx.poll() is None:
            mtx.terminate()
            try:
                mtx.wait(timeout=5)
            except subprocess.TimeoutExpired:
                mtx.kill()


def port_busy(port: int) -> bool:
    """Something already answers on this port (an old tools/mac_show.sh, another copy of the app)."""
    try:
        with socket.create_connection((HOST, port), timeout=0.5):
            return True
    except OSError:
        return False


def wait_until_up(child, port: int = PORT, seconds: float = 40.0) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if child.poll() is not None:
            return False
        try:
            urllib.request.urlopen("http://%s:%d/state" % (HOST, port), timeout=1.0)
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            time.sleep(0.4)
    return False


def log_tail(lines: int = 6) -> str:
    try:
        with open(LOG, errors="replace") as f:
            return "".join(f.readlines()[-lines:]).strip()
    except OSError:
        return ""


def show_problem(text: str) -> None:
    script = 'display dialog "%s" with title "%s" buttons {"OK"} default button 1 with icon caution' % (
        text.replace('"', "'")[:900], APP_NAME)
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        pass


def _shared():
    """The Steezy start page: beside this file in the app, or in the neighbouring steezy_studio folder."""
    try:
        import pi_or_mac
    except ImportError:
        sys.path.insert(0, os.path.join(HERE, "..", "..", "steezy_studio", "build"))
        import pi_or_mac
    return pi_or_mac


class Local:
    """The show on this Mac, started at most once however often "Run on this Mac" is pressed."""

    def __init__(self, popen=subprocess.Popen, wait=None, port_busy=port_busy):
        self.popen, self.wait, self.child, self.awake = popen, wait or wait_until_up, None, None
        self.port_busy = port_busy

    def __call__(self) -> tuple:
        if self.child is None or self.child.poll() is not None:
            # Never trust a port someone else holds: our server would fail to start while the
            # "is it up?" check got its answer from the other one.
            if self.port_busy(PORT):
                return False, ("Something else on this Mac is already using port %d (an old tools/mac_show.sh, "
                               "or %s open twice?). Close it and press Run on this Mac again." % (PORT, APP_NAME))
            os.makedirs(data_dir(), exist_ok=True)
            self.child = self.popen([sys.executable, "-u", os.path.abspath(__file__), "--serve"])
        if not self.wait(self.child):
            return False, "%s could not start.\n\n%s\n\nFull log: %s" % (APP_NAME, log_tail(), LOG)
        if self.awake is None and self.popen is subprocess.Popen:
            try:                    # no sleep (screen or Wi-Fi) while the show runs here; ends with this process
                self.awake = subprocess.Popen(["caffeinate", "-dimsu", "-w", str(os.getpid())])
            except OSError:
                pass
        return True, "http://%s:%d/" % (HOST, PORT)

    def stop(self) -> None:
        for p, grace in ((self.child, 10), (self.awake, 2)):
            if p is not None and p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=grace)
                except subprocess.TimeoutExpired:
                    p.kill()


def make_start(run_here, opener=urllib.request.urlopen):
    P = _shared()
    return P.Start(APP_NAME, data_dir(), PI_ADDRESSES,
                   lambda url: P.looks_like(url, P.video_state, opener=opener), run_here, "the show")


def pi_history(P, data: str) -> bool:
    """Has a Pi ever been used from this app? (its address saved, last used, or any address it answered on). If so, a Pi that does not
    answer at launch is NOT a reason to start a program of our own on this Mac: it is probably just on another network (2026-12-12)."""
    import reconnect
    mem = P.load_memory(data)
    return bool(mem.get("pi") or mem.get("last") == "pi" or reconnect.seen(data))


def pi_candidates(P, data: str, origin: str = "") -> list:
    import reconnect
    return reconnect.candidates(origin, data, saved=P.load_memory(data).get("pi", ""), defaults=list(PI_ADDRESSES) + PiWatch.NAMES)


def find_saved_pi(P, data: str, opener=urllib.request.urlopen, deadline: float = 3.0) -> str:
    """The page of the Pi this app used before, if any known address answers now ("" otherwise): the saved address, every address it has
    answered on (one per network), and its usual name, all asked at once (a few seconds at most). The one that answers is remembered, so the
    next launch on this network goes straight to it. With no Pi ever used there is no search at all."""
    import reconnect
    if not pi_history(P, data):
        return ""
    prober = reconnect.Prober(lambda url: P.looks_like(url, P.video_state, opener=opener))
    found = reconnect.find(lambda c, probe, deadline=reconnect.DEADLINE_S: P.find_pi(c, probe, deadline=deadline),
                           pi_candidates(P, data), prober, data)
    if not found:
        return ""
    reconnect.remember(data, found)
    return found.rstrip("/") + "/"


def choose_start(P, data: str, local, opener=urllib.request.urlopen, option: bool = False) -> tuple:
    """What the app opens on: ("choose", "") the full choice (Option held); ("pi", url); ("seek", "") a Pi was used before but does not answer
    yet, so keep looking and never start our own program by ourselves; ("mac", url) first ever launch or no Pi: this Mac's own program;
    ("problem", message) this Mac's program could not start."""
    if option:
        return "choose", ""
    where = find_saved_pi(P, data, opener)
    if where:
        P.save_memory(data, last="pi")
        return "pi", where
    if pi_history(P, data):
        return "seek", ""
    ok, where = local()
    return ("mac", where) if ok else ("problem", where)


class Seeker:
    """The window while a Pi that was used before does not answer (on another network, off, or not up yet): "Looking for your Pi…", asking every
    known address again every few seconds, forever, and going to it the moment one answers. "Run on this Mac instead" is the only way to start
    a program of our own from here. The page may call only look() and run_here(), by exact name (the same rule as pi_or_mac.Start)."""
    FUNCTIONS = ("look", "run_here", "connect")

    def __init__(self, data: str, local, P=None, opener=urllib.request.urlopen):
        self.data, self.local, self.P, self.opener = data, local, P or _shared(), opener
        self.window, self.left = None, False

    def attach(self, window) -> None:
        self.window = window
        if hasattr(window, "expose"):
            if getattr(window, "_js_api", None) is self:
                window._js_api = None
            def named(fn, name):
                def call(*a): return fn(*a)
                call.__name__ = call.__qualname__ = name
                return call
            window.expose(*[named(getattr(self, n), n) for n in self.FUNCTIONS])

    def _go(self, url: str) -> None:
        self.left = True
        self.window.load_url(url)

    def look(self) -> dict:
        if self.left:
            return {"found": "", "left": True}
        where = find_saved_pi(self.P, self.data, self.opener)
        if where:
            self.P.save_memory(self.data, last="pi")
            self._go(where)
        return {"found": where}

    def connect(self, addr: str) -> dict:
        """"Connect to my Pi…": an address typed by hand, checked the same way as on the Option page (pi_or_mac.Start.connect): one plain address,
        its usual ports tried when none is typed, and it must really be a Video Streamer. What the person chose is saved as the Pi."""
        if self.left:
            return {"ok": False, "message": "This window has moved on."}
        P = self.P
        url = P.normalize(addr if isinstance(addr, str) else "")
        if not url:
            return {"ok": False, "message": "That doesn't look like an address. Try something like 192.168.1.20 or mypi.local:9000."}
        tries = [url]
        if P.port_of(url) is None:                       # no port typed: also the one the control room answers on besides 80
            tries.append("%s:%d" % (url, PORT))
        import reconnect
        found = reconnect.find(lambda c, probe, deadline=reconnect.DEADLINE_S: P.find_pi(c, probe, deadline=deadline), tries,
                               reconnect.Prober(lambda u: P.looks_like(u, P.video_state, opener=self.opener)), self.data)
        if not found:
            return {"ok": False, "message": "Nothing at %s is running %s. Check the address and that the Pi is on." % (url, APP_NAME)}
        import reconnect
        reconnect.remember(self.data, found)
        P.save_memory(self.data, pi=found, last="pi")
        self._go(found.rstrip("/") + "/")
        return {"ok": True}

    def run_here(self) -> dict:
        if self.left:
            return {"ok": False, "message": "This window has moved on."}
        try:
            ok, where = self.local()
        except Exception as e:
            ok, where = False, "%s could not start: %s" % (APP_NAME, e)
        if not ok:
            return {"ok": False, "message": where}
        self.P.save_memory(self.data, last="mac")
        self._go(where)
        return {"ok": True}


SEEK_PAGE = """<!doctype html><meta charset="utf-8"><title>__APP__</title>
<body style="margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#16171b;color:#e9e7e2;font:15px/1.5 -apple-system,system-ui,sans-serif">
<div style="width:min(480px,90vw);text-align:center;display:flex;flex-direction:column;gap:14px">
<div style="font-size:20px;font-weight:700">Looking for your Pi…</div>
<div id="s" style="color:#8b8d95">It is not answering on this network yet. Trying every address it has used; this window opens it by itself the moment it answers.</div>
<div><button id="mac" style="font:inherit;font-weight:600;border-radius:7px;padding:9px 18px;cursor:pointer;border:1px solid #a78bfa;background:transparent;color:#a78bfa">Run on this Mac instead</button></div>
<div><button id="other" style="font:inherit;font-weight:600;border-radius:7px;padding:9px 18px;cursor:pointer;border:1px solid #a78bfa;background:transparent;color:#a78bfa">Connect to my Pi…</button></div>
<div id="addr" hidden style="display:flex;gap:10px"><input id="where" placeholder="Pi address, e.g. 192.168.1.20 or mypi.local:9000" style="flex:1;min-width:0;background:#16171b;color:#e9e7e2;border:1px solid #2c2f37;border-radius:7px;padding:8px 10px;font:inherit"><button id="go" style="font:inherit;font-weight:600;border-radius:7px;padding:9px 18px;cursor:pointer;border:1px solid #a78bfa;background:#a78bfa;color:#16171b">Connect</button></div>
<div id="m" style="color:#ff6b5e;font-size:13px;min-height:18px"></div></div>
<script>
 let stop = false;
 async function loop() { while (!stop) { try { const r = await pywebview.api.look(); if (r && (r.found || r.left)) return; } catch (e) {} await new Promise(r => setTimeout(r, 2500)); } }
 document.getElementById("mac").onclick = async () => { stop = true; document.getElementById("s").textContent = "Starting on this Mac…";
   try { const r = await pywebview.api.run_here(); if (!r || !r.ok) { document.getElementById("m").textContent = (r && r.message) || ""; stop = false; loop(); } } catch (e) { stop = false; loop(); } };
 document.getElementById("addr").style.display = "none";
 document.getElementById("other").onclick = () => { document.getElementById("addr").style.display = "flex"; document.getElementById("where").focus(); };
 document.getElementById("go").onclick = async () => { stop = true; document.getElementById("m").textContent = "Checking " + document.getElementById("where").value + "…";
   try { const r = await pywebview.api.connect(document.getElementById("where").value); if (!r || !r.ok) { document.getElementById("m").textContent = (r && r.message) || ""; stop = false; loop(); } } catch (e) { stop = false; loop(); } };
 document.getElementById("where").onkeydown = (e) => { if (e.key === "Enter") document.getElementById("go").click(); };
 if (window.pywebview && window.pywebview.api) loop(); else window.addEventListener("pywebviewready", loop);
</script>"""


def seek_page() -> str:
    return SEEK_PAGE.replace("__APP__", APP_NAME)


def local_origin(win) -> str:
    """http://127.0.0.1:PORT when the window is showing THIS Mac's control room (a video dropped on it is read from this Mac's disk, so a page from the Pi cannot take it), else ""."""
    try:
        u = urllib.parse.urlparse(win.get_current_url() or "")
    except Exception:
        return ""
    return f"{u.scheme}://{u.netloc}" if u.hostname in ("127.0.0.1", "localhost") and u.scheme == "http" else ""


def add_backdrop(win, path: str, opener=urllib.request.urlopen) -> tuple:
    """Ask the local control room to turn the video at `path` into a backdrop loop (it works in the background). (ok, message)."""
    origin = local_origin(win)
    if not origin:
        return False, "Open this Mac's own control room to add a video."
    req = urllib.request.Request(origin + "/api/backdrop_add", json.dumps({"path": path}).encode(), {"Content-Type": "application/json"})
    try:
        with opener(req, timeout=10) as r:
            r.read()
        return True, "Adding the video to the backdrops…"
    except urllib.error.HTTPError as e:
        try:
            return False, json.loads(e.read().decode()).get("error") or f"refused ({e.code})"
        except Exception:
            return False, f"refused ({e.code})"
    except OSError as e:
        return False, str(e)


def drop_paths(event) -> list:
    """The file paths in a pywebview DOM drop event."""
    try:
        files = event["dataTransfer"]["files"]
        return [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
    except (KeyError, TypeError):
        return []


def attach_backdrop_drops(win, webview, add=add_backdrop):
    """Dragging a video onto the window adds it to the backdrops; the Backdrop menu's "Add a video…" does the same with a file picker. Python-side only: the page gets no bridge."""
    from webview.dom import DOMEventHandler
    done = {"on": False}

    def on_drop(event):
        for p in drop_paths(event)[:1]:
            add(win, p)

    def loaded():
        if not done["on"]:
            done["on"] = True
            ev = win.dom.document.events
            ev.dragenter += DOMEventHandler(lambda e: None, True, False)       # the page must say "drop allowed here" or WebKit never sends the drop
            ev.dragover += DOMEventHandler(lambda e: None, True, False)
            ev.drop += DOMEventHandler(on_drop, True, False)
    win.events.loaded += loaded

    def pick():
        r = win.create_file_dialog(webview.OPEN_DIALOG, file_types=("Videos and pictures (*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.webm;*.mts;*.gif;*.png;*.jpg;*.jpeg;*.heic;*.webp;*.tif)",))
        if r:
            add(win, r[0])
    return pick


def window_origin(win) -> str:
    """http://host:port of whatever control room the window shows (this Mac's or the Pi's), else "" (the start page, a problem page)."""
    try:
        u = urllib.parse.urlparse(win.get_current_url() or "")
    except Exception:
        return ""
    return f"{u.scheme}://{u.netloc}" if u.scheme == "http" and u.netloc else ""


class PiWatch:
    """The window is showing a Pi (the Pi runs the program, this app only watches it). When the Mac loses its Wi-Fi, or changes network, or the Pi
    restarts, the page would sit dead: this notices, says so ("Lost contact with the Pi, reconnecting…"), looks for the Pi on every address it
    has been seen on (and the usual names, looked up afresh each time), and puts the window back on the same page the moment one answers.
    The logic is in reconnect.py (shared with Stage Lighting); this is the glue to the window. Never watches this Mac's own control room."""
    NAMES = ["raspberrypi.local"]

    def __init__(self, win, data: str, P=None, opener=urllib.request.urlopen):
        import reconnect
        self.rc, self.win, self.data, self.P = reconnect, win, data, P or _shared()
        self.opener, self.watch, self.before = opener, None, ""
        self.lost = False

    def _origin(self) -> str:
        """The Pi the window is on right now ("" when it shows this Mac, the start page, or our lost page)."""
        try:
            u = urllib.parse.urlparse(self.win.get_current_url() or "")
        except Exception:
            return ""
        if u.scheme not in ("http", "https") or not u.hostname or u.hostname in ("127.0.0.1", "localhost"):
            return ""
        return f"{u.scheme}://{u.netloc}"

    def _probe(self, url: str) -> bool:
        return self.P.looks_like(url, self.P.video_state, timeout=3.0, opener=self.opener)

    def _find(self, cands, probe):
        """The search while the Pi is lost: names get their own 8 s to look up (a .local name can take 5 s), the whole search 12 s, and an
        address found by name is saved (2026-12-12)."""
        rc = self.rc
        return rc.find(lambda c, p, deadline=rc.DEADLINE_S: self.P.find_pi(c, p, deadline=deadline), cands, rc.Prober(probe), self.data)

    def _candidates(self, origin: str):
        saved = self.P.load_memory(self.data).get("pi", "")
        return self.rc.candidates(origin, self.data, saved=saved, defaults=list(PI_ADDRESSES) + self.NAMES)

    def _on_lost(self, origin: str):
        self.lost = True
        print("lost contact with the Pi at", origin, flush=True)
        self.win.load_html(self.rc.lost_page(APP_NAME))

    def _on_back(self, found: str):
        self.lost = False
        print("the Pi answers again at", found, flush=True)
        self.rc.remember(self.data, found)                      # the saved name stays as it was: it may be the one that works on the other network
        self.win.load_url(self.rc.same_view(self.before, found))

    def tick(self) -> float:
        """One look (the thread calls this forever). Returns how long to wait."""
        if not self.lost:
            origin = self._origin()
            if not origin:
                self.watch = None
                return 2.0
            if self.watch is None or self.watch.origin != origin:
                self.watch = self.rc.Watch(origin, self._probe, self._candidates, self._on_lost, self._on_back,
                                           find=self._find)
            try:
                self.before = self.win.get_current_url() or self.before
            except Exception:
                pass
            if (self.rc.seen(self.data) or [""])[-1] != origin and self._probe(origin):
                self.rc.remember(self.data, origin)             # one more address the Pi is known by (each network gives it another)
        return self.watch.step() if self.watch is not None else 2.0

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                delay = self.tick()
            except Exception as e:
                print("pi watch error:", e, flush=True)
                delay = 3.0
            if stop.wait(delay):
                return


def hello_body(state: str = HELPER_STATE, opener=urllib.request.urlopen) -> Optional[dict]:
    """What the Pi needs to find this Mac: the receiver's key, its port and every address this Mac has (2026-12-20: the Pi kept an old name
    and address, never found the running receiver, and nothing copied). None while the receiver is not answering here."""
    try:
        key = open(os.path.join(state, "key")).read().strip()
        req = urllib.request.Request("http://127.0.0.1:%d/status" % HELPER_PORT, headers={"X-Helper-Key": key})
        st = json.load(opener(req, timeout=3))
    except Exception:
        return None
    ips = [str(x) for x in (st.get("ips") or []) if isinstance(x, str)][:12]
    return {"key": key, "port": HELPER_PORT, "ips": ips} if key and ips else None


def say_hello(origin: str, state: str = HELPER_STATE, opener=urllib.request.urlopen) -> bool:
    """Tell the Pi at `origin` where this Mac's receiver is. True when the Pi took it."""
    body = hello_body(state, opener)
    if not origin or body is None:
        return False
    try:
        req = urllib.request.Request(origin.rstrip("/") + "/api/mac/hello", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with opener(req, timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def hello_loop(origin_of, stop: threading.Event, every: float = 20.0, say=say_hello) -> None:
    """While the window shows a Pi, keep telling it where this Mac is (it can change at any moment: a cable, Wi-Fi, a lid)."""
    while not stop.is_set():
        try:
            origin = origin_of()
            if origin:
                say(origin)
        except Exception as e:
            print("hello to the Pi:", e, flush=True)
        if stop.wait(every):
            return


class CameraSwitch:
    """The Camera menu: this Mac's own camera as an angle (mac_camera.py), on or off, remembered between runs."""
    def __init__(self, win, data: str, make=None):
        self.win, self.data, self.cam, self.stop_ev, self.thread = win, data, None, None, None
        self.make = make or self._make

    def _make(self):
        import mac_camera
        ffmpeg = os.path.join(ENGINE_BIN, "ffmpeg")
        if not os.path.isfile(ffmpeg):
            ffmpeg = shutil.which("ffmpeg", path=with_engine_path(os.environ)["PATH"]) or "ffmpeg"
        return mac_camera.MacCamera(lambda: window_origin(self.win), ffmpeg, os.path.join(os.path.expanduser("~/Movies"), "Video Streamer", "Mac camera"))

    def on(self):
        import mac_camera
        if self.thread is not None and self.thread.is_alive():
            return
        self.cam, self.stop_ev = self.make(), threading.Event()
        self.thread = threading.Thread(target=self.cam.run, args=(self.stop_ev,), daemon=True)
        self.thread.start()

    def off(self):
        import mac_camera
        if self.stop_ev is not None:
            self.stop_ev.set()
        if self.thread is not None:
            self.thread.join(timeout=8)
        self.cam = self.stop_ev = self.thread = None

    def page_function(self):
        """The one function the Settings page calls: mac_camera() says whether this Mac's camera is on; mac_camera(True/False) switches it."""
        def mac_camera(on=None):
            if on is not None:
                self.on() if on else self.off()
            return self.running()
        return mac_camera

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


def shutdown(local, cam) -> None:
    """Closing the window: the Mac's camera first (its light must go off), then the show."""
    try:
        if cam is not None:
            cam.off()
    finally:
        local.stop()


def main(argv: list) -> int:
    if argv and argv[0] == "--serve":
        serve()
        return 0
    if argv and argv[0] == "--background":
        background()
        return 0
    if argv and argv[0] == "--login":
        print(set_login(len(argv) < 2 or argv[1] != "off"))
        return 0
    if login_wanted(data_dir()):
        try:
            set_login(True)                  # the first time the app opens it also starts at every login from then on
        except OSError as e:
            print("start at login:", e, flush=True)
    local = Local()
    cam = None
    try:
        import webview                     # imported late so the helpers above work without it
        size = dict(width=1280, height=860, min_size=(800, 560))
        P = _shared()
        data = data_dir()
        what, where = choose_start(P, data, local, option=P.option_held())
        if what == "choose":
            # Option held at launch: the Pi-or-Mac page, the one place the choice is still shown
            start = make_start(local)
            # attach() takes `start` back out of pywebview and exposes only the start page's four functions by
            # name (pi_or_mac.Start.attach): a js_api object would let any page in this window walk to its internals.
            win = webview.create_window(APP_NAME, html=P.page(APP_NAME), js_api=start, **size)
            start.attach(win)
        elif what == "seek":
            # a Pi was used before but does not answer here (another network?): keep looking, never start a program of our own by ourselves
            seeker = Seeker(data, local, P)
            win = webview.create_window(APP_NAME, html=seek_page(), js_api=seeker, **size)
            seeker.attach(win)
        elif what == "problem":
            show_problem(where)
            return 1
        else:
            win = webview.create_window(APP_NAME, where, **size)
        menu = None
        try:
            from webview.menu import Menu, MenuAction
            pick = attach_backdrop_drops(win, webview)
            menu = [Menu("Backdrop", [MenuAction("Add a video or picture…", pick)])]
        except Exception as e:                     # an older pywebview: the app still opens
            print("backdrop drops unavailable:", e, flush=True)
        cam = CameraSwitch(win, data)
        try:
            import mac_camera
            mac_camera.stop_leftover_cameras()           # a camera an earlier run left behind (it would hold the Mac's camera light on)
        except Exception:
            pass
        if hasattr(win, "expose"):
            win.expose(cam.page_function())            # the Settings window's "This Mac's camera" switch; no key or path goes through it
        watch_stop = threading.Event()
        try:
            threading.Thread(target=PiWatch(win, data).run, args=(watch_stop,), daemon=True, name="pi-watch").start()
        except Exception as e:                     # the window still works without it
            print("pi watch unavailable:", e, flush=True)
        try:
            threading.Thread(target=hello_loop, args=(PiWatch(win, data)._origin, watch_stop), daemon=True, name="pi-hello").start()
        except Exception as e:
            print("hello to the Pi unavailable:", e, flush=True)
        webview.start(menu=menu) if menu else webview.start()
        watch_stop.set()
    finally:
        shutdown(local, cam)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
