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
import os
import secrets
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
TLS_PORT = 9443                 # the guests' camera page (https; 443 on the Pi)
LIGHTS = "http://127.0.0.1:9100/state"      # Stage Lighting's Mac app, when it runs on this Mac too
PI_ADDRESSES = ["host.local", "host.local:9200"]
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
         "--assets", os.path.join(data, "assets"), "--hls-dir", os.path.join(data, "hls"), "--lights", LIGHTS]
    if mediamtx:                # MediaMTX relays the program (WebRTC preview) and the guests' cameras
        a += ["--webrtc-srt", "udp://127.0.0.1:8891", "--tls-port", str(TLS_PORT)]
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
    return dest, st, ["--dest", dest, "--state", st, "--port", str(HELPER_PORT), "--kind", "mac", "--archive", "--file-into", root] + extra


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
    cur, proc, awake = None, None, None
    sys.path.insert(0, os.path.dirname(script))
    mover = None
    while True:
        want = os.path.isdir(ARCHIVE_VOL)
        if want != cur or proc is None or proc.poll() is not None:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            dest, st, args = background_plan(want)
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


def page_url(current, path: str) -> str:
    """`path` on the control room this window is showing (same address, same scheme). "" while the window is still on the
    start page (no control room yet) or on anything that is not one."""
    try:
        u = urllib.parse.urlsplit(str(current or ""))
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not u.netloc:
        return ""
    return "%s://%s%s" % (u.scheme, u.netloc, path)


def viewer_url(current) -> str:
    return page_url(current, "/watch")


def _current(window) -> str:
    try:
        return window.get_current_url()
    except Exception:
        return ""


def _bring_to_front(w) -> None:
    for fn in ("restore", "show"):
        try:
            getattr(w, fn)()
        except Exception:
            pass
    try:
        import AppKit
        AppKit.NSApp.activateIgnoringOtherApps_(True)
    except Exception:
        pass


class Windows:
    """The Film / Share screen / Watch windows: one of each kind at a time. Pressing a button again brings that window forward."""

    def __init__(self, create=None, front=None):
        self._create, self._front, self._open = create, front or _bring_to_front, {}
        self.connected = False          # this Mac was offered to the control room (the first Film or Share press of this app run)

    def open(self, kind: str, url: str, title: str, width: int, height: int) -> str:
        w = self._open.get(kind)
        if w is not None:
            self._front(w)
            return "fronted"
        create = self._create
        if create is None:
            import webview
            create = webview.create_window
        w = create(title, url=url, width=width, height=height, min_size=(480, 270))     # no js_api: the page gets no bridge into the app
        self._open[kind] = w
        w.events.closed += lambda: self._open.pop(kind, None) if self._open.get(kind) is w else None
        return "opened"


def host_name() -> str:
    """This Mac's name, so Film and Share never ask for one (you are the host)."""
    try:
        n = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        n = ""
    return (n or socket.gethostname().split(".")[0] or "Mac")[:40]


_PAGES = {"film": ("/film", "Film", 900, 700), "share": ("/share", "Share screen", 700, 500), "watch": ("/watch", "Viewer", 1280, 720)}


def open_here(window, windows: "Windows", kind: str, connect=None, name: str = "") -> bool:
    """Film / Share screen / Watch for this Mac: a native window on the control room's own page. False while the window is still on the start page."""
    path, title, w, h = _PAGES[kind]
    if not page_url(_current(window), path):
        return False
    if kind != "watch":
        path += "?name=" + urllib.parse.quote(name or host_name(), safe="")
        if connect is not None and not windows.connected:
            windows.connected = True         # once per app run; a failure here never stops the window
            try:
                connect()
            except Exception as e:
                print("use this computer:", e, flush=True)
        try:
            import webview
            webview.settings["IGNORE_SSL_ERRORS"] = True      # the show's own self-signed https port (the camera needs https); only ever the user's own Pi
        except Exception:
            pass
    windows.open(kind, page_url(_current(window), path), APP_NAME + " " + title, w, h)
    return True


def this_mac_ip(pi_url: str, sock=None) -> str:
    """This Mac's address on the network that faces the Pi (a UDP connect sends nothing; it only picks the route)."""
    host = urllib.parse.urlsplit(pi_url).hostname or ""
    s = sock or socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def _receiver_running() -> bool:
    try:
        key = open(os.path.join(HELPER_STATE, "key")).read().strip()
        req = urllib.request.Request("http://127.0.0.1:%d/status" % HELPER_PORT, headers={"X-Helper-Key": key})
        urllib.request.urlopen(req, timeout=3).read()
        return True
    except Exception:
        return False


def _post_json(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return {"ok": True}


def use_this_computer(window, post=None, key=None, ip=None, running=None) -> dict:
    """Stream sheet > Use this computer: tell the control room where this Mac's receiver is (address + key), so it shows up
    as a destination. The key is read and sent here, in Python: the page only learns whether it worked."""
    cur = _current(window)
    base = page_url(cur, "")
    if not base:
        return {"ok": False, "message": "Open the control room first."}
    if not (running or _receiver_running)():
        return {"ok": False, "message": "This Mac's receiver is not running yet. Give it a few seconds and try again."}
    try:
        k = key if key is not None else share_key()
    except OSError:
        return {"ok": False, "message": "This Mac has no receiver key yet."}
    addr = ip if ip is not None else this_mac_ip(base)
    if not addr:
        return {"ok": False, "message": "Could not tell which network this Mac shares with the Pi."}
    try:
        (post or _post_json)(base + "/api/mac", {"url": "http://%s:%d" % (addr, HELPER_PORT), "key": k})
    except Exception as e:
        return {"ok": False, "message": "The Pi did not take it: %s" % e}
    return {"ok": True, "url": "http://%s:%d" % (addr, HELPER_PORT)}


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
    try:
        import webview                     # imported late so the helpers above work without it
        size = dict(width=1280, height=860, min_size=(800, 560))
        # With no Pi ever used from this app (and Option not held) there is nothing to choose: straight into the show on this Mac.
        own = not _shared().should_ask(data_dir())
        if own:
            ok, where = local()
            if not ok:
                show_problem(where)
                return 1
            win = webview.create_window(APP_NAME, where, **size)
        else:
            start = make_start(local)
            # attach() takes `start` back out of pywebview and exposes only the start page's four functions by
            # name (pi_or_mac.Start.attach): a js_api object would let any page in this window walk to its internals.
            win = webview.create_window(APP_NAME, html=_shared().page(APP_NAME), js_api=start, **size)
            start.attach(win)
        # the Stream sheet's This computer buttons: plain functions, exposed by name, no arguments
        windows = Windows()
        join = None if own else (lambda: use_this_computer(win))      # on this Mac's own control room it is already the destination
        def film_here(): return open_here(win, windows, "film", connect=join)
        def share_screen_here(): return open_here(win, windows, "share", connect=join)
        def watch_here(): return open_here(win, windows, "watch")
        win.expose(film_here, share_screen_here, watch_here)
        from webview.menu import Menu, MenuAction
        webview.start(menu=[Menu("Window", [
            MenuAction("Viewer", watch_here),
            MenuAction("Film With This Mac", film_here),
            MenuAction("Share This Mac's Screen", share_screen_here)])])
    finally:
        local.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
