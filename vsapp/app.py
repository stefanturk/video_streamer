"""The the Video Streamer server hub: settings (angles, output, band), the phone registry, the engine, and the 1 Hz brain loop that turns audio
into 'show the logo' / 'show the loud angle'. HTTP lives in server.py; this file has no I/O besides settings.json."""
import hashlib
import hmac
import json
import math
import os
import struct
import random
import re
import secrets
import shutil
import ipaddress
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional

from . import assets as assets_mod
from . import net
from . import namecheck
from . import filters as filters_mod
from . import beatpulse as beatpulse_mod
from . import beatinput as beatinput_mod
from . import greenscreen as gs_mod
from . import autosend as autosend_mod
from . import sender as sender_mod
from . import copywatch as cw_mod
from . import deskmux as deskmux_mod
from . import showaudio as showaudio_mod
from . import retention
from . import setnames
from . import showfile as showfile_mod
from . import audio_map as audio_map_mod
from . import streamout as streamout_mod
from .collect import Collector
from .trash import Trash
from vsswitch.durable import write_atomic
from .maclink import MacLink
from . import maclink as maclink_mod
from .brain import AutoDim, SilenceDetector, SmartPicker
from .director import MODES as CONTROLS, Director
from .engine import OUTPUTS
from .registry import OFFLINE_S, Registry, needs_for
from . import webcam as webcam_mod
from .webcam import HD, UHD
from . import drives as drives_mod

COMMANDS = ("rec_start", "rec_stop", "zoom", "snapshot", "set_snapshot_every", "level", "keyframe")

# A USB camera with its own zoom (zoom_absolute 0..50): the Lens buttons. Measured 2026-12-11 on the fisheye (feature matching between snapshots):
# zoom 0 = 1.0x, 23 = 1.3x, 37 = 1.6x, 50 = 2.0x. A camera with another range is scaled.
USB_LENS = ((1.0, 0), (1.3, 23), (1.6, 37), (2.0, 50))


def usb_zoom_for(lens: float, zmax: int = 50) -> int:
    """The camera's zoom_absolute for a lens button (a straight line between the measured points, the ends hold)."""
    pts = USB_LENS
    if lens <= pts[0][0]:
        z = pts[0][1]
    elif lens >= pts[-1][0]:
        z = pts[-1][1]
    else:
        z = pts[-1][1]
        for (l0, z0), (l1, z1) in zip(pts, pts[1:]):
            if l0 <= lens <= l1:
                z = z0 + (z1 - z0) * (lens - l0) / (l1 - l0)
                break
    return int(round(z * zmax / 50.0))


def usb_lens_for(zoom: int, zmax: int = 50) -> float:
    """The lens button nearest to a camera zoom_absolute."""
    z50 = zoom * 50.0 / max(1, zmax)
    return min(USB_LENS, key=lambda p: abs(p[1] - z50))[0]


def usb_key(device: str) -> str:
    """What names one camera in settings usb_controls: its serial from the /dev/v4l/by-id name (the same on every port and replug)."""
    m = re.search(r"_([0-9A-Za-z]+)-video-index\d+$", str(device))
    return m.group(1) if m else os.path.basename(str(device))
TEST_PATTERN = "testpattern"   # engine source name of the test pattern clip ("Test the TVs")
TEST_PATTERN_S = 60.0          # ... which takes itself off after this long
STREAM_MODES = ("both", "either", "record_only")   # per phone: Stream AND Record, Stream OR Record, Record Only
LOGO = "logo"          # engine source name of the current band's logo clip
GSBG = "gsbg"          # engine source name of the clip behind the green screen (its own set, chosen apart from the backdrop set)
CONTACT_S = 15.0       # a phone silent for longer than this is not put on air
POLL_WAIT = 4.0        # long-poll: answer at once on a change, else after this long (that is also the status cadence)
STREAM_GRACE_S = 8.0   # a phone just asked to stream is not "down" until this long has passed
LIVE_PHOTO_S = 1       # tile photo rate while an iPad has the control room open ...
VIEWER_S = 6.0         # ... i.e. fetched /state within this many seconds
KEY_PHOTO_SHOW_S = 12.0  # ... and while a show records, twice as seldom: the recordings come before the tile photos (2026-12-11)
KEY_PHOTO_MIN_S = 6.0   # a camera's tile photo is made by a fresh ffmpeg (about half a core): never more often than this (2026-11-24)
IDLE_PHOTO_S = 30      # tile photo rate when no iPad is open (not a setting any more)
ZOOM_SCALE = 2.0       # tap on the program view: the stream zooms 2x on that spot ...
ZOOM_RAMP_S = 1.2      # ... easing in over 1.2 s, and out over 1.5 s on the second tap
ZOOM_OUT_RAMP_S = 1.5
ZOOM_MOVE_RAMP_S = 0.5 # holding to pan: each step glides to the next
FOLLOW_MIN_GAP_S = 0.08  # 2026-12-13: at most ~12 positions a second per instrument go on to the lights, whatever a phone sends
FOLLOW_PATH = "/api/follow/position"
FEED_GAP_HOLD_S = 8.0  # the lights' feed stops mid-quiet (it reads as unknown 3 s in): the quiet holds this long after the last reading
ZOOM_IDLE_S = 45.0     # zoomed and untouched this long: it eases back out by itself (a forgotten zoom must not freeze the show)
APP_VERSION = "0.21"   # the phone app this server ships (dist/videostreamer-debug.apk); older ones are named in the ready check
USB_RECONNECT_SHOW_S = 5.0   # a camera that was streaming and stopped says "reconnecting" only after this long (a short dropout shows nothing)
MAX_PHONES = 16        # real phones (the Video Streamer server app); a new id beyond this is refused, known ones keep working
GUEST_COMMANDS = ("zoom", "crop", "keyframe", "level")     # all a browser can do; never purge, delete or record
GUEST_MAX_LOCAL = 8    # guests filming from the show's own Wi-Fi at once (they never touch the internet link)
GUEST_MAX_REMOTE = 4   # guests filming from the internet (through the tunnel): each one uses the venue's internet link
SCREEN_MAX = 2         # computers sharing their screen at once (2026-11-22), wherever they are: counted apart from the cameras
SCREEN_ROLES = ("backdrop", "playing")   # "Backdrop in silence" (the default) / "Show while playing" (vsapp.director)
GUEST_HIDDEN_S = 20.0  # a guest page hidden (locked screen, another app) this long is taken off: its camera is dead anyway
GUEST_DARK_S = 20.0    # ...or a picture this dark this long (a pocket, face down on a table)
GUEST_IDLE_S = 300.0   # ...or a phone lying still this long that nobody featured or put on air (put down, forgotten)
GUEST_FORGET_S = 10.0  # a guest page silent this long is gone: its tile goes (a live page polls every 4 s)
GUEST_READ = "rtsp://127.0.0.1:8554"   # where the engine reads a guest's camera (MediaMTX; path = the guest's id)

VIEW_ACCESS = ("closed", "code", "open")   # who may watch (the Viewer page, its player and its head-count): separate from Filming
WATCH_ACCESS = ("off", "code", "open")   # watching from the internet; the Wi-Fi can always watch
# The one Internet control (2026-11-22, replaces Public + Watching on the iPad): off; open = anyone films and watches, no code;
# code = filming and watching need the code; watch_open = filming needs the code, anyone with the link watches.
INTERNET_MODES = ("off", "open", "code", "watch_open")
WATCHER_S = 15.0          # a watch page says hello every 5 s; silent this long and it no longer counts
WATCHERS_MAX = 200
WATCHER_ID = re.compile(r"w-[a-z0-9]{6,16}")
AWAY_HIDE_S = 120.0       # a phone from last time that has not come this long after power-up leaves the strip, without a word
MISSED_SHOWS_FORGET = 3   # shows in a row without a phone, then it is forgotten
DEFAULTS = {"usb_known": {},   # every USB camera ever plugged in, by serial: {"<serial>": {"id", "name", "order", "enabled", "device"}}; it comes back as the same angle
            "usb_controls": {"default": {"exposure_dynamic_framerate": 0}},   # a USB camera's own settings, put back each time it starts: {"default": {...}, "<part of its by-id name, e.g. its serial>": {"zoom_absolute": 25}}
            "show": False, "live": False, "record_only": False, "show_started": None, "output": "hdmi", "control": "auto", "band": None, "interval": 6.0, "silence_s": 4.0, "snapshot_every": 30,
            "size": "1080p", "multitrack_source": "udp", "multitrack_device": "desk_shared", "angles": {}, "backdrop_set": {}, "auto_backdrop": True, "logo_on": {}, "backdrop_seeded": {}, "greenscreen": {}, "greenscreen_set": {}, "filters": {}, "watch_access": "off", "view_access": "open", "view_code": "", "audio_delay_ms": 0, "hdmi_force": False, "hdmi_mode": "auto", "usb_cam_port": None, "quiet_mute": True, "film_code": "", "film_no_code": False, "tls_real_cert": "", "tls_real_key": "", "tls_real_name": "", "guests_open": True, "public_open": False, "film_open": False,
            "copy_paused": False,       # the Pause button for copying (2026-11-24)
            "sync_until": None,         # 2026-11-30: "Start syncing" was pressed at this time: sets that began before it may copy (None = nothing copies)
            "sync_sets": [],            # sets allowed one by one (Prioritize)
            "hidden_bands": [],         # 2026-11-30: bands taken off the Files pickers with Delete band (their past sets keep the name)
            "show_by": "",              # 2026-12-20: the address of the computer that pressed Start show (shown while the show is on)
            "auto_copy": False,         # 2026-11-30: ON = every set may copy by itself (Start syncing for good); OFF = copying waits for a press
            "sync_first": "",           # the prioritized set: it goes first
            "next_set": {"band": "", "where": ""},      # 2026-11-25: who plays the next set, and where (picked in Files)
            "sets": {},                 # set id -> {start, stop, band, where, cameras, mixer}: what show.json names each set
            "short_show_s": 10,         # 2026-12-13: a show whose recording is shorter than this is an accident (like an undo): deleted for good right after Stop. 0 = off
            "send_hold": [],            # 2026-11-30: shows whose send you stopped: the automatic send leaves them until you start them again
            "alive_at": None,            # 2026-11-30: while a show is on, when the Pi was last seen working (a restart reads it)
            "ledger": {},               # 2026-11-30: phone id -> {files: {id: {name, size, t}}, seen}: files a phone still holds that are not On Computer (the registry is memory only)
            "deleted_sets": {},         # 2026-11-30: show id -> {from, to, t, title}: a deleted set; a phone that comes back with its files is cleaned quietly
            "archive": {},              # 2026-11-30: show id -> {title, when, length_s, files, channels} of shows fully On Computer (the Files archive)
            "desk_names": {},           # USB channel -> the desk's name, last read
            # the owner's channel list (2026-11-25). Not read since 2026-12-02: the shared channel list (vsapp/audio_map.py) holds the names now
            "channel_names": dict(zip(map(str, range(11, 33)), ["Guit1", "Guit2", "Guit3", "Guit4", "Bass", "Trump", "Sax", "Keys", "Keys",
                                  "Tom F", "Vox F", "Vox L", "Vox R", "Vox B", "Kick", "Snare", "OH L", "OH R", "Tom L", "Tom R", "Ipod L", "Ipod R"])),
            "keep_recordings": True,    # kept for old settings files: Stop show never deletes anything any more
            "drives_approved": [], "drives_ignored": [],   # lent drives the owner said yes / no to, by UUID
            "pin_hash": "", "pin_salt": "", "mac_url": "", "mac_key": "", "mac_ips": [], "fast_network": "", "target": "",
            "turn_month": "", "turn_gb": 0.0}   # the operator PIN (salted PBKDF2): deleting anything asks for it
# The steezysound door's relay (Cloudflare TURN, free 1,000 GB a month): each internet guest costs about this much, and the door closes by
# itself at the cap, well under what Cloudflare would charge for. Our own estimate: the owner's billing alert in Cloudflare is the real backstop.
TURN_CAP_GB = 800.0
TURN_GUEST_MBPS = 8.0
TURN_TTL_S = 6 * 3600
DRIVE_STORES = set(drives_mod.STORE_FOR.values())   # storage helpers that write to the Pi's own drives (they follow the drive manager)
MOUNT_RETRY_S = 60.0     # a drive of ours that is plugged in but not mounted: try mounting it this often
DRIVE_LABEL_RE = re.compile(r"[A-Za-z0-9 _-]{1,11}")     # an exFAT name
PIN_RE = re.compile(r"\d{4,8}")
CODE_MAX_LEN = 64                    # a longer code is simply wrong
CODE_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
CODE_FAILS, CODE_WINDOW_S, CODE_LOCK_S = 30, 60.0, 300.0   # this many wrong codes in a minute (from anyone) and every check waits 5 minutes
PIN_FAILS, PIN_LOCK_S = 5, 60.0     # this many wrong PINs in a row and every guess waits a minute


def _read_rig() -> dict:
    """Load and (on a Pi) the CPU temperature of the machine running the Video Streamer server."""
    temp = None
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as fh:
            temp = int(fh.read().strip()) / 1000.0
    except (OSError, ValueError):
        pass
    return {"load": os.getloadavg()[0], "cpus": os.cpu_count() or 1, "temp_c": temp}


def _ver(text) -> Optional[tuple]:
    """"0.18a" -> (0, 18); None for anything that is not a version ("sim")."""
    m = re.match(r"^(\d+)\.(\d+)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _unit(v) -> float:
    """A position 0-1 in the picture; NaN, infinity and non-numbers are refused (they would reach the phone as a crop)."""
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")):
        raise ValueError("not a position")
    return min(1.0, max(0.0, f))


class App:
    def __init__(self, settings_path: str, engine, registry: Registry, audio, assets_dir: str = "assets",
                 now: Callable[[], float] = time.time, srt_base: int = 9000, log_path: Optional[str] = None):
        self.path, self.engine, self.registry, self.audio = settings_path, engine, registry, audio
        self.assets_dir, self.now, self.srt_base = assets_dir, now, srt_base
        # 2026-11-25: text logos made for typed bands live beside the settings, not in assets/ (pi_install.sh replaces that folder)
        self.made_logos_dir = os.path.join(os.path.dirname(os.path.abspath(settings_path)), "band_logos")
        self._bd_adding = ""                      # the video being added to the backdrops right now (its name)
        self._bd_undo = None                      # the last change to the backdrop library, for an Undo (see undo_backdrop)
        self._bd_busy = ""                        # what the library is doing right now, in words (adding, or making a forward-and-back loop)
        self.shared_dir = os.path.join(os.path.dirname(os.path.abspath(settings_path)), "shared_backdrops")   # backdrops every band can show
        self.shared_files: List[str] = []
        self.trash_dir = os.path.expanduser("~/.Trash")
        self.beat_input = None                      # a vsapp.beatinput.MacInput while the pulses listen to the Mac's own sound input (no lights sound coming)
        self._mic_opening, self._mic_error = False, None
        self._tap_refused = -1e9                    # when the Computer output helper last delivered only silence (the microphone is used for 5 minutes after)
        self.beat_listener = None                   # a vsapp.beatpulse.BeatTap while the pulsing filters follow the music's beat (start_beat)
        self.filters_ok = False                     # True on the Mac only (set in __main__): live picture effects need the stage's re-encode (vsapp/looks.py)
        self.corner_logo_ok = True                # False on the Pi (set in __main__): the overlay re-encodes the program, ~1 core, and lags the show
        self.make_text_logo = None                # (band, out_dir, size=) -> '' | why  (vsapp.textlogo.make on the Pi); None = no text logos
        self._logo_threads, self._logo_waiting = [], set()
        self.log_path = log_path or os.path.join(os.path.dirname(os.path.abspath(settings_path)), "showlog.jsonl")
        self.lock = threading.RLock()
        self._boot_t = now()                      # this power-up: phones not heard from since are "not here yet"
        self._show_seen: set = set()              # phones heard from during the current show (missed-show count)
        self._snoozed: set = set()                # (phone, kind) prompts the operator put off with 'Not now'
        self.multitrack = None                    # vsswitch.multitrack.MultitrackRecorder (the desk's channels, one WAV each) or None
        self.desk_names = None                    # () -> {mixer input: name} | None (vsapp.deskname.read_names on the Pi): names the set's WAVs
        self.audio_map_path = None                # the shared channel list (vsapp/audio_map.py; __main__ sets its file). None: the usual channels
        self._audio_map_said = ""
        self._desk_threads = []
        self._mt_why = ""
        self._send: dict = {}                     # the show being sent to the Mac right now (or the last one's outcome)
        self._send_stop = threading.Event()
        self._mux_wait_log: dict = {}
        self._deskmux_busy = ""                   # the show whose camera file is getting the desk's sound now (vsapp/deskmux.py)
        self._deskmux_skip: set = set()           # (path, size) of camera files that need nothing or failed: not probed again
        self._watchers: Dict[str, dict] = {}      # watch pages: id -> {name, remote, at}
        self.changed = threading.Condition(self.lock)        # long-polls wait on this
        self.v4l2 = self._run_v4l2                # v4l2-ctl calls (a test swaps it)
        self._usb_caps: Dict[str, Optional[int]] = {}   # device -> top of its own zoom, or None
        self._usb_ever: set = set()               # usb angles that have delivered a frame since their pipeline was last (re)started
        self._usb_up: Dict[str, float] = {}       # usb angle -> when it last delivered a frame
        self.s = self._load()
        self.director = Director(interval=self.s["interval"], start_timeout=6.0, retry_after=10.0, now=now)  # real phones: SRT handshake + keyframe can take 3-5 s
        self.director.set_mode(self.s["control"])
        self.director.set_auto_backdrop(self.s.get("auto_backdrop", True))
        self.engine.hdmi_mode = self.hdmi_mode()
        self.engine.usb_controls = self.s.get("usb_controls") or {}
        relay = getattr(engine, "show_audio", None)
        if relay is not None:
            relay.set_delay(self.s.get("audio_delay_ms", 0))
        self._decision = None
        self._picked: Optional[str] = None
        self._silent = False
        self._told: Dict[str, bool] = {}          # last stream flag each phone was given
        self._told_every: Dict[str, int] = {}     # last photo rate each phone was given
        self._told_rec: Dict[str, bool] = {}      # last `record` each phone was given
        self._told_feat: Dict[str, bool] = {}     # last `featured` each phone was given
        self._feature_said: Dict[str, bool] = {}  # each phone's last Feature me button state (a change is a press)
        self.guest_max_local, self.guest_max_remote = GUEST_MAX_LOCAL, GUEST_MAX_REMOTE   # the director can change these
        self._code_fails: List[float] = []; self._code_lock_until = -1e9; self._code_lock = threading.Lock()
        self._addr_cache: Optional[tuple] = None; self.host_name = socket.gethostname().split('.')[0]
        self._viewer_t = -1e9                     # when an iPad last fetched /state
        self._early: Dict[str, float] = {}        # when a poll last answered early because the phone disagreed
        self._want_since: Dict[str, float] = {}   # when each phone was first asked to stream (alert grace)
        self.assets: Dict = {}
        self.silence = SilenceDetector(self.s["silence_s"])
        self.autodim = AutoDim()
        self._sf_at = None                          # when the lights last gave an Auto Dim reading
        self._rq_at = None                          # when the relay's held peak last passed the quiet line (judged before our auto gain)
        self.picker: Optional[SmartPicker] = None
        self._smart_pick: Optional[str] = None
        self._last_audio = ([], None)
        self._last_start: Dict[str, float] = {}
        self._pin_bad, self._pin_locked_until = 0, 0.0
        self._follow_at: Dict[str, float] = {}     # instrument -> when its last position went to the lights
        self._follow_pending: Dict[str, dict] = {}
        self._follow_cv = threading.Condition()
        self._follow_thread: Optional[threading.Thread] = None
        self.follow_post = self._post_follow       # tests replace this; it is how a position leaves for the lights
        self.mac = None                           # the ACTIVE storage helper's link (name kept from when it was only a Mac); None = nowhere to send
        self.targets: Dict[str, object] = {}      # id -> link, every helper we know: "pi" (the 2TB), "pi-sd", "mac"...
        self.collector = Collector(self.registry, now, self.log, lambda: self.mac,
                                   os.path.join(os.path.dirname(os.path.abspath(settings_path)), "copied.json"),
                                   busy=self._copy_busy)
        # 2026-11-24 (the owner): copying runs by itself (show by show, paused while recording); a copied file is cleared off the phone
        self.collector.auto = True
        self.collector.blocked = lambda pid, f: bool(self._tombstoned(f))      # 2026-11-30: a deleted set's files are never copied, even by a phone short of room
        self.collector.gate = self._gate                       # 2026-11-30: but only what he started (Start syncing / Prioritize)
        self.collector.paused = bool(self.s.get("copy_paused"))
        self._meter = cw_mod.Meter(lambda: self.now())          # bytes the Mac says landed: the stall watch (2026-12-12)
        self._watch_wanted = False
        self._speedtest: Optional[dict] = None                  # the last "Test copy speed" result (2026-12-12)
        self._speedtest_running = False
        self._drive_shows: list = []                           # the recording drive's show names, kept by refresh_activity (the gate must not read the drive)
        self._send_yield = threading.Event()                   # a prioritized set is waiting: the running send stops after the file it is on
        self._clear_told: Dict[tuple, float] = {}  # (phone, file id) -> when the phone was last asked to clear that copied file
        self._stray_since: Optional[float] = None  # when the watchdog first saw a recorder running with no show
        self.probe_len = None                      # path -> seconds (a test can replace it); None = ffprobe, remembered, a few per look
        self._len_cache: Dict[tuple, Optional[float]] = {}
        self._probes_left = 0
        self.trash = Trash(self._trash_dir, now=lambda: self.now(), log=lambda *a: self.log("trash", note=" ".join(map(str, a))[:200]))   # 24 h before a thrown-away file is really gone
        self._told_collect: Dict[str, list] = {}  # last `collect` state each phone was given
        self._serving = False
        self.uploads = None                       # vsapp.uploads.GuestUploads once a recording folder is set (guests' "send a video")
        self._pi_rec_why = ""
        self.drives = None                        # vsapp.drives.DriveManager once enable_drives() is called (on the Pi, --drives)
        self.drive_run: Optional[Callable] = None # runs tools/pi_drive.sh <args> (mount, umount): injected
        self.drive_fmt: Optional[Callable] = None # formats one drive: injected, so no test ever touches a disk
        self.is_mount: Callable[[str], bool] = os.path.ismount
        self.drive_sd_allow_root = False          # the SD-card fallback folder lives on the root filesystem
        self.drive_rescan: Optional[Callable] = None
        self._mount_tried: Dict[str, float] = {}
        self._drive_lock = threading.Lock()
        if self.s.get("mac_url"):
            self.targets["mac"] = MacLink(self.s["mac_url"], self.s.get("mac_key", ""), self.collector, now, self.log, ips=self.s.get("mac_ips"))
        self.pick_target()
        self._cut_at = None                       # (angle, when asked, already sending?) until its picture lands
        self._booted: Dict[str, str] = {}         # guests taken off the show (why), until they tap Start again
        self._giving_up: Dict[str, dict] = {}     # per guest: when it first looked hidden / dark / idle, to time the boot
        self._leveled: set = set()                # phones told "your angle now is level" this show
        self._zoom_at = (0.5, 0.5)                # where the program view was held
        self.guest_read = GUEST_READ
        self._client_ip: Dict[str, str] = {}      # phone/guest id -> the address its reports came from
        self._airtime: Dict[str, float] = {}      # seconds each camera has been on the TVs this show (kept after Stop for the report)
        self._air_t = 0.0
        self._show_t0: Optional[float] = None     # for the show report: when the show started / ended, cuts, lowest battery seen
        self._show_t1: Optional[float] = None
        self._cuts = 0
        self.tls_port = None                      # set by __main__ when the https film link runs
        self.name_check = namecheck.NameCheck()   # does the network's own DNS know the guest name (asked in the background, kept ~30 s)
        self._nn, self._nn_at = [], 0.0
        self.tls_note = ""                        # set when the guest page had to use its fallback port (shown in the health line)
        self.real_cert = None                     # a realcert.RealCert when the owner has a real certificate for a name (settings tls_real_*), else None
        self.whip_base = "http://127.0.0.1:8889"
        self.turn = None                          # a vsapp.turn.TurnClient when the Pi has Cloudflare credentials: internet guests get relay credentials
        self.turn_sync = False                    # tests: revoke in the caller instead of a thread
        self._ice_at: Dict[str, float] = {}
        self._ice: Dict[str, dict] = {}           # internet guest -> the relay credentials minted for them
        self._turn_t: Optional[float] = None
        self._turn_saved_gb = 0.0
        self.probe_relay = self._tcp_probe_relay
        self.disk_free_mb = self._hls_disk_free_mb
        self._relay = (-1e9, True)                # (checked at, ok): the probe is cached for a few seconds
        self.wall = time.time                     # wall clock for "when did this show end" (injectable for tests)
        self._guest_names: Dict[str, str] = {}    # guests seen this show: id -> name (they leave; the report keeps them)
        self._guest_names: Dict[str, str] = {}    # guests seen this show by id -> name (they leave; the report keeps them)
        self._bat_min: Dict[str, int] = {}
        self.read_rig = _read_rig
        self._rig_since: Dict[str, float] = {}; self._feed_hist: list = []
        self.health = None                        # health.HealthMonitor (set by __main__): the 48 h history behind /api/health
        self._prev_cam: Optional[str] = None      # the camera on air before the current one (for Back)
        self._test_was_on = False
        self._test_until = 0.0                    # test pattern on the TVs until then (0 = off)
        self.make_test_clip = self._ffmpeg_test_clip
        self.make_snapshot = self._ffmpeg_snapshot  # one keyframe of TS -> a JPEG (the USB camera's tile photo)
        self.usb_snap_sync = False                # tests: make the photo in the tick instead of a thread
        self._snap_at: Dict[str, float] = {}     # usb / screen angle -> when its last tile photo was made from a keyframe
        self._usb_snapping = False
        self._bd_id: Optional[str] = None         # the backdrop on now: picked at random from the set each time it comes on
        self._bd_on = False
        self._rand = random.Random()
        self._guest_feat: Dict[str, float] = {}   # guest -> when its Feature me started (it lasts one interval)
        self._guest_wait: Dict[str, float] = {}   # guest -> when it may press Feature me again
        self.reload_assets()
        for aid, a in self.s["angles"].items():
            if a.get("usb") or a.get("port") is None:             # a saved USB camera (not plugged in yet) is no phone listener: it is declared when found
                continue
            self.engine.define(aid, "phone", port=a["port"])     # kept-out angles too: a tap can still show them
        self.director.set_kept_out(self._kept_out())
        self.engine.set_control("manual")              # the Director decides; the switcher only executes
        if self.s["output"] == "neither":              # the TVs and the iPad view are always on now (logo between shows)
            self.s["output"] = "hdmi"
        self.engine.set_output(self.s["output"])
        self._rebuild_picker()

    # --- persistence ------------------------------------------------------------------------
    def _load(self) -> dict:
        s = json.loads(json.dumps(DEFAULTS))
        try:
            with open(self.path) as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                s.update({k: v for k, v in loaded.items() if k in DEFAULTS})
                if "interval" not in loaded and isinstance(loaded.get("hold_s"), (int, float)):
                    s["interval"] = float(loaded["hold_s"])
        except (OSError, ValueError):
            pass
        if s["control"] not in CONTROLS:                 # 'hold' from older versions
            s["control"] = "manual"
        if s["public_open"] and s["watch_access"] == "off":   # the old "film only" door: the Internet control has no such step
            s["watch_access"] = "code"
        # every filter's full settings (strength, Always on, colours, speeds, trail and pulse length...) are always in the file, so they can be read and edited there
        saved = s.get("filters") if isinstance(s.get("filters"), dict) else {}
        s["filters"] = {l["id"]: filters_mod.params(l["id"], saved.get(l["id"]) if isinstance(saved.get(l["id"]), dict) else None) for l in filters_mod.FILTERS}
        known = s.get("usb_known") if isinstance(s.get("usb_known"), dict) else {}
        s["usb_known"] = known
        for k in known.values():                          # a camera seen before is listed from the start, as "not plugged in", until it is found
            if isinstance(k, dict) and k.get("id") and k.get("device") and k["id"] not in s["angles"]:
                s["angles"][k["id"]] = {"name": k.get("name") or "USB camera", "port": None, "audio_channels": [], "enabled": k.get("enabled", True),
                                        "order": k.get("order", -9), "usb": True, "device": k["device"], "missing": True}
        return s

    HEALTH_EVENTS = {"show": "SHOW", "corner_logo": "LOGO", "filter": "FILTER", "greenscreen": "GREEN", "fade": "FADE", "cut": "CUT", "mode": "MODE", "usb": "USB", "guest": "GUEST", "backdrop": "BACKDROP", "sound_pause": "SOUND"}

    def log(self, ev: str, **kw):
        """Show log: one JSON line per event (cuts, holds, show start/stop). Debugging now, an edit list later. The ones that explain a
        change in the health numbers also go on the health history."""
        kind = self.HEALTH_EVENTS.get(ev)
        if kind and self.health is not None:
            try:
                self.health.event(kind, 1, ev + " " + " ".join(f"{k}={v}" for k, v in kw.items())[:200])
            except Exception:
                pass
        try:
            with open(self.log_path, "a") as fh:
                fh.write(json.dumps(dict({"t": round(self.now(), 3), "ev": ev}, **kw)) + "\n")
        except OSError:
            pass

    SOUND_PAUSE_MIN_MS = 700    # the USB aux dongles deliver their sound in ~0.5 s lumps, so a gap up to ~0.5 s between packets is their normal rhythm
    SOUND_PAUSE_EVERY_S = 5.0   # (2026-11-29: nothing is lost). Logging each one ran vcgencmd and dmesg ~4 times a second on a Pi that is short of CPU.

    def sound_pause(self, ev: dict):
        """A pause in the lights' sound feed (or our listener) over 200 ms (2026-11-29, the 2 s holes while jamming): one journal line and
        a health event, with what the Pi looked like that second, so a pause can be told apart: mixer/USB, power, Wi-Fi or load.
        Called on the listener thread: the slow bits (vcgencmd, dmesg) run on their own thread. 2026-12-20: only a real pause (over
        SOUND_PAUSE_MIN_MS) and at most one a few seconds: the aux dongle's 0.5 s lumps were logged ~4 times a second, each spawning two
        commands; the relay still counts every gap in its own status."""
        gap = ev.get("gap_ms")
        if isinstance(gap, (int, float)) and gap < self.SOUND_PAUSE_MIN_MS:
            return
        mono = time.monotonic()
        if mono - getattr(self, "_sound_pause_at", -1e9) < self.SOUND_PAUSE_EVERY_S:
            self._sound_pause_skipped = getattr(self, "_sound_pause_skipped", 0) + 1
            return
        self._sound_pause_at = mono
        def work():
            ctx = {"kind": ev.get("kind"), "gap_ms": ev.get("gap_ms")}
            skipped = getattr(self, "_sound_pause_skipped", 0)
            if skipped:
                ctx["more_pauses"] = skipped; self._sound_pause_skipped = 0
            try:
                with open("/proc/loadavg") as fh:
                    ctx["load"] = fh.read().split()[0]
            except OSError:
                pass
            try:
                with open("/proc/net/wireless") as fh:
                    for line in fh:
                        if line.strip().startswith("wlan0:"):
                            p = line.split(); ctx["wifi_q"], ctx["wifi_dbm"], ctx["wifi_retry"] = p[2].rstrip("."), p[3].rstrip("."), p[8]
            except (OSError, IndexError):
                pass
            for key, cmd in (("throttled", ["vcgencmd", "get_throttled"]), ("dmesg", ["dmesg", "-T"])):
                try:
                    out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout.strip()
                    ctx[key] = out.split("=")[-1] if key == "throttled" else " | ".join(out.splitlines()[-2:])[-240:]
                except (OSError, subprocess.SubprocessError):
                    pass
            print("show sound: the " + ("lights' feed" if ev.get("kind") == "sender" else "listener") + f" paused {ev.get('gap_ms')} ms "
                  + " ".join(f"{k}={v}" for k, v in ctx.items() if k not in ("kind", "gap_ms")), flush=True)
            self.log("sound_pause", **ctx)
        threading.Thread(target=work, daemon=True).start()

    def client_log(self, b: dict, ip: str):
        """An error a guest page met (film, watch, the chooser): one 'client' line in the show log, cut short, so it can be read on the Pi
        while someone holds the phone."""
        cut = lambda k, n: str(b.get(k) or "")[:n]
        self.log("client", page=cut("page", 24), kind=cut("kind", 16), msg=cut("msg", 500), ua=cut("ua", 200), ip=ip)

    def _why_logo(self, silent, sf, online, no_signal):
        """Say WHY the quiet logo came on or went off (and when the audio feed from the lights drops), so a false switch can be traced:
        a short click ('sound', silent_for just under 0.25) is different from the feed going away ('feed offline': silent_for is None)."""
        silent, online = bool(silent), bool(online)
        if online != getattr(self, "_why_online", True):
            self._why_online = online
            self.log("audio_feed", online=online)
        if silent != getattr(self, "_why_silent", False):
            self._why_silent = silent
            reason = ("quiet" if silent else "sound") if sf is not None else ("quiet (flag)" if silent else "sound (flag)")
            if not silent and sf is None and not online:
                reason = "feed offline"
            m = getattr(self.audio, "meter", None) or {}
            lvl = max(m.get("kick") or 0, m.get("snare") or 0) if m else None      # what the lights heard, against their silence line
            self.log("logo", on=silent, reason=reason, silent_for=None if sf is None else round(sf, 2), online=online, no_signal=no_signal,
                     level=lvl, floor=m.get("floor"))
            self._why_recent = (getattr(self, "_why_recent", []) + [{"t": round(self.now(), 1), "logo": silent, "why": reason}])[-20:]

    def _save(self):
        for aid, a in self.s["angles"].items():           # a USB camera is remembered by its serial: same id, name and place when it is plugged in again
            if a.get("usb") and a.get("device"):
                self.s.setdefault("usb_known", {})[usb_key(a["device"])] = {"id": aid, "name": a.get("name"), "order": a.get("order", -9),
                                                                          "enabled": a.get("enabled", True), "device": a["device"]}
        s = dict(self.s, angles={k: v for k, v in self.s["angles"].items() if not v.get("guest") and not v.get("usb")})   # guests come and go; the camera comes back when plugged in
        write_atomic(self.path, json.dumps(s, indent=1))                  # synced: a power cut must not leave the settings (PIN, targets) empty

    # --- angles / phones --------------------------------------------------------------------
    def _ensure_angle(self, aid: str, model: Optional[str] = None) -> dict:
        a = self.s["angles"].get(aid)
        if a is None:
            used = {x["port"] for x in self.s["angles"].values()}
            port = self.srt_base
            while port in used:
                port += 1
            a = {"name": model or aid, "port": port, "audio_channels": [], "enabled": True,
                 "order": len(self.s["angles"])}
            self.s["angles"][aid] = a
            self.engine.define(aid, "phone", port=port)
            self._save()
        return a

    def report(self, r: dict, server_ip: str) -> dict:
        """A phone's status POST. Returns the reply (stream target, wanted stream state, snapshot interval, queued commands)."""
        if r.get("guest"):
            return self._guest_report(r)
        with self.lock:
            aid = str(r["id"])
            if aid not in self.s["angles"] and sum(1 for x in self.s["angles"].values() if not x.get("guest") and not x.get("usb")) >= MAX_PHONES:
                # anything on the LAN can post a new id; each one would get an SRT listener, so there is a ceiling
                return {"ok": False, "full": True, "stream": False, "record": False, "snapshot_every": 60, "commands": [],
                        "featured": False, "on_air": False}
            a = self._ensure_angle(aid, r.get("model"))
            if self.s["show"]:
                self._show_seen.add(aid)
            # Copying runs by itself (2026-11-24, the owner): the reply's `collect` comes from the collector, which queues every finished file.
            gap = self.registry.age(aid)
            if gap is None or gap > OFFLINE_S:
                self._snoozed = {k for k in self._snoozed if k[0] != aid}      # a phone that came back gets its prompts again
            cmds = self.registry.report(r)
            self._update_ledger(aid)
            cmds = cmds + self._auto_clear(aid) + self._tombstone_cmds(aid)
            b = r.get("battery_pct")
            if self.s["show"] and isinstance(b, (int, float)) and not isinstance(b, bool):
                self._bat_min[aid] = min(self._bat_min.get(aid, 101), int(b))      # lowest battery this show, for the report
            if "feature" in r:                        # 0.18+: the Feature me button; only a change counts, so a tap on the
                f = bool(r["feature"])                # iPad that ended it is not undone by the phone's next report
                if f != self._feature_said.get(aid, False):
                    self.director.feature(aid, f)
                    self.log("feature", angle=aid, on=f)
                self._feature_said[aid] = f
            follows = bool(r.get("follows_record"))     # 0.17+: obeys the reply's `record` state, so the rec_* commands are noise
            if follows:
                cmds = [c for c in cmds if c.get("cmd") not in ("rec_start", "rec_stop")]
            if self._streaming() and aid not in self._leveled:
                self._leveled.add(aid)                # "this is level" at the start of each show, and for a late joiner
                cmds = cmds + [{"cmd": "level"}]
            if not follows and self._want_record(a, aid) and r.get("recording") is False \
                    and self.now() - self._last_start.get(aid, -1e9) >= 5:
                self._last_start[aid] = self.now()          # show is on and this phone is not recording: start it (also late joiners)
                cmds = cmds + [{"cmd": "rec_start"}]
            if isinstance(r.get("track"), list):                  # 0.22+: where the tracker sees the tagged people (also batched with the status)
                self._follow_items(aid, r["track"])
            self._decide()
            reply = self._reply(aid, server_ip, cmds)
            self._told[aid] = reply["stream"]
            self._told_every[aid] = reply["snapshot_every"]
            self._told_rec[aid] = reply["record"]
            self._told_feat[aid] = reply["featured"]
            self._told_collect[aid] = reply.get("collect", [])
            return reply

    # --- guests (0.19c): a browser on /join that films for one interval at a time, never picked by Auto or Smart ---------
    def _guests(self) -> List[str]:
        return [aid for aid, a in self.s["angles"].items() if a.get("guest")]

    def note_client(self, aid: str, ip: str):
        """Where a phone's (or guest's) reports come from: a phone that is filming does not also watch (it costs the camera)."""
        with self.lock:
            self._client_ip[aid] = str(ip)

    def filming_ip(self, ip: str) -> bool:
        """Is this address a phone that is in the show right now (the Video Streamer server app open, or a film page)? /watch refuses it."""
        if not ip or ip.startswith("127.") or ip == "::1":
            return False
        with self.lock:
            for aid, cip in self._client_ip.items():
                age = self.registry.age(aid)
                if cip == ip and aid in self.s["angles"] and age is not None and age <= CONTACT_S:
                    return True
        return False

    def guest_ok(self, aid: str) -> bool:
        """May this guest publish its camera (it has a place in the show)?"""
        with self.lock:
            return bool((self.s["angles"].get(aid) or {}).get("guest"))

    def _guest_report(self, r: dict) -> dict:
        with self.lock:
            aid = str(r["id"])
            if r.get("fresh"):
                self._booted.pop(aid, None)               # they tapped Start again: a new clip, a new place
            elif aid in self._booted:
                return {"ok": False, "booted": True, "why": self._booted[aid], "guest": True, "show": self._streaming(), "commands": []}
            a = self.s["angles"].get(aid)
            if a is None:
                if not self.s.get("guests_open", True):
                    return {"ok": False, "closed": True, "guest": True, "show": self._streaming(), "commands": []}
                remote = bool(r.get("remote"))           # set by the server from how the request arrived, never by the guest
                scr = r.get("screen") is True
                live = [g for g in self._guests() if self.registry.age(g) is not None and self.registry.age(g) <= CONTACT_S
                        and bool(self.s["angles"][g].get("screen")) == scr]
                if scr and len(live) >= SCREEN_MAX:
                    return {"ok": False, "full": True, "guest": True, "screen": True, "show": self._streaming(), "commands": []}
                active = [g for g in live if bool(self.s["angles"][g].get("remote")) == remote]
                if not scr and len(active) >= (self.guest_max_remote if remote else self.guest_max_local):
                    return {"ok": False, "full": True, "guest": True, "show": self._streaming(), "commands": []}
                a = {"name": "Guest", "port": None, "audio_channels": [], "enabled": True, "order": 1000 + len(self.s["angles"]),
                     "guest": True, "remote": remote}
                if scr:
                    a.update(screen=True, screen_role="backdrop")
                self.s["angles"][aid] = a
                self.engine.define(aid, "screen" if scr else "guest", path=f"{self.guest_read.rstrip('/')}/{aid}")
                self.director.set_kept_out(self._kept_out())
                self.log("guest", angle=aid, on=True)
            if r.get("model"):
                a["name"] = "".join(c for c in str(r["model"]) if c not in "<>&\"'`\\")[:24].strip() or "Guest"   # shown in the control room
            if self.s["show"]:
                self._guest_names[aid] = a["name"]
            cmds = self.registry.report(r)            # status + tile photo age; the camera commands (zoom, crop...) go to the guest
            if self._streaming() and aid not in self._leveled and not a.get("screen"):
                self._leveled.add(aid)                # "this is level" at the start of each show, like a phone (the page's tipped warning)
                cmds = cmds + [{"cmd": "level"}]
            f = bool(r.get("feature")) and not a.get("screen")       # a screen share has no Feature me
            if f != self._feature_said.get(aid, False):
                self._feature_said[aid] = f
                if not f:
                    self.director.feature(aid, False)
                elif a.get("enabled", True) and self._streaming() and self.now() >= self._guest_wait.get(aid, 0.0) \
                        and r.get("landscape") is not False:
                    self.director.feature(aid, True)
                    self._guest_feat[aid] = self.now()
                    self.log("feature", angle=aid, on=True)
            why = "" if a.get("screen") else self._gave_up(aid, r)   # a share's page is hidden on purpose (the sharer is on YouTube): no timeout
            if why:
                self._booted[aid] = why
                self.log("guest_boot", angle=aid, why=why)
                self._drop_guest(aid)
                return {"ok": False, "booted": True, "why": why, "guest": True, "show": self._streaming(), "commands": []}
            self._decide()
            return self._guest_reply(aid, cmds)

    def _gave_up(self, aid: str, r: dict) -> str:
        """Has this guest stopped filming? ("hidden", "dark", "idle") or "". Timed by our own clock from what the page reports, so a
        throttled page cannot hold its place. Anyone featured or on air is filming on purpose and is never idle."""
        t, st = self.now(), self._giving_up.setdefault(aid, {})
        used = bool(r.get("feature")) or self.engine.status().get("current") == aid
        for key, bad, limit in (("hidden", bool(r.get("hidden")) and not r.get("desktop"), GUEST_HIDDEN_S),   # a computer's page hidden behind other windows still films
                                 ("dark", bool(r.get("dark")), GUEST_DARK_S),
                                ("idle", r.get("moving") is False and not used, GUEST_IDLE_S)):
            if not bad:
                st.pop(key, None)
            elif t - st.setdefault(key, t) >= limit:
                return key
        return ""

    def _guest_reply(self, aid: str, cmds: Optional[List[dict]] = None) -> dict:
        a, t = self.s["angles"][aid], self.now()
        feat = self._featured(aid)
        line = self.director.featured()
        return {"ok": True, "guest": True, "screen": bool(a.get("screen")), "show": self._streaming(), "record_only": bool(self.s.get("record_only")) and bool(self.s["show"]), "featured": feat,
                "backdrop": self._streaming() and self.director.backdrop_rule(),   # Feature me is refused meanwhile
                "air_s": int(self._airtime.get(aid, 0.0)),               # seconds on the big screen this show: the thank-you
                "ahead": line.index(aid) if aid in line else None,      # how many others pressed Feature me before this guest
                "feature_left": round(max(0.0, self._guest_feat.get(aid, t) + self.s["interval"] - t), 1) if feat and not a.get("unlimited") else 0,
                "unlimited": bool(a.get("unlimited")),
                "again_in": round(max(0.0, self._guest_wait.get(aid, 0.0) - t), 1), "interval": self.s["interval"],
                "on_air": self._streaming() and self.engine.status().get("current") == aid, "blocked": not a.get("enabled", True),
                "mode": self._mode(), "stream": False, "snapshot_every": self._photo_every(a),
                "commands": [c for c in (cmds or []) if c.get("cmd") in GUEST_COMMANDS]}

    def _guest_turns(self, after: bool):
        """Before the Director runs: a guest's Feature me ends after one interval. After: a guest no longer featured (time up,
        let go, or the iPad cut away) waits one interval before it may press again."""
        t, n = self.now(), self.s["interval"]
        for aid, at in list(self._guest_feat.items()):
            ga = self.s["angles"].get(aid, {})
            free = bool(ga.get("unlimited")) and ga.get("enabled", True)     # the director gave this guest as long as they like (a blocked one has none)
            if not after and t - at >= n and not free:
                self.director.feature(aid, False)
            elif after and aid not in self.director.featured():
                del self._guest_feat[aid]
                if not free:
                    self._guest_wait[aid] = t + n
                self.log("feature", angle=aid, on=False)

    def stop_sharing(self, aid: str) -> bool:
        """Stop a shared screen from the control room (2026-12-11): it leaves the show, and the share page, on its next report, is told it was
        stopped and ends its own capture. False when it is already gone; ValueError when the angle is not a shared screen."""
        with self.lock:
            a = self.s["angles"].get(aid)
            if a is None:
                return False
            if not a.get("screen"):
                raise ValueError("that angle is not a shared screen")
            self._booted[aid] = "The control room stopped your sharing."
            self.log("screen_stop", angle=aid)
            self._drop_guest(aid)
            self._decide()
            self.changed.notify_all()
        return True

    def _drop_guest(self, aid: str):
        self._turn_release(aid)
        del self.s["angles"][aid]
        self.engine.undefine(aid)
        self.registry.forget(aid)
        for d in (self._guest_feat, self._guest_wait, self._feature_said, self._told, self._told_every, self._told_rec,
                  self._told_feat):
            d.pop(aid, None)
        self._client_ip.pop(aid, None)
        (self.s.get("ledger") or {}).pop(aid, None)
        self._leveled.discard(aid)
        self._giving_up.pop(aid, None)
        self._snap_at.pop(aid, None)
        self.director.feature(aid, False)
        self.director.set_kept_out(self._kept_out())
        self.log("guest", angle=aid, on=False)
        self._decide()                                # if it was on air the scene moves on now

    def _forget_guests(self):
        for aid in self._guests():
            if (self.registry.age(aid) or 0.0) > GUEST_FORGET_S:
                self._drop_guest(aid)

    # --- 2026-12-13: tagged people (design: DESIGN_follow_spot.md) ----------------------------------------------------------------------
    # A tap on an angle's picture says "this person plays <instrument>"; the instrument is one of THAT angle's own mixer channels (the same
    # ones smart mode listens to). One tag per instrument per angle. Saved with the angle, copied into each set's show.json.
    PEOPLE_MAX = 8

    def _people_of(self, a: dict) -> List[dict]:
        """The angle's tags with each instrument's CURRENT name (a channel renamed later renames its tag)."""
        ppl = a.get("people") or []
        if not ppl:
            return []
        m = self.audio_map()
        return [{"id": p["id"], "instrument": audio_map_mod.name_of(m, int(p["channel"]) + 1), "channel": int(p["channel"]),
                 "x": p["x"], "y": p["y"]} for p in ppl]

    def _people_all(self) -> dict:
        return {aid: ppl for aid, a in self.s["angles"].items() for ppl in [self._people_of(a)] if ppl}

    @staticmethod
    def _unit(v, what: str) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not (0.0 <= float(v) <= 1.0) or v != v:
            raise ValueError(f"{what} must be a number from 0 to 1")
        return round(float(v), 4)

    def tag_person(self, aid: str, x, y, channel, pid=None) -> dict:
        """Tap (x, y) on angle `aid`'s picture (0..1 across and down) and say which of its instruments plays there. Tagging an instrument
        that is already tagged on this angle moves that tag. `pid` moves/re-labels an existing tag instead of making a new one."""
        x, y = self._unit(x, "x"), self._unit(y, "y")
        if isinstance(channel, bool) or not isinstance(channel, int):
            raise ValueError("channel must be one of this angle's own instruments")
        with self.lock:
            a = self.s["angles"].get(aid)
            if a is None or a.get("screen"):
                raise ValueError("no such camera")
            if channel not in (a.get("audio_channels") or []):
                raise ValueError("that instrument is not one of this camera's own: tie it to the camera first")
            ppl = a.setdefault("people", [])
            same = next((p for p in ppl if p.get("channel") == channel), None)
            mine = next((p for p in ppl if p.get("id") == pid), None) if pid else None
            if same is not None and mine is not None and same is not mine:
                ppl.remove(mine)                                    # re-labelled onto an instrument already tagged here: that tag moves
            tag = same if same is not None else mine
            if tag is None:
                if len(ppl) >= self.PEOPLE_MAX:
                    raise ValueError("too many people tagged on this camera")
                used = {p.get("id") for p in ppl}
                n = 1
                while f"p{n}" in used:
                    n += 1
                tag = {"id": f"p{n}"}
                ppl.append(tag)
            tag.update({"channel": channel, "x": x, "y": y})
            self._save(); self.changed.notify_all()
            return {"ok": True, "people": self._people_of(a)}

    def untag_person(self, aid: str, pid: str) -> dict:
        with self.lock:
            a = self.s["angles"].get(aid)
            if a is None:
                raise ValueError("no such camera")
            a["people"] = [p for p in (a.get("people") or []) if p.get("id") != pid]
            self._save(); self.changed.notify_all()
            return {"ok": True, "people": self._people_of(a)}

    # --- 2026-12-13: the follow chain (phone tracker -> here -> the lights' /api/follow/position) --------------------------------------------
    def _track_init(self, a: dict) -> dict:
        """The reply's "track_init": whom the phone's tracker should follow (the angle's tags). Only when this angle's Track switch is on, so a phone
        (or a 0.21 app) that never asked gets exactly the reply it always got."""
        if not a.get("track") or not a.get("people"):
            return {}
        return {"track_init": [{"id": p["id"], "x": p["x"], "y": p["y"]} for p in a["people"]]}

    def _follow_items(self, aid: str, items) -> int:
        """Positions from a phone: [{"id": "p1", "x": 0.41, "conf": 0.9}]. Each one for a tagged person becomes
        {"instrument", "x", "conf", "t"} for the lights. Called with self.lock held (from report) or not (from track): only reads settings, then posts."""
        a = self.s["angles"].get(aid)
        if a is None or a.get("guest") or a.get("screen") or not a.get("people") or not isinstance(items, list):
            return 0
        names = {p["id"]: p["instrument"] for p in self._people_of(a)}
        now, sent = self.wall(), 0
        for it in items[:16]:
            if not isinstance(it, dict) or it.get("id") not in names:
                continue
            try:
                x, c = self._unit(it.get("x"), "x"), self._unit(it.get("conf", 1.0), "conf")
            except ValueError:
                continue
            inst = names[it["id"]]
            last = self._follow_at.get(inst)
            if last is not None and 0 <= self.now() - last < FOLLOW_MIN_GAP_S:
                continue
            self._follow_at[inst] = self.now()
            self.follow_post({"instrument": inst, "x": x, "conf": c, "t": round(now, 3)})
            sent += 1
        return sent

    def track(self, aid: str, items) -> int:
        """POST /api/phone/track: the tracker's fast lane (5-10 a second), so a position is not held up by the status long-poll. Returns how many were forwarded."""
        with self.lock:
            return self._follow_items(str(aid), items)

    def _post_follow(self, payload: dict):
        """Hand a position to the sender thread (latest one per instrument wins); never blocks the phone's request and never raises."""
        with self._follow_cv:
            self._follow_pending[payload["instrument"]] = payload
            if self._follow_thread is None:
                self._follow_thread = threading.Thread(target=self._follow_loop, daemon=True, name="follow-out")
                self._follow_thread.start()
            self._follow_cv.notify()

    def _follow_loop(self):
        said = 0.0
        while True:
            with self._follow_cv:
                while not self._follow_pending:
                    self._follow_cv.wait()
                batch, self._follow_pending = list(self._follow_pending.values()), {}
            for payload in batch:
                got = self._lights_call(FOLLOW_PATH, payload, timeout=1.0)
                if got is None and time.monotonic() - said > 30:
                    said = time.monotonic(); self.log("follow_lights_unreachable")

    def forget_angle(self, aid: str) -> bool:
        """Take a phone that is gone for good off the list (a test phone, a lost one). Never one that is calling in, a guest or the USB camera."""
        with self.lock:
            a = self.s["angles"].get(aid)
            if a is None or a.get("guest") or a.get("usb"):
                return False
            age = self.registry.age(aid)
            if age is not None and age <= OFFLINE_S:
                return False
            self._drop_guest(aid)                         # the same clean-up a guest gets: the engine, the registry, the director, the saved settings
            self.s.get("ledger", {}).pop(aid, None)        # and the files it was remembered to hold: the owner said he no longer cares about this phone
            self._save(); self.changed.notify_all()
            return True

    def guest_leave(self, aid: str) -> bool:
        """The guest closed their page (sendBeacon): their tile and any Feature me go now. Only ever a guest, never a phone."""
        with self.lock:
            if not (self.s["angles"].get(aid) or {}).get("guest"):
                return False
            self._drop_guest(aid)
            self.changed.notify_all()
            return True

    def _want_record(self, a: dict, aid: Optional[str] = None) -> bool:
        """The Pi's wish, sent as a state in every reply: record whenever the show is on, every phone, even one kept out of the
        stream, whatever its space or battery (the owner: the phone records 4K to the bitter end; it, not the Pi, decides when it must stop). A phone that reconnects (Pi
        reboot, wifi drop, app restart) does the right thing from its first reply, including a Stop it missed."""
        return bool(self.s["show"])

    def _kept_out(self) -> set:
        # guests are never picked by auto unless the iPad put them "in rotation" (a guest who props the phone somewhere steady)
        gs_bg = self._gs_bg_angle()      # the camera that is the green screen's background stays there: the director rotates among the others
        return {aid for aid, a in self.s["angles"].items() if not a.get("enabled", True) or (a.get("guest") and not self._in_rotation(a)) or self._either_now(a) or aid == gs_bg}

    def _gs_bg_angle(self) -> Optional[str]:
        """The angle used as the green screen's background while the green screen is on, else None."""
        if not getattr(self, "_gs_on", False):
            return None
        bg = (self.s.get("greenscreen") or {}).get("bg")
        return bg if bg in self.s["angles"] else None

    @staticmethod
    def _in_rotation(a: dict) -> bool:
        """A guest the director may pick on its own. Tagged with an instrument (a["instruments"], set by the people tagging, not built yet)
        puts them in, and that cannot be switched off while anyone is tagged."""
        return bool(a.get("guest")) and (bool(a.get("in_rotation")) or bool(a.get("instruments")))

    def _reply(self, aid: str, server_ip: str, cmds: List[dict]) -> dict:
        a = self.s["angles"][aid]
        if a.get("guest"):
            return self._guest_reply(aid, cmds)
        return {"ok": True, "stream_to": f"{server_ip}:{a['port']}", "stream": self._want_stream(aid), "record": self._want_record(a, aid), "live": self._streaming(), "size": self.s["size"],
                "record_only": self._rec_only(a),
                "srt_latency_ms": int(getattr(self.engine, "srt_latency_ms", 80)),
                "snapshot_every": self._photo_every(a), "commands": cmds, "featured": self._featured(aid),
                "on_air": self._streaming() and self._picked == aid, "mode": self._mode(), "addresses": self._addresses(),
                "collect": self.collector.state_for(aid, bool(self.s["show"]), server_ip),           # on the TVs now, whoever put it there: the phone shows FEATURED
                **self._track_init(a)}

    def _addresses(self) -> List[str]:
        """Every address this Pi answers on, as base URLs: one per network it is on now, then its names. The phones keep them and try each one
        after a network change. Asked of the system at most every 10 s (each phone polls every few seconds)."""
        now = self.now()
        if self._addr_cache is not None and now - self._addr_cache[0] < 10.0:
            return list(self._addr_cache[1])
        web = getattr(self, "public_port", None) or getattr(self, "http_port", None) or 9200
        suffix = "" if web == 80 else f":{web}"
        out = [f"http://{ip}{suffix}" for ip in net.local_ips()]          # just the addresses: this runs under the app's lock, so no nmcli name lookups
        if self.host_name:                                              # this machine's own .local name (a phone that is told it by a QR keeps using the numbers)
            out.append(f"http://{self.host_name}.local{suffix}")
        self._addr_cache = (now, out)
        return list(out)

    def _featured(self, aid: str) -> bool:
        return aid in self.director.featured()

    def saw_viewer(self):
        """An iPad fetched /state: tiles want a photo every second for the next few seconds. Wakes polls when it starts."""
        with self.lock:
            was = self._watched()
            self._viewer_t = self.now()
            if not was:
                self.changed.notify_all()

    def _watched(self) -> bool:
        return self.now() - self._viewer_t <= VIEWER_S

    def _photo_every(self, a: dict) -> int:
        # one rate for every tile (2026-11-22: the per-angle "tile photo" setting is gone; a stored value is ignored)
        return LIVE_PHOTO_S if self._watched() else IDLE_PHOTO_S

    def poll(self, r: dict, server_ip: str, wait: float = POLL_WAIT) -> dict:
        """Long-poll: like report, but if nothing is new for this phone, hold the answer until something is (a command, or it
        is wanted on / off air) or `wait` seconds pass. This is what makes a tap reach the phone in well under 100 ms.
        Answers at once (at most every 2 s) when the phone's own streaming state disagrees, e.g. after its app restarted."""
        deadline = time.monotonic() + max(0.0, min(float(wait), 25.0))
        with self.lock:
            aid = str(r.get("id"))
            last = self._told.get(aid)
            last_every = self._told_every.get(aid)
            last_rec = self._told_rec.get(aid)
            last_feat = self._told_feat.get(aid)
            last_collect = self._told_collect.get(aid)
            reply = self.report(r, server_ip)
            if not reply.get("ok", True):
                return reply                          # a guest the show has no room for
            sig = lambda x: (x.get("stream"), x.get("snapshot_every"), x.get("record"), x.get("featured"), x.get("on_air"),
                             x.get("blocked"), x.get("show"), x.get("collect"))
            if r.get("guest"):
                last_sig = (self._told.get(aid), last_every, None, last_feat, None, None, None, None)
                disagrees = False
            else:
                last_sig = (last, last_every, last_rec, last_feat, reply.get("on_air"), reply.get("blocked"), reply.get("show"), last_collect)
                disagrees = reply["stream"] != bool(r.get("streaming"))
            if disagrees and time.monotonic() - self._early.get(aid, -1e9) >= 2.0:
                self._early[aid] = time.monotonic()
            else:
                if r.get("guest"):
                    last_sig = sig(reply)                 # a guest's poll waits for any change from what this report said
                while not reply["commands"] and sig(reply) == last_sig:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self.changed.wait(left)
                    reply = self._reply(aid, server_ip, self.registry.take(aid))
            if aid in self.s["angles"]:
                self._told[aid] = reply["stream"]
                self._told_every[aid] = reply["snapshot_every"]
                self._told_rec[aid] = reply.get("record")
                self._told_feat[aid] = reply["featured"]
            return reply

    def _want_stream(self, aid: str) -> bool:
        a = self.s["angles"].get(aid) or {}
        if not self._may_stream(aid, a):
            return False
        if aid == self._gs_bg_angle():               # the green screen's background camera sends all the time: its picture is the stage's second input, and an input that goes quiet stalls the whole stage
            return True
        return self._decision is not None and aid in self._decision.streaming

    def _streaming(self) -> bool:
        """Phones and guests stream: while recording (the show) or in the stream-only mode. Recording is `show` alone."""
        return (bool(self.s["show"]) and not self.s.get("record_only")) or bool(self.s.get("live"))

    def _may_stream(self, aid: str, a: dict) -> bool:
        return self._streaming() and self.s["output"] != "neither" and not self._rec_only(a)

    def _upright(self, aid: str, a: dict) -> bool:
        """A guest holding the phone upright (2026-11-22): its page stops sending, and it is never on the big screen meanwhile."""
        return bool(a.get("guest")) and (self.registry.last_of(aid) or {}).get("landscape") is False

    def _available(self) -> List[str]:
        out = []
        for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
            age = self.registry.age(aid)
            if self._may_stream(aid, a) and age is not None and age <= CONTACT_S and not self._upright(aid, a):
                out.append(aid)
        return out

    def _decide(self):
        """Run the Director and push the result to the engine; wake long-polls when anything a phone cares about changed."""
        st = self.engine.status()
        before = self._decision
        self.director.set_kept_out(self._kept_out())      # Stream OR Record phones drop out when the show starts, back in when it stops
        smart = self._smart_pick if self.s["control"] == "smart" else None
        self._guest_turns(after=False)
        self.director.set_screens({aid: a.get("screen_role", "backdrop") for aid, a in self.s["angles"].items()
                                   if a.get("screen") and a.get("enabled", True)})
        d = self.director.update(self._available(), st.get("current"), silent=self._silent, smart_choice=smart)
        self._decision = d
        for aid in self.director.take_refused():    # Feature me while the backdrop shows: turned down, not a turn used
            if aid in self._guest_feat:
                del self._guest_feat[aid]
            self.log("feature_refused", angle=aid, why="backdrop")
        self._guest_turns(after=True)
        z = self.director.take_unzoom()
        if z is not None:                             # a tap or a feature ended the zoom: that phone drops its crop now
            self._crop(z, 1.0, 0.0)
        if d.logo and not self._bd_on:                # the backdrop is coming on: pick one from the set, and stay on it
            self._bd_on = True
            self._pick_backdrop()
        elif not d.logo:
            self._bd_on = False
        if self._test_until and (self._streaming() or self.now() >= self._test_until):
            self._test_until = 0.0                    # the show started, or a minute passed: the test pattern ends by itself
        if self._test_until:
            self.engine.set_override(TEST_PATTERN)
        elif self._quiet() is not None:
            self.engine.set_override(LOGO if d.logo else None)
        elif self._test_was_on:
            self.engine.set_override(None)
        self._test_was_on = bool(self._test_until)
        if d.target != self._picked:
            if self._picked and self._picked != LOGO and d.target != self._picked and d.target != LOGO:
                self._prev_cam = self._picked          # remembered for Back (a cut to or from the logo does not count)
            self._picked = d.target
            if self.s["show"]:
                self._cuts += 1
            self.engine.pick(d.target)
            if d.target:
                self.log("cut", angle=d.target, held=bool(d.held))
                warm = before is not None and d.target in before.streaming
                self._cut_at = (d.target, self.now(), warm)
                if before is not None and d.target in before.streaming and not (self.s["angles"].get(d.target) or {}).get("usb"):
                    self.registry.queue(d.target, {"cmd": "keyframe"})     # already sending: cut on a fresh IDR, not the next GOP
                    self.changed.notify_all()
        cur = st.get("current") if hasattr(st, "get") else None
        if getattr(self, "_logged_on_air", None) != cur:                  # 2026-12-12: what the engine really puts out, next to what the Director wanted
            self._logged_on_air = cur
            if cur is not None:
                self.log("on_air", angle=cur, wanted=d.target)
        if self._cut_at and d.landed and d.target == self._cut_at[0]:
            aid, at, warm = self._cut_at; self._cut_at = None
            self.log("landed", angle=aid, s=round(self.now() - at, 2), warm=warm)   # how long the picture took to arrive
        if hasattr(self.engine, "set_streaming"):
            self.engine.set_streaming(d.streaming)
        for aid in d.streaming:
            self._want_since.setdefault(aid, self.now())
        for aid in list(self._want_since):
            if aid not in d.streaming:
                del self._want_since[aid]
        feat = tuple(self.director.featured())
        if before is None or before.streaming != d.streaming or before.target != d.target or feat != getattr(self, "_feat_seen", ()):
            self._feat_seen = feat
            self.changed.notify_all()

    def set_angle(self, aid: str, fields: dict):
        with self.lock:
            a = self._ensure_angle(aid)
            if "name" in fields:
                a["name"] = str(fields["name"])[:60]
            if fields.get("tilt_here"):
                # "This phone is angled correctly" (2026-11-22): whatever tilt it reports now is the right one for this angle
                raw = (self.registry.last_of(aid) or {}).get("tilt_deg")
                if raw is None:
                    raise ValueError("this phone has not reported its tilt yet")
                a["tilt_zero"] = float(raw)
            if "audio_channels" in fields and not a.get("screen"):      # a screen share has no mics tied to it
                a["audio_channels"] = sorted({int(c) for c in fields["audio_channels"]})
                if a.get("people"):                                    # a tag whose instrument is no longer this angle's own goes
                    a["people"] = [p for p in a["people"] if p.get("channel") in a["audio_channels"]]
            if "track" in fields and not a.get("guest") and not a.get("screen") and not a.get("usb"):
                a["track"] = bool(fields["track"])                      # the phone's own tracker: off unless asked (it costs battery and heat)
            if "screen_role" in fields and a.get("screen"):
                if fields["screen_role"] not in SCREEN_ROLES:
                    raise ValueError("screen_role must be backdrop or playing")
                a["screen_role"] = fields["screen_role"]
            if "unlimited" in fields and a.get("guest"):
                a["unlimited"] = bool(fields["unlimited"])  # a guest the director lets stay on the big screen as long as they like
            if "in_rotation" in fields and a.get("guest"):
                a["in_rotation"] = bool(fields["in_rotation"])     # a guest the director may pick on its own (not Feature me, not unlimited time)
                self.director.set_kept_out(self._kept_out())
            if "stream_mode" in fields and not a.get("guest") and not a.get("screen"):
                if fields["stream_mode"] not in STREAM_MODES:
                    raise ValueError("stream_mode must be both, either or record_only")
                a["stream_mode"] = fields["stream_mode"]
                fields = dict(fields, enabled=fields["stream_mode"] != "record_only")
            if "enabled" in fields:
                a["enabled"] = bool(fields["enabled"])     # False = Record Only (the old "Keep out of the Stream")
                if "stream_mode" not in fields:
                    a["stream_mode"] = "both" if a["enabled"] else "record_only"
                if not a["enabled"] and a.get("guest"):
                    self.director.feature(aid, False)      # blocking a guest takes them off the big screen now, however long their turn was
                self.director.set_kept_out(self._kept_out())
            self._save()
            self._rebuild_picker()
            self._decide()
            self.changed.notify_all()

    def set_order(self, ids):
        """The tile order, from a drag on the iPad: these first, in this order; any left out keep their order after them."""
        with self.lock:
            ids = [str(i) for i in (ids or [])]
            if any(i not in self.s["angles"] for i in ids) or len(set(ids)) != len(ids):
                raise ValueError("unknown or repeated angle")
            rest = [aid for aid, _ in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)) if aid not in ids]
            for n, aid in enumerate(ids + rest):
                self.s["angles"][aid]["order"] = n
            self._save()
            self.changed.notify_all()

    def command(self, aid: str, cmd: dict):
        if cmd.get("cmd") not in COMMANDS:
            raise ValueError("unknown command")
        a = self.s["angles"].get(aid)
        if a and a.get("usb") and cmd.get("cmd") == "zoom":           # a USB camera has no app to tell: its own zoom is set here
            return self._usb_lens(aid, a, float(cmd.get("value") or 1))
        with self.lock:
            self.registry.queue(aid, {k: v for k, v in cmd.items() if k in ("cmd", "value", "seconds")})
            self.changed.notify_all()

    def _crop(self, aid: str, scale: float, ramp_s: float):
        x, y = self._zoom_at
        self.registry.queue(aid, {"cmd": "crop", "x": x, "y": y, "scale": scale, "ramp_s": ramp_s})
        self.changed.notify_all()

    def zoom(self, x: float, y: float):
        """Hold on the program view at (x, y), 0-1 of the picture: the on-air phone's stream zooms in there (the 4K file
        stays wide) and the scene freezes until the zoom-out is done."""
        with self.lock:
            on = self.director.target
            if on is not None and ((self.s["angles"].get(on) or {}).get("usb") or str(on).startswith("mac-")):
                raise ValueError("this camera can't zoom")        # its picture is copied through as is (2026-11-22: no re-encode)
            aid = self.director.zoom_on()
            if aid is None:
                raise ValueError("no camera on air to zoom")
            self._zoom_at = _unit(x), _unit(y)
            self._zoom_held = True
            self._zoom_touched = self.now()
            self._crop(aid, ZOOM_SCALE, ZOOM_RAMP_S)
            self.log("zoom", angle=aid, x=self._zoom_at[0], y=self._zoom_at[1])
            self._decide()

    def zoom_move(self, x: float, y: float):
        """The finger moved while held: the zoomed picture follows it (a short ease, the scene is still frozen). Ignored unless
        a hold is down, so a late move after let-go cannot zoom back in."""
        with self.lock:
            aid = self.director.zoomed
            if aid is None or not getattr(self, "_zoom_held", False):
                return
            self._zoom_at = _unit(x), _unit(y)
            self._zoom_touched = self.now()
            self._crop(aid, ZOOM_SCALE, ZOOM_MOVE_RAMP_S)

    def zoom_off(self):
        with self.lock:
            self._zoom_held = False
            aid = self.director.zoom_off(ZOOM_OUT_RAMP_S, stay_s=self.director.interval)
            if aid is not None:
                self._crop(aid, 1.0, ZOOM_OUT_RAMP_S)
                self.log("zoom", angle=aid, off=True)
            self._decide()

    # --- the USB cameras (HDMI capture dongles or webcams on the Pi): angles "usb", "usb2", ..., first in line ---------------------
    # the owner, 2026-11-22: 1080p and live like any angle in Stream and Logo; 4K only while the Pi is really recording, and then never
    # live (4K on the live stream throttled it for the viewers). The size change restarts the camera for about a second.
    @staticmethod
    def _usb_4k_able(a: dict) -> bool:
        return not str(a.get("device") or "").startswith("avfoundation:")      # the Mac stand-in camera is not a 4K dongle

    def _usb_ids(self) -> List[str]:
        return [aid for aid, a in self.s["angles"].items() if a.get("usb") and not a.get("missing")]

    SLOW_USB_MBIT = 1000        # a camera on a USB 2 link (480) cannot carry 4K properly: 14 Mbit/s at 15 fps on 2026-12-20

    def _usb_size_for(self, device) -> tuple:
        """The size for this camera now: 4K while the Pi records it, but only if it is on a fast (USB 3) link. A USB 2 dongle's 4K was 15 fps at
        14 Mbit/s, much worse than its own 1080p at 30 fps (2026-12-20)."""
        size = self._usb_size()
        if size != UHD:
            return size
        speed = webcam_mod.usb_speed_mbit(str(device or "")) if device and not str(device).startswith("avfoundation:") else None
        return HD if speed is not None and speed < self.SLOW_USB_MBIT else size

    def _usb_size(self) -> tuple:
        rs = getattr(self.engine, "record_status", None)
        recording = bool(rs().get("recording")) if rs else False
        return UHD if self.s["show"] and recording else HD

    def _either_now(self, a: dict) -> bool:
        """"Stream OR Record": while the show records, this phone only records (it still streams when only streaming)."""
        return a.get("stream_mode") == "either" and bool(self.s["show"]) and not a.get("guest") and not a.get("screen")

    def _kept_out_cam(self, a: dict) -> bool:
        """Record Only ("Keep out of the Stream"), or Stream OR Record while the show records, on a camera of ours (not a guest or a screen)."""
        return not a.get("guest") and not a.get("screen") and (not a.get("enabled", True) or self._either_now(a))

    def _rec_only(self, a: dict) -> bool:
        """Records, is never live (2026-11-25: one rule for every camera, so a phone and a USB camera look and act alike): kept out of the
        Stream (a phone also leaves its live encode out, which the Moto cannot run beside 4K), or a USB camera while it records in 4K."""
        if self._kept_out_cam(a):
            return True
        return bool(a.get("usb")) and self._usb_4k_able(a) and self._usb_size_for(a.get("device")) == UHD

    def _usb_resize(self):
        """Every camera at the size for now (the engine restarts only the ones whose size changes)."""
        for aid in self._usb_ids():
            self.engine.define(aid, "usb", path=self.s["angles"][aid]["device"], size=self._usb_size_for(self.s["angles"][aid]["device"]))

    @staticmethod
    def _run_v4l2(argv, **kw) -> str:
        return subprocess.run(argv, capture_output=True, text=True, timeout=5, **kw).stdout

    def _usb_zoom_max(self, a: dict) -> Optional[int]:
        """The top of this camera's own zoom (zoom_absolute), or None when it has none (asked once per camera, then remembered)."""
        dev = str(a.get("device") or "")
        if not dev or dev.startswith("avfoundation:"):
            return None
        if dev not in self._usb_caps:
            zmax = None
            try:
                m = re.search(r"zoom_absolute .*?min=(-?\d+) max=(\d+)", self.v4l2(["v4l2-ctl", "-d", dev, "--list-ctrls"]))
                zmax = int(m.group(2)) if m and int(m.group(2)) > int(m.group(1)) else None
            except Exception:
                pass
            self._usb_caps[dev] = zmax
        return self._usb_caps[dev]

    def _usb_lens(self, aid: str, a: dict, lens: float):
        """A Lens button on a USB camera: set its zoom now, and save it for that camera so it comes back after a replug or a restart."""
        zmax = self._usb_zoom_max(a)
        if not zmax:
            raise ValueError("this camera has no zoom")
        z = usb_zoom_for(lens, zmax)
        self.v4l2(["v4l2-ctl", "-d", a["device"], f"--set-ctrl=zoom_absolute={z}"])
        with self.lock:
            self.s.setdefault("usb_controls", {}).setdefault(usb_key(a["device"]), {})["zoom_absolute"] = z
            self.engine.usb_controls = self.s["usb_controls"]
            self._save()
            self._usb_tick_report(aid)
            self.changed.notify_all()

    def _usb_tick_report(self, aid: str, streaming: bool = True):
        """What a USB camera tells the registry about itself: that it is here, and which Lens it is on when it has a zoom."""
        a = self.s["angles"].get(aid) or {}
        rep = {"id": aid, "model": "USB camera", "streaming": streaming}
        zmax = self._usb_zoom_max(a)
        if zmax:
            saved = ((self.s.get("usb_controls") or {}).get(usb_key(a.get("device", "")), {}) or {}).get("zoom_absolute", 0)
            rep.update({"zoom_min": USB_LENS[0][0], "zoom_max": USB_LENS[-1][0], "zoom": usb_lens_for(int(saved), zmax)})
        self.registry.report(rep)

    def usb_seen(self, device: str):
        """A camera is plugged in (the scanner calls this every few seconds for each one). A camera seen before comes back as the same
        angle (same id, name, place: matched by its serial, not by /dev/videoN); a new one is a new angle, first in the tile order."""
        key = usb_key(device)
        with self.lock:
            for aid, a in self.s["angles"].items():
                if a.get("usb") and usb_key(a.get("device", "")) == key:
                    if not a.get("missing") and a.get("device") == device:
                        return
                    a.pop("missing", None); a["device"] = device
                    self.log("usb", on=True, device=device, angle=aid, back=True)
                    self._usb_ever.discard(aid); self._usb_up.pop(aid, None)
                    self.engine.define(aid, "usb", path=device, size=self._usb_size_for(device))
                    self.director.set_kept_out(self._kept_out())
                    self._rebuild_picker()
                    self._save()
                    self.changed.notify_all()
                    return
            n = 1
            while (("usb" if n == 1 else f"usb{n}") in self.s["angles"]):
                n += 1
            aid = "usb" if n == 1 else f"usb{n}"
            self.s["angles"][aid] = {"name": "USB camera" if n == 1 else f"USB camera {n}", "port": None, "audio_channels": [],
                                     "enabled": True, "order": -10 + n, "usb": True, "device": device}
            self.log("usb", on=True, device=device, angle=aid)
            self.engine.define(aid, "usb", path=device, size=self._usb_size_for(device))
            self.director.set_kept_out(self._kept_out())
            self._rebuild_picker()
            self._save()
            self.changed.notify_all()

    def usb_gone(self, device: Optional[str] = None):
        """Unplugged for a while (None: every camera): it stops, and its tile says "not plugged in" (no alert); it stays listed with its
        name, so plugging it back in brings the same angle back."""
        with self.lock:
            gone = [aid for aid in self._usb_ids() if device is None or self.s["angles"][aid].get("device") == device]
            for aid in gone:
                self.s["angles"][aid]["missing"] = True
                self.engine.undefine(aid)
                self.registry.forget(aid)
                self.director.feature(aid, False)
                self.log("usb", on=False, angle=aid)
            if gone:
                self.director.set_kept_out(self._kept_out())
                self._decide()
                self.changed.notify_all()

    def _usb_tick(self):
        """While a camera is giving us a picture it is 'in contact' (that is what lets the Director pick it); and its tile photo."""
        live = set(self.engine.status().get("live", []))
        for aid in self._usb_ids():
            if aid in live:
                self._usb_ever.add(aid); self._usb_up[aid] = self.now()
                self._usb_tick_report(aid)
                self._key_photo(aid, self.s["angles"][aid])

    def _screen_photos(self):
        """A screen share's tile photo is made here from its own keyframes: the sharing tab is hidden (the sharer is on YouTube), and a
        hidden tab's timers are slowed down too much to send photos."""
        live = set(self.engine.status().get("live", []))
        for aid, a in list(self.s["angles"].items()):
            if a.get("screen") and aid in live:
                self._key_photo(aid, a)

    def _key_photo(self, aid: str, a: dict):
        kf = getattr(self.engine, "key_frame", None)
        every = self._photo_every(a)
        if kf is None or every <= 0 or self._usb_snapping or self.now() - self._snap_at.get(aid, -1e9) < max(KEY_PHOTO_SHOW_S if self.s.get("show") else KEY_PHOTO_MIN_S, every):
            return
        ts = kf(aid)
        if not ts:
            return
        self._snap_at[aid] = self.now()
        if self.usb_snap_sync:
            self._usb_photo(ts, aid)
        else:
            self._usb_snapping = True
            threading.Thread(target=self._usb_photo, args=(ts, aid), daemon=True).start()

    def _usb_photo(self, ts: bytes, aid: str = "usb"):
        try:
            jpeg = self.make_snapshot(ts)
            if jpeg and aid in self.s["angles"]:
                self.registry.set_snapshot(aid, jpeg)
        except Exception:
            pass
        finally:
            self._usb_snapping = False

    @staticmethod
    def _ffmpeg_snapshot(ts: bytes) -> Optional[bytes]:
        """One keyframe of MPEG-TS -> a small JPEG. Never raises: no photo this time is fine."""
        try:
            r = subprocess.run(["nice", "-n", "19", "ffmpeg", "-v", "error", "-threads", "1", "-f", "mpegts", "-i", "pipe:0", "-frames:v", "1", "-vf", "scale=640:-2",
                                "-f", "image2pipe", "-c:v", "mjpeg", "-"], input=ts, capture_output=True, timeout=15)
            return r.stdout if r.returncode == 0 and r.stdout[:2] == b"\xff\xd8" else None
        except (OSError, subprocess.SubprocessError):
            return None

    # --- the show ---------------------------------------------------------------------------
    def start_show(self, by: str = ""):
        if self.s["show"]:
            return                                    # already on: a second Record used to begin a second show and a second audio folder
        self.make_room()                              # a full drive: the trash goes first, before the recorders open (2026-11-30)
        with self.lock:
            self.s["show"] = True; self.s["show_by"] = str(by or "")[:64]; self._save()
            self._snoozed = set()                              # a new show brings every prompt back
            self._show_seen = {aid for aid in self.s["angles"] if (self.registry.age(aid) or 1e9) <= OFFLINE_S}
            self._airtime = {}; self._air_t = 0.0
            t0 = self.now()
            self._show_t0, self._show_t1, self._cuts, self._bat_min = t0, None, 0, {}
            self.s["show_started"] = t0; self._save()         # a restart in the middle of a show keeps its name
            self._guest_names = {g: self.s["angles"][g]["name"] for g in self._guests()}
            self._leveled = set()
            for aid, a in self.s["angles"].items():   # phones waiting in a long-poll get it now (others on their first report)
                if not a.get("usb"):
                    self.registry.queue(aid, {"cmd": "level"}); self._leveled.add(aid)
            self.log("show", on=True)
            nxt = self.s.get("next_set") or {}
            self._nudge = self._nudge_for(t0, nxt.get("band") or "")
            self.s.setdefault("sets", {})[setnames.stamp(t0)] = {
                "start": t0, "stop": None, "band": nxt.get("band") or "", "where": nxt.get("where") or "",
                "cameras": {aid: a.get("name") or aid for aid, a in self.s["angles"].items()},
                "expect": [a.get("name") or aid for aid, a in self.s["angles"].items()          # 2026-12-11: who should leave a video ("N angles missing")
                           if a.get("enabled", True) and not a.get("guest") and not a.get("screen")],
                "audio": self._audio_of(self.audio_map()),           # 2026-12-02: the set keeps the channel list it was recorded with
                "people": self._people_all()}                        # 2026-12-13: who was tagged on which angle (Movie Maker, the lights' Follow)
            self._save()
            self._pi_rec_why = ""
            hold = getattr(self.engine, "hold_usb_taps", None)
            if hold is not None:
                hold()                                # the cameras change size when the recording starts: none of the old size may reach the file
            try:
                rs = getattr(self.engine, "record_start", None)
                if rs is not None:
                    self._pi_rec_why = rs(setnames.stamp(t0)) or ""
                    if self._pi_rec_why:
                        self.log("pi_record_off", why=self._pi_rec_why)
                self._start_multitrack()
                self._usb_resize()                    # 4K while the Pi records it (and then off the live picture)
            finally:
                release = getattr(self.engine, "release_usb_taps", None)
                if release is not None:
                    release()
            self._decide()
            self.changed.notify_all()                 # every phone hears record=true now, not at its next poll

    def _start_multitrack(self):
        """The audio interface's channels go beside the video, in "<show> Audio" of the show being recorded. Also the way back after a
        restart. Always started: it only makes files when audio arrives (the the mixer's channels, or a 2-channel input's pair), so with
        nothing plugged in there is nothing to record and nothing to complain about (2026-12-03, the owner: recording follows what is plugged in)."""
        self._mt_why = ""
        if self.multitrack is not None:
            try:
                self.multitrack.protect = tuple(audio_map_mod.stream_channels(self.audio_map()))     # the 50 dB check never trashes the stream pair
            except Exception:
                pass
            self.multitrack.first_channel = max(1, int(self.s.get("multitrack_first_channel", 11) or 1))   # 11: the mixer's mixes (1-10) are not recorded
            rec = getattr(self.engine, "recorder", None)
            base = getattr(rec, "dir", None) if getattr(rec, "show", None) else None     # the folder of THIS show, never an old one
            if base:
                self._mt_why = self.multitrack.start(os.path.join(base, f"{os.path.basename(base)} Audio")) or ""
            else:
                self._mt_why = "no recording drive: the the mixer's channels are not being recorded"
            if self._mt_why:
                self.log("multitrack_off", why=self._mt_why)
            self._start_aux_tap(base)
            self._desk_names_soon()

    def _start_aux_tap(self, base):
        """2026-12-20 (the owner): the USB cameras must always get sound, even when no mixer channel is recorded. The show sound the Pi hears
        (the USB aux input) is copied beside the picture as two small files; finish_recordings keeps them only if the mixer left nothing."""
        relay = getattr(self.engine, "show_audio", None)
        if not isinstance(relay, showaudio_mod.Relay) or not base:
            return
        old = getattr(relay, "aux_tap", None)
        if old is not None:
            old.finish(False)
        tap = showaudio_mod.AuxTap(os.path.join(base, f"{os.path.basename(base)} Audio"))
        why = tap.start()
        if why:
            self.log("aux_copy_off", why=why)
            relay.aux_tap = None
        else:
            relay.aux_tap = tap

    def _finish_aux_tap(self):
        relay = getattr(self.engine, "show_audio", None)
        tap = getattr(relay, "aux_tap", None) if isinstance(relay, showaudio_mod.Relay) else None
        if tap is None:
            return
        relay.aux_tap = None
        try:
            show_dir = os.path.dirname(tap.folder)
            try:
                mix = tuple(self.set_audio(os.path.basename(show_dir))["stream"])
            except Exception:
                mix = deskmux_mod.MIX
            keep = not deskmux_mod.mixer_mix_exists(show_dir, mix)
            kept = tap.finish(keep)
            self.log("aux_copy", kept=kept, seconds=round(tap.heard / showaudio_mod.RATE, 1), mixer_recorded=not keep)
        except Exception as e:
            self.log("aux_copy_failed", error=str(e)[:200])

    # --- a restart in the middle of a show (2026-11-30, the owner: resume recording) ------------------------------------------------
    RESUME_WINDOW_S = 600.0                          # resume only if the Pi was seen working this recently; older = nobody is filming, end the show
    HEARTBEAT_S = 30.0                               # while a show is on, "the Pi is alive" is written this often

    def beat(self):
        """While a show is on, remember (in the settings) that the Pi was alive just now: a restart reads it to tell a blip from a forgotten show."""
        if not self.s["show"]:
            return
        now = self.now()
        if now - float(self.s.get("alive_at") or 0) >= self.HEARTBEAT_S:
            with self.lock:
                self.s["alive_at"] = now; self._save()

    def resume_after_restart(self) -> str:
        """At start-up with the show flag still on: "resumed" (seen alive within RESUME_WINDOW_S: the recorders come back when the drive
        appears, in _apply_drive), "ended" (nobody was filming for a long while: the show is stopped, so an unattended Pi cannot record for hours
        as it did on 2026-11-29), or "" (no show)."""
        if not self.s["show"]:
            return ""
        started = self.s.get("show_started")
        t0 = started if isinstance(started, (int, float)) and not isinstance(started, bool) else 0
        seen = max(float(self.s.get("alive_at") or 0), float(t0))      # a heartbeat from the PREVIOUS show is not this show's
        if isinstance(started, (int, float)) and not isinstance(started, bool):
            self._show_t0, self._show_t1 = float(started), None
        if self.now() - float(seen or 0) > self.RESUME_WINDOW_S:
            self.log("show_stale_ended", started=started, last_seen=seen)
            self._show_seen = set(self.s["angles"])                # nobody "missed" a show that nobody was running: no phone is counted out
            self.stop_show()
            with self.lock:                                        # the set ended when the Pi was last seen working, not when we noticed
                st = (self.s.get("sets") or {}).get(setnames.stamp(self._show_t0)) if self._show_t0 is not None else None
                if st is not None and seen:
                    st["stop"] = float(seen); self._save()
            return "ended"
        self.log("show_resumed", started=started, last_seen=seen)
        return "resumed"

    def _mode(self) -> str:
        return "record" if self.s["show"] else "stream" if self.s.get("live") else "logo"

    def set_mode(self, mode: str):
        """The three-way switch: "logo" (nothing streams), "stream" (phones and guests stream, nothing records anywhere), "record" (the
        show: streams and records). Leaving "record" is a normal Stop show, so the report and the phones' last files behave as ever."""
        if mode not in ("logo", "stream", "record", "recordonly"):
            raise ValueError("bad mode")
        if mode != "logo" and self._mode() == "logo":
            self.director.unpin_logo()                # Off Air to Stream or Record: a camera comes up, in manual mode too
            self._opened_at = self.now()              # 2026-12-12: for the program's note about the default camera
        if mode in ("record", "recordonly"):
            with self.lock:
                # "recordonly" (2026-12-02): the whole show records, nothing is streamed. The mode string phones hear stays "record".
                was = bool(self.s.get("record_only"))
                self.s["live"] = False; self.s["record_only"] = mode == "recordonly"; self._save()
            if not self.s["show"]:
                self.start_show()
            elif was != (mode == "recordonly"):
                with self.lock:
                    self._leveled = set(); self._decide(); self.changed.notify_all()      # a running show switched between streaming and not
            return
        if self.s["show"]:
            self.stop_show()
        elif self._recorders_running():
            self.finish_recordings()                  # a stop that died halfway left them running with the flag already off
        with self.lock:
            on = mode == "stream"
            if bool(self.s.get("live")) != on:
                self.s["live"] = on; self._save()
                self._leveled = set()
                self.log("mode", mode=mode)
                self._decide()
                self.changed.notify_all()             # every phone hears stream on/off now, not at its next poll

    def show_tag(self) -> Optional[str]:
        """The current show's name (its start time, like its recording folders), else the last one's; None before any show this run."""
        t0 = self._show_t0 if self._show_t0 is not None else (self.s.get("show_started") if self.s.get("show") else None)
        return setnames.stamp(t0) if isinstance(t0, (int, float)) else None

    def _count_missed_shows(self):
        """At Stop show: a phone that was not here for the whole show counts one missed show; one that came resets to 0. Three in a
        row and it is forgotten (2026-11-19: the rig learns which phones are at the venue, so a phone never brought again stops
        appearing). Guests and the USB camera are never counted."""
        st = (self.s.get("sets") or {}).get(setnames.stamp(self._show_t0)) if self._show_t0 is not None else None
        if st is not None and "expect" in st:         # 2026-12-12: who should leave a video = who was here for it (a phone off all night never can)
            st["expect"] = [a.get("name") or aid for aid, a in self.s["angles"].items()
                            if a.get("enabled", True) and not a.get("guest") and not a.get("screen")
                            and ((a.get("usb") and not a.get("missing")) or (not a.get("usb") and aid in self._show_seen))]
        gone = []
        for aid, a in self.s["angles"].items():
            if a.get("guest") or a.get("usb"):
                continue
            if aid in self._show_seen:
                a["missed_shows"] = 0
            else:
                a["missed_shows"] = int(a.get("missed_shows", 0)) + 1
                if a["missed_shows"] >= MISSED_SHOWS_FORGET:
                    gone.append(aid)
        for aid in gone:
            self._drop_guest(aid)
            self.log("forgot", angle=aid, why="missed shows")
        self._show_seen = set()

    def stop_show(self):
        """Explicit stop by the operator: tell every phone to stop recording, once. Whatever goes wrong in the bookkeeping, the Pi's own
        recorders (the picture of guests and the desk's channels) are always stopped: 2026-11-29 a crash here left them running for an hour."""
        try:
            self._stop_show_state()
        finally:
            try:
                warn = self._pi_record_state().get("warn")       # before the recorder closes: its counters are still there
                if warn:
                    self.log("pi_frames_lost", warn=warn)
            except Exception:
                pass
            self.finish_recordings()              # slow, and a hung drive must not freeze every phone and the iPad: outside the lock
        try:
            if self._show_t0 is not None:
                self._drop_short_show(setnames.stamp(self._show_t0))     # the recorders are closed: now the recording itself can be measured
        except Exception as e:                    # never lets a check hurt the stop
            self.log("short_show_check_failed", error=str(e)[:200])
        self._kick = True                         # 2026-12-12: the camera files get their sound and the copy starts now, not at the next 10-15 s tick
        if self.multitrack is not None:
            self._desk_names_soon()               # a channel renamed during the set counts
        for band in sorted(self._logo_waiting):   # text logos asked for during the set
            self._text_logo_soon(band)
        self._logo_waiting.clear()

    def _stop_show_state(self):
        with self.lock:
            if self.s["show"]:
                self._count_missed_shows()
            self.s["show"] = False; self.s["record_only"] = False; self._save()
            if self._show_t0 is not None and self._show_t1 is None:
                self._show_t1 = self.now()
                self._keep_show()
                st = (self.s.get("sets") or {}).get(setnames.stamp(self._show_t0))
                if st is not None:
                    st["stop"] = self._show_t1
                    st["people"] = self._people_all()
                    # 2026-11-29: this was dict(old, **angles, **guests): a guest is in both, and Python raises "multiple values for keyword argument"
                    st["cameras"] = {**(st.get("cameras") or {}), **{aid: a.get("name") or aid for aid, a in self.s["angles"].items()},
                                     **(getattr(self, "_guest_names", None) or {})}
            self.log("show", on=False)
            for aid, a in self.s["angles"].items():
                if not a.get("usb"):
                    self.registry.queue(aid, {"cmd": "rec_stop"})
            hold = getattr(self.engine, "hold_usb_taps", None)
            if hold is not None:
                hold()                                # the cameras change size now, and the recording is still open: none of it may reach the file
            self._usb_resize()                        # back to 1080p, live again
            self._decide()
            self.changed.notify_all()

    STRAY_S = 8.0                                     # a recorder may run this long with no show (a stop in progress) before the watchdog ends it

    def _recorders_running(self) -> bool:
        mt = getattr(self.multitrack, "status", None)
        return self.recording_now() or bool(mt and (mt() or {}).get("running"))

    def watch_recorders(self):
        """Belt and braces: the guest picture and the desk's channels only record while a show is on. If they are still running with no show
        for STRAY_S (a stop that died halfway), end them and say so."""
        if self.s["show"] or not self._recorders_running():
            self._stray_since = None
            return
        now = self.now()
        if self._stray_since is None:
            self._stray_since = now
        elif now - self._stray_since >= self.STRAY_S:
            self._stray_since = None
            self.log("recorders_stopped", why="no show is on")
            self.finish_recordings()

    def finish_recordings(self):
        """At a service stop (systemd, pkill): close what is being recorded so every file gets its final name. 2026-11-29: the service was
        stopped mid-show and the desk's 32 channels stayed `.wav.part`, so the Files sheet said 'No multitrack audio recorded'. One that
        fails must not stop the rest of the shutdown."""
        for stop in (getattr(self.engine, "record_stop", None), getattr(self.multitrack, "stop", None)):
            if stop is not None:
                try:
                    stop()
                except Exception as e:                    # a drive that went away: say so, carry on closing
                    self.log("finish_recordings_failed", error=str(e)[:200])
        self._finish_aux_tap()
        release = getattr(self.engine, "release_usb_taps", None)
        if release is not None:
            release()                                 # (nothing records now; the next Start show holds them again before it starts)

    def audio_map(self) -> dict:
        """The shared channel list (2026-12-02), read fresh each time (the lights may have changed it). A broken file is said once in the
        log and the usual channels are used; this never raises and never writes."""
        if not self.audio_map_path:
            return audio_map_mod.defaults()
        m, problems = audio_map_mod.load(self.audio_map_path)
        said = "; ".join(problems)
        if said != self._audio_map_said:
            self._audio_map_said = said
            if said:
                self.log("audio_map_problems", why=said[:300])
        return m

    # --- editing the shared channel list (group 3 step 4, 2026-12-02) -----------------------------------------------------------------
    # The lights own the sound card, so while they answer every edit goes through their POST /audio_map (kick/snare, the stream pair
    # and a new card apply at once there). When they do not, the file is written here, and a card cannot be picked.
    def _lights_call(self, path: str, body=None, timeout: float = 4.0):
        """(status, reply) from the lights, or None when they do not answer (or are too old to know the path: 404)."""
        url = getattr(self.audio, "url", None)
        if not url:
            return None
        req = urllib.request.Request(url.rsplit("/", 1)[0] + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"} if body is not None else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {"error": "the lights said %d" % e.code}
        except (OSError, ValueError):
            return None

    def audio_map_view(self) -> dict:
        """The Channels screen: {map, problems, note, devices (the lights' cards, or None), lights (True when edits go through them)}."""
        got = self._lights_call("/audio_map")
        if got and got[0] == 200 and got[1].get("available") and isinstance(got[1].get("map"), dict):
            dv = self._lights_call("/audio_devices")
            devices = dv[1] if dv and dv[0] == 200 and dv[1].get("available") else {"listed": False, "cards": []}
            return {"map": got[1]["map"], "problems": got[1].get("problems") or [], "note": got[1].get("note") or "",
                    "devices": devices, "lights": True}
        if not self.audio_map_path:
            return {"map": audio_map_mod.defaults(), "problems": [], "note": "", "devices": None, "lights": False}
        m, problems = audio_map_mod.load(self.audio_map_path)
        return {"map": m, "problems": problems, "note": "", "devices": None, "lights": False}

    def save_audio_map(self, body) -> tuple:
        """(HTTP status, reply) for an edit {map, rev}: through the lights when they answer, else into the file. 409 = changed meanwhile."""
        if not isinstance(body, dict) or not isinstance(body.get("map"), dict):
            return 400, {"problems": ["no list sent"]}
        got = self._lights_call("/audio_map", body)
        if got is not None:
            return got
        if not self.audio_map_path:
            return 400, {"problems": ["this video app has no shared list file"]}
        new = dict(body["map"])
        cur, _ = audio_map_mod.load(self.audio_map_path)
        if (new.get("device") or "") != cur["device"]:
            return 400, {"problems": ["the lights own the sound card: open the lights app to pick another card"]}
        for k in ("device", "in_use", "channels", "cards"):          # the lights' own: an edit here only changes the labels
            new[k] = cur[k]
        rev = body.get("rev")
        try:
            saved = audio_map_mod.save(new, self.audio_map_path, base_rev=rev if isinstance(rev, int) and not isinstance(rev, bool) else None)
        except audio_map_mod.Conflict as c:
            return 409, {"map": c.current, "error": "changed in the other app since you opened it"}
        except ValueError as e:
            return 400, {"problems": str(e).split("; ")}
        except OSError as e:
            return 500, {"error": "could not save: %s" % e}
        self.log("audio_map_saved", rev=saved["rev"], by="video app")
        return 200, {"map": saved}

    def _audio_of(self, m: dict) -> dict:
        """What a set keeps of the shared list: its show mix, its mixer inputs and the channels' names."""
        return {"stream": audio_map_mod.stream_channels(m), "inputs": sorted(m["groups"]["inputs"]), "names": dict(m["names"])}

    def set_audio(self, show: str) -> dict:
        """The channels a set was recorded with ({stream, inputs, names}). A set recorded before the shared list (or never seen) keeps
        what sets were recorded with then: the show mix on 7+8, the inputs on 11-32 and the old channel_names setting. (The shared
        list's own defaults moved to the main mix on 1+2 on 2026-12-06; old sets must not be relabelled by that.)"""
        with self.lock:
            a = ((self.s.get("sets") or {}).get(show) or {}).get("audio")
            names = dict(self.s.get("channel_names") or {})
        if a:
            return dict(a)
        return {"stream": list(setnames.MIX_USB), "inputs": list(range(setnames.FIRST_INPUT_USB, setnames.LAST_INPUT_USB + 1)), "names": names}

    def refresh_desk_names(self) -> bool:
        """Ask the mixer for its channel names (2026-11-25: the set's WAVs say "11 KICK.wav"). The last good names stay when the mixer
        can't be reached. True when the mixer answered."""
        reader = self.desk_names
        got = reader() if reader is not None else None
        if got is None:
            return False
        from .deskname import usb_names
        with self.lock:
            self.s["desk_names"] = {str(k): v for k, v in sorted(usb_names(got).items())}
            if self._show_t0 is not None:                     # the set being (or just) recorded keeps the names it was played with
                st = (self.s.get("sets") or {}).get(setnames.stamp(self._show_t0))
                if st is not None:
                    st["desk"] = dict(self.s["desk_names"])
            self._save()
        return True

    def _desk_names_soon(self):
        """In the background: the mixer can take seconds to answer, and Record and Stop never wait for it."""
        if self.desk_names is None:
            return
        def run():
            try:
                self.refresh_desk_names()
            except Exception as e:                # never takes the show down
                self.log("desk_names_error", why=str(e)[:200])
        th = threading.Thread(target=run, daemon=True, name="desk-names")
        self._desk_threads = [t for t in self._desk_threads if t.is_alive()] + [th]
        th.start()

    def set_keep_recordings(self, on: bool):
        with self.lock:
            self.s["keep_recordings"] = bool(on); self._save()

    # --- the operator PIN -------------------------------------------------------------------
    def _pin_hash(self, pin: str, salt: str) -> str:
        return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 60000).hex()

    def pin_is_set(self) -> bool:
        return bool(self.s.get("pin_hash"))

    def pin_locked(self) -> bool:
        return self.now() < self._pin_locked_until

    def pin_ok(self, pin) -> bool:
        """True for the right PIN. Five wrong ones in a row lock every guess for a minute (even the right one)."""
        with self.lock:
            if not self.pin_is_set() or not isinstance(pin, str) or self.pin_locked():
                return False
            good = hmac.compare_digest(self._pin_hash(pin, self.s["pin_salt"]), self.s["pin_hash"])
            if good:
                self._pin_bad = 0
            else:
                self._pin_bad += 1
                if self._pin_bad >= PIN_FAILS:
                    self._pin_bad = 0; self._pin_locked_until = self.now() + PIN_LOCK_S
                    self.log("pin_locked")
            return good

    def pin_set(self, pin, old=None):
        if not isinstance(pin, str) or not PIN_RE.fullmatch(pin):
            raise ValueError("the PIN is 4 to 8 digits")
        if self.pin_is_set() and not self.pin_ok(old):
            raise PermissionError("pin_wrong")
        with self.lock:
            salt = secrets.token_hex(16)
            self.s["pin_salt"], self.s["pin_hash"] = salt, self._pin_hash(pin, salt); self._save()
            self.log("pin_set")

    def pin_token(self) -> str:
        """What the iPad's cookie holds: derived from the stored hash, so a new PIN forgets every old iPad."""
        return hmac.new(bytes.fromhex(self.s["pin_salt"] or "00"), (self.s["pin_hash"] + "cookie").encode(), "sha256").hexdigest()

    def token_ok(self, tok) -> bool:
        return self.pin_is_set() and isinstance(tok, str) and hmac.compare_digest(tok, self.pin_token())

    # --- the Mac helper (storage step 4): the Pi polls it, so the iPad only has to be told where it is once ----------------------
    def set_mac(self, url: str, key: str = ""):
        """Add (or, with no url, remove) the Mac as a destination. It is only ever the active one if chosen, or if nothing else is there."""
        url = str(url or "").strip().rstrip("/")
        if url and not re.fullmatch(r"https?://[A-Za-z0-9.\-]{1,100}(:\d{1,5})?", url):
            raise ValueError("the Mac address looks like http://192.168.68.5:9300")
        with self.lock:
            old = self.targets.pop("mac", None)
            if old is not None:
                old.stop()
            old_url = self.s.get("mac_url") or ""
            self.s["mac_url"], self.s["mac_key"] = url, str(key or self.s.get("mac_key", ""))[:64] if url else ""
            if url:
                link = MacLink(url, self.s["mac_key"], self.collector, self.now, self.log, ips=self.s.get("mac_ips") if url == old_url else None)
                self.targets["mac"] = link
                if self._serving:
                    self._start_link_thread(link)
            self._save()
            self.pick_target(); self.changed.notify_all()

    def mac_hello(self, key: str, ips: list, port: int = 9300, peer: str = "") -> dict:
        """The Mac app says where it is (2026-12-20: the Pi kept an old name and an old address and never found a Mac that was running, so
        nothing copied and "Test copy speed" said no helper was ready). Its own addresses, and the one this request came from, go first in
        the list the Pi tries. With no Mac set up yet the first call sets it up. A different key never replaces a Mac that still answers."""
        key = str(key or "")[:64]
        port = int(port) if isinstance(port, int) and 0 < port < 65536 else 9300
        with self.lock:
            link = self.targets.get("mac")
            hint = list(ips or [])[:12] + ([peer] if peer else [])
            if link is None or (link.key != key and not link.reachable()):
                probe = MacLink("http://x", key, self.collector, self.now, self.log)
                probe.add_hint(hint)
                if not key or not probe.ips:
                    raise ValueError("the Mac said no usable address")
                first = maclink_mod.order_candidates(probe.ips, probe.nets(), "")[0]
                self.set_mac(f"http://{first}:{port}", key)
                link = self.targets.get("mac")
                link.add_hint(hint)
                return {"set": True, "url": link.base}
            if link.key != key:
                return {"set": False, "why": "another Mac is connected"}
            changed = link.add_hint(hint)
            if changed:
                self.s["mac_ips"] = list(link.ips); self._save()
            if not link.reachable():
                threading.Thread(target=link.step, daemon=True, name="mac-hello").start()
            return {"set": False, "url": link.base, "ready": link.ready()}

    def add_store(self, tid: str, url: str, key: str):
        """A helper that runs on this Pi (the 2TB drive, the SD card): configured at start-up, not saved to settings."""
        link = MacLink(url, key, self.collector, self.now, self.log)
        with self.lock:
            self.targets[tid] = link
            if self._serving:
                self._start_link_thread(link)
            self.pick_target()

    def pick_target(self):
        """The active destination: the saved choice if it is still there, else the first Pi helper, else the Mac, else none."""
        with self.lock:
            want = self.s.get("target", "")
            auto = self.drives.store() if self.drives is not None else ""
            if self.drives is not None and auto in self.targets and (want in DRIVE_STORES or want not in self.targets):
                pick = auto                                    # the Pi's own drives: the drive manager's choice (PI RECORD, guest, SD)
            else:
                pick = want if want in self.targets else next((t for t in self.targets if t != "mac"), "mac" if "mac" in self.targets else "")
            link = self.targets.get(pick)
            if link is not self.mac:
                self.mac = link
                self.collector.reset_active()

    def use_target(self, tid: str):
        with self.lock:
            if tid not in self.targets:
                raise ValueError("unknown destination")
            self.s["target"] = "" if (self.drives is not None and tid in DRIVE_STORES) else tid; self._save()   # a Pi drive = "the Pi chooses"
            self.pick_target()
            self.log("target", id=tid)
            self.changed.notify_all()

    def targets_view(self) -> list:
        out = []
        guest = None
        if self.drives is not None:
            guest = next((d for d in self.drives.drives if d["role"] == "guest_approved" and d.get("mountpoint")), None)
        for tid, link in self.targets.items():
            pub = link.public() if hasattr(link, "public") else {}
            kind = getattr(link, "kind", "") or ""
            name = getattr(link, "label", "") or ("Mac" if tid == "mac" else tid)
            if self.drives is not None and tid == drives_mod.STORE_FOR["guest_approved"]:
                if guest is None:
                    continue                                   # no lent drive in use: its helper is not a choice
                name = drives_mod.name_of(guest)
            out.append({"id": tid, "name": name, "kind": kind,
                        "ready": bool(pub.get("ready")), "reachable": bool(pub.get("reachable", pub.get("ready"))), "free_gb": pub.get("free_gb"),
                        "why": pub.get("why", ""), "wired": bool(pub.get("wired")),
                        "busy": bool(pub.get("busy")), "active": link is self.mac,
                        "warn": "SD card: short tests only" if kind == "pi-sd" else ""})
        return out

    def _start_link_thread(self, link):
        def wake():
            with self.lock:
                if link is self.targets.get("mac") and list(getattr(link, "ips", []) or []) != list(self.s.get("mac_ips") or []):
                    self.s["mac_ips"] = list(link.ips); self._save()      # 2026-12-12: kept, so a restart can still find the Mac when its name is stale
                self.changed.notify_all()
        threading.Thread(target=link.run, args=(wake,), daemon=True, name="store-link").start()

    # --- the Pi's drives (2026-11-21): PI RECORD -> an approved lent drive -> the SD card, always named, never silent -------------------
    def enable_drives(self, manager, run: Optional[Callable] = None, fmt: Optional[Callable] = None,
                      is_mount: Optional[Callable[[str], bool]] = None, sd_allow_root: bool = False):
        self.drives, self.drive_run, self.drive_fmt = manager, run, fmt
        if is_mount is not None:
            self.is_mount = is_mount
        self.drive_sd_allow_root = sd_allow_root

    def approved_drives(self) -> List[str]:
        return [str(u) for u in (self.s.get("drives_approved") or [])]

    def _ignored_drives(self) -> set:
        return {str(u) for u in (self.s.get("drives_ignored") or [])}

    def _drive_cmd(self, args: list) -> dict:
        """tools/pi_drive.sh <args> through the injected runner. Never raises: a failed mount is logged and tried again later."""
        if self.drive_run is None:
            return {"ok": False, "error": "drive tools are not set up on this Pi"}
        try:
            r = self.drive_run(list(args)) or {}
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if not r.get("ok"):
            self.log("drive_cmd", args=list(args), error=str(r.get("error", ""))[:200])
        return r

    def drives_update(self, drives: List[dict]):
        """The scanner's news (every 5 s). Mounts our drives that are plugged in but not mounted, re-chooses where the show records,
        and when that changed moves the recording and the phones' destination there and logs it."""
        if self.drives is None:
            return
        ignored = self._ignored_drives()
        for d in drives:
            if d["role"] in ("pi_record", "guest_approved") and not d.get("mountpoint") and d["uuid"] not in ignored:
                if self.now() - self._mount_tried.get(d["uuid"], -1e9) >= MOUNT_RETRY_S:
                    self._mount_tried[d["uuid"]] = self.now()
                    self._drive_cmd(["mount", d["uuid"]])            # seen mounted at the next scan
        with self._drive_lock:
            with self.lock:
                changed = self.drives.update([d for d in drives if not (d["uuid"] in ignored and d["role"] == "guest_approved")])
            if changed:
                self._apply_drive()
        with self.lock:
            self.changed.notify_all()

    def _apply_drive(self):
        """Point the recorder, guests' uploads and the phones' destination at the drive in use. Outside the app lock (disk calls)."""
        m = self.drives
        root, active = m.root(), m.active
        d = m.drive(active)
        if root and d is not None:
            try:
                if self.is_mount(d["mountpoint"]):
                    os.makedirs(root, exist_ok=True)                # only on the drive itself, never on the card under an empty mount point
            except OSError as e:
                self.log("drive_mkdir", error=str(e)[:200])
        rec = getattr(self.engine, "recorder", None)
        why = ""
        if rec is not None and hasattr(rec, "set_root"):
            why = rec.set_root(root, allow_root=active == "sd" and self.drive_sd_allow_root) or ""
        if self.uploads is not None:
            self.uploads.root = root or None
        rs = getattr(self.engine, "record_start", None)
        if root and rs is not None and self.s["show"] and rec is not None and getattr(rec, "show", "") is None:
            tag = self.show_tag() or setnames.stamp(self.now())
            self._pi_rec_why = rs(tag) or ""                       # the show began with nowhere to record: it records from now
            if not self.s["show"]:                                 # Stop show landed meanwhile: do not leave a recorder running after the show
                rstop = getattr(self.engine, "record_stop", None)
                if rstop is not None:
                    rstop()
            self.log("pi_record_on" if not self._pi_rec_why else "pi_record_off", why=self._pi_rec_why)
            if not self._pi_rec_why and self.s["show"]:
                self._start_multitrack()                           # the desk's channels come back with the picture (resume after a restart)
        self.pick_target()
        self.log("drive", active=active, banner=m.view()["banner"], why=why)

    def drives_view(self) -> Optional[dict]:
        if self.drives is None:
            return None
        v = self.drives.view()
        ig = self._ignored_drives()
        for r in v["drives"]:
            if r["uuid"] in ig:
                r.update(ask=False, ignored=True, reason="Ignored: the Pi leaves it alone")
        return v

    def _drive_known(self, uuid) -> dict:
        if self.drives is None:
            raise ValueError("drive handling is off on this Pi")
        d = self.drives.drive(str(uuid))
        if d is None:
            raise ValueError("that drive is not plugged in")
        return d

    @staticmethod
    def _role_refusal(d: dict) -> str:
        return {"system": "That is a system disk (the Pi's own card): it is never used",
                "mac_format": "That is a Mac drive: the Pi never writes to it",
                "readonly": "That drive is read-only (write-protected)"}.get(d["role"], "")

    def _rescan(self):
        if self.drive_rescan is not None:
            try:
                self.drive_rescan()
            except Exception:
                pass

    def drive_approve(self, uuid) -> dict:
        """Use as is: a lent drive may now be written (after PI RECORD, before the SD card). Kept by UUID across restarts."""
        d = self._drive_known(uuid)
        if self._role_refusal(d):
            raise ValueError(self._role_refusal(d))
        if d["role"] == "pi_record":
            raise ValueError("That is PI RECORD: it is used already")
        uuid = d["uuid"]
        with self.lock:
            self.s["drives_approved"] = [u for u in self.approved_drives() if u != uuid][-49:] + [uuid]
            self.s["drives_ignored"] = [u for u in self._ignored_drives() if u != uuid]
            self._save()
        self.log("drive_approve", uuid=uuid, label=d.get("label", ""))
        self._mount_tried[uuid] = self.now()
        mp = d.get("mountpoint")
        if mp and (d.get("read_only") or mp == drives_mod.PREVIEW_MOUNT):
            self._drive_cmd(["umount", uuid])                  # it was only mounted read-only for a look: mount it for writing
            mp = None
        r = {"ok": True} if mp else self._drive_cmd(["mount", uuid])
        self.drives_update([dict(x, role="guest_approved") if x["uuid"] == uuid else x for x in self.drives.drives if x.get("role") != "sd"])
        self._rescan()
        return r

    def drive_ignore(self, uuid) -> dict:
        """Ignore: never ask again about this drive and never write to it. If it was in use, the show moves on first, then it is unmounted."""
        d = self._drive_known(uuid)
        if d["role"] in ("system", "pi_record", "mac_format"):
            raise ValueError("Only a lent drive can be ignored")
        uuid = d["uuid"]
        was = str(d.get("mountpoint") or "").startswith(drives_mod.MOUNT_ROOT + "/")    # we mounted it (to use, or to look): let go
        with self.lock:
            self.s["drives_approved"] = [u for u in self.approved_drives() if u != uuid]
            self.s["drives_ignored"] = sorted(self._ignored_drives() | {uuid})[-50:]
            self._save()
        self.log("drive_ignore", uuid=uuid)
        self.drives_update([dict(x, role="guest_new") if x["uuid"] == uuid and x["role"] == "guest_approved" else x
                            for x in self.drives.drives if x.get("role") != "sd"])
        if was:
            self._drive_cmd(["umount", uuid])
        self._rescan()
        return {"ok": True}

    def _format_refusal(self, d: dict) -> str:
        if self._role_refusal(d):
            return self._role_refusal(d)
        if d["uuid"] == self.drives.active and (d["role"] == "pi_record" or self.s["show"]):
            return f"{drives_mod.name_of(d)} is in use: it cannot be reformatted while the Pi records to it"
        return ""

    def drive_preview(self, uuid) -> dict:
        """The Reformat step's 'this will be erased': top-level names and how much is used, never what is inside a file. Hands out the
        phrase to type, good for a few minutes and for this drive only."""
        d = self._drive_known(uuid)
        why = self._format_refusal(d)
        if why:
            raise ValueError(why)
        mp = d.get("mountpoint")
        if not mp:
            mp = self._drive_cmd(["mount", d["uuid"], "--ro"]).get("mountpoint")     # read-only, just to look
        items, hidden, used = None, 0, None
        if mp:
            try:
                names = sorted(os.listdir(mp))
                hidden = sum(1 for n in names if n.startswith("."))
                shown = [n for n in names if not n.startswith(".")]
                items = [{"name": n[:120], "dir": os.path.isdir(os.path.join(mp, n))} for n in shown[:200]]
                hidden += max(0, len(shown) - 200)
                du = shutil.disk_usage(mp)
                used = round(du.used / 1e9, 1)
            except OSError:
                items = None
        return {"uuid": d["uuid"], "name": drives_mod.name_of(d), "fstype": d.get("fstype", ""), "size_gb": d.get("size_gb"), "used_gb": used,
                "items": items, "more": hidden, "confirm": self.drives.issue_token(d["uuid"]), "expires_s": drives_mod.TOKEN_S}

    def drive_format(self, uuid, confirm, label, owner_ok) -> dict:
        """Reformat to exFAT. Only with the owner's permission ticked, the phrase from drive_preview typed exactly (within a few
        minutes), a sane new name, and a drive that is not the system disk, a Mac drive, read-only or in use. Never automatic."""
        d = self._drive_known(uuid)
        if owner_ok is not True:
            raise ValueError("Tick \"I have the owner's permission\" first")
        why = self._format_refusal(d)
        if why:
            raise ValueError(why)
        label = str(label or "").strip()
        if not DRIVE_LABEL_RE.fullmatch(label):
            raise ValueError("The new name must be 1 to 11 letters, digits, spaces, - or _")
        if not self.drives.token_ok(d["uuid"], confirm):
            raise ValueError("The phrase does not match: open the erase step again and type it exactly")
        self.drives.spend_token(d["uuid"])
        if self.drive_fmt is None:
            raise ValueError("drive tools are not set up on this Pi")
        self.log("drive_format", uuid=d["uuid"], label=label, device=d.get("device", ""))
        try:
            r = self.drive_fmt(d.get("device", ""), d["uuid"], label) or {}
        except Exception as e:
            r = {"ok": False, "error": str(e)}
        if not r.get("ok"):
            self.log("drive_format_failed", uuid=d["uuid"], error=str(r.get("error", ""))[:200])
            raise ValueError("The reformat did not work: " + str(r.get("error") or "no reason given"))
        new = str(r.get("uuid") or "")
        with self.lock:
            keep = [u for u in self.approved_drives() if u != d["uuid"]]
            self.s["drives_approved"] = (keep + [new])[-50:] if new else keep
            self._save()
        self._rescan()
        return dict(r, ok=True)

    # --- sending a recorded show from the Pi's recording drive to the Mac (always by hand) -----------------------------------------
    def _rec_root(self) -> str:
        rec = getattr(self.engine, "recorder", None)
        return getattr(rec, "root", "") or ""

    def _trash_dir(self) -> str:
        """Where thrown-away files wait their day: beside `guests/` and `phones/` on the recording drive, so no show list or send sees it."""
        root = self._rec_root()
        if not root:
            return ""
        return os.path.join(os.path.dirname(root) if os.path.basename(root) == "guests" else root, ".trash")

    def _disk_numbers(self):
        """(free bytes, total bytes) of the drive the trash lives on, or (None, None)."""
        d = self._trash_dir()
        if not d or not os.path.isdir(d):
            return None, None                                  # no trash folder: nothing to empty (and never create one under an unmounted mount point)
        du = shutil.disk_usage(d)
        return du.free, du.total

    def make_room(self) -> int:
        """2026-11-30 (the owner): when the recording drive is under the phones' free-space line, the trash is emptied early, oldest first
        (an entry under an hour old is kept, so a tap just made can still be undone). Returns the bytes freed; never raises."""
        try:
            return self.trash.make_room(self._disk_numbers, float(self.s.get("min_free_pct", retention.MIN_FREE_PCT)))
        except Exception as e:
            self.log("trash_make_room_failed", error=str(e)[:200])
            return 0

    def trash_put(self, paths: list, reason: str) -> str:
        """Throw files away into the 24 hour trash, labelled with the show being recorded (the recorder's, or the last one)."""
        rec = getattr(self.engine, "recorder", None)
        return self.trash.put(paths, reason, show=str(getattr(rec, "show", "") or self.show_tag() or ""))

    def _shows_on_drive(self) -> list:
        root = self._rec_root()
        try:
            names = [n for n in os.listdir(root) if not n.startswith(".") and n != "guest-uploads" and os.path.isdir(os.path.join(root, n))]
        except OSError:
            return []
        def mtime(n):
            try:
                return os.path.getmtime(os.path.join(root, n))
            except OSError:
                return 0.0
        return sorted(names, key=mtime, reverse=True)

    def send_view(self) -> dict:
        shows = self._shows_on_drive()
        mac = self.targets.get("mac")
        ready = mac is not None and bool(getattr(mac, "ready", lambda: False)())
        v = {"running": False, "show": "", "file": "", "n": 0, "of": 0, "verified": [], "failed": [], "deleted": [], "cancelled": False}
        v.update({k: (list(x) if isinstance(x, list) else x) for k, x in self._send.items()})
        v["can"] = bool(shows) and ready and not self.s["show"] and not v["running"]
        real = [x for x in shows if not x.startswith("Other ")]
        v["last_show"] = real[0] if real else ""
        return v

    def _sent_path(self) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(self.path)), "sent.json")

    def _sent_record(self) -> dict:
        try:
            with open(self._sent_path()) as fh:
                d = json.load(fh)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _phone_place_items(self):
        """The phone files that went straight to a Mac's disk and are not On Computer (the 2TB) yet, and what the helper is asked about each:
        {pid, name, size} plus the show it belongs to and the camera's name, so the helper can find a file the Mac moved onto the 2TB by
        sight (its folder, that name, the exact size) when it has no record of it any more (2026-12-11)."""
        phone = [c for c in self.collector.copied_items() if not c["archive"] and c["kind"] not in ("pi-record", "pi-sd", "pi-guest", "pi-drive")
                 and not str(c["dest"]).startswith(("/mnt/", "/home/"))][:self.PLACES_PER_PASS]      # phone files that went straight to the Mac's disk
        shows = sorted((set(self._shows_on_drive()) | set(self._sent_record())) - set(self.s.get("deleted_sets") or {}),
                       key=lambda n: autosend_mod.show_start(n) or 0)
        items = []
        for c in phone:
            it = {"pid": c["pid"], "name": c["name"], "size": c["size"]}
            t = autosend_mod.name_time(c["name"])
            home = None
            for sh in shows:
                st = autosend_mod.show_start(sh)
                if t is not None and st is not None and st - autosend_mod.EARLY_S <= t <= st + autosend_mod.LONGEST_S:
                    home = sh
            label = (self.s["angles"].get(c["pid"]) or {}).get("name") or ""
            if home and label:
                it.update(show=home, label=label)
            items.append(it)
        return phone, items

    def check_places(self) -> dict:
        """The Files sheet's "Check the 2TB": ask the 2TB helper which files it holds right now instead of at the next 2-minute pass."""
        link = self.targets.get("mac")
        info = getattr(link, "info", None) or {}
        if link is None or not link.ready() or not info.get("archive") or not str(info.get("label") or "").upper().startswith("2TB"):
            return {"ok": False, "error": "the 2TB is not connected right now"}
        n = self.refresh_places()
        with self.changed:
            self.changed.notify_all()
        return {"ok": True, "changed": n}

    def places_preview(self):
        """What the 2TB helper would add a record for if asked now (nothing is written, here or there): the phone files it finds by sight."""
        link = self.targets.get("mac")
        have = getattr(link, "have", None)
        info = getattr(link, "info", None) or {}
        if link is None or have is None or not link.ready() or not info.get("archive") or not str(info.get("label") or "").upper().startswith("2TB"):
            return {"error": "the 2TB helper is not ready"}
        _, items = self._phone_place_items()
        answers = have(items, dry=True) if items else []
        if len(answers) != len(items):
            return {"error": "the 2TB helper did not answer"}
        return [dict(it, would_adopt=a["would_adopt"]) for it, a in zip(items, answers) if isinstance(a, dict) and a.get("would_adopt")]

    PLACES_EVERY_S = 120.0       # how often the Pi asks the 2TB helper which files it now holds (2026-11-30)
    PLACES_PER_PASS = 400

    def refresh_places(self) -> int:
        """2026-11-30 (the owner): the Mac may move files from its own disk onto the 2TB long after the Pi sent them, and nobody told the Pi.
        Ask the 2TB's helper, per file the Pi has marked "only on the Mac's disk", whether it holds that file now; if it says so (on its
        drive, at the filed size) the record becomes On Computer with the check, and the file is not sent again. The helper's word only:
        an unplugged 2TB, another drive or a different size changes nothing. Returns how many records changed."""
        link = self.targets.get("mac")
        have = getattr(link, "have", None)
        info = getattr(link, "info", None) or {}
        if link is None or have is None or not link.ready() or not info.get("archive") or not str(info.get("label") or "").upper().startswith("2TB"):
            return 0
        root = self._rec_root()
        items, where = [], []
        for show, files in self._sent_record().items():
            names = {}
            try:
                with open(os.path.join(root, show, sender_mod.MANIFEST)) as fh:
                    names = {rel: n for n, rel in (json.load(fh).get("files") or {}).items()}
            except (OSError, ValueError, AttributeError, TypeError):
                pass
            for rel, v in files.items():
                if not isinstance(v, list) or len(v) < 3 or (v[2] and (len(v) < 4 or not v[3] or str(v[3]).upper().startswith("2TB"))):
                    continue                                   # already On Computer (the 2TB), or not a record we understand
                items.append({"pid": show, "name": names.get(rel) or sender_mod.sent_name(rel), "size": v[0]}); where.append((show, rel))
                if len(items) >= self.PLACES_PER_PASS:
                    break
            if len(items) >= self.PLACES_PER_PASS:
                break
        phone, p_items = self._phone_place_items()
        p_answers = have(p_items) if p_items else []
        changed = 0
        if len(p_answers) == len(p_items):
            for c, a in zip(phone, p_answers):
                if isinstance(a, dict) and a.get("have") and self.collector.promote(c["pid"], c["name"], c["size"]):
                    changed += 1
        if not items:
            if changed:
                self.log("places_updated", files=changed)
            return changed
        answers = have(items)
        if len(answers) != len(items):
            return changed
        got = [(w, a) for w, a in zip(where, answers) if isinstance(a, dict) and a.get("have")]
        if not got:
            if changed:
                self.log("places_updated", files=changed)
            return changed
        with self.lock:
            rec = self._sent_record()                          # fresh: a send may have written meanwhile
            for (show, rel), a in got:
                v = (rec.get(show) or {}).get(rel)
                if isinstance(v, list) and len(v) >= 3:
                    rec[show][rel] = [v[0], v[1], True, str(a.get("label") or "2TB")[:40]]
                    changed += 1
            if changed:
                write_atomic(self._sent_path(), json.dumps(rec))
        if changed:
            self.log("places_updated", files=changed)
        return changed

    def _phone_extras(self) -> tuple:
        """({show: {"Phones/<phone>/<name>": path}}, {"Other <day>": {...}}) for the phones' 4K on the recording drive."""
        root = self._rec_root()
        if not root:
            return {}, {}
        return autosend_mod.assign(self._shows_on_drive(), autosend_mod.phone_files(os.path.join(os.path.dirname(root), "phones")))

    # --- one glance: the activity bar and the show cards (2026-11-24, like movie_maker's) -------------------------------------
    PHONE_BPS = 3e6             # until measured: a phone over the Wi-Fi (the 7a on 2.4 GHz did 1.4 MB/s, the 8a 6)
    MAC_BPS = 12e6              # until measured: the Pi to the Mac over the wired network

    def _phone_rate(self) -> float:
        for pid in list(self.collector._active):
            b = self.collector.speed(pid)
            if b:
                self._phone_bps = 0.7 * getattr(self, "_phone_bps", b) + 0.3 * b
        return getattr(self, "_phone_bps", self.PHONE_BPS)

    def _piece_sent(self, path: str, got: int):
        """Called by the sender before each piece: measures the Pi -> Mac speed for the time left."""
        now = time.monotonic()
        last = getattr(self, "_piece_last", None)
        self._piece_last = (now, path, got)
        if last and last[1] == path and now > last[0] and got > last[2]:
            b = (got - last[2]) / (now - last[0])
            self._mac_bps = 0.7 * getattr(self, "_mac_bps", b) + 0.3 * b
        with self.lock:
            self._send["bytes_done"] = got

    def _phone_dest_name(self) -> str:
        """Where the phones send right now, in words: Computer (the 2TB, or the Mac's own disk when the 2TB is away), PI RECORD, ..."""
        m = self.mac
        if m is None:
            return "nowhere yet"
        info = getattr(m, "info", None) or {}
        if m is self.targets.get("mac"):
            return "Computer"                          # 2026-11-30 (the owner): the 2TB and the Mac are one place to him
        return str(getattr(m, "label", "") or info.get("label") or "the Pi's drive")

    def _update_ledger(self, aid: str):
        """Write down the files this phone holds that are not On Computer yet. The registry forgets them at a restart; the list of shows with a
        file still out there (the owner's reminder) must not, and a phone that stays away must keep its show on it. Saved only when it changes."""
        mine = {}
        for f in self.registry.files_of(aid):
            if f.get("pending") or self.collector.is_verified(aid, f) or self._tombstoned(f):
                continue
            mine[str(f["id"])] = {"name": f["name"], "size": int(f["size"]), "t": autosend_mod.name_time(f["name"]) or f.get("t") or 0}
        led = self.s.setdefault("ledger", {})
        if mine:
            if (led.get(aid) or {}).get("files") != mine:
                led[aid] = {"files": mine, "seen": self.now()}; self._save()
        elif aid in led:
            del led[aid]; self._save()

    def _phone_items(self) -> List[dict]:
        out = []
        to = self._phone_dest_name()
        for pid in self.registry.ids():
            last = self.registry.last_of(pid) or {}
            ups = {u.get("id"): u for u in last.get("uploads") or []}
            name = (self.s["angles"].get(pid) or {}).get("name") or pid
            for f in self.registry.files_of(pid):
                if f.get("pending") or self.collector.is_verified(pid, f) or self._tombstoned(f):
                    continue
                st = self.collector.file_state(pid, f)
                sent = int((ups.get(f["id"]) or {}).get("sent") or 0) if st == "copying" else 0
                out.append({"from": "phone", "pid": pid, "to": to, "source": name, "name": f["name"], "size": int(f["size"]),
                            "left": max(0, int(f["size"]) - sent), "t": autosend_mod.name_time(f["name"]) or f.get("t") or 0,
                            "state": st, "away": self.registry.age(pid) is None or self.registry.age(pid) > OFFLINE_S})
        known = set(self.registry.ids())
        for pid, ent in list((self.s.get("ledger") or {}).items()):      # phones that have not checked in since the Pi started
            if pid in known:
                continue
            name = (self.s["angles"].get(pid) or {}).get("name") or pid
            for f in (ent.get("files") or {}).values():
                if self._tombstoned(f):
                    continue
                out.append({"from": "phone", "pid": pid, "to": to, "source": name, "name": f["name"], "size": int(f["size"]), "left": int(f["size"]),
                            "t": f.get("t") or 0, "state": "todo", "away": True})
        return sorted(out, key=lambda x: (x["state"] != "copying", x["t"]))

    def _pi_items(self) -> List[dict]:
        link = self.targets.get("mac")
        root = self._rec_root()
        if link is None or not root:
            return []
        archive = bool((getattr(link, "info", None) or {}).get("archive"))
        got, other = self._phone_extras()
        got.update(other)
        rec = self._sent_record()
        out = []
        for show in sorted(set(self._shows_on_drive()) | set(other), key=lambda n: (autosend_mod.show_start(n) or 0, n)):
            for rel, size in autosend_mod.pending_files(os.path.join(root, show), got.get(show, {}), rec.get(show, {}), archive):
                out.append({"from": "pi", "to": "Computer", "show": show, "rel": rel,
                            "source": autosend_mod.show_title(show), "name": os.path.basename(rel), "size": size, "left": size})
        return out

    def activity_view(self) -> dict:
        """The one line on top of the iPad: what is moving, how much is left, about how long, and what is next. Never looks at the drive
        here (state() holds the lock and is polled every second; 2026-11-24 review): refresh_activity() builds it in the background, and
        during a show it is just the Recording line."""
        if self.s["show"]:
            return {"state": "recording", "line": "Recording · copying waits until Stop show", "files_left": 0, "left_gb": 0,
                    "eta_s": 0, "next": [], "paused": bool(self.collector.paused)}
        c = getattr(self, "_activity_cache", None)
        if c is None:
            return {"state": "idle", "line": "", "files_left": 0, "left_gb": 0, "eta_s": 0, "next": [], "paused": bool(self.collector.paused)}
        return dict(c, paused=bool(self.collector.paused))

    @staticmethod
    def _safe(fn):
        try:
            return fn()
        except Exception as e:                        # extras on /state must never break the iPads
            print("state extra error:", getattr(fn, "__name__", fn), e, flush=True)
            return None

    def refresh_activity(self):
        """Build the activity line from the drive and the phones (outside the app lock). Called every few seconds by run_forever."""
        if self.s["show"]:
            return
        try:
            self._drive_shows = list(self._shows_on_drive())
            self._activity_cache = self._activity_view()
        except Exception as e:                        # a drive hiccup must never break the bar
            print("activity error:", e, flush=True)

    def _activity_view(self) -> dict:
        link = self.targets.get("mac")
        ready = link is not None and bool(link.ready())
        archive = ready and bool((getattr(link, "info", None) or {}).get("archive"))
        ph_all, pi_all = self._phone_items(), self._pi_items()
        ph = [x for x in ph_all if x["state"] in ("copying", "queued") or self.collector._allowed(x["pid"], {"name": x["name"], "t": x["t"]})]
        pi = [x for x in pi_all if self._show_level(x["show"]) > 0]
        held = ({self._set_of_time(x["t"]) for x in ph_all if x not in ph} | {x["show"] for x in pi_all if x not in pi})
        sd = self._send
        if sd.get("running") and sd.get("file"):
            for x in pi:
                if x.get("show") == sd.get("show") and sender_mod.sent_name(x["rel"]) == sd.get("file"):
                    x["left"] = max(0, x["size"] - int(sd.get("bytes_done") or 0))
        ph_left = sum(x["left"] for x in ph)
        pi_left = sum(x["left"] for x in pi)
        phone_t = ph_left / self._phone_rate() if ph_left else 0
        mac_t = (ph_left + pi_left) / getattr(self, "_mac_bps", self.MAC_BPS) if ready else 0
        eta = max(phone_t, mac_t)
        n = len(ph) + len(pi)
        # --- the copy watchdog (2026-12-12): what really lands, not what was hoped ---------------------------------------------
        info = (getattr(link, "info", None) or {}) if link is not None else {}
        retry_in = self._retry_in_s()
        idle_ok = info.get("rx_idle_s")                                  # a file announced at the Mac that has had no byte for 10 min is a phone that left, not a copy under way
        announced = bool(info.get("active")) and (not isinstance(idle_ok, (int, float)) or idle_ok < self.ANNOUNCED_IDLE_S)
        trying = bool(sd.get("running")) or announced or any(x["state"] == "copying" for x in ph)
        wanted = bool(n) and not self.collector.paused and not self.s["show"] and (trying or retry_in is not None)
        if wanted and not self._watch_wanted:
            self._meter.reset()                                  # a copy begins: the quiet time counts from now
        self._watch_wanted = wanted
        if link is not None and getattr(link, "reachable", lambda: ready)():
            self._meter.feed(info.get("rx_bytes"))
        stalled = self._meter.stalled(wanted)
        rate = self._meter.rate()
        why_code, why = "", ""
        if stalled:
            why_code, why = self._why_stalled(link, info, sd, retry_in, rate)
        if trying or stalled:
            eta = cw_mod.eta_s(ph_left + pi_left, rate, stalled) or 0        # measured recent speed only: never a time for a copy that is not moving
        gb = round((ph_left + pi_left) / 1e9, 1)
        tot = ph_left + pi_left
        amount = f"{gb} GB" if tot >= 1e8 else f"{max(1, round(tot / 1e6))} MB"
        nf = f"{n} file" + ("" if n == 1 else "s")
        mins = max(1, round(eta / 60)) if eta else 0
        if self.s["show"]:
            state, line = "recording", "Recording · copying waits until Stop show" + (f" ({nf}, {amount})" if n else "")
        elif self.collector.paused:
            state, line = "paused", f"Copying paused · {nf}, {amount} waiting" if n else "Copying paused"
        elif not n and held:
            state, line = "held", f"{len(held)} set{'' if len(held) == 1 else 's'} waiting · tap Start syncing"
        elif not n:
            state = "done"
            line = "Everything is on Computer ✓" if archive else ("Everything is copied ✓" if ready else "All copied to PI RECORD ✓")
        elif not ph and not ready:
            state, line = "waiting", f"On PI RECORD · {nf}, {amount} go to Computer once it is connected"
        else:
            moving = any(x["state"] == "copying" for x in ph) or bool(sd.get("running"))
            state = "copying" if moving else "waiting"
            line = (f"Copying · {nf} · {amount} left" + (f" · about {mins} min" if mins else "")) if moving else f"Waiting to copy · {nf}, {amount}"
            if stalled:
                state, line = "stalled", f"Copy stalled · {nf}, {amount} waiting"
            if not moving and ph:
                held_on_air = sorted({x["source"] for x in ph if x["pid"] in {y["pid"] for y in ph} and self._on_air_held(x["pid"])})
                if len(held_on_air) == len({x["pid"] for x in ph}):        # every phone with files waiting is held back by being on air
                    line = f"Waiting for {', '.join(held_on_air)}: it is on air · put another camera or the Logo on air, then it copies"
                    if len(held_on_air) > 1:
                        line = f"Waiting for {', '.join(held_on_air)}: they are on air · put another camera or the Logo on air, then they copy"
        return {"state": state, "line": line, "hint": why if stalled and why else self._wifi_hint(n, ready, link, rate=rate, trying=trying), "files_left": n, "left_gb": gb,
                "speedtest": self._speedtest_view(ph_left + pi_left), "testing": bool(self._speedtest_running),
                "stalled": bool(stalled), "why": why, "why_code": why_code, "retry_in_s": round(retry_in) if retry_in is not None else None,
                "can_retry": bool(stalled or retry_in is not None), "rate_bps": round(rate) if rate else 0,
                "eta_s": round(eta) if eta else 0,
                "next": [{k: x[k] for k in ("from", "to", "source", "name") if k in x} | {"size_gb": round(x["size"] / 1e9, 2),
                          "note": "phone not connected" if x.get("away") else ""} for x in (ph + pi)[:10]],
                "paused": bool(self.collector.paused)}

    @staticmethod
    def _why_no_mac(link) -> str:
        if link is None:
            return "No Mac is set up yet: open Video Streamer on the Mac while it is on this network."
        return getattr(link, "why", lambda: "")() or "The Mac is not ready."

    def copy_speed_test(self, mb: int = 32) -> dict:
        """The "Test copy speed" button (2026-12-12): send a throwaway body to the Mac and measure Mbit/s, round trip and loss, and say whether the
        Pi reached it over a cable or Wi-Fi. Never during a show or a copy (it would only compete with them)."""
        with self.lock:
            if self.s["show"]:
                raise ValueError("a show is on: test the copy speed after Stop show")
            if self._send.get("running") or self._speedtest_running:
                raise ValueError("a copy or a test is running: try again when it is done")
            link = self.targets.get("mac")
            if link is None or not link.ready():
                raise ValueError(self._why_no_mac(link))
            self._speedtest_running = True
            self.changed.notify_all()
        def run():
            try:
                r = sender_mod.speed_test(lambda: link.base, link.key, mb=mb)
            except Exception as e:                               # a test must never break the app
                r = {"ok": False, "mbit_s": 0.0, "error": str(e)[:120]}
            r["at"] = self.now(); r["via"] = self._via(link)
            with self.lock:
                self._speedtest, self._speedtest_running = r, False
                self.changed.notify_all()
            self.log("copy_speed_test", **{k: v for k, v in r.items() if k != "at"})
        threading.Thread(target=run, daemon=True, name="speed-test").start()
        return {"started": True}

    def _via(self, link) -> str:
        """"cable" when the Mac is reached at an address on one of this computer's wired networks, else "wifi"."""
        m = re.match(r"https?://([^/:]+)", str(getattr(link, "base", "")))
        try:
            a = ipaddress.ip_address(m.group(1)) if m else None
        except ValueError:
            a = None
        nets = (getattr(link, "nets", None) or maclink_mod.local_nets)()
        return "cable" if a is not None and any(i.startswith(maclink_mod.WIRED) and a in n.network for i, n in nets) else "wifi"

    def _speedtest_view(self, left_bytes: int) -> Optional[dict]:
        r = self._speedtest
        if not r or not r.get("ok") or self.now() - r.get("at", 0) > 1800:
            return None
        bps = r["mbit_s"] * 1e6 / 8 * 0.8                         # a real copy gets about 80% of what a bare test does
        how = "Cable" if r.get("via") == "cable" else "Wi-Fi"
        line = f"{how} · {r['mbit_s']:g} Mbit/s"
        if r.get("rtt_ms") is not None:
            line += f" · {r['rtt_ms']} ms" + (f" · {r['loss_pct']}% lost" if r.get("loss_pct") else "")
        if left_bytes > 1e7 and bps > 0:
            mins = max(1, round(left_bytes / bps / 60))
            line += f" · what is left ({round(left_bytes / 1e9, 1)} GB) takes about {mins} min"
        return {"mbit_s": r["mbit_s"], "rtt_ms": r.get("rtt_ms"), "loss_pct": r.get("loss_pct", 0), "via": r.get("via"), "line": line}

    def _retry_in_s(self) -> Optional[float]:
        """Seconds until the soonest file that failed is tried again (its back-off), or None when none is waiting."""
        now = time.monotonic()
        waits = [until - now for (_n, until) in (getattr(self, "_send_backoff", None) or {}).values() if until > now]
        return min(waits) if waits else None

    def retry_copy_now(self) -> int:
        """The Retry now button: every file waiting out a back-off is tried at the next look. Returns how many were waiting."""
        with self.lock:
            bo = getattr(self, "_send_backoff", None) or {}
            n = len(bo); bo.clear()
            self.changed.notify_all()
        if n:
            self.log("retry_now", files=n)
        return n

    def _resolve(self, host: str) -> str:
        """What the Pi's lookup says the name is right now ("" when it cannot say). Cached 15 s: a lookup can take seconds."""
        c = getattr(self, "_resolved", None) or {}
        hit = c.get(host)
        if hit and time.monotonic() - hit[0] < 15.0:
            return hit[1]
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = ""
        self._resolved = dict(c, **{host: (time.monotonic(), ip)})
        return ip

    def _why_stalled(self, link, info: dict, sd: dict, retry_in: Optional[float], rate: Optional[float]):
        host = (getattr(link, "name", "") or "") if link is not None else ""
        if not host and link is not None:
            m = re.match(r"https?://([^/:]+)", str(getattr(link, "base", "")))
            host = m.group(1) if m else ""
        reachable = link is not None and bool(getattr(link, "reachable", lambda: True)())
        resolves = "" if (reachable or not host or re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host)) else self._resolve(host)
        failed = (sd.get("failed") or [["", ""]])[-1]
        code, text = self._diagnose_stalled(link, info, sd, retry_in, rate, host, reachable, resolves, failed)
        idle = info.get("rx_idle_s")
        if code == "no_data" and info.get("active") and isinstance(idle, (int, float)) and idle >= cw_mod.STALL_S:
            # the Mac's own side of it: files are announced and it has been waiting this long for the bytes
            code, text = "waiting_for_sender", f"The Mac is waiting for {info['active'][0].get('name', 'a file')}: nothing has arrived for {int(idle)} s."
        return code, text

    def _diagnose_stalled(self, link, info, sd, retry_in, rate, host, reachable, resolves, failed):
        return cw_mod.diagnose(
            reachable=reachable, ready=bool(link is not None and link.ready()) if reachable else False, free_gb=info.get("free_gb"),
            floor_gb=info.get("floor_gb"), host=host or "the Mac", resolves_to=resolves, known_ips=list(getattr(link, "ips", []) or []),
            retry_in_s=retry_in, failed_why=str(failed[1] if len(failed) > 1 else ""), rtt_s=getattr(link, "rtt_s", None),
            busy_other=bool(info.get("busy")) and not sd.get("running"), rate=rate)

    SLOW_BPS = 8e6              # a copy below this for SLOW_FOR_S is "slow" (the wired path did 12 MB/s; a 2.4 GHz link far less)
    SLOW_FOR_S = 180.0

    CRAWL_BPS = 2.5e6           # 20 Mbit/s: below this, measured over the recent 30 s, a copy to the Mac is "slow" on any Wi-Fi (2026-12-12)
    CRAWL_FOR_S = 30.0
    IDLE_BPS = 5e4              # below this nothing is really moving (a few tiny files between big ones): not "slow"
    CRAWL_RTT_S = 0.4           # a status answer that takes this long is a Wi-Fi in trouble, whatever the speed
    WIRED_BPS = 12e6            # what the wired path did (the Pi to the Mac over a cable): the "about N times faster" is measured against it

    def _wifi_hint(self, n_left: int, ready: bool, link, rate: Optional[float] = None, trying: bool = False) -> str:
        """Why copies to the Mac are slow, in a sentence, and what to do. Two ways to trigger: (1) the old one, a long stretch under 8 MB/s on
        a 2.4 GHz network (switch to 5 GHz); (2) 2026-12-12, ANY network: the recent measured speed under 20 Mbit/s, or answers slower than
        0.4 s, for 30 s while a copy runs. Only a sentence: nothing is ever switched for you."""
        bps = getattr(self, "_mac_bps", None)
        w = ((getattr(link, "info", None) or {}).get("wifi")) or {}
        now = self.now()
        old = bool(n_left and ready and bps and bps < self.SLOW_BPS)
        if not old:
            self._slow_since = None
        elif getattr(self, "_slow_since", None) is None:
            self._slow_since = now
        if old and now - self._slow_since >= self.SLOW_FOR_S and w.get("band") == "2.4 GHz":
            return f"Copies to the Mac are slow: it is on {w.get('name') or 'a'} 2.4 GHz Wi-Fi. Switching it to a 5 GHz network is faster."
        rtt = getattr(link, "rtt_s", None)
        crawl = bool(n_left and ready and trying and ((rate is not None and rate < self.CRAWL_BPS) or (rtt is not None and rtt > self.CRAWL_RTT_S)))
        on_cable = callable(getattr(link, "_on_wired", None)) and bool(link._on_wired())
        if on_cable or (rate is not None and rate < self.IDLE_BPS and not (rtt is not None and rtt > self.CRAWL_RTT_S)):
            crawl = False                       # 2026-12-20: over a cable it is not the Wi-Fi's fault, and a rate of ~0 is "nothing is moving", not "slow"
        if not crawl:
            self._crawl_since = None
            return ""
        if getattr(self, "_crawl_since", None) is None:
            self._crawl_since = now
        if now - self._crawl_since < self.CRAWL_FOR_S:
            return ""
        name = w.get("name") or "this Wi-Fi"
        times = max(2, min(20, round(self.WIRED_BPS / max(rate or 0.0, 5e4)))) if rate is not None else 5
        fast = str(self.s.get("fast_network") or "").strip()
        how = (f"Join {fast} on this Mac, or plug the Mac into the router with a cable" if fast and fast != w.get("name")
               else "Plug the Mac into the router with a cable (or join a faster Wi-Fi)")
        speed = f" ({rate * 8 / 1e6:.1f} Mbit/s)" if rate is not None else ""
        return f"Copying is slow on {name}{speed}. {how}, to copy about {times} times faster."

    VIDEO_EXT = (".ts", ".mp4", ".mov", ".m4v", ".mkv")
    LEN_CACHE_MAX = 500
    GROWING_S = 60.0                                 # a file touched this recently may still be growing: not measured now (it would be every look)
    PROBES_PER_LOOK = 4                              # new files measured per refresh of the Files sheet: the rest next time
    LENGTH_DIFFERS_S = 10.0                          # a phone / USB camera / audio this much shorter than the longest is flagged

    def _probe_ffprobe(self, path: str) -> Optional[float]:
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                               capture_output=True, timeout=10)
            return float(r.stdout.decode().strip()) if r.returncode == 0 and r.stdout.strip() else None
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    def _length_of(self, path: str) -> Optional[float]:
        """Seconds of a video file on the Pi: measured once (ffprobe), remembered by path+size+time, a few new ones per look."""
        if self.probe_len is not None:
            return self.probe_len(path)
        try:
            st = os.stat(path)
        except OSError:
            return None
        key = (path, st.st_size, int(st.st_mtime))
        if key in self._len_cache:
            return self._len_cache[key]
        if self._probes_left <= 0 or time.time() - st.st_mtime < self.GROWING_S:
            return None
        self._probes_left -= 1
        if len(self._len_cache) >= self.LEN_CACHE_MAX:
            for k in list(self._len_cache)[: len(self._len_cache) - self.LEN_CACHE_MAX // 2]:       # down to half the cap, oldest out: it never grows without limit
                del self._len_cache[k]
        self._len_cache[key] = self._probe_ffprobe(path)
        return self._len_cache[key]

    def _streaming_set(self, show: str) -> bool:
        """Is this the set recording right now?"""
        return bool(self.s["show"]) and self._show_t0 is not None and setnames.stamp(self._show_t0) == show

    def shows_view(self, limit: int = 8) -> List[dict]:
        """The Files menu: one card per show, newest first: its video (each camera, each phone) and its mixer audio, and where each copy is
        (phone, PI RECORD, the 2TB or a Mac's own disk), from the recording drive, the phones' reports and the record of what was sent."""
        root = self._rec_root()
        self._probes_left = self.PROBES_PER_LOOK
        rec = self._sent_record()
        got, other = self._phone_extras() if root else ({}, {})
        got.update(other)
        on_phone: Dict[str, list] = {}
        for x in self._phone_items():
            shows = sorted((set(self._shows_on_drive()) | set(rec)) - set(self.s.get("deleted_sets") or {}), key=lambda n: autosend_mod.show_start(n) or 0)
            home = None
            for sh in shows:
                st = autosend_mod.show_start(sh)
                if st is not None and st - autosend_mod.EARLY_S <= x["t"] <= st + autosend_mod.LONGEST_S:
                    home = sh
            if not home and shows and x["t"]:
                # 2026-12-02 (the owner): a file that matches no set (a guest's upload, no VS_ time) goes in the show running now, else the last one.
                home = self.show_tag() if self.s["show"] and self.show_tag() in shows else shows[-1]
                x = dict(x, placed=True)
            if home:
                on_phone.setdefault(home, []).append(x)
        direct: Dict[str, list] = {}
        all_shows = sorted(set(self._shows_on_drive() if root else []) | set(rec), key=lambda n: autosend_mod.show_start(n) or 0)
        for c in self.collector.copied_items():
            if c["kind"] in ("pi-record", "pi-sd", "pi-guest", "pi-drive") or str(c["dest"]).startswith(("/mnt/", "/home/")):
                continue                                   # on the Pi's own drive: the folder listing covers it
            t = autosend_mod.name_time(c["name"])
            home = None
            for sh in all_shows:
                st = autosend_mod.show_start(sh)
                if t is not None and st is not None and st - autosend_mod.EARLY_S <= t <= st + autosend_mod.LONGEST_S:
                    home = sh
            if home:
                direct.setdefault(home, []).append({"dev": c["pid"], "source": (self.s["angles"].get(c["pid"]) or {}).get("name") or c["pid"], "name": c["name"],
                                                    "size_gb": round(c["size"] / 1e9, 2), "phone": False, "pi": False,
                                                    "mac": "2tb" if c["archive"] else "mac"})
        names = (set(self._shows_on_drive() if root else []) | set(rec) | set(on_phone)) - set(self.s.get("deleted_sets") or {})
        with self.lock:
            set_info = {k: dict(v) for k, v in (self.s.get("sets") or {}).items()}
        for n in names:
            if not n.startswith("Other ") and n not in set_info and autosend_mod.show_start(n):
                set_info[n] = {"start": autosend_mod.show_start(n), "band": "", "where": ""}
        set_names = showfile_mod.set_names({k: v for k, v in set_info.items() if v.get("start")}, self._shows_folder_of)
        cards = []
        with self.lock:
            archived = set(self.s.get("archive") or {})
        for n_seen, show in enumerate(sorted(names, key=lambda n: (autosend_mod.show_start(n) or 0, n), reverse=True)):
            if n_seen >= limit and show in archived:
                continue                       # old and fully on the computer: the archive line covers it (a not-done set always stays listed)
            folder = os.path.join(root, show) if root else ""
            r = rec.get(show, {})
            def place(rel):
                v = r.get(rel)
                if v is None:
                    return None
                on_2tb = len(v) > 2 and v[2] and (len(v) < 4 or not v[3] or str(v[3]).upper().startswith("2TB"))
                return "2tb" if on_2tb else "mac"
            rels = {rel: os.path.join(folder, rel) for rel in (sender_mod.files_of(folder) if folder and os.path.isdir(folder) else [])}
            rels.update(got.get(show, {}))
            for rel in r:
                rels.setdefault(rel, None)
            video, wavs, gaps, a_size, a_done, wav_secs = [], [], 0, 0, 0, 0.0
            ch_secs: Dict[str, float] = {}
            live_show = bool(self.s["show"]) and show == self.show_tag()      # the growing files of the show being recorded are never probed
            for rel, path in sorted(rels.items()):
                if rel in autosend_mod.NOT_WORK:
                    continue
                here = bool(path) and os.path.exists(path)
                size = os.path.getsize(path) if here else int((r.get(rel) or [0])[0])
                if " Audio/" in rel:
                    if rel.endswith(".wav"):
                        wavs.append(place(rel) if not here or rel in r else None); a_size += size; a_done += size if wavs[-1] else 0
                        mch = re.search(r"Ch(\d+)", os.path.basename(rel))
                        ch_secs[mch.group(1) if mch else rel] = ch_secs.get(mch.group(1) if mch else rel, 0.0) + max(0.0, (size - 44) / 144000.0)     # parts of one channel add up
                        wav_secs = max(ch_secs.values())                                  # 48 kHz 24-bit mono: 144,000 bytes a second
                    elif rel.endswith("gaps.log") and here:
                        try:
                            with open(path) as fh:
                                gaps = sum(1 for _ in fh)
                        except OSError:
                            pass
                    continue
                if rel.lower().endswith(self.VIDEO_EXT):
                    src_raw = rel.split("/")[1] if rel.startswith("Phones/") else os.path.splitext(os.path.basename(rel))[0]
                    src = src_raw
                    src = (self.s["angles"].get(src) or {}).get("name") or ("USB camera" if src.startswith("usb") else src)
                    video.append({"dev": src_raw, "source": src, "name": os.path.basename(rel), "size_gb": round(size / 1e9, 2), "phone": False,
                                  "pi": here, "mac": place(rel) if (not here or rel in r) else None,
                                  "dur_s": self._length_of(path) if here and not live_show and n_seen < limit else None})
            for x in (((getattr(self.targets.get("mac"), "info", None) or {}).get("filer") or {}).get("mac_camera") or {}).get(show, []):
                video.append({"dev": "mac-camera", "source": "Mac camera", "name": str(x.get("name")), "size_gb": round(int(x.get("size") or 0) / 1e9, 2),
                              "phone": False, "pi": False, "mac": "2tb"})       # this Mac's own camera: the helper that files it says it is in the show (2026-12-11)
            for x in direct.get(show, []):                 # went straight from the phone to a Mac (not through the Pi's drive)
                if not any(v["name"] == x["name"] and v.get("dev") == x.get("dev") for v in video):      # same device AND name: two phones can name a file alike (2026-12-11)
                    video.append(x)
            for x in on_phone.get(show, []):
                if not any(v["name"] == x["name"] and v.get("dev") == x["pid"] for v in video):
                    video.append({"dev": x["pid"], "source": x["source"], "name": x["name"], "size_gb": round(x["size"] / 1e9, 2), "phone": True,
                                  "pi": False, "mac": None, "state": x["state"],
                                  "pct": round(100 * (x["size"] - x["left"]) / x["size"]) if x["size"] else 0,
                                  **({"placed": True} if x.get("placed") else {})})
            audio = None
            sd = self._send
            moving = bool(sd.get("running") and sd.get("show") == show)
            if wavs:
                inflight = int(sd.get("bytes_done") or 0) if moving and str(sd.get("file") or "").lower().endswith(".wav") else 0
                audio = {"channels": len(wavs), "size_gb": round(a_size / 1e9, 2), "gaps": gaps, "length_s": round(wav_secs, 2),
                         "pct": min(100, round(100 * (a_done + inflight) / a_size)) if a_size else 0,
                         "mac": "2tb" if all(w == "2tb" for w in wavs) else (None if any(w is None for w in wavs) else "mac")}
            places = [v["mac"] for v in video] + ([audio["mac"]] if audio else [])
            status = ("safe" if places and all(p == "2tb" for p in places) else "on_mac" if places and all(places) else
                      "on_phones" if any(v["phone"] for v in video) else "on_pi")
            st = set_info.get(show) or {}
            band, where = st.get("band") or "", st.get("where") or ""
            folder_name = (set_names.get(show) or ("", ""))[1]
            t0 = st.get("start") or autosend_mod.show_start(show)
            title = (f"{band} at {where}" if band and where else band or where or
                     ("Phone videos from no set" if show.startswith("Other ") else setnames.UNNAMED_SET))
            level = self._show_level(show)
            copying = moving or any(v.get("state") == "copying" for v in video)
            state = ("done" if status == "safe" else "copying" if copying else "mac" if status == "on_mac" else      # 2026-12-11: all on a computer = nothing to copy, queued or not
                     "waiting" if level else "held")
            known = [v["dur_s"] for v in video if v.get("dur_s")]
            if wav_secs:
                known.append(wav_secs)
            set_len = (st["stop"] - st["start"]) if st.get("start") and st.get("stop") and st["stop"] > st["start"] else None
            longest = max(known + ([set_len] if set_len else []), default=None)
            steady = [v["dur_s"] for v in video if v.get("dur_s") and not str(v["name"]).startswith("guest-")] + ([wav_secs] if wav_secs else [])
            differs = bool(longest) and any(x < longest - self.LENGTH_DIFFERS_S for x in steady)      # a guest's visit is shorter by nature: not counted
            have = {str(v.get("source") or "").strip().lower() for v in video}
            missing = ([n for n in (st.get("expect") or []) if str(n).strip().lower() not in have]
                       if st.get("stop") and not self._streaming_set(show) else [])        # only a finished set: while it records, files are still coming
            cards.append({"id": show, "length_s": round(longest, 1) if longest else None, "lengths_differ": differs, "missing": missing,
                          "send_held": show in (self.s.get("send_hold") or []),
                          "title": title, "when": setnames.title(t0) if t0 else show, "band": band, "where": where,
                          "set": folder_name, "video": video, "audio": audio, "status": status,
                          "audio_on_mac": bool(st.get("audio_on_mac")),     # only sets recorded before 2026-12-03 have it: their Files line says so

                          "state": state, "allowed": level > 0, "first": level == 2})
            if n_seen >= limit and state == "done":
                cards[-1]["archive_only"] = True      # old and all on the computer: only the archive line shows it (files_view splits these off)
        return cards

    # --- 2026-11-25: set names (band and where) and show.json --------------------------------------------------------------
    OTHER_FOLDER = "Other recordings"

    def set_next(self, band: Optional[str] = None, where: Optional[str] = None):
        """Who plays the next set and where. While a set records, it is renamed too (the owner: change it during the set)."""
        with self.lock:
            nxt = dict(self.s.get("next_set") or {})
            if band is not None:
                nxt["band"] = setnames.safe(band)
                self.s["hidden_bands"] = [b for b in (self.s.get("hidden_bands") or []) if b != nxt["band"]]     # typing a deleted band again brings it back
            if where is not None:
                nxt["where"] = setnames.safe(where)
            self.s["next_set"] = nxt; self._save()
            live = setnames.stamp(self._show_t0) if self.s["show"] and self._show_t0 is not None else None
            self._nudge = None                                 # answered
        if band is not None and nxt["band"] in self.assets and nxt["band"] != self.s.get("band"):
            self.set_band(nxt["band"])                         # a band with its own logos and videos: the screen follows
        elif band is not None and nxt["band"] and nxt["band"] not in self.assets:
            self._text_logo_soon(nxt["band"])                  # a new band: its name becomes its logo, then the screen follows
        if live:
            self.name_sets([live], band=band, where=where)

    def name_sets(self, ids, band: Optional[str] = None, where: Optional[str] = None) -> list:
        """Give sets a band and/or a where (several at once: "these two were Another Band"). Their show.json is written again now, so the
        Mac re-files them on the next send. Returns the ids changed."""
        changed = []
        with self.lock:
            sets = self.s.setdefault("sets", {})
            for sid in ids:
                sid = str(sid)
                if sid.startswith("Other "):
                    continue                                   # phone clips from no set have no band
                st = sets.setdefault(sid, {"start": autosend_mod.show_start(sid), "stop": None, "band": "", "where": "", "cameras": {}})
                if band is not None:
                    st["band"] = setnames.safe(band)
                if where is not None:
                    st["where"] = setnames.safe(where)
                changed.append(sid)
            self._save()
        if changed and self._rec_root():
            got, _ = self._phone_extras()
            self.refresh_show_files(got)
        return changed

    NUDGE_S = 10.0          # the "Still Other Band?" line shows this long, never blocking anything
    BACK_TO_BACK_S = 900.0  # a set starting this soon after the last one is the same band carrying on: no nudge

    def _nudge_for(self, t0: float, band: str) -> Optional[dict]:
        """Record pressed with the same band as the night's last set, after a break: maybe another band forgot to be named."""
        if not band:
            return None
        prev = [v for v in (self.s.get("sets") or {}).values() if (v.get("stop") or 0) and (v.get("start") or 0) < t0]
        if not prev:
            return None
        last = max(prev, key=lambda v: v.get("start") or 0)
        if last.get("band") != band or setnames.night_date(last["start"]) != setnames.night_date(t0) or t0 - last["stop"] < self.BACK_TO_BACK_S:
            return None
        return {"band": band, "until": t0 + self.NUDGE_S}

    def delete_band(self, band) -> dict:
        """Delete a band from the Files pickers (2026-11-30, the owner). A text logo the app made for it is removed (it can be made again by
        typing the band); a band with its own folder under assets/ is only taken off the list, its files are never touched. Past sets keep
        the band's name. Refused while that band's set records."""
        if not isinstance(band, str) or not band.strip() or "/" in band or "\\" in band or band.startswith(".") or ".." in band:
            raise ValueError("that is not a band")
        band = band.strip()
        removed = False
        with self.lock:
            nxt = dict(self.s.get("next_set") or {})
            if self.s["show"] and (nxt.get("band") == band or self.s.get("band") == band):
                raise ValueError("that band is playing now: delete it after the set")
        if self.s.get("band") == band:
            self.set_band(None)                               # off the screen first, then its logo folder goes
        with self.lock:
            nxt = dict(self.s.get("next_set") or {})
            made = os.path.join(self.made_logos_dir, band)
            if os.path.isdir(made) and os.path.dirname(os.path.abspath(made)) == os.path.abspath(self.made_logos_dir):
                shutil.rmtree(made, ignore_errors=True); removed = True
            if nxt.get("band") == band:
                nxt["band"] = ""; self.s["next_set"] = nxt
            self.s["hidden_bands"] = ([b for b in (self.s.get("hidden_bands") or []) if b != band] + [band])[-200:]
            self._save()
        self.reload_assets()
        self.log("band_deleted", band=band, files=removed)
        with self.lock:
            self.changed.notify_all()
        return {"ok": True, "removed_files": removed}

    def text_logos_check(self):
        """At start: every made text logo is looked at once (a card with B-frames, or not the show's size, is made again, in the
        background and never during a set). A good one costs one ffprobe."""
        if self.make_text_logo is None or not os.path.isdir(self.made_logos_dir):
            return
        for band in sorted(os.listdir(self.made_logos_dir)):
            if not band.startswith(".") and os.path.isdir(os.path.join(self.made_logos_dir, band)):
                self._text_logo_soon(band)

    def _text_logo_soon(self, band: str):
        """Make a typed band's text logo in the background, never while a set records (it would take CPU from the cameras)."""
        if self.make_text_logo is None:
            return
        if self.s["show"]:
            self._logo_waiting.add(band); return
        def run():
            try:
                why = self.make_text_logo(band, self.made_logos_dir, size=self.s.get("size") or "1080p")
            except Exception as e:
                why = str(e)
            if why:
                self.log("text_logo_failed", band=band, why=why[:200]); return
            self.reload_assets()
            with self.lock:
                follow = (self.s.get("next_set") or {}).get("band") == band and band in self.assets
            if follow:
                self.set_band(band)
        th = threading.Thread(target=run, daemon=True, name="text-logo")
        self._logo_threads = [t for t in self._logo_threads if t.is_alive()] + [th]
        th.start()

    def band_dir(self, band: Optional[str]) -> Optional[str]:
        """The folder a band's logos and videos are in: its own under assets/, or its made text logo."""
        e = self.assets.get(band or "")
        return os.path.join(e.get("dir") or self.assets_dir, band) if e and band else None

    def naming_view(self) -> dict:
        """Files' Band and Where pickers: the next set, the bands with their own logos and videos, the bands typed before, past venues."""
        sets = (self.s.get("sets") or {}).values()
        nxt = dict({"band": "", "where": ""}, **(self.s.get("next_set") or {}))
        hidden = set(self.s.get("hidden_bands") or [])
        known = sorted(b for b in self.assets if b not in hidden)
        typed = sorted(({v.get("band") for v in sets if v.get("band")} | ({nxt["band"]} if nxt["band"] else set())) - set(known) - hidden, key=str.lower)
        venues = sorted({v.get("where") for v in sets if v.get("where")} | ({nxt["where"]} if nxt["where"] else set()), key=str.lower)
        # "bands": ONE plain list for the pickers (2026-11-30: a band with a logo that also had past sets was listed twice and both lit up)
        out = {"next": nxt, "bands": sorted(set(known) | set(typed), key=str.lower), "bands_with_logo": known, "bands_typed": typed, "venues": venues,
               "recording": setnames.stamp(self._show_t0) if self.s["show"] and self._show_t0 is not None else None}
        nd = getattr(self, "_nudge", None)
        if nd and self.now() < nd["until"]:
            out["nudge"] = {"band": nd["band"]}
        return out

    def _shows_folder_of(self, band: str) -> str:
        """'<Band> Shows', or what assets/<band>/band.json says ({"shows_folder": "The Band Shows"})."""
        over = None
        if band:
            try:
                with open(os.path.join(self.band_dir(band) or os.path.join(self.assets_dir, band), "band.json")) as fh:
                    over = (json.load(fh) or {}).get("shows_folder")
            except (OSError, ValueError, AttributeError):
                over = None
        return setnames.shows_folder(band, over)

    def _direct_by_set(self, shows: list) -> dict:
        """{set: [(phone, file, time)]} for phone files that went straight to the Mac, placed in their set by time like those on PI RECORD."""
        files = []
        for it in self.collector.copied_items():
            on_mac = it.get("kind") == "mac" or (not it.get("kind") and str(it.get("dest") or "").startswith("/")
                                                 and not str(it.get("dest")).startswith(("/mnt/", "/home/")))   # recorded before kinds were kept
            if on_mac:
                t = autosend_mod.name_time(it.get("name") or "")
                if t is not None:
                    files.append((it["pid"], it["name"], "", t))
        got, other = autosend_mod.assign([s for s in shows if not s.startswith("Other ")], files)
        out = {}
        for grp in (got, other):
            for show, items in grp.items():
                for rel in items:
                    _, pid, name = rel.split("/", 2)
                    out.setdefault(show, []).append((pid, name, autosend_mod.name_time(name) or 0.0))
        return out

    def refresh_show_files(self, extras_by_show: dict) -> list:
        """(Re)write every set's show.json on PI RECORD, only where it changed (an unchanged file is not sent again). Returns the sets written."""
        root = self._rec_root()
        if not root:
            return []
        shows = self._shows_on_drive()
        with self.lock:
            sets = {k: dict(v) for k, v in (self.s.get("sets") or {}).items()}
            angles = {aid: a.get("name") or aid for aid, a in self.s["angles"].items()}
            desk_now = dict(self.s.get("desk_names") or {})
        info = {}
        for show in shows:
            if show.startswith("Other "):
                continue
            st = sets.get(show) or {"start": autosend_mod.show_start(show), "band": "", "where": ""}
            info[show] = st
        names = showfile_mod.set_names({k: v for k, v in info.items() if v.get("start")}, self._shows_folder_of)
        direct = self._direct_by_set(shows)
        sent = self._sent_record()
        written = []
        for show in shows:
            folder = os.path.join(root, show)
            if not (extras_by_show.get(show) or direct.get(show) or sent.get(show)
                    or [r for r in (sender_mod.files_of(folder) if os.path.isdir(folder) else []) if r != showfile_mod.NAME]):
                continue                               # 2026-11-29: show.json is for recorded shows; a streamed-only folder stays bare
            if show.startswith("Other "):
                day = show[len("Other "):]
                band, where, shows_folder, set_name, st = "", "", self.OTHER_FOLDER, f"{day} Other", {}
            else:
                st = info.get(show) or {}
                band, where = st.get("band") or "", st.get("where") or ""
                shows_folder, set_name = names.get(show) or (setnames.UNNAMED_FOLDER, f"{show} {setnames.UNNAMED_SET}")
            cams = dict(angles, **(st.get("cameras") or {}))
            aud = self.set_audio(show)                 # 2026-12-02: the set's own channel list; the desk's names win over its names
            data = showfile_mod.build(show, folder, band=band, where=where, shows_folder=shows_folder, set_name=set_name,
                                      cameras=cams, desk=dict(aud["names"], **{k: v for k, v in (st.get("desk") or desk_now).items() if v}),
                                      start=st.get("start"), stop=st.get("stop"),
                                      extras=extras_by_show.get(show, {}), direct=direct.get(show, []), gone=list(sent.get(show, {})),
                                      mix=aud["stream"], inputs=aud["inputs"])
            data = showfile_mod.with_people(data, st.get("people") or self._people_all())
            old = showfile_mod.read(folder)
            data = showfile_mod.keep_sent(old, data)
            if old != data:
                try:
                    showfile_mod.write(folder, data); written.append(show)
                except OSError as e:
                    print("show.json: cannot write", show, e, flush=True)
        return written

    # --- 2026-11-30 (the owner): copying waits for "Start syncing" / "Prioritize" -------------------------------------------------
    def _set_of_time(self, t: float) -> str:
        """Which set a phone file that started at `t` belongs to (the same window as autosend.assign), else its "Other <day>" group.
        From the saved sets and the cached drive list only: this runs under the collector's lock on every phone report."""
        names = set(self.s.get("sets") or {}) | set(self._drive_shows)
        starts = sorted((st, n) for n in names for st in [autosend_mod.show_start(n)] if st is not None)
        home = None
        for i, (st, n) in enumerate(starts):
            nxt = starts[i + 1][0] if i + 1 < len(starts) else None
            if st - autosend_mod.EARLY_S <= t <= st + autosend_mod.LONGEST_S and (nxt is None or t < nxt - autosend_mod.EARLY_S):
                home = n
        return home or "Other " + setnames.night_date(t)

    def _gate(self, pid: str, f: dict) -> int:
        """0 this file's set waits for a press, 1 it may copy, 2 it belongs to the prioritized set."""
        if self._tombstoned(f):
            return 0                                   # a deleted set's files are never copied: they are deleted when the phone checks in
        t = autosend_mod.name_time(f.get("name") or "") or f.get("t") or 0
        home = self._set_of_time(t)
        if home == self.s.get("sync_first"):
            return 2
        until = self.s.get("sync_until")
        if self.s.get("auto_copy") or home in (self.s.get("sync_sets") or []) or (until is not None and t <= until):
            return 1
        return 0

    def _show_level(self, show: str) -> int:
        """The same for a whole show folder on the drive (what auto_send_tick sends)."""
        if show == self.s.get("sync_first"):
            return 2
        until, st = self.s.get("sync_until"), autosend_mod.show_start(show)
        if self.s.get("auto_copy") or show in (self.s.get("sync_sets") or []) or (until is not None and (st is None or st <= until)):
            return 1
        return 0

    # --- 2026-12-13: a show under 10 seconds is an accident (the owner: like an undo): deleted for good, right after Stop --------------------------
    @staticmethod
    def _wav_seconds(path: str) -> Optional[float]:
        """Length of a .wav from its own header and its real size on the disk (a recorder that was cut short leaves the size field unset)."""
        try:
            with open(path, "rb") as fh:
                head = fh.read(4096)
                size = os.fstat(fh.fileno()).st_size
        except OSError:
            return None
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return None
        i, rate, frame, data_at = 12, 0, 0, None
        while i + 8 <= len(head):
            cid, n = head[i:i + 4], struct.unpack("<I", head[i + 4:i + 8])[0]
            if cid == b"fmt " and i + 24 <= len(head):
                _, ch, rate, _, _, bits = struct.unpack("<HHIIHH", head[i + 8:i + 24])
                frame = ch * (bits // 8)
            elif cid == b"data":
                data_at = i + 8
                break
            i += 8 + n + (n & 1)
        if not (rate and frame and data_at is not None):
            return None
        return max(0, size - data_at) / (rate * frame)

    def _recorded_seconds(self, folder: str) -> Optional[float]:
        """How long the show really recorded: the longest of its sound files and camera files, measured from the files themselves. None when
        there is nothing to measure or any file cannot be read (then nothing is ever judged short)."""
        best = None
        for dp, _, names in os.walk(folder):
            for n in names:
                low = n.lower()
                path = os.path.join(dp, n)
                if low.endswith(".wav"):
                    s = self._wav_seconds(path)
                elif low.endswith((".ts", ".mp4", ".mov")):
                    s = self.probe_len(path) if self.probe_len is not None else self._probe_ffprobe(path)
                else:
                    continue
                if s is None:
                    return None
                best = s if best is None else max(best, s)
        return best

    def _drop_short_show(self, tag: str):
        """Called once, for the show that has just stopped and whose recorders are closed: when its recording is shorter than the setting it is
        deleted for good (no trash, no undo, no confirmation: the owner, 2026-12-13). Never a longer show, never one that is on again, being
        sent, has an unfinished file, or has a file already sent to the Mac or the 2TB, and never one whose length cannot be measured. One line
        in the show log either way. Only the show's own folder goes: a phone's files are not part of it."""
        limit = self.s.get("short_show_s") or 0
        root = self._rec_root()
        if limit <= 0 or self.s["show"] or not tag or not root or "/" in tag or tag.startswith("."):
            return
        folder = os.path.join(root, tag)
        if not os.path.isdir(folder):
            return
        secs = self._recorded_seconds(folder)
        if secs is None:
            self.log("short_show_kept", show=tag, why="its length could not be measured")
            return
        if secs >= limit:
            return
        unfinished = any(n.endswith(".part") for _, _, names in os.walk(folder) for n in names)
        why = ("it is being sent" if self._send.get("running") and self._send.get("show") == tag else
               "part of it is already sent" if self._sent_record().get(tag) else
               "a file is not finished" if unfinished else "")
        if why:
            self.log("short_show_kept", show=tag, seconds=round(secs, 1), limit=limit, why=why)
            return
        n = 0
        for dp, _, names in os.walk(folder, topdown=False):
            for name in names:
                try:
                    os.remove(os.path.join(dp, name)); n += 1
                except OSError:
                    pass
            try:
                os.rmdir(dp)
            except OSError:
                pass
        with self.lock:
            (self.s.get("sets") or {}).pop(tag, None)
            (self.s.get("archive") or {}).pop(tag, None)
            self._save(); self.changed.notify_all()
        self.log("short_show_deleted", show=tag, seconds=round(secs, 1), limit=limit, files=n,
                 why=f"the recording was {round(secs, 1)} s, under the {limit} s setting")

    def set_short_show(self, value) -> dict:
        """How short is an accident (seconds; 0 = never delete a show for being short)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (0 <= value <= 300):
            raise ValueError("seconds must be 0-300")
        with self.lock:
            self.s["short_show_s"] = int(value) if float(value).is_integer() else float(value)
            self._save(); self.changed.notify_all()
        self.log("short_show_setting", seconds=value)
        return {"ok": True, "short_show_s": self.s["short_show_s"]}

    def sync(self, all: bool = False, first=None) -> dict:
        """Start syncing (`all`): every set that began before now may copy. Prioritize (`first` = a set id): just that set, before the rest.
        Both end a Pause. Nothing moves during a show; the choice is kept for after it."""
        if first is not None:
            if not isinstance(first, str) or not first or len(first) > 80 or "/" in first:
                raise ValueError("bad set")
            self._drive_shows = list(self._shows_on_drive())          # a button press may look at the drive (the phone gate never does)
            known = set(self.s.get("sets") or {}) | set(self._drive_shows)
            if first not in known and not first.startswith("Other "):
                raise ValueError("unknown set")
        with self.lock:
            if all:
                self.s["sync_until"] = time.time()
                self._lift_hold()                            # Start syncing: you want everything to go, a stopped send included
            if first is not None:
                self._lift_hold(first)
                if first not in self.s["sync_sets"]:
                    self.s["sync_sets"] = list(self.s["sync_sets"]) + [first]
                if self.s.get("sync_first") != first and self._send.get("running") and self._send.get("show") != first:
                    self._send_yield.set()                   # the file moving now finishes, then this set goes
                self.s["sync_first"] = first
            self.collector.paused = False; self.s["copy_paused"] = False
            self._save(); self.changed.notify_all()
        self.log("sync", all=bool(all), first=first or "")
        return {"ok": True}

    DESKMUX_EVERY_S = 15.0

    HOLD_CAMERA_S = 1200.0       # a camera file waits at most this long (from when it was last written) for the show mix, however it ends up

    def _deskmux_held(self, show: str, root: str) -> set:
        """2026-12-12: the camera files of this show that must NOT be sent as they are: every USB camera's first clip, while the show has a show
        mix to put into it (the sound step takes 25-40 s and the 28 small files used to wait for it). A file is let go when the sound step has
        failed on it or found sound already in it (it is in _deskmux_skip), when its .mp4 and .ts are both gone or the show has no show-mix
        files at all, or after HOLD_CAMERA_S. It does NOT depend on what pending() lists right now: that is empty while the audio files are
        still being closed or a file cannot be read for a moment, and the cameras went out raw (2026-12-12 test show). Relative names."""
        folder = os.path.join(root, show)
        out = set()
        try:
            mix = tuple(self.set_audio(show)["stream"])
            if not deskmux_mod.mix_files_exist(folder, mix):
                return out
            sent = set(self._sent_record().get(show) or {})
            failed = {(os.path.basename(k[0]), k[1]) for k in self._deskmux_skip}
            now = time.time()
            for n in deskmux_mod.camera_clips(folder):
                st = os.stat(os.path.join(folder, n))
                if n in sent or (n, st.st_size) in failed or now - st.st_mtime > self.HOLD_CAMERA_S:
                    continue
                out.add(n)
        except Exception:
            pass
        return out

    def deskmux_tick(self) -> bool:
        """2026-11-30 (the owner): after Stop, the USB camera's file gets channels 7 and 8 (the show mix) on the Pi, one show at a time, niced, and it
        gives way the moment a show starts. True when a run started."""
        with self.lock:
            if self.s["show"] or self._deskmux_busy:                 # 2026-12-12: a send may run beside it (the camera files are held back from that send)
                return False
            root = self._rec_root()
            if not root:
                return False
        rec = self._sent_record()
        for show in self._shows_on_drive():
            sent = set(rec.get(show) or {})
            try:
                deskmux_mod.clean_stale(os.path.join(root, show))       # a half-made .mp4 from a power cut (no run is going: _deskmux_busy is empty)
                mix = tuple(self.set_audio(show)["stream"])            # 2026-12-02: the set's own show mix
                todo = deskmux_mod.pending(os.path.join(root, show), sent, "ffprobe", self._deskmux_skip, mix)
                if not todo:
                    held = self._deskmux_held(show, root)
                    if held and time.monotonic() - self._mux_wait_log.get(show, -1e9) > 60.0:       # held but nothing to do yet: say why, once a minute
                        self._mux_wait_log[show] = time.monotonic()
                        self.log("deskmux_waiting", show=show, held=sorted(held))
                    continue
            except Exception as e:
                self.log("deskmux_error", error=str(e)[:200]); return False
            with self.lock:
                if self.s["show"] or self._deskmux_busy:
                    return False
                self._deskmux_busy = show
            self.log("deskmux_start", show=show, files=[os.path.basename(p[0]) for p in todo], held=sorted(self._deskmux_held(show, root)))
            def run(show=show, sent=sent, mix=mix):
                try:
                    deskmux_mod.process(os.path.join(root, show), sent, "ffmpeg", "ffprobe", log=self.log, stop=lambda: bool(self.s["show"]),
                                        skip=self._deskmux_skip, mix=mix)
                except Exception as e:                      # never let a thread die silently
                    self.log("deskmux_error", error=str(e)[:200])
                finally:
                    with self.lock:
                        self._deskmux_busy = ""; self.changed.notify_all()
                    self._kick = True             # its camera file is final now: send it at once
            threading.Thread(target=run, daemon=True, name="deskmux").start()
            return True
        return False

    def set_auto_copy(self, on) -> dict:
        """The Auto copy switch (2026-11-30, the owner). ON: every set may copy by itself, like Start syncing pressed for good; nothing opens.
        OFF: copying waits for Start syncing / Prioritize, as before. Pause and a stopped send still hold."""
        if not isinstance(on, bool):
            raise ValueError("on must be true or false")
        with self.lock:
            self.s["auto_copy"] = on
            if on:
                self.collector.paused = False; self.s["copy_paused"] = False        # you switched it on to have things move
            self._save(); self.changed.notify_all()
        self.log("auto_copy", on=on)
        return {"ok": True, "auto_copy": on}

    def _forget_send_backoff_on_recovery(self):
        """2026-12-12: the Mac was away (Wi-Fi switched, lid shut) and is answering again: files that failed meanwhile are tried now, not after
        their 1, 2, 4... minute waits (a copy is resumable, so trying early costs nothing)."""
        link = self.targets.get("mac")
        n = getattr(link, "recovered", 0) if link is not None else 0
        if n != getattr(self, "_recovered_seen", 0):
            self._recovered_seen = n
            if n and getattr(self, "_send_backoff", None):
                self._send_backoff.clear(); self.log("send_backoff_cleared", why="the Mac is back")

    def auto_send_tick(self) -> bool:
        """2026-11-24 (the owner): whenever nothing records, the Mac helper is ready and copying is not paused, send the NEWEST show with
        anything not yet on the Mac (2026-12-12: a show just recorded was waiting behind 18 old ones) (its folder plus its phones' 4K). The Pi's copy is cleared only when the helper is the archive (the 2TB).
        True when a send started."""
        with self.lock:
            self._forget_send_backoff_on_recovery()
            link = self.targets.get("mac")
            if self.s["show"] or self.collector.paused or self._send.get("running") or link is None or not link.ready():
                return False
            root = self._rec_root()
            if not root:
                return False
        # the drive scan runs outside the lock (2026-11-24 review); send_show re-checks the show and the running send under it
        got, other = self._phone_extras()
        rec = self._sent_record()
        for name, extras in other.items():
            try:
                os.makedirs(os.path.join(root, name), exist_ok=True)   # a home for phone files from no show
            except OSError as e:
                print("auto send: no folder for", name, e, flush=True); continue
            got[name] = extras
        self.refresh_show_files(got)                   # every set's show.json first: the Mac files nothing without it
        archive = bool((getattr(link, "info", None) or {}).get("archive"))
        now = time.monotonic()
        backoff = getattr(self, "_send_backoff", {})
        self._drive_shows = list(self._shows_on_drive())
        for show in sorted(self._drive_shows, key=lambda n: (0 if self._show_level(n) == 2 else 1, -(autosend_mod.show_start(n) or 0), n)):     # 2026-12-12: newest first
            if self._show_level(show) == 0:
                continue                                  # not started by the owner (Start syncing / Prioritize)
            if show in (self.s.get("send_hold") or []):
                continue                                  # he stopped this send: only he starts it again
            held = self._deskmux_held(show, root)            # 2026-12-12: only its camera files wait for the show mix; the rest goes at once
            extras = got.get(show, {})
            todo = [rel for rel, _ in autosend_mod.pending_files(os.path.join(root, show), extras, rec.get(show, {}), archive)
                    if rel not in held and backoff.get((show, rel), (0, 0))[1] <= now]
            if todo:
                self.send_show(show, delete_after=archive, extras=extras, skip=autosend_mod.done_record(rec.get(show, {}), archive),
                               auto=True, archive=archive)
                return True
        return False

    def send_show(self, show: str = "", delete_after: bool = False, extras: Optional[dict] = None, skip: Optional[dict] = None,
                  auto: bool = False, archive: bool = False) -> dict:
        """Send a recorded show to the Mac helper, one file at a time (by hand, or by auto_send_tick). The Pi's own copy goes only per
        verified file, and only with delete_after."""
        with self.lock:
            if self.s["show"]:
                raise ValueError("a show is on: send it after Stop show")
            if self._send.get("running"):
                raise ValueError("already sending")
            link = self.targets.get("mac")             # only ever the Mac: the Pi's own helpers write to a drive in this Pi, which is no second copy
            if link is None or not link.ready():
                raise ValueError(self._why_no_mac(link))
            show = show or (self._shows_on_drive() or [""])[0]
            if not show or show != os.path.basename(show) or show.startswith("."):
                raise ValueError("pick one of the shows on the recording drive")
            folder = os.path.join(self._rec_root(), show)
            if not os.path.isdir(folder):
                raise ValueError("that show is not on the recording drive")
            if not auto:
                self._lift_hold(show)                       # the Send button: you asked for it
            self._send_stop.clear(); self._send_yield.clear()
            self._send = {"running": True, "show": show, "file": "", "n": 0, "of": 0, "verified": [], "failed": [], "deleted": [], "cancelled": False}
            base, key = link.base, link.key
            # Clearing the Pi's copy needs a fresh token every time, so the helper must confirm the bytes now, not an old receipt.
            secret = hashlib.sha256(self.collector._secret + b"send" + (os.urandom(8) if delete_after else b"")).hexdigest()
        held = self._deskmux_held(show, os.path.dirname(folder))     # the camera files that are still getting the show mix are left out of this send
        def progress(name, n, of):
            with self.lock:
                self._send.update(file=name, n=n, of=of); self.changed.notify_all()
        stop_when = (lambda: self._send_stop.is_set() or bool(self.s["show"]) or self.collector.paused) if auto else self._send_stop.is_set
        def run():
            try:
                r = sender_mod.send_show(folder, base, key, secret, delete_after=bool(delete_after), progress=progress, cancelled=stop_when,
                                         extras=extras, skip=skip, hold=held, _before_piece=self._piece_sent,
                                         between=(self._send_yield.is_set if auto else None),
                                         base_fn=lambda: getattr(link, "base", base), on_fail=getattr(link, "failover", None),
                                         on_file=lambda s: self.log("send_file", show=show, **s))      # 2026-12-12: MB/s and where the time went, per file       # 2026-12-12: the Mac's address is asked for on every call
                out = {"verified": r.verified, "failed": [list(f) for f in r.failed], "deleted": r.deleted, "cancelled": r.cancelled}
                bo = getattr(self, "_send_backoff", {})
                self._send_backoff = bo
                for rel in r.failed_rels:                  # a file that failed waits longer each time, so newer shows go meanwhile
                    n = bo.get((show, rel), (0, 0))[0] + 1
                    bo[(show, rel)] = (n, time.monotonic() + autosend_mod.retry_delay(rel, n))
                    self.log("send_retry_later", show=show, file=rel, tries=n)
                for rel in r.sent:
                    bo.pop((show, rel), None)
                if r.sent:
                    with self.lock:
                        rec = self._sent_record()
                        rec.setdefault(show, {}).update(r.sent)        # [size, mtime, on_archive], each file's own answer from the helper
                        write_atomic(self._sent_path(), json.dumps(rec))
            except Exception as e:                     # never let a thread die silently: say what went wrong
                out = {"failed": [["", str(e)]]}
            with self.lock:
                self._send.update(out, running=False); self.changed.notify_all()
            self.log("send_done", show=show, ok=len(self._send.get("verified", [])), bad=len(self._send.get("failed", [])))
        threading.Thread(target=run, daemon=True, name="send-show").start()
        self.log("send_start", show=show, delete=bool(delete_after), held=sorted(held))
        return {"show": show}

    def stop_send(self):
        """Stop the send now running. 2026-11-30: that show is also HELD, because the automatic send rescans every 10 s and used to start it
        again at once (the whole 15.6 GB went anyway). Send, Prioritize or Start syncing lift the hold; so does deleting the set."""
        with self.lock:
            show = self._send.get("show") if self._send.get("running") else None
            if show:
                hold = list(self.s.get("send_hold") or [])
                if show not in hold:
                    hold.append(show)
                self.s["send_hold"] = hold[-50:]; self._save()
                self.log("send_held", show=show)
        self._send_stop.set()

    def _lift_hold(self, show=None):
        """Let the automatic send take a held show again (all of them when `show` is None). Called with the lock held, by what YOU press."""
        hold = list(self.s.get("send_hold") or [])
        new = [] if show is None else [h for h in hold if h != show]
        if new != hold:
            self.s["send_hold"] = new; self._save()

    def stop_collect(self):
        """The old Stop copying button: now the same as Pause (copying is automatic, so a cancel would only queue it all again)."""
        self.pause_copy(True)

    def pause_copy(self, on: bool):
        """Pause / Resume every copy (phones to the drive). Kept across restarts; a running file resumes where it stopped."""
        with self.lock:
            self.collector.paused = bool(on)
            self.s["copy_paused"] = bool(on); self._save()
            self.changed.notify_all()
        self.log("copy_paused" if on else "copy_resumed")

    def _copy_busy(self, aid: str) -> bool:
        """This phone is sending its picture (on air, or warming up as next), or is too hot (its app will not upload at heat 3+): it does
        not take the copy slot meanwhile."""
        if self._want_stream(aid):
            return True
        if ((self.registry.last_of(aid) or {}).get("thermal") or 0) >= 3:
            return True
        return bool((self.registry.last_of(aid) or {}).get("streaming")) and self._streaming()

    def _on_air_held(self, aid: str) -> bool:
        """The reason this phone's copy waits is that it is on air (not heat): the words the activity bar uses (2026-12-11)."""
        return self._copy_busy(aid) and ((self.registry.last_of(aid) or {}).get("thermal") or 0) < 3

    CLEAR_RETRY_S = 120

    def _auto_clear(self, aid: str) -> List[dict]:
        """Delete commands for files this phone still holds that are verified on the drive and old enough (2026-11-25, the owner: keep a
        filed recording 30 days, sooner only when the phone is under 30% free, oldest first: vsapp/retention.py). Never during a show,
        never forced, each file asked again only after CLEAR_RETRY_S."""
        if self.s["show"]:
            return []
        out, now = [], self.now()
        files = [f for f in self.registry.files_of(aid) if not f.get("pending") and self.collector.may_clear(aid, f)]
        last = self.registry.last_of(aid) or {}
        ids = set(retention.pick(files, now, free_gb=last.get("free_gb"), total_gb=last.get("total_gb"),
                                 keep_days=self.s.get("keep_days", retention.KEEP_DAYS),
                                 min_free_pct=self.s.get("min_free_pct", retention.MIN_FREE_PCT)))
        for f in files:
            if f["id"] not in ids:
                continue
            k = (aid, f["id"])
            if now - self._clear_told.get(k, -1e9) < self.CLEAR_RETRY_S:
                continue
            if k not in self._clear_told:
                self.log("auto_clear", angle=aid, file=f["name"])
            self._clear_told[k] = now
            out.append({"cmd": "delete", "id": str(f["id"]), "name": f["name"], "size": str(f["size"]), "force": "0"})
        return out

    # --- what needs a hand: copy prompts for a phone short on storage, plug-in reminders for a low battery -------------------------
    def snooze_need(self, aid: str, kind: str):
        """'Not now': hide this prompt until the phone reconnects or the next show starts."""
        with self.lock:
            if str(aid) in self.s["angles"] and str(kind) in ("storage", "charge"):      # a bounded set: only real phones and real prompts
                self._snoozed.add((str(aid), str(kind)))
            self.changed.notify_all()

    def needs_view(self) -> list:
        out = []
        for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
            if a.get("guest") or a.get("usb"):
                continue
            last, age = self.registry.last_of(aid), self.registry.age(aid)
            if not last or age is None:
                continue
            todo = sum(1 for f in self.registry.files_of(aid) if not self.collector.is_verified(aid, f))
            copy_to = None
            if todo and self.mac is not None and not self._blocked_reason(aid, last, age, True):
                copy_to = getattr(self.mac, "label", "") or "the destination"
            for n in needs_for(last, age, copy_to, todo):
                if (aid, n["kind"]) not in self._snoozed:
                    out.append(dict(n, id=aid, name=a["name"]))
        return out

    def _blocked_reason(self, aid: str, last: dict, age, unsafe: bool) -> str:
        """Why this phone is not handing over its files right now, in words an operator can act on ('' = nothing in the way)."""
        if not unsafe:
            return ""
        if age is None or age > OFFLINE_S:
            return "not connected: open the app or fix its Wi-Fi"
        v = _ver(last.get("app"))
        if v is not None and v < (0, 21):
            return f"app {last.get('app')} cannot hand over files: install 0.21"
        if self.mac is None:
            return "no destination: plug in the Pi's drive, or start the helper on a Mac (tools/mac_helper.sh start)"
        if not self.mac.ready():
            return f"{getattr(self.mac, 'label', '') or 'the destination'} is not ready: plug in the drive or start the helper"
        if self.s["show"]:
            return "a show is on: files move after Stop show"
        if (last.get("thermal") or 0) >= 3:
            return "too hot: let it cool down"
        if self._copy_busy(aid):
            return "on air: it copies once another camera is showing"
        return ""

    def _guest_videos(self) -> dict:
        tag, up = self.show_tag(), self.uploads
        try:
            n = up.count(tag) if up is not None and tag else 0
        except Exception:
            n = 0
        return {"count": n, "show": tag}

    def _now_view(self, shows: list) -> list:
        """What is moving right now, for the top of Files: the phone upload and/or the Pi's send to the 2TB. [] when nothing is."""
        title = {c["id"]: c["title"] + " · " + (c["when"] or "") for c in shows}
        out = []
        for pid in list(self.collector._active):
            cur, last = self.collector._active.get(pid) or {}, self.registry.last_of(pid) or {}
            up = next((u for u in last.get("uploads", []) if u.get("id") == cur.get("id")), None)
            f = next((x for x in self.registry.files_of(pid) if x["id"] == cur.get("id")), None)
            if not up or not cur.get("size"):
                continue
            sid = self._set_of_time(autosend_mod.name_time(cur.get("name", "")) or (f or {}).get("t") or 0)
            out.append({"from": "phone", "set": title.get(sid, sid), "what": (self.s["angles"].get(pid) or {}).get("name") or pid,
                        "to": self._phone_dest_name(), "pct": min(100, round(100 * up["sent"] / cur["size"])),
                        "bps": self.collector.speed(pid), "eta_s": self.collector.eta(pid)})
        sd = self._send
        if sd.get("running"):
            show, name = sd.get("show"), str(sd.get("file") or "")
            card = next((c for c in shows if c["id"] == show), None)
            wav = name.lower().endswith(".wav")
            pct = (card or {}).get("audio", {}) and card["audio"].get("pct") if wav else (round(100 * max(0, (sd.get("n") or 1) - 1) / sd["of"]) if sd.get("of") else 0)
            out.append({"from": "pi", "set": title.get(show, show), "what": "Multitrack audio package" if wav else name, "to": "Computer",
                        "pct": pct or 0, "bps": getattr(self, "_mac_bps", None), "eta_s": None, "file": f"file {sd.get('n')} of {sd.get('of')}"})
        return out

    SHOWS_TTL_S = 4.0                    # how old the scan of the recorded shows may be before it is redone in the background

    def _shows_cached(self, fresh: bool = False) -> List[dict]:
        """The cards of the recorded shows, without making the Files sheet wait for the slow scan of every file (2026-12-11: the sheet asked
        every 2 s, each scan took 0.5-6 s on a busy Pi, and the scans themselves kept the app busy). The first look scans; after that the last
        scan is returned at once and, when it is older than SHOWS_TTL_S, ONE background scan replaces it. fresh=True (a button was pressed, the
        screen must show the result of it) scans now."""
        last = getattr(self, "_shows_last", None)
        if fresh or last is None:
            shows = self.shows_view()
            self._shows_last, self._shows_at = shows, time.time()
            return shows
        if time.time() - getattr(self, "_shows_at", 0.0) > self.SHOWS_TTL_S and not getattr(self, "_shows_busy", False):
            self._shows_busy = True

            def work():
                try:
                    shows = self.shows_view()
                    self._shows_last, self._shows_at = shows, time.time()
                except Exception as e:                        # the cards must never break the Files sheet
                    print("shows_view error:", e, flush=True)
                finally:
                    self._shows_busy = False
            threading.Thread(target=work, daemon=True).start()
        return last

    def files_view(self, fast: bool = False, fresh: bool = False) -> dict:
        """Everything the Files sheet and the Show over checklist need: per phone, each file with where it is, and what blocks it.
        fast=True (the sheet's first look): skips the slow scan of every recorded file and uses the last scan's sets, or none yet
        ("shows_pending": true); the sheet then asks again without it."""
        guest_videos = self._guest_videos()                   # a directory listing on the USB drive: never while holding the lock
        pending = False
        if fast:
            shows = getattr(self, "_shows_last", None)
            pending = shows is None
            shows = shows or []
        else:
            try:
                shows = self._shows_cached(fresh)
            except Exception as e:                            # the cards must never break the Files sheet
                print("shows_view error:", e, flush=True); shows = []
        with self.lock:
            phones, n_unsafe, b_unsafe = [], 0, 0
            for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
                if a.get("guest"):
                    continue
                last, age = self.registry.last_of(aid) or {}, self.registry.age(aid)
                files = [dict(f, state=self.collector.file_state(aid, f)) for f in self.registry.files_of(aid)]
                bad = [f for f in files if f["state"] != "safe"]
                n_unsafe += len(bad); b_unsafe += sum(f["size"] for f in bad)
                phones.append({"id": aid, "name": a["name"], "online": age is not None and age <= OFFLINE_S, "files": files,
                               "battery_pct": last.get("battery_pct"), "charging": bool(last.get("charging")), "free_gb": last.get("free_gb"),
                               "recording": bool(last.get("recording")), "uploads": self.registry.view(aid, False)["uploads"] if last else [],
                               "speed_bps": self.collector.speed(aid), "eta_s": self.collector.eta(aid),
                               "blocked": self._blocked_reason(aid, last, age, bool(bad))})
            return {"phones": phones, "unsafe_files": n_unsafe, "unsafe_gb": round(b_unsafe / 1e9, 1),
                    "mac": (self.mac.public() if self.mac and hasattr(self.mac, "public") else None), "pin_set": self.pin_is_set(),
                    "targets": self.targets_view(),
                    "show": bool(self.s["show"]),
                    "guest_videos": guest_videos, "sending": self.send_view(),
                    "drives": self.drives_view(),
                    "pi_record": self._pi_record_state(), "shows": [c for c in shows if not c.get("archive_only")], "archive": (self._archive_view(shows) if not fast else [dict(v) for k, v in sorted(self.s.get("archive", {}).items(), reverse=True)]), "deleted": self.deleted_view(),
                    "activity": self.activity_view(), "auto_copy": bool(self.s.get("auto_copy")), "short_show_s": self.s.get("short_show_s", 10), "now": self._now_view(shows), "naming": self.naming_view(),
                    "shows_pending": pending}

    ARCHIVE_KEEP = 300                               # shows the archive remembers (a line each: title, date, length, file names)

    def _archive_view(self, cards: List[dict]) -> List[dict]:
        """2026-11-30 (the owner): a show fully On Computer leaves the list; the archive just remembers which shows we did and their file names,
        even after the files have moved on. A show that is not all On Computer any more (a late phone file) leaves the archive again."""
        with self.lock:
            arch = self.s.setdefault("archive", {})
            changed = False
            for c in cards:
                if c.get("state") == "done":
                    entry = {"id": c["id"], "title": c["title"], "when": c.get("when") or "", "length_s": c.get("length_s"),
                             "files": sorted({f"{v.get('source') or '?'} \u00b7 {v['name']}" for v in c.get("video") or []}), "channels": int((c.get("audio") or {}).get("channels") or 0)}
                    if arch.get(c["id"]) != entry:
                        arch[c["id"]] = entry; changed = True
                elif c["id"] in arch:
                    del arch[c["id"]]; changed = True
            for k in sorted(arch)[:-self.ARCHIVE_KEEP] if len(arch) > self.ARCHIVE_KEEP else []:
                del arch[k]; changed = True
            if changed:
                self._save()
            return [dict(arch[k]) for k in sorted(arch, reverse=True)]

    def _sound_warning(self, recording: bool) -> str:
        """2026-12-20: while recording, say so when the cameras' files will have no sound: no show-mix channel from the mixer is being recorded
        and the aux copy has heard nothing for 10 s. "" when all is well (or when nothing can be said)."""
        if not recording or not self.s.get("show"):
            return ""
        try:
            mix = set(self.set_audio(setnames.stamp(self._show_t0))["stream"]) if self._show_t0 is not None else set(deskmux_mod.MIX)
        except Exception:
            mix = set(deskmux_mod.MIX)
        ms = self.multitrack.status() if self.multitrack is not None else {}
        got = ms.get("channels")
        if ms.get("running") and mix & set(got if isinstance(got, (list, tuple, set)) else []):
            return ""
        relay = getattr(self.engine, "show_audio", None)
        tap = getattr(relay, "aux_tap", None) if isinstance(relay, showaudio_mod.Relay) else None
        if tap is None or tap.heard > 0 or tap.clock() - tap.t0 < 10.0:
            return ""
        return "No sound is reaching the Pi: the USB camera files will have none. Check the aux input or the mixer."

    def _pi_record_state(self) -> dict:
        rs = getattr(self.engine, "record_status", None)
        st = rs() if rs else {"recording": False}
        why = self._pi_rec_why or (("stopped: " + st["stopped"]) if st.get("stopped") else "")
        if not why and st.get("problem"):                          # the recorder's alarm: a drive gone or read-only mid-show
            p = str(st["problem"])
            why = f"{p[:1].upper()}{p[1:]}: nothing is being saved right now. It carries on in new files when the drive is fine again."
        elif not why and st.get("failed"):
            why = f"Not saving {', '.join(st['failed'][:4])}{' and more' if len(st['failed']) > 4 else ''}: it carries on when the drive is fine again."
        out = {"on": bool(st.get("recording")), "why": why, "sources": st.get("sources", {}), "failed": list(st.get("failed") or []),
               "warn": " ".join(x for x in (self._lost_warning(st.get("sources") or {}), self._sound_warning(bool(st.get("recording")))) if x)}
        if self.multitrack is not None:
            ms = self.multitrack.status()
            out["multitrack"] = ms
            out["multitrack_why"] = self._mt_why or (f"mixer channels stopped: {ms['stopped']}" if ms.get("stopped") else "")
        if self.drives is not None:
            v = self.drives.view()
            out.update(drive=v["banner"], level=v["level"])
        return out

    def _lost_warning(self, sources: dict) -> str:
        """Frames that never reached the recorder (the camera's buffer overflowed while the Pi was busy): its own counters stay 0."""
        bits = []
        for n, s in sources.items():
            lost = int(s.get("lost") or 0)
            if lost > 0:
                label = (self.s["angles"].get(n) or {}).get("name") or n
                bits.append(f"{label} lost {lost} frames (worst gap {float(s.get('worst_gap_s') or 0):g} s)")
        return ("; ".join(bits) + ": the Pi was too busy to keep up.") if bits else ""

    def _storage_badge(self) -> dict:
        n, b = 0, 0
        for aid, a in self.s["angles"].items():
            if a.get("guest"):
                continue
            for f in self.registry.files_of(aid):
                if not self.collector.is_verified(aid, f):
                    n += 1; b += f["size"]
        return {"unsafe_files": n, "unsafe_gb": round(b / 1e9, 1)}

    # --- collecting and deleting a phone's 4K files (storage step 3) ----------------------------
    def collect(self, pid: str, ids=None) -> dict:
        with self.lock:
            if self.s["show"]:
                raise ValueError("files move after Stop show")
            r = self.collector.request(pid, None if ids is None else [int(i) for i in ids])
            self.log("collect", angle=pid, queued=len(r["queued"]))
            self.changed.notify_all()
            return r

    def delete_files(self, pid: str, ids: list, force: bool = False) -> int:
        """Ask a phone to delete files it holds. Verified copies only unless `force`; never while it films a show. PIN is the server's job."""
        if not ids or len(ids) > 10:
            raise ValueError("1 to 10 files at a time")
        with self.lock:
            files = [self.collector.delete_check(pid, int(i), bool(force), bool(self.s["show"])) for i in ids]   # all or nothing
            for f in files:
                self.registry.queue(pid, {"cmd": "delete", "id": str(f["id"]), "name": f["name"], "size": str(f["size"]),
                                          "force": "1" if force else "0"})
                self._clear_told[(pid, f["id"])] = self.now()     # the automatic clear does not ask a second time
                self.log("delete", angle=pid, file=f["name"], force=bool(force))
            self.changed.notify_all()
            return len(files)

    # --- 2026-11-30 (the owner): Delete set --------------------------------------------------------------------------------------------
    TOMBSTONE_DAYS = 180                             # how long a phone that never comes back is still cleaned if it does
    TOMB_AFTER_S = 300.0                             # a phone's file of a set may start up to this long after the set stopped
    TOMB_NO_STOP_S = 1800.0                          # a set with no recorded stop: its window is this long after its start

    def _show_window(self, show: str) -> tuple:
        """(from, to) in epoch seconds: the files of this show. Starts EARLY_S before the show; ends 5 minutes after it stopped (or after its
        last file on the Pi, or 30 minutes after it started when neither is known), and never runs into the next set."""
        info = (self.s.get("sets") or {}).get(show) or {}
        start = info.get("start") or autosend_mod.show_start(show) or 0.0
        end = info.get("stop")
        if not end:
            root = self._rec_root()
            folder = os.path.join(root, show) if root else ""
            mt = []
            for dp, _, fn in os.walk(folder) if folder and os.path.isdir(folder) else []:
                for n in fn:
                    try:
                        m = os.path.getmtime(os.path.join(dp, n))
                    except OSError:
                        continue
                    if start <= m <= start + autosend_mod.LONGEST_S:
                        mt.append(m)
            end = max(mt) if mt else start + self.TOMB_NO_STOP_S - self.TOMB_AFTER_S
        end += self.TOMB_AFTER_S
        later = sorted(x for n in (set(self.s.get("sets") or {}) | set(self._drive_shows)) for x in [autosend_mod.show_start(n)] if x and x > start)
        if later:
            end = min(end, later[0] - autosend_mod.EARLY_S)
        return start - autosend_mod.EARLY_S, end

    def _tombstoned(self, f: dict) -> str:
        """The deleted set this phone file belongs to ('' = none): inside the set's own window, and not claimed by a later set."""
        tombs = self.s.get("deleted_sets")
        if not tombs:
            return ""
        t = autosend_mod.name_time(f.get("name") or "") or f.get("t") or 0
        for sid, tb in list(tombs.items()):
            if tb.get("from", 0) <= t <= tb.get("to", 0):
                home = self._set_of_time(t)
                if home == sid or home.startswith("Other "):
                    return sid
        return ""

    def _tombstone_cmds(self, aid: str) -> List[dict]:
        """Delete commands for files this phone holds of a deleted set (quietly, forced: the set was deleted on purpose). Never during a show."""
        if self.s["show"] or not self.s.get("deleted_sets"):
            return []
        out, now = [], self.now()
        for f in self.registry.files_of(aid):
            if f.get("pending") or not self._tombstoned(f):
                continue
            k = (aid, f["id"])
            if now - self._clear_told.get(k, -1e9) < self.CLEAR_RETRY_S:
                continue
            if k not in self._clear_told:
                self.log("deleted_set_clear", angle=aid, file=f["name"], show=self._tombstoned(f))
            self._clear_told[k] = now
            out.append({"cmd": "delete", "id": str(f["id"]), "name": f["name"], "size": str(f["size"]), "force": "1"})
        return out

    def expire_tombstones(self):
        with self.lock:
            tombs = self.s.get("deleted_sets") or {}
            old = [k for k, v in tombs.items() if self.now() - float(v.get("t") or 0) > self.TOMBSTONE_DAYS * 86400]
            for k in old:
                del tombs[k]
            if old:
                self._save()

    def _pi_files_of(self, show: str) -> List[str]:
        """Every file of a show on the recording drive: its folder, and the phones' 4K filed to it (phones/<phone>/...)."""
        root = self._rec_root()
        if not root:
            return []
        out = []
        folder = os.path.join(root, show)
        if os.path.isdir(folder):
            for dp, _, fn in os.walk(folder):
                out += [os.path.join(dp, n) for n in sorted(fn)]
        got, other = self._phone_extras()
        out += [p for p in {**got, **other}.get(show, {}).values() if p and os.path.isfile(p)]
        return out

    def delete_preview(self, show: str) -> dict:
        """What Delete set would remove, for the confirmation: counts, and the files that are NOT On Computer (gone for good if deleted)."""
        card = next((c for c in self.shows_view(limit=10 ** 6) if c["id"] == show), None)
        if card is None:
            raise ValueError("no such set")
        lost = [{"name": v["name"], "size_gb": v["size_gb"], "where": "phone" if v.get("phone") else "PI RECORD"} for v in card["video"] if not v.get("mac")]
        if card.get("audio") and not card["audio"].get("mac"):
            lost.append({"name": "Multitrack audio package", "size_gb": card["audio"]["size_gb"], "where": "PI RECORD"})
        return {"show": show, "title": card["title"], "when": card.get("when") or "", "pi_files": len(self._pi_files_of(show)),
                "phone_files": sum(1 for v in card["video"] if v.get("phone")), "not_copied": lost,
                "not_copied_gb": round(sum(x["size_gb"] for x in lost), 2)}

    def delete_set(self, show: str) -> dict:
        """Delete a set. The Pi's files wait 24 hours in the trash (Undo); the phones are told to delete at once, and a phone that is away is
        cleaned when it next checks in. What is On Computer is never touched. PIN is the server's job."""
        if not isinstance(show, str) or not show or "/" in show or show.startswith(".") or autosend_mod.show_start(show) is None:
            raise ValueError("that is not a set")         # a set is named by the time it began; "Other <day>" groups and stray folders are not deleted this way
        if not self._rec_root():
            raise ValueError("no recording drive: nothing was deleted")
        with self.lock:
            if self.s["show"] and self.show_tag() == show:
                raise ValueError("that set is still recording")
        if self._send.get("running") and self._send.get("show") == show:
            self.stop_send()                          # a send of it must not be copying files that are about to go
        title = autosend_mod.show_title(show)
        for c in self.s.get("archive", {}).values():
            if c.get("id") == show:
                title = c.get("title") or title
        lo, hi = self._show_window(show)
        paths = self._pi_files_of(show)
        if paths and not self.trash.put(paths, "deleted set", show=show):
            raise ValueError("could not move the files to the trash: is the drive plugged in?")
        root = self._rec_root()
        if root:                                      # the emptied folder must not stay in the list
            for dp, _, _ in os.walk(os.path.join(root, show), topdown=False):
                try:
                    os.rmdir(dp)
                except OSError:
                    pass
        with self.lock:
            self.s.setdefault("deleted_sets", {})[show] = {"from": lo, "to": hi, "t": self.now(), "title": title}
            self.s.get("archive", {}).pop(show, None)
            self._lift_hold(show)
            self._save()
        n = 0
        for aid in list(self.registry.ids()):
            age = self.registry.age(aid)
            if age is None or age > OFFLINE_S:
                continue                                   # a phone that is away is told when it checks in; a queued command would wait for the NEXT show
            for c in self._tombstone_cmds(aid):
                self.registry.queue(aid, c); n += 1
        self.log("delete_set", show=show, files=len(paths), phone_deletes=n)
        with self.lock:
            self.changed.notify_all()
        return {"trashed": len(paths), "phone_deletes": n}

    def undo_delete_set(self, show: str) -> str:
        """Put a deleted set's Pi files back (while they are still in the trash). "" = done, else why not. Phone files already deleted stay deleted."""
        for e in self.trash.entries(show):
            if e["reason"] == "deleted set":
                why = self.trash.restore(e["id"])
                if why:
                    return why
        with self.lock:
            (self.s.get("deleted_sets") or {}).pop(show, None)
            self._save()
            self.changed.notify_all()
        self.log("delete_set_undone", show=show)
        return ""

    def deleted_view(self) -> List[dict]:
        """Recently deleted sets, for an Undo row in Files: what is still in the trash and for how long."""
        out = []
        for e in self.trash.entries():
            if e["reason"] != "deleted set":
                continue
            tb = (self.s.get("deleted_sets") or {}).get(e["show"]) or {}
            out.append({"show": e["show"], "title": tb.get("title") or autosend_mod.show_title(e["show"]), "count": e["count"],
                        "gb": round(e["bytes"] / 1e9, 2), "expires_in_s": max(0, round(e["expires"] - self.now()))})
        return out

    def purge_recordings(self):
        """The iPad's "Delete test recordings": every phone deletes its finished files (never the one being written)."""
        with self.lock:
            for aid in self.s["angles"]:
                self.registry.queue(aid, {"cmd": "purge"})   # at once: the phone never deletes the file it is writing
            self.log("purge", angle="all")
            self.changed.notify_all()

    # --- modes ------------------------------------------------------------------------------
    def set_output(self, mode: str):
        if mode not in OUTPUTS:
            raise ValueError("bad output mode")
        with self.lock:
            self.s["output"] = mode; self._save()
            self.engine.set_output(mode)
            self._decide()

    def set_control(self, mode: str):
        if mode not in CONTROLS:
            raise ValueError("bad control mode")
        with self.lock:
            self.s["control"] = mode; self._save()
            self.director.set_mode(mode)
            self.engine.set_control("manual")
            self._decide()

    def set_interval(self, seconds: float):
        with self.lock:
            self.director.set_interval(seconds)           # validates
            self.s["interval"] = float(seconds); self._save()

    def pick(self, aid: str):
        """Tap: on air now. In auto/smart it holds for one interval, then cycling resumes; in manual it stays.
        Under the logo it also wins for one interval. pick("logo") puts the band logo on until a camera is tapped."""
        with self.lock:
            if aid == LOGO and self._quiet() is None:
                raise ValueError("no logo for this band")
            if aid != LOGO and aid in self.s["angles"] and self._kept_out_cam(self.s["angles"][aid]):
                raise ValueError("that camera is kept out of the stream: it only records")
            self.director.tap(aid)
            self.log("logo" if aid == LOGO else "tap", angle=aid)
            self._decide()

    def back(self):
        """Last channel: cut to the camera that was on air before this one (pressing again returns). Refused if there is none or
        it is not available any more."""
        with self.lock:
            prev = self._prev_cam
            if not prev:
                raise ValueError("nothing to go back to yet")
            if prev not in self._available():
                raise ValueError("that camera is not available")
            self.pick(prev)

    def hold(self, aid: str):
        """Finger down on a tile: that angle while held."""
        with self.lock:
            self.director.hold(aid)
            self.log("hold", angle=aid)
            self._decide()

    def release(self, keep: bool = False, angle: Optional[str] = None):
        """Finger up: one finger (angle) or all of them (None, older iPad pages)."""
        with self.lock:
            self.director.release(angle, keep=keep)
            self._decide()

    def set_band(self, band: Optional[str]):
        with self.lock:
            self.s["band"] = band; self._save()
            self._sync_logo()
        self.seed_default_backdrop()

    def reload_assets(self):
        self.assets = assets_mod.scan_all([self.assets_dir, self.made_logos_dir])
        self.shared_files = assets_mod.list_shared(self.shared_dir)
        self._sync_logo()

    def _sources(self) -> List[dict]:
        """This band's backdrop tiles plus the shared ones."""
        return assets_mod.sources(self.assets, self.s["band"], self.shared_files)

    def add_backdrop(self, path: str) -> str:
        """Drag a video onto the Mac window (or Add video…): it is kept whole (a longer one than 10 minutes is cut to its first 10), re-encoded to the stream size as a loop
        clip in this band's loops folder, given a tile photo and added to the band's backdrop set. Runs in the background; state.backdrop.adding says what is being made. Only for a file on this machine."""
        if not self.filters_ok:
            raise ValueError("adding a video from this computer only works in the Mac app")
        band = self.s["band"]
        bd = self.band_dir(band)
        if not bd:
            raise ValueError("pick a band first (Logo and backdrop…), the video is added to its backdrops")
        path = os.path.realpath(str(path or ""))
        if not os.path.isfile(path) or not path.lower().endswith(assets_mod.VIDEO_EXT + assets_mod.PICTURE_EXT + (".heic", ".heif")):
            raise ValueError("that is not a video file")
        stem = re.sub(r"[^\w .\-]", "", os.path.splitext(os.path.basename(path))[0]).strip(" .")[:60] or "Backdrop"
        loops = os.path.join(bd, "loops")
        out, n = os.path.join(loops, stem + ".ts"), 2
        while os.path.exists(out):
            out = os.path.join(loops, f"{stem} {n}.ts"); n += 1
        if self._bd_adding:
            raise ValueError("one video is being added already")
        with self.lock:
            self._bd_adding = stem
            self._bd_busy = f"Adding {stem}… (a few minutes for a long video)"
            self.changed.notify_all()
        def work():
            try:
                ff = getattr(self.engine, "pull_ffmpeg", "ffmpeg")
                src = path
                if path.lower().endswith((".heic", ".heif")):           # ffmpeg cannot read these: the Mac's own converter makes a jpg first
                    src = out[:-3] + ".convert.jpg"
                    subprocess.run(["sips", "-s", "format", "jpeg", path, "--out", src], check=True, capture_output=True, stdin=subprocess.DEVNULL)
                if src.lower().endswith(assets_mod.PICTURE_EXT):
                    secs = assets_mod.PICTURE_SECONDS
                else:
                    try:
                        total = assets_mod._probe_seconds(src, ff)
                    except Exception:
                        total = assets_mod.MAX_VIDEO_SECONDS
                    secs = min(total, assets_mod.MAX_VIDEO_SECONDS)
                    if total > assets_mod.MAX_VIDEO_SECONDS:
                        with self.lock:
                            self._bd_busy = f"Adding {stem}… (cut to its first 10 minutes)"
                            self.changed.notify_all()
                        self.log("backdrop_cut", name=stem, seconds=round(total))
                assets_mod.make_clip(src, out, seconds=secs, ffmpeg=ff, size=self.s.get("size", "1080p"))
                if src != path:
                    os.remove(src)
                assets_mod.make_thumb(out, ff)
                with self.lock:
                    self.reload_assets()
                    ids = list(self._backdrop_set()); new = f"loops/{os.path.basename(out)}"
                    self.s.setdefault("backdrop_set", {})[band or ""] = list(dict.fromkeys(ids + [new])); self._save()
                    self._lib_undo(f"Added {os.path.basename(out)[:-3]}", kind="add", id=new)
                    self.log("backdrop_added", name=os.path.basename(out))
            except Exception as e:
                self.log("backdrop_add_failed", error=str(e)[:200])
                try:
                    os.remove(out)
                except OSError:
                    pass
            finally:
                with self.lock:
                    self._bd_adding = ""
                    self._bd_busy = ""
                    self.changed.notify_all()
        threading.Thread(target=work, daemon=True).start()
        return stem

    # ---- the backdrop library: rename, remove, share with every band, forward-and-back loop (Mac app only: these are files on this Mac) ----
    def _lib_video(self, id: str) -> dict:
        if not self.filters_ok:
            raise ValueError("changing backdrops only works in the Mac app")
        x = next((x for x in self._sources() if x["id"] == str(id)), None)
        if not x or x["kind"] != "video":
            raise ValueError("pick one of the videos you added")
        return x

    def _retarget(self, old: str, new_for) -> None:
        """Rewrite one tile id in every band's backdrop and green screen sets: new_for(band) is the new id, None to drop it, or `old` to leave it."""
        for key in ("backdrop_set", "greenscreen_set"):
            sets = self.s.get(key) or {}
            for band in list(sets):
                if old not in sets[band]:
                    continue
                new = new_for(band)
                ids = [new if i == old else i for i in sets[band] if i != old or new]
                if ids:
                    sets[band] = list(dict.fromkeys(ids))
                else:
                    del sets[band]
        here = new_for(self.s["band"] or "")
        if self._bd_id == old:
            self._bd_id = here
        if getattr(self, "_gs_clip_id", None) == old:
            self._gs_clip_id = here

    def _library_changed(self) -> None:
        """After files moved: rescan, repoint the backdrop and green screen at what exists, and tell the pages."""
        self._save()
        self.reload_assets()
        if self._bd_id is not None and self._bd_id not in [x["id"] for x in self._sources()]:
            self._bd_id = None
        if self._bd_on and self._bd_id is None:
            self._pick_backdrop()
        if (self.s.get("greenscreen") or {}).get("bg") in ("clip", LOGO):
            self._gs_sync_clip()
        self.changed.notify_all()

    def _unique_name(self, folder: str, stem: str) -> str:
        stem = re.sub(r"[^\w .\-]", "", str(stem or "")).strip(" .")[:60]
        if not stem:
            raise ValueError("give it a name")
        name, n = stem, 2
        while os.path.exists(os.path.join(folder, name + ".ts")):
            name = f"{stem} {n}"; n += 1
        return name

    def _move_clip(self, src: str, dest_dir: str, stem: str) -> str:
        """Move a clip and everything that belongs to it to `dest_dir` under a new name; returns the new clip path."""
        os.makedirs(dest_dir, exist_ok=True)
        new = os.path.join(dest_dir, stem + ".ts")
        for f in assets_mod.clip_files(src):
            if f == src:
                dest = new
            elif f.endswith(".jpg"):
                dest = os.path.join(dest_dir, stem + ".jpg")
            else:
                dest = new + f[len(src):]
            os.replace(f, dest)
        return new

    UNDO_S = 300.0                                     # a library change can be taken back for this long (and until the next one)

    def _memberships(self, old: str) -> list:
        """Which sets (backdrop / green screen, per band) list a tile: what an undo puts back."""
        return [(key, band) for key in ("backdrop_set", "greenscreen_set") for band, ids in (self.s.get(key) or {}).items() if old in ids]

    def _lib_undo(self, label: str, **info) -> None:
        self._bd_undo = dict(info, label=label, t=self.now())

    def backdrop_undo_label(self) -> str:
        u = getattr(self, "_bd_undo", None)
        return u["label"] if u and self.now() - u["t"] <= self.UNDO_S else ""

    def undo_backdrop(self) -> str:
        """Take back the last change to the library (an add, a move between this band and every band, a rename or a removal). Returns what was undone."""
        with self.lock:
            u = getattr(self, "_bd_undo", None)
            if not u or self.now() - u["t"] > self.UNDO_S:
                raise ValueError("nothing to undo")
            self._bd_undo = None
            kind, label = u["kind"], u["label"]
            if kind == "share":
                self.share_backdrop(u["id"], not u["shared"], record=False)
                self._restore_memberships(u["was"], u["memberships"])
            elif kind == "rename":
                nid = self.rename_backdrop(u["id"], u["name"], record=False)
                self._restore_memberships(nid, u["memberships"])
            elif kind == "add":
                self.remove_backdrop(u["id"], record=False)
            elif kind == "remove":
                for src, dest in u["files"]:
                    if os.path.exists(src) and not os.path.exists(dest):
                        os.replace(src, dest)
                self.reload_assets()
                if u["id"] in [x["id"] for x in self._sources()]:
                    self._restore_memberships(u["id"], u["memberships"])
            self._library_changed()
            self.log("backdrop_undo", what=kind)
            return label

    def _restore_memberships(self, tile: str, ms: list) -> None:
        for key, band in ms:
            ids = self.s.setdefault(key, {}).setdefault(band, [])
            if tile not in ids:
                ids.append(tile)
        self._save()

    def rename_backdrop(self, id: str, name: str, record: bool = True) -> str:
        with self.lock:
            x = self._lib_video(id)
            folder = os.path.dirname(x["path"])
            if re.sub(r"[^\w .\-]", "", str(name or "")).strip(" .")[:60] == x["name"]:
                return x["id"]
            stem = self._unique_name(folder, name)
            ms = self._memberships(x["id"])
            new = self._move_clip(x["path"], folder, stem)
            nid = ("shared/" if x.get("shared") else "loops/") + os.path.basename(new)
            band = self.s["band"] or ""
            self._retarget(x["id"], (lambda b: nid) if x.get("shared") else (lambda b: nid if b == band else x["id"]))
            if record:
                self._lib_undo(f"Renamed {x['name']} to {stem}", kind="rename", id=nid, name=x["name"], memberships=[m for m in ms if m[1] == band or x.get("shared")])
            self.log("backdrop_renamed", old=x["name"], new=stem)
            self._library_changed()
            return nid

    def remove_backdrop(self, id: str, record: bool = True) -> None:
        """Put a video you added in the Mac's Trash (never deleted for good) and take it out of the sets."""
        with self.lock:
            x = self._lib_video(id)
            os.makedirs(self.trash_dir, exist_ok=True)
            moved, ms = [], self._memberships(x["id"])
            for f in assets_mod.clip_files(x["path"]):
                dest = os.path.join(self.trash_dir, os.path.basename(f))
                n = 2
                while os.path.exists(dest):
                    dest = os.path.join(self.trash_dir, f"{n} " + os.path.basename(f)); n += 1
                os.replace(f, dest)
                moved.append((dest, f))
            band = self.s["band"] or ""
            self._retarget(x["id"], (lambda b: None) if x.get("shared") else (lambda b: None if b == band else x["id"]))
            if record:
                self._lib_undo(f"Moved {x['name']} to the Trash", kind="remove", id=x["id"], files=moved, memberships=ms)
            self.log("backdrop_removed", name=x["name"])
            self._library_changed()

    def share_backdrop(self, id: str, shared: bool, record: bool = True) -> str:
        """Move a video between this band's own backdrops and the ones every band can show."""
        with self.lock:
            x = self._lib_video(id)
            if bool(x.get("shared")) == bool(shared):
                return x["id"]
            band = self.s["band"] or ""
            if shared:
                dest = self.shared_dir
            else:
                bd = self.band_dir(self.s["band"])
                if not bd:
                    raise ValueError("pick a band first")
                dest = os.path.join(bd, "loops")
            stem = self._unique_name(dest, x["name"])
            ms = self._memberships(x["id"])
            new = self._move_clip(x["path"], dest, stem)
            nid = ("shared/" if shared else "loops/") + os.path.basename(new)
            if shared:
                self._retarget(x["id"], lambda b: nid if b == band else x["id"])
            else:
                self._retarget(x["id"], lambda b: nid if b == band else None)
            if record:
                self._lib_undo(f"Moved {stem} to {'every band' if shared else 'this band only'}", kind="share", id=nid, shared=bool(shared), was=x["id"], memberships=ms)
            self.log("backdrop_shared" if shared else "backdrop_unshared", name=stem)
            self._library_changed()
            return nid

    def set_backdrop_bounce(self, id: str, on: bool) -> None:
        """Play a video forward then backward (the loop never jumps), or as a plain loop again. Making it takes a while, in the background."""
        with self.lock:
            x = self._lib_video(id)
            clip, marked = x["path"], os.path.exists(x["path"] + ".bounce")
            if bool(on) == marked:
                return
            if not assets_mod.can_bounce(clip):
                raise ValueError("this one was made to play forward and back; it has no plain version to go back to")
            if self._bd_adding:
                raise ValueError("one video is being worked on already")
            if not on:
                assets_mod.unbounce_clip(clip)
                self.log("backdrop_plain", name=x["name"])
                self.changed.notify_all()
                return
            self._bd_adding = x["name"]
            self._bd_busy = f"Making {x['name']} play forward then backward… (a few minutes for a long video)"
            self.changed.notify_all()
        def work():
            try:
                assets_mod.bounce_clip(clip, getattr(self.engine, "pull_ffmpeg", "ffmpeg"))
                self.log("backdrop_bounced", name=x["name"])
            except Exception as e:
                self.log("backdrop_bounce_failed", error=str(e)[:200])
            finally:
                with self.lock:
                    self._bd_adding = ""
                    self._bd_busy = ""
                    self.changed.notify_all()
        threading.Thread(target=work, daemon=True).start()

    def seed_default_backdrop(self):
        """A band with no loop video gets the bundled generic moving backdrop (made here with ffmpeg, never committed) in its set. Once per band: a removed one stays removed."""
        band = self.s["band"]
        bd = self.band_dir(band)
        old = os.path.join(bd, "loops", "Moving backdrop.ts") if bd else ""
        if self.filters_ok and old and os.path.isfile(old) and not os.path.exists(old + ".bounce"):
            def reverse_too():                 # one made before it played forward then backward
                try:
                    assets_mod.boomerang(old, getattr(self.engine, "pull_ffmpeg", "ffmpeg"))
                except Exception as e:
                    self.log("backdrop_seed_failed", error=str(e)[:200])
            threading.Thread(target=reverse_too, daemon=True).start()
        if not self.filters_ok or not bd or (self.s.get("backdrop_seeded") or {}).get(band or ""):
            return
        if (self.assets.get(band or "") or {}).get("loops"):
            self.s.setdefault("backdrop_seeded", {})[band or ""] = True; self._save(); return
        out = os.path.join(bd, "loops", "Moving backdrop.ts")
        def work():
            try:
                assets_mod.make_default_loop(out, getattr(self.engine, "pull_ffmpeg", "ffmpeg"), self.s.get("size", "1080p"))
                with self.lock:
                    self.s.setdefault("backdrop_seeded", {})[band or ""] = True
                    self.reload_assets()
                    ids = list(self._backdrop_set()); new = "loops/Moving backdrop.ts"
                    self.s.setdefault("backdrop_set", {})[band or ""] = list(dict.fromkeys(ids + [new])); self._save()
                    self.changed.notify_all()
            except Exception as e:
                self.log("backdrop_seed_failed", error=str(e)[:200])
        threading.Thread(target=work, daemon=True).start()

    def _backdrop_set(self) -> List[str]:
        """The band's chosen backdrops (logos and loop videos), like the lights' Favorites. Never empty while the band has any:
        nothing chosen yet = every logo (or every source when it has no logo)."""
        src = [x["id"] for x in self._sources()]
        got = [i for i in (self.s.get("backdrop_set") or {}).get(self.s["band"] or "", []) if i in src]
        if got:
            return got
        logos = [x["id"] for x in self._sources() if x["kind"] == "logo"]
        return logos or src

    def _gs_set(self) -> List[str]:
        """The pictures and videos the green screen may show behind the person: its own choice per band (the same library as the backdrop, overlapping or not);
        nothing chosen yet = the backdrop's set."""
        src = [x["id"] for x in self._sources()]
        got = [i for i in (self.s.get("greenscreen_set") or {}).get(self.s["band"] or "", []) if i in src]
        return got or self._backdrop_set()

    def _gs_sync_clip(self, new: bool = False):
        """Define the engine clip behind the green screen: one random pick of the set (never the same twice in a row when there is a choice), kept until `new`."""
        gset = self._gs_set()
        cur = getattr(self, "_gs_clip_id", None)
        if new or cur not in gset:
            pool = [i for i in gset if i != cur] or gset
            cur = self._rand.choice(pool) if pool else None
            self._gs_clip_id = cur
        x = next((x for x in self._sources() if x["id"] == cur), None)
        if x and x.get("path"):
            self.engine.define(GSBG, "clip", path=x["path"])
        else:
            self.engine.undefine(GSBG)

    def set_greenscreen_set(self, ids):
        """The pictures and videos the green screen may show behind the person (at least one of this band's)."""
        with self.lock:
            src = [x["id"] for x in self._sources()]
            ids = [str(i) for i in (ids or [])]
            if not ids or any(i not in src for i in ids):
                raise ValueError("pick at least one of this band's pictures or videos")
            self.s.setdefault("greenscreen_set", {})[self.s["band"] or ""] = list(dict.fromkeys(ids)); self._save()
            if (self.s.get("greenscreen") or {}).get("bg") in ("clip", LOGO):
                self._gs_sync_clip()
            self.log("greenscreen_set", n=len(ids))
            self.changed.notify_all()

    def _quiet(self) -> Optional[dict]:
        """The backdrop source: the one picked when it last came on, else the first of the set."""
        src = self._sources()
        bset = self._backdrop_set()
        want = self._bd_id if self._bd_id in bset else (bset[0] if bset else None)
        return next((x for x in src if x["id"] == want), None) or (src[0] if src else None)

    def _pick_backdrop(self):
        """A random one of the set, never the one shown last time when there is a choice (2026-11-19)."""
        bset = self._backdrop_set()
        if not bset:
            return
        pool = [i for i in bset if i != self._bd_id] or bset
        new = self._rand.choice(pool)
        if new != self._bd_id or self._quiet() is None or self._quiet()["id"] != new:
            self._bd_id = new
            self._sync_logo()
            self.log("backdrop", source=new)

    def _ffmpeg_test_clip(self, path: str):
        """A looping test pattern clip (colour bars, grid, moving clock) made once with ffmpeg."""
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30", "-t", "6", "-c:v", "libx264",
                        "-preset", "ultrafast", "-g", "30", "-bf", "0", "-sc_threshold", "0", "-b:v", "5M", "-pix_fmt", "yuv420p",
                        "-f", "mpegts", path], check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def set_test_tvs(self, on: bool):
        """Put a test pattern on the TVs (to check cables, overscan and which screen is which) for up to a minute. Only between
        shows: it would replace the program."""
        with self.lock:
            if not on:
                self._test_until = 0.0
                self._decide(); return
            if self._streaming():
                raise ValueError("switch to Logo first: the test pattern replaces the program")
            path = os.path.join(os.path.dirname(os.path.abspath(self.path)), "testpattern.ts")
            if not os.path.isfile(path):
                try:
                    self.make_test_clip(path)
                except (OSError, subprocess.SubprocessError) as e:
                    raise ValueError("could not make the test pattern (is ffmpeg installed?)")
            self.engine.define(TEST_PATTERN, "clip", path=path)
            self._test_until = self.now() + TEST_PATTERN_S
            self._decide()

    def set_film_access(self, on: bool, no_code: bool = False):
        """Filming: Closed (new guests wait for it; those filming carry on), Open with the code (the QR carries it, 2026-11-19), or
        Open with no code (2026-11-22): anyone on the Wi-Fi, or a network bridged to it, films from a bare link. The internet always
        needs the code, so one is made when there is none, and it is kept."""
        with self.lock:
            if on and not self.s.get("film_code"):
                self.s["film_code"] = secrets.token_hex(3)[:6]
            if on:
                self.s["film_no_code"] = bool(no_code)
            self.s["guests_open"] = bool(on); self._save(); self.changed.notify_all()

    def set_view_access(self, v: str, value: Optional[str] = None):
        """Viewing (2026-12-06, the owner): Closed, Open with a code, or Open with no code. Separate from Filming: its own setting
        and its own code (made when there is none, kept after). Closed also shuts the internet's viewers; the code and open steps
        govern the Wi-Fi (the internet's viewers have the Internet control's own code)."""
        if v not in VIEW_ACCESS:
            raise ValueError("viewing is closed, code or open")
        with self.lock:
            val = (value or "").strip()
            if val and not CODE_RE.fullmatch(val):
                raise ValueError("the code can be letters, digits and _ (up to 64)")
            if v == "code" and (val or not self.s.get("view_code")):
                self.s["view_code"] = val or secrets.token_hex(3)[:6]
            self.s["view_access"] = v; self._save(); self.changed.notify_all()

    def view_code_ok(self, code) -> bool:
        c = self.s.get("view_code") or ""
        code = str(code or "")
        return bool(c) and len(code) <= CODE_MAX_LEN and hmac.compare_digest(code.encode(), c.encode())

    def set_watch_access(self, v: str):
        """Watching from the internet (through the public door): off, with the code, or open to anyone with the link."""
        if v not in WATCH_ACCESS:
            raise ValueError("watching is off, code or open")
        with self.lock:
            self.s["watch_access"] = v; self._save(); self.changed.notify_all()

    def access(self, remote: bool) -> dict:
        """What the Film/Watch menu page is told: can it offer Watch (open / code / off) and Film (code / off)."""
        if remote and not self.public_open():
            return {"watch": "off", "film": "off"}
        open_ = self.s.get("film_open") or (self.s.get("film_no_code") and not remote)
        film = ("open" if open_ else "code") if self.s.get("guests_open", True) else "off"
        watch = self.s.get("watch_access", "off") if remote else "open"
        return {"watch": watch, "film": film}

    def watcher_hello(self, wid: str, name: str, remote: bool):
        """A watch page is open (it says so every 5 s). Its name is the one the guest gave on the menu page."""
        if not WATCHER_ID.fullmatch(str(wid or "")):
            raise ValueError("bad watcher id")
        with self.lock:
            t = self.now()
            self._watchers = {k: v for k, v in self._watchers.items() if t - v["at"] < WATCHER_S}
            if wid not in self._watchers and len(self._watchers) >= WATCHERS_MAX:
                raise ValueError("too many watchers")
            clean = "".join(c for c in str(name or "") if c not in "<>&\"'`\\")[:24].strip()
            self._watchers[wid] = {"name": clean or "Someone", "remote": bool(remote), "at": t}

    def watchers(self) -> dict:
        t = self.now()
        live = [v for v in self._watchers.values() if t - v["at"] < WATCHER_S]
        return {"count": len(live), "list": sorted(({"name": v["name"], "remote": v["remote"]} for v in live), key=lambda x: x["name"].lower())}

    def set_guests_open(self, on: bool):
        """Close the film link to new guests (those already in carry on) or open it again."""
        with self.lock:
            self.s["guests_open"] = bool(on); self._save(); self.changed.notify_all()

    def set_film_code(self, on: bool, value: Optional[str] = None):
        """Film link: open (as before) or needs a code that the QR carries. Turning it on makes a fresh code every time,
        or uses the one given (the show's own word, e.g. "ilovetone": letters, digits and underscore, up to 64). With no code
        there is nothing to let internet guests in with, so the public door closes too."""
        with self.lock:
            v = (value or "").strip()
            if on and v and not CODE_RE.fullmatch(v):
                raise ValueError("the code can be letters, digits and _ (up to 64)")
            self.s["film_code"] = (v or secrets.token_hex(3)[:6]) if on else ""
            self._clear_code_lock()
            if not on and self.s.get("public_open"):
                self.set_public(False)
            self._save(); self.changed.notify_all()

    def _clear_code_lock(self):
        with self._code_lock:
            self._code_fails = []; self._code_lock_until = -1e9

    def public_open(self) -> bool:
        return bool(self.s.get("public_open"))

    # --- the relay for internet guests (Cloudflare TURN) -------------------------------------------------------------------
    def turn_capped(self) -> bool:
        return bool(self.turn) and float(self.s.get("turn_gb") or 0.0) >= TURN_CAP_GB

    def turn_view(self) -> dict:
        return {"on": bool(self.turn), "gb": round(float(self.s.get("turn_gb") or 0.0), 1), "cap": TURN_CAP_GB, "capped": self.turn_capped(),
                "guests": len(self._ice)}

    def guest_ice(self, aid: str, ip: str) -> Optional[dict]:
        """Relay credentials for one admitted internet guest ({"iceServers": [...]}), minted once and kept until they leave. None for anyone
        else: Wi-Fi guests (they never need the relay), strangers, a closed door, an used-up allowance, no Cloudflare key on this machine."""
        with self.lock:
            a = self.s["angles"].get(aid) or {}
            if not (self.turn and a.get("guest") and a.get("remote") and self.public_open() and self.guest_admitted(aid, ip)) or self.turn_capped():
                return None
            if aid in self._ice and self.now() - self._ice_at.get(aid, 0.0) < TURN_TTL_S - 1800:
                return self._ice[aid]
            old = self._ice.get(aid)
            client = self.turn
        try:
            ice = client.mint(TURN_TTL_S)                  # a network call: never under the lock
        except Exception:
            self.log("turn", ok=False)
            return None
        with self.lock:
            if aid not in self.s["angles"] or not self.public_open() or self.turn_capped() or (aid in self._ice and self._ice[aid] is not old):
                self._revoke_async(ice)                       # left, the door closed, the cap was hit, or a parallel call got there first
                return self._ice.get(aid) if aid in self._ice and aid in self.s["angles"] and self.public_open() and not self.turn_capped() else None
            self._ice[aid] = ice; self._ice_at[aid] = self.now()
            if old:
                self._revoke_async(old)
            self.log("turn", angle=aid, ok=True)
            return ice

    def _revoke_async(self, ice: Optional[dict]):
        from . import turn as turn_mod
        user, client = turn_mod.username_of(ice or {}), self.turn
        if not (user and client):
            return
        if self.turn_sync:
            client.revoke(user)
        else:
            threading.Thread(target=client.revoke, args=(user,), daemon=True).start()

    def _turn_release(self, aid: str):
        self._ice_at.pop(aid, None)
        self._revoke_async(self._ice.pop(aid, None))      # a guest who leaves, is kicked or is dropped has no relay any more

    def _turn_account(self):
        """Each tick: the relay's use so far this month (estimated from guests x time), saved as it grows; the door closes itself at the cap."""
        t = self.now(); last, self._turn_t = self._turn_t, t
        month = time.strftime("%Y-%m", time.gmtime(self.wall()))
        have = self.s.get("turn_month") or ""
        if month != have and month >= "2025-01" and month > have:     # only forwards: the Pi has no battery clock, a boot before NTP must not zero the count
            self.s["turn_month"], self.s["turn_gb"], self._turn_saved_gb = month, 0.0, 0.0
        if last is None or not self._ice:
            return
        self.s["turn_gb"] = float(self.s.get("turn_gb") or 0.0) + min(t - last, 5.0) * len(self._ice) * TURN_GUEST_MBPS / 8.0 / 1000.0
        if self.turn_capped() and self.public_open():
            self.log("turn", capped=True)
            self.set_public(False)
        if self.s["turn_gb"] - self._turn_saved_gb >= 1.0 or self.turn_capped():
            self._turn_saved_gb = self.s["turn_gb"]; self._save()

    def set_public(self, on: bool):
        """The master switch for the steezysound door (anything that arrives through the tunnel). Never touches the Wi-Fi or a bridged
        network. On: a code is always needed (one is made if none is set). Off: the internet guests are dropped now, and only them."""
        with self.lock:
            on = bool(on)
            if on and self.turn_capped():
                raise ValueError("this month's internet relay allowance is used up")
            if on and not self.s.get("film_code"):
                self.s["film_code"] = secrets.token_hex(5)[:10]
            self.s["public_open"] = on
            self._clear_code_lock()
            if not on:
                for aid in [g for g in self._guests() if self.s["angles"][g].get("remote")]:
                    self._drop_guest(aid)
            self._save(); self.changed.notify_all()

    def internet(self) -> str:
        """Which step of the Internet control is on (see INTERNET_MODES)."""
        if not self.public_open():
            return "off"
        if self.s.get("film_open"):
            return "open"
        return "watch_open" if self.s.get("watch_access") == "open" else "code"

    def set_internet(self, mode: str):
        """The Internet control. Off closes the door (internet guests dropped, as set_public). The others open it with a code made if
        there is none; "open" also lets anyone film without it, on the Wi-Fi too (the code is kept for when it closes again)."""
        if mode not in INTERNET_MODES:
            raise ValueError("internet is off, open, code or watch_open")
        with self.lock:
            if mode != "off" and self.turn_capped():
                raise ValueError("this month's internet relay allowance is used up")      # before anything changes
            if mode == "off":
                self.s["film_open"] = False
                self.set_public(False)
                return
            self.s["film_open"] = mode == "open"
            self.s["watch_access"] = "code" if mode == "code" else "open"
            self.set_public(True)

    def code_locked(self) -> bool:
        return self.now() < self._code_lock_until

    def guest_admitted(self, aid: str, ip: str) -> bool:
        """Is this a guest already in the show, calling from the address it joined from? (It keeps going while a lockout holds strangers out.)"""
        with self.lock:
            return bool((self.s["angles"].get(aid) or {}).get("guest")) and self._client_ip.get(aid) == ip

    def film_code_ok(self, code, remote: bool = False, admitted: bool = False) -> bool:
        """Is this the show code? No code set means open on the Wi-Fi, but never through the tunnel (remote). Wrong guesses from the
        INTERNET are counted together: past CODE_FAILS in a minute every internet check fails for CODE_LOCK_S, even with the right code,
        so a short word can't be brute-forced from many addresses. The Wi-Fi and guests already in (admitted) are never locked out, and
        wrong codes from the Wi-Fi (old pages after a code change) never count."""
        if self.s.get("film_open") and (self.public_open() or not remote):   # Internet: "anyone films, no code"
            return True
        if self.s.get("film_no_code") and not remote:                        # Filming: "Open, no code" (the Wi-Fi only)
            return True
        c = self.s.get("film_code") or ""
        if not c:
            return not remote
        code = str(code or "")
        right = len(code) <= CODE_MAX_LEN and hmac.compare_digest(code.encode(), c.encode())
        if not remote:
            return right
        now = self.now()
        with self._code_lock:
            if now < self._code_lock_until:
                return right and admitted
            if right:
                return True
            self._code_fails = [t for t in self._code_fails if now - t < CODE_WINDOW_S] + [now]
            if len(self._code_fails) >= CODE_FAILS:
                self._code_lock_until = now + CODE_LOCK_S; self._code_fails = []
                self.log("code", locked=True)
            return False

    def set_backdrop_set(self, ids):
        """The backdrops this band can show (at least one). If the one on now is taken out, another from the set comes on."""
        with self.lock:
            src = [x["id"] for x in self._sources()]
            ids = [str(i) for i in (ids or [])]
            if not ids or any(i not in src for i in ids):
                raise ValueError("pick at least one of this band's backdrops")
            self.s.setdefault("backdrop_set", {})[self.s["band"] or ""] = list(dict.fromkeys(ids)); self._save()
            if self._bd_id not in ids:
                self._bd_id = None
                if self._bd_on:
                    self._pick_backdrop()
                else:
                    self._sync_logo()
            self.log("backdrop_set", n=len(ids))
            self.changed.notify_all()

    def set_audio_delay(self, ms) -> int:
        """How late the show's sound plays, to line it up with the cameras. 0 by default and not on the iPad (the owner, 2026-11-24: the mux
        held the picture back as long as the sound, 0.6 s); POST /api/audio_delay {"ms": N} if a show needs it."""
        if isinstance(ms, bool) or not isinstance(ms, (int, float)) or not (0 <= ms <= 3000):
            raise ValueError("delay must be 0-3000 ms")
        with self.lock:
            self.s["audio_delay_ms"] = int(ms); self._save()
            relay = getattr(self.engine, "show_audio", None)
            if relay is not None:
                relay.set_delay(int(ms))
            self.changed.notify_all()
            return int(ms)

    def set_quiet_mute(self, on: bool):
        """Whether the show's sound fades out in the quiet (with the backdrop). Off for a band that talks between songs."""
        with self.lock:
            self.s["quiet_mute"] = bool(on); self._save()
            self.log("quiet_mute", on=bool(on))
            self._gate_sound()
            self.changed.notify_all()

    def _gate_sound(self):
        """The show's sound follows the quiet: muted while the backdrop's quiet holds, open the moment the band plays. A short pause in
        the lights' feed rides through like the backdrop does; no word from them for longer is never quiet (the sound comes back)."""
        relay = getattr(self.engine, "show_audio", None)
        if relay is not None and hasattr(relay, "set_quiet"):
            relay.set_quiet(bool(self.silence.silent) and bool(self.s.get("quiet_mute", True)))

    LIGHTS_GAIN_DB = 20.0       # the lights' fixed input gain, applied before their quiet line is judged (the same number showaudio assumes)

    def _relay_quiet(self) -> Optional[float]:
        """Seconds since the show's incoming sound last passed the quiet line, from the show-sound relay (None: no sound arriving, or no relay).
        Also hands the relay the line: the lights' sound_floor when they say it, else the last one it was given.
        2026-12-03 (the owner: the threshold has to be PRE gain, the varying gain would mess it up): the line is judged HERE on the raw held peak
        lifted by the lights' fixed gain only, never by the auto gain; the relay's own clock (which still follows the auto gain) is only
        the fallback for a relay that does not report its held peak. The held peak is a 1 s window, so the quiet starts up to 1 s late."""
        relay = getattr(self.engine, "show_audio", None)
        if relay is None or not hasattr(relay, "silent_for"):
            return None
        m = getattr(self.audio, "meter", None) or {}
        if m.get("floor") is not None:
            relay.floor = float(m["floor"])
        own = relay.silent_for()
        peak = relay.status().get("level_peak") if hasattr(relay, "status") else None
        if own is None or peak is None:
            self._rq_at = None
            return own
        now = self.now()
        if self._rq_at is None or peak * 10 ** (self.LIGHTS_GAIN_DB / 20.0) > float(getattr(relay, "floor", 0) or 0):
            self._rq_at = now
        return max(0.0, now - self._rq_at)

    def _meter_state(self) -> Optional[dict]:
        """The quiet meter the control room draws. Sound in is the RAW input (no gain at all), and the quiet line is drawn on that same raw
        scale: raw_db and line_db in dBFS. `level` and `floor` stay in the lights' units (the shared slider and the line it moves): level is
        the raw held peak lifted by the lights' fixed gain, the number the quiet line is judged on. The lights' kick/snare numbers ride along
        when they are there; with no lights at all the relay's level and line are enough."""
        m = getattr(self.audio, "meter", None)
        relay = getattr(self.engine, "show_audio", None)
        st = relay.status() if relay is not None and hasattr(relay, "status") else {}
        if st.get("silent_for") is None:
            return self._with_raw_db(m, None)
        base = dict(m) if m else {"kick": 0, "snare": 0, "max": 20000, "floor": int(getattr(relay, "floor", 5000))}
        peak = st.get("level_peak")
        if peak is None:
            peak = int(st.get("level_raw") or 0)
        base["level"] = int(peak * 10 ** (self.LIGHTS_GAIN_DB / 20.0))
        return self._with_raw_db(base, peak)

    def _with_raw_db(self, m, raw_peak):
        if m is None:
            return None
        out = dict(m)
        g = self.LIGHTS_GAIN_DB
        def db(v):
            return round(20 * math.log10(v / 32767.0), 1) if isinstance(v, (int, float)) and v > 0 else -120.0
        lights = out["level"] if out.get("level") is not None else max(out.get("kick") or 0, out.get("snare") or 0)
        out["raw_db"] = db(raw_peak) if raw_peak is not None else (db(lights) - g if lights else -120.0)
        out["line_db"] = db(out.get("floor")) - g if out.get("floor") else -120.0
        return out

    DESK_QUIET_S = 5.0          # no mixer packets this long during a show: the the mixer's USB is out (or the lights' audio stopped)
    LOW_WINDOW_S = 10.0         # the show sound's loudest peak over this long...
    LOW_MARGIN = 2.0            # ...under this many times the quiet line (+6 dB, both after the lights' fixed gain) = too low: it keeps going "quiet"

    def audio_check(self) -> Optional[dict]:
        """During a show: are the desk's channels arriving, and is the show sound loud enough? Plain words for the main screen
        (2026-11-24: two shows went by with the mixer unplugged and nothing said so). None when no show is on."""
        if not self.s["show"]:
            self._ac = None
            return None
        now = self.now()
        ac = getattr(self, "_ac", None) or {"rx": None, "rx_at": now, "peaks": []}
        self._ac = ac
        out = {}
        mt = self.multitrack
        card, width = self._input_in_use()
        if card and width <= 2:
            mt = None                     # a 2-channel input (USB Aux): no mixer channels to wait for (2026-12-02)
        if mt is not None:
            st = mt.status()
            if st.get("received") != ac["rx"]:
                ac["rx"], ac["rx_at"] = st.get("received"), now
            ch = st.get("channels") or []
            n = ch if isinstance(ch, int) else len(ch)
            if st.get("stopped"):
                out["desk"] = {"ok": False, "text": f"mixer channels stopped: {st['stopped']}"}
            elif not st.get("received"):
                pass                      # nothing has ever arrived: nothing is plugged in, which is not a fault to shout about (2026-12-03)
            elif now - ac["rx_at"] >= self.DESK_QUIET_S:
                out["desk"] = {"ok": False, "text": "mixer channels stopped arriving: is its USB still plugged into the Pi?"}
            else:
                gaps = st.get("gaps") or 0
                out["desk"] = {"ok": True, "text": f"mixer: {n} channels recording" + (f" ({gaps} tiny gaps)" if gaps else "")}
        relay = getattr(self.engine, "show_audio", None)
        if relay is not None:
            rs = relay.status()
            floor = float(getattr(relay, "floor", 0) or 0)
            ac["peaks"] = [(t, v) for t, v in ac["peaks"] if now - t <= self.LOW_WINDOW_S] + [(now, int(rs.get("level_raw") or 0))]
            pk = max(v for _, v in ac["peaks"])
            db = round(20 * math.log10(pk / 32767.0), 1) if pk > 0 else None
            full = now - ac["peaks"][0][0] >= self.LOW_WINDOW_S - 1
            if not rs.get("source"):
                out["sound"] = {"ok": False, "db": db, "text": "No show sound in the video (the audio interface's sound is not reaching it)"}
            elif full and floor and pk * 10 ** (self.LIGHTS_GAIN_DB / 20.0) < floor * self.LOW_MARGIN:      # judged like the quiet line: after the lights' fixed gain (2026-12-03)
                if card and width <= 2:
                    what = f"turn up what goes into {card}"
                else:
                    a = audio_map_mod.stream_channels(self.audio_map())
                    what = f"turn up what {card or 'the mixer'} sends to USB {'-'.join(str(c) for c in a)}"
                out["sound"] = {"ok": False, "db": db, "text": f"Show sound very low ({db} dB): {what}"}
            else:
                out["sound"] = {"ok": True, "db": db, "text": "Show sound OK" + (f" ({db} dB)" if db is not None else "")}
        return out

    def _input_in_use(self):
        """(name, channels) of the audio input the lights listen to, from their /state; ("", 0) when they do not say."""
        m = getattr(self.audio, "meter", None) or {}
        return str(m.get("card") or ""), int(m.get("card_channels") or 0)

    def _sound_state(self) -> dict:
        relay = getattr(self.engine, "show_audio", None)
        if relay is None:
            return {"on": False, "delay_ms": self.s.get("audio_delay_ms", 0), "quiet_mute": bool(self.s.get("quiet_mute", True))}
        st = dict(relay.status(), on=True, quiet_mute=bool(self.s.get("quiet_mute", True)))
        card, width = self._input_in_use()
        if card and width <= 2:
            st["input"] = card                    # what the Sound sheet names as the show's sound (2026-12-02)
        else:
            st["input"] = "%s channels %s" % (card or "Mixer", "+".join(str(c) for c in audio_map_mod.stream_channels(self.audio_map())))
        mux = getattr(self.engine, "mux", None)
        if mux is not None and hasattr(mux, "status"):             # diagnostics (2026-11-29): where the program's sound is lost on its way out
            st["mux"] = mux.status()
            st["sinks_dropped"] = {k: s.dropped for k, s in getattr(self.engine, "sinks", {}).items() if s.thread is not None}
        return st

    def set_threshold(self, value) -> float:
        """The quiet threshold, shared with the lights: it IS their silence line (one number, one detector, both iPads)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not (1 <= value <= 32767):
            raise ValueError("threshold must be 1-32767")
        setter = getattr(self.audio, "set_floor", None)
        if setter is None:
            raise ValueError("the lights are not connected")
        try:
            got = setter(value)
        except Exception as e:
            raise ValueError("the lights did not take it: %s" % (e,))
        self.log("threshold", value=got)
        return got

    def usb_cam_port(self):
        """The hub port the USB camera was last seen on, ('2-2.3', 4), kept so a camera that does not come up after a reboot can have that
        port power-cycled (vsapp/webcam.py Scanner)."""
        p = self.s.get("usb_cam_port")
        return (str(p[0]), int(p[1])) if isinstance(p, (list, tuple)) and len(p) == 2 else None

    def set_usb_cam_port(self, port):
        with self.lock:
            self.s["usb_cam_port"] = [port[0], int(port[1])]; self._save()
            self.log("usb_cam_port", port=f"{port[0]} port {port[1]}")

    def recording_now(self) -> bool:
        rs = getattr(self.engine, "record_status", None)
        return bool(rs().get("recording")) if rs else False

    def hdmi_mode(self) -> str:
        m = self.s.get("hdmi_mode")
        return m if m in ("auto", "on", "off") else ("on" if self.s.get("hdmi_force") else "auto")

    def set_hdmi_mode(self, mode: str):
        """The Stream sheet's HDMI switch: auto (when a TV is detected), on (always), off (never: no player, no CPU)."""
        if mode not in ("auto", "on", "off"):
            raise ValueError("mode must be auto, on or off")
        with self.lock:
            self.s["hdmi_mode"] = mode; self.s["hdmi_force"] = mode == "on"; self._save()
            self.engine.hdmi_mode = mode
            self.log("hdmi_mode", mode=mode)
            self.changed.notify_all()

    def set_hdmi_force(self, on: bool):
        """The Stream sheet's switch: keep the Pi's HDMI player running even when no TV is detected."""
        with self.lock:
            self.s["hdmi_force"] = bool(on); self._save()
            self.engine.hdmi_force = bool(on)
            self.log("hdmi_force", on=bool(on))
            self.changed.notify_all()

    def set_auto_backdrop(self, on: bool):
        """The Auto-backdrop switch: the backdrop comes on by itself in the quiet, in every mode (like the lights' Auto Dim)."""
        with self.lock:
            self.s["auto_backdrop"] = bool(on); self._save()
            self.director.set_auto_backdrop(bool(on))
            self.log("auto_backdrop", on=bool(on))
            self._decide()
            self.changed.notify_all()

    GS_DEFAULT = {"camera": "", "bg": "color", "bg_color": "#203040", "key": "#00FF00", "similarity": 0.2, "blend": 0.1}

    def greenscreen_state(self) -> dict:
        c = dict(self.GS_DEFAULT); c.update(self.s.get("greenscreen") or {})
        c["blend"] = gs_mod.clamp(c["blend"], gs_mod.BLEND_MIN, gs_mod.BLEND_MAX)      # an older, wider saved Soft edge comes down to the new maximum
        c["camera"] = "*"                                                               # every camera is keyed: there is no camera to pick
        if c.get("bg") == LOGO:
            c["bg"] = "clip"                                                            # the old "Backdrop" choice is now "Picture or video" with its own set
        return {"available": self.filters_ok, "on": bool(getattr(self, "_gs_on", False)), **c, "set": self._gs_set(), "can_add": self.filters_ok,
                "notice": getattr(self, "gs_notice", "")}

    def set_greenscreen(self, body: dict):
        """The Green screen row: the chosen camera is keyed over another source or a flat colour on the stream (never in recordings). Settings are saved
        (the colour and sliders); `on` is not: it is off when the app starts. Raises ValueError for anything it cannot use."""
        if not self.filters_ok:
            raise ValueError("green screen is not available on this machine")
        cur = self.greenscreen_state()
        cam = "*"                                       # every live camera is keyed (the background camera never keys onto itself)
        bg = str(body.get("bg", cur["bg"]) or "color")
        key = gs_mod.clean_hex(body.get("key", cur["key"]))
        bgc = gs_mod.clean_hex(body.get("bg_color", cur["bg_color"]))
        sim = gs_mod.clamp(body.get("similarity", cur["similarity"]), gs_mod.SIM_MIN, gs_mod.SIM_MAX)
        blend = gs_mod.clamp(body.get("blend", cur["blend"]), gs_mod.BLEND_MIN, gs_mod.BLEND_MAX)
        on = bool(body.get("on", cur["on"]))
        known = set(self.s["angles"])
        if bg != "color" and bg not in known and bg != "clip":
            raise ValueError("no such background")
        with self.lock:
            self._gs_on = on
            self.s["greenscreen"] = {"camera": cam, "bg": bg, "bg_color": "#" + bgc[2:], "key": "#" + key[2:], "similarity": sim, "blend": blend}
            self._save()
            self.log("greenscreen", on=on, camera=cam, bg=bg)
            self._gs_lost_since = None
            self.gs_notice = ""
            self.director.set_kept_out(self._kept_out())
            fn = getattr(self.engine, "set_greenscreen", None)
            if fn is not None:
                if bg == "clip":
                    self._gs_sync_clip(new=not getattr(self, "_gs_clip_id", None))
                fn({"on": on, "camera": cam, "bg_source": None if bg == "color" else (GSBG if bg == "clip" else bg), "bg_color": bgc, "key": key, "similarity": sim, "blend": blend})
            self.changed.notify_all()

    GS_LOST_S = 3.0      # a background gone this long turns the effect off (a phone's Wi-Fi blinks for a second or two)

    def _gs_bg_lost(self) -> bool:
        """Is the green screen's background gone: its camera not here, or no picture/video to play?"""
        bg = (self.s.get("greenscreen") or {}).get("bg", "color")
        if bg == "color":
            return False
        if bg in ("clip", LOGO):
            return not any(x["id"] in self._gs_set() and x.get("path") for x in self._sources())
        a = self.s["angles"].get(bg)
        if a is None:
            return True
        if a.get("guest") or not a.get("usb"):
            v = self.registry.view(bg, False, "idle", a.get("tilt_zero", 0.0))
            return v is None or bool(v.get("offline"))
        return bool(a.get("missing"))

    def _gs_check_bg(self):
        """Turn the green screen off (and say so) when its background has been lost for GS_LOST_S, instead of holding a still picture. It stays off."""
        if not getattr(self, "_gs_on", False) or not self._gs_bg_lost():
            self._gs_lost_since = None
            return
        t = self.now()
        since = getattr(self, "_gs_lost_since", None)
        if since is None:
            self._gs_lost_since = t
        elif t - since >= self.GS_LOST_S:
            self._gs_lost_since = None
            self._gs_on = False
            self.log("greenscreen_lost", bg=(self.s.get("greenscreen") or {}).get("bg"))
            fn = getattr(self.engine, "set_greenscreen", None)
            if fn is not None:
                c = self.greenscreen_state()
                fn({"on": False, "camera": "*", "bg_source": None, "bg_color": "0x" + c["bg_color"][1:], "key": "0x" + c["key"][1:],
                    "similarity": c["similarity"], "blend": c["blend"]})
            self.director.set_kept_out(self._kept_out())
            self.gs_notice = "Green screen turned off: its background is gone"
            self.changed.notify_all()

    def stream_out(self) -> "streamout_mod.StreamOut":
        """Stream out to up to two RTMP/RTMPS destinations (vsapp/streamout.py). Made on first use; every destination starts off."""
        so = getattr(self, "_streamout", None)
        if so is None:
            so = self._streamout = streamout_mod.StreamOut()
        return so

    def set_stream_out(self, body: dict):
        """The Settings sheet's Stream out row i: name, URL, a new key (never sent back) and the Go live switch. Keys are never logged."""
        i = body.get("i")
        if not isinstance(i, int) or isinstance(i, bool):
            raise ValueError("bad destination")
        for k in ("name", "url", "key"):
            if body.get(k) is not None and not isinstance(body[k], str):
                raise ValueError(f"bad {k}")
        on = body.get("enabled")
        with self.lock:
            so = self.stream_out()
            so.update(i, name=body.get("name"), url=body.get("url"), key=body.get("key") or None,
                      enabled=None if on is None else bool(on))
            fn = getattr(self.engine, "set_stream_out", None)
            if fn is not None:
                fn(so.command(getattr(self.engine, "pull_ffmpeg", "ffmpeg")))
            self.log("stream_out", dest=so.dests[i]["name"], live=so.dests[i]["enabled"])
            self.changed.notify_all()

    def stream_out_view(self) -> dict:
        sinks = getattr(self.engine, "sinks", None) or {}
        return self.stream_out().public(sinks.get("rtmp"))

    def set_fade(self, on: bool):
        """Fade cuts: every cut crossfades from the outgoing camera over about a second (stream only, Mac only; off when the app starts)."""
        if not self.filters_ok:
            raise ValueError("fade is not available on this machine")
        with self.lock:
            self._fade_on = bool(on)
            self.log("fade", on=bool(on))
            fn = getattr(self.engine, "set_fade", None)
            if fn is not None:
                fn(bool(on))
            self.changed.notify_all()

    def _filter_params(self, fid: str) -> dict:
        return filters_mod.params(fid, (self.s.get("filters") or {}).get(fid))

    def set_filter(self, fid: Optional[str]):
        """The Filters row on the director page: one live effect on the stream (never on recordings), or None for none. Tapping the one that is on turns it off (a pulse that is not
        "Always on" begins again instead). It is not saved as on: filters are off when the app starts, only their settings are kept."""
        if not self.filters_ok:
            raise ValueError("filters are not available on this machine")
        if fid is not None and fid not in filters_mod.BY_ID:
            raise ValueError("no such filter")
        with self.lock:
            self.log("filter", id=fid)
            fn = getattr(self.engine, "set_filter", None)
            if fn is not None:
                if self.beat_listener is not None:
                    fn(fid, self._filter_params(fid) if fid is not None else None, beat=True)      # the pulsing filters wait for the music's beat
                else:
                    fn(fid, self._filter_params(fid) if fid is not None else None)
            self.changed.notify_all()

    def start_beat(self) -> bool:
        """Pulses on the music's beat (vsapp/beatpulse.py): the beat detector listens to the show sound the relay receives. Mac only (with the filters); False when there is no
        show sound relay or no numpy, and then the pulsing filters stay tap-to-pulse."""
        relay = getattr(self.engine, "show_audio", None)
        if not self.filters_ok or relay is None or self.beat_listener is not None:
            return self.beat_listener is not None
        tap = beatpulse_mod.BeatTap(self._beat_pulse)
        if not tap.start():
            self.log("beat_off", why=tap.error)
            return False
        self.beat_listener = relay.beat_tap = tap
        self.engine.look_beat = self._look_beat          # the looks (Soft glow, Sparks) glow on it too
        return True

    def _look_beat(self):
        """(the beat's position 0..1 or None when it is not found, how loud 0..1) for the looks' feeder thread; never raises."""
        try:
            det = self.beat_listener.det
            return det.beat_phase(), min(1.0, max(0.0, float(det.level)))
        except Exception:
            return None, 0.0

    def _beat_pulse(self, seconds: float):
        fn = getattr(self.engine, "pulse_filter", None)
        if fn is not None:
            fn(seconds)

    def _beat_state(self) -> Optional[dict]:
        """For the Filters row: None when pulses are by tap; else how often they pulse and whether the music's beat is found."""
        b = self.beat_listener
        if b is None:
            return None
        mi = self.beat_input
        return {"locked": bool(b.locked), "bpm": round(b.bpm, 1) if b.bpm else None, "source": "lights" if self._relay_sound() else (mi.name if mi else None),
                "problem": None if (mi and mi.name) or self._relay_sound() or not self.beat_wanted() else (self._mic_error or "waiting for a sound input")}

    def _relay_sound(self) -> bool:
        """The show sound from the lights is arriving."""
        r = getattr(self.engine, "show_audio", None)
        return bool(r is not None and r.packets and r.clock() - r.last_packet < 3.0)

    def beat_wanted(self) -> bool:
        """An effect that follows the music is on: a pulsing one waiting for its beat, or a look (Soft glow, Sparks)."""
        return (getattr(self.engine, "beat_filter", None) is not None or bool(getattr(self.engine, "look_on", lambda: False)())
                or bool(getattr(self.engine, "swell_on", lambda: False)()))

    def _beat_input_sync(self):
        """Called every tick. While an effect that follows the music is on and no lights sound is arriving, listen to what this Mac plays (the app's Computer output helper), and
        to the microphone when that is refused or not there; stop listening when it is not needed. Opened off this thread (macOS may ask for permission); never at launch."""
        if self.beat_listener is None:
            return
        need = self.beat_wanted() and not self._relay_sound()
        mi = self.beat_input
        if need and mi is None and not self._mic_opening:
            self._mic_opening = True
            threading.Thread(target=self._mic_open, daemon=True, name="beat-input").start()
        elif not need and mi is not None:
            self.beat_input = None
            mi.stop()
        elif need and isinstance(mi, beatinput_mod.TapInput) and mi.silent_for_good() and not self._mic_opening:
            self.beat_input = None                       # the helper is only delivering silence (macOS has not allowed it): use the microphone
            mi.stop()
            self._tap_refused = time.monotonic()      # leave it alone for 5 minutes (music may just be paused), then try again
            self.log("beat_input", error="Computer output is silent: allow it in Privacy and Security, using the microphone")

    def _mic_open(self):
        try:
            candidates = []
            if time.monotonic() - self._tap_refused > 300.0 and beatinput_mod.tap_helper_path():
                candidates.append(beatinput_mod.TapInput)
            candidates.append(beatinput_mod.MacInput)
            last = None
            for cls in candidates:
                mi = cls(self.beat_listener.feed)
                if mi.start():
                    if self.beat_wanted() and not self._relay_sound():
                        self.beat_input, self._mic_error = mi, None
                    else:
                        mi.stop()
                    return
                last = mi.error
            self._mic_error = last
            self.log("beat_input", error=last)
        finally:
            self._mic_opening = False

    def set_filter_params(self, body: dict):
        """A filter's settings (the slider, Always on, and every tuning option: speeds, colours, how far apart, pulse length...): saved in settings.json under "filters" and applied at once if it is the filter on."""
        if not self.filters_ok:
            raise ValueError("filters are not available on this machine")
        fid = body.get("id")
        if fid not in filters_mod.BY_ID:
            raise ValueError("no such filter")
        with self.lock:
            cur = self._filter_params(fid)
            new = {k: body[k] for k in filters_mod.option_keys(fid) if k in body}
            if "hold" in new and "bounce" not in new and filters_mod.BY_ID[fid]["kind"] == "curve":
                new["bounce"] = not new["hold"]               # the old "Always on" is Beat Bounce turned round
            p = filters_mod.params(fid, {**cur, **new})
            saved = dict(self.s.get("filters") or {})
            saved[fid] = p
            self.s["filters"] = saved
            self._save()
            fn = getattr(self.engine, "set_filter_params", None)
            if fn is not None:
                fn(fid, p)
            self.changed.notify_all()

    def corner_logo(self) -> Optional[str]:
        """This band's transparent corner logo file, or None (then the Logo switch isn't shown)."""
        from .overlay import corner_logo_path
        if not self.corner_logo_ok:
            return None
        d = self.band_dir(self.s["band"])
        return corner_logo_path(os.path.dirname(d), self.s["band"]) if d else None

    def logo_on(self) -> bool:
        saved = (self.s.get("logo_on") or {}).get(self.s["band"] or "")       # 2026-12-21: on unless this band was switched off (the switch is in the Effects window)
        return (True if saved is None else bool(saved)) and self.corner_logo() is not None

    def set_logo_on(self, on: bool):
        """The "Logo and band name" switch in the Effects window (per band, on until turned off): the band's logo in the bottom-left over live cameras."""
        with self.lock:
            if self.corner_logo() is None:
                raise ValueError("this band has no corner logo")
            self.s.setdefault("logo_on", {})[self.s["band"] or ""] = bool(on); self._save()
            self.log("corner_logo", on=bool(on))
            self._sync_corner_logo()
            self.changed.notify_all()

    def _sync_corner_logo(self):
        from .overlay import LOGO_WIDTH
        fn = getattr(self.engine, "set_logo", None)
        if fn is not None:
            fn(self.corner_logo() if self.logo_on() else None, LOGO_WIDTH.get(self.s.get("size"), LOGO_WIDTH["1080p"]))

    def _sync_logo(self):
        self._sync_corner_logo()
        if (self.s.get("greenscreen") or {}).get("bg") in ("clip", LOGO):
            self._gs_sync_clip()
        q = self._quiet()
        path = q["path"] if q else None
        if path:
            self.engine.define(LOGO, "clip", path=path)
            self.engine.set_fallback(LOGO)
        else:
            self.engine.undefine(LOGO)
            self.engine.set_fallback(None)
            self.engine.set_override(None)

    # --- the brain loop ---------------------------------------------------------------------
    def _rebuild_picker(self):
        angles = {aid: a["audio_channels"] for aid, a in self.s["angles"].items() if a.get("enabled", True) and a["audio_channels"]}
        self.picker = SmartPicker(angles) if angles else None

    def tick(self):
        """A few times a second: audio -> silence logo / smart pick, then the Director (auto cuts, prewarm, rollback)."""
        with self.lock:
            levels, no_signal = self.audio.get()
            self._last_audio = (levels, no_signal)
            sf = getattr(self.audio, "silent_for", None)
            rsf = self._relay_quiet()
            if rsf is not None:                       # the show's own sound (mixer 7+8) says when it is quiet: no need for the lights
                sf = rsf
            if sf is not None:                        # the lights publish their Auto Dim clock: follow it exactly
                silent = self.silence.silent = self.autodim.update(sf, self.now())
                self._sf_at = self.now()
            elif (self.autodim.silent and self._sf_at is not None and not getattr(self.audio, "online", True)
                  and self.now() - self._sf_at <= FEED_GAP_HOLD_S):
                silent = self.silence.silent = True   # the feed paused in the quiet (a stall of the lights' server): ride it out, no camera flash
            else:                                     # older lights build: the slow no_signal flag
                self.silence.quiet_s = self.s["silence_s"]
                silent = self.silence.update(no_signal, self.now())
            has_logo = assets_mod.logo_for(self.assets, self.s["band"]) is not None
            self._silent = bool(silent and has_logo)
            self._why_logo(silent, sf, getattr(self.audio, "online", True) or rsf is not None, no_signal)
            self._gate_sound()
            self._smart_pick = None
            if getattr(self, "_zoom_held", False) and self.now() - getattr(self, "_zoom_touched", 0.0) > ZOOM_IDLE_S:
                self.zoom_off()                       # nobody touched the zoomed picture for a while: ease back out
            self._forget_guests()
            self._turn_account()
            self._usb_tick()
            self._gs_check_bg()
            self._beat_input_sync()
            self._screen_photos()
            t = self.now()
            dt = t - self._air_t if self._air_t else 0.0
            self._air_t = t
            if self.s["show"] and self._picked and 0.0 < dt <= 5.0:     # a long gap (suspend, sleep) is not airtime
                self._airtime[self._picked] = self._airtime.get(self._picked, 0.0) + dt
            if self.s["control"] == "smart" and self.picker and levels and not silent:
                self._smart_pick = self.picker.update(levels, self.now())
            self._decide()

    _kick = False

    def take_kick(self) -> bool:
        """True once after something made the Pi's after-show jobs (camera sound, copy) worth running now. Read and cleared by run_forever."""
        k, self._kick = self._kick, False
        return k

    def run_forever(self, stop: threading.Event):
        self._serving = True
        for link in list(self.targets.values()):
            self._start_link_thread(link)
        next_send = next_act = next_trash = next_room = next_mux = 0.0
        next_places = time.monotonic() + 30.0
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:      # the brain must never take the server down
                print("tick error:", e, flush=True)
            if self.take_kick():                       # a show just stopped, or a file just got its sound: do not wait for the next tick
                next_send = next_mux = 0.0
            if time.monotonic() >= next_send:          # the Pi sends to the Mac by itself (2026-11-24)
                next_send = time.monotonic() + 10.0
                try:
                    self.auto_send_tick()
                except Exception as e:
                    print("auto send error:", e, flush=True)
            if time.monotonic() >= next_places:
                next_places = time.monotonic() + self.PLACES_EVERY_S
                try:
                    self.refresh_places()
                except Exception as e:
                    print("places refresh error:", e, flush=True)
            if time.monotonic() >= next_mux:
                next_mux = time.monotonic() + self.DESKMUX_EVERY_S
                try:
                    self.deskmux_tick()
                except Exception as e:
                    print("deskmux error:", e, flush=True)
            if time.monotonic() >= next_room:
                next_room = time.monotonic() + 60.0          # a minute: the drive fills while a show records
                self.make_room()
            if time.monotonic() >= next_trash:
                next_trash = time.monotonic() + 3600.0       # at start and hourly
                try:
                    self.trash.purge(); self.expire_tombstones()
                except Exception as e:
                    print("trash purge error:", e, flush=True)
            if time.monotonic() >= next_act:
                next_act = time.monotonic() + 3.0
                self.refresh_activity()
                try:
                    self.beat()
                    self.watch_recorders()
                except Exception as e:
                    print("recorder watchdog error:", e, flush=True)
            stop.wait(0.25)

    # --- view -------------------------------------------------------------------------------
    def state(self) -> dict:
        with self.lock:
            st = self.engine.status()
            live = set(st.get("live", []))
            angles: List[dict] = []
            n_alerts = 0
            for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
                overdue = self._want_stream(aid) and self.now() - self._want_since.get(aid, self.now()) > STREAM_GRACE_S
                v = self.registry.view(aid, overdue, "record_stream" if self.s["show"] else "stream" if self._streaming() else "idle", a.get("tilt_zero", 0.0))
                if v and aid in (st.get("stutter") or []) and not a.get("usb"):
                    v["alerts"] = list(v["alerts"]) + [{"kind": "stutter", "level": "warn", "text": "video is stuttering: check its Wi-Fi"}]
                if v and a.get("usb"):
                    v["alerts"] = []                  # a camera on a cable has no battery, Wi-Fi or tilt, and unplugging it is not a fault
                if v:
                    n_alerts += len(v["alerts"])
                away = v is None and not a.get("guest") and not a.get("usb")     # a phone from last time, not here (yet) this power-up
                dropped = bool(a.get("usb")) and not a.get("missing") and aid in self._usb_ever and aid not in live     # it HAD started and stopped: never "didn't start"
                angles.append({"id": aid, "name": a["name"], "kind": "guest" if a.get("guest") else "usb" if a.get("usb") else "phone", "port": a["port"],
                               "guest": bool(a.get("guest")), "remote": bool(a.get("remote")), "unlimited": bool(a.get("unlimited")),
                               "in_rotation": self._in_rotation(a), "rotation_locked": bool(a.get("guest")) and bool(a.get("instruments")),
                               "screen": bool(a.get("screen")), "screen_role": a.get("screen_role") if a.get("screen") else None,
                               "rec_only": self._rec_only(a),
                               "audio_channels": a["audio_channels"], "people": self._people_of(a), "track": bool(a.get("track")), "enabled": a.get("enabled", True), "stream_mode": a.get("stream_mode") or ("both" if a.get("enabled", True) else "record_only"),
                               "phone": v, "live": aid in live, "on_air": st.get("current") == aid,
                               "streaming": self._want_stream(aid), "gs_bg": aid == self._gs_bg_angle(), "failed": bool(self._decision and aid in self._decision.failed) and not dropped,
                               "reconnecting": dropped and self.now() - self._usb_up.get(aid, 0.0) > USB_RECONNECT_SHOW_S,
                               "featured": self._featured(aid),
                               "away": away, "hidden": away and self.now() - self._boot_t >= AWAY_HIDE_S,
                               "missing": bool(a.get("missing")), "missing_text": f"{a['name']}: not plugged in" if a.get("missing") else ""})
            levels, no_signal = self._last_audio
            q = self._quiet()
            return {"program_note": self._program_note(st), "show": self.s["show"], "show_by": str(self.s.get("show_by") or "") if self.s["show"] else "", "live": self._streaming(), "record_only": bool(self.s.get("record_only")) and bool(self.s["show"]), "mode": self._mode(), "output": self.s["output"], "control": self.s["control"], "band": self.s["band"], "bands": sorted(self.assets), "naming": self._safe(self.naming_view) or {},
                    "has_logo": self._quiet() is not None, "angles": angles,
                    "sources": [{"id": x["id"], "kind": x["kind"], "name": x["name"], "quiet": x["id"] == (q or {}).get("id"),
                                 "in_set": x["id"] in self._backdrop_set(), "shared": bool(x.get("shared")),
                                 "bounce": x["kind"] == "video" and os.path.exists(x["path"] + ".bounce"),
                                 "can_bounce": x["kind"] == "video" and assets_mod.can_bounce(x["path"])} for x in self._sources()],
                    "backdrop": {"set": self._backdrop_set(), "current": (q or {}).get("id"), "on": bool(self._bd_on), "adding": self._bd_adding, "busy": self._bd_busy, "can_add": self.filters_ok, "undo": self.backdrop_undo_label()},
                    "auto_backdrop": bool(self.s.get("auto_backdrop", True)), "hdmi_force": bool(self.s.get("hdmi_force", False)), "hdmi_mode": self.hdmi_mode(),
                    "corner_logo": {"available": self.corner_logo() is not None, "on": self.logo_on()},
                    "greenscreen": self.greenscreen_state(),
                    "fade": {"available": self.filters_ok, "on": bool(getattr(self, "_fade_on", False))},
                    "filters": {"available": self.filters_ok, "items": filters_mod.public(self.s.get("filters")), "curve_s": filters_mod.CURVE_S, "beat": self._beat_state(),
                              "on": (getattr(self.engine, "filter_status", lambda: None)() if self.filters_ok else None)},
                    "view_access": self.s.get("view_access", "open"), "view_code": self.s.get("view_code") or "", "watch_access": self.s.get("watch_access", "off"), "internet": self.internet(), "watchers": self.watchers(), "sound": self._sound_state(), "audio_check": self._safe(self.audio_check), "activity": self._safe(self.activity_view),
                    "engine": st, "on_air": st.get("current"), "on_air_name": self._name_of(st.get("current")),
                    "audio": {"online": bool(getattr(self.audio, "online", True)), "levels": levels, "no_signal": no_signal,
                              "silent": self.silence.silent, "meter": self._meter_state()},
                    "alert_count": n_alerts, "server_time": self.now(), "interval": self.s["interval"], "size": self.s["size"], "auto_logo": self.director.auto_logo, "film_code": self.s.get("film_code") or "", "guests_open": bool(self.s.get("guests_open", True)), "film_no_code": bool(self.s.get("film_no_code")), "public_open": self.public_open(), "turn": self.turn_view(), "code_locked": self.code_locked(), "rig": self.rig_health(), "test_tvs": bool(self._test_until), "ready": self.readiness(), "report": self.show_report(),
                    "airtime": {k: round(v, 1) for k, v in self._airtime.items()}, "keep_recordings": self.s["keep_recordings"], "copy_paused": bool(self.s.get("copy_paused")), "auto_copy": bool(self.s.get("auto_copy")), "pin_set": self.pin_is_set(), "pi_record": self._pi_record_state(), "drives": self.drives_view(), "needs": self.needs_view(), "sending": self.send_view(), "storage": self._storage_badge(), "mac": (self.mac.public() if self.mac and hasattr(self.mac, "public") else None), "targets": self.targets_view(), "target": self.s.get("target") if self.s.get("target") in self.targets else next((k for k, v in self.targets.items() if v is self.mac), ""), "webrtc": "webrtc" in (getattr(self.engine, "sinks", None) or {}), "stream_out": self._safe(self.stream_out_view),
                    "director": self.director.status(), "why": list(getattr(self, "_why_recent", [])), "photo_every": self._photo_every({}), "smart_ok": self.picker is not None and bool(levels)}

    OPENING_NOTE_S = 30.0
    ANNOUNCED_IDLE_S = 600.0

    def _default_angle(self) -> Optional[str]:
        """The camera a show opens on after Off Air (2026-12-12): the first of our own cameras in the iPad's tile order (no setting: reorder
        the tiles to choose). If it is not streaming yet, the director takes the first one that is, and the program says so."""
        for aid, a in sorted(self.s["angles"].items(), key=lambda kv: kv[1].get("order", 0)):
            if a.get("enabled", True) and not a.get("guest") and not a.get("screen"):
                return aid
        return None

    def _program_note(self, st: dict) -> dict:
        """Why the control room's program shows the logo while the show is on air (2026-12-12): "quiet" (Auto backdrop: the room is quiet),
        "pinned" (the logo was tapped), "no_camera" (no camera may be live: kept out, only recording, or not connected), or "" (not on the
        logo, or between shows). The window used to say only "logo"."""
        if self._streaming() and st.get("current") not in (None, LOGO):
            first = self._default_angle()
            opened = getattr(self, "_opened_at", None)
            if first and opened is not None and self.now() - opened < self.OPENING_NOTE_S and st.get("current") != first and first not in self._available():
                return {"why": "default_down", "text": f"on air: {self._name_of(st['current'])} ({self._name_of(first)} is not streaming yet)"}
            return {"why": "", "text": ""}
        if not self._streaming() or st.get("current") != LOGO:
            return {"why": "", "text": ""}
        d = self.director
        if d.logo_pinned:
            return {"why": "pinned", "text": "logo: tapped. Tap a camera to go back"}
        avail = self._available()
        if not avail:
            return {"why": "no_camera", "text": "logo: no camera has a picture (none is connected and allowed on air; a camera that only records cannot go on air)"}
        if d.auto_logo and self._silent:
            return {"why": "quiet", "text": "logo: the room is quiet (Auto backdrop). A camera comes back with the music"}
        live = set(st.get("live") or [])
        if not any(aid in live for aid in avail):
            names = ", ".join(self._name_of(a) or a for a in avail[:3])
            return {"why": "no_picture", "text": f"logo: {names} {'is' if len(avail) == 1 else 'are'} connected but no picture is arriving"}
        return {"why": "waiting", "text": "logo: waiting for the first camera picture"}

    def _tcp_probe_relay(self) -> bool:
        """Is MediaMTX (where guests publish) accepting connections?"""
        import socket
        from urllib.parse import urlsplit
        u = urlsplit(self.whip_base)
        try:
            with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), timeout=0.5):
                return True
        except OSError:
            return False

    def _relay_ok(self) -> bool:
        at, ok = self._relay
        if self.now() - at >= 5.0:
            try:
                ok = bool(self.probe_relay())
            except Exception:
                ok = False
            self._relay = (self.now(), ok)
        return ok

    def _hls_disk_free_mb(self) -> Optional[float]:
        """Free space where the web view's segments go (RAM on the Pi); None when there is no such place."""
        import shutil
        d = getattr(self.engine, "hls_dir", None)
        try:
            while d and not os.path.isdir(d):
                d = os.path.dirname(d)
            return shutil.disk_usage(d).free / 1e6 if d else None
        except OSError:
            return None

    SHOWS_KEPT = 10

    def _shows_path(self) -> str:
        return os.path.join(os.path.dirname(os.path.abspath(self.path)), "shows.json")

    def past_shows(self) -> List[dict]:
        """The last shows' reports, newest first ({ended_at, report}); a missing or broken file is just no history."""
        try:
            with open(self._shows_path()) as fh:
                data = json.load(fh)
            return [x for x in data if isinstance(x, dict) and "report" in x][:self.SHOWS_KEPT] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _keep_show(self):
        """Called when a show is stopped: keep its report (only if something went on air), newest first, the last ten."""
        rep = self.show_report()
        if not rep["airtime"] or not sum(x["seconds"] for x in rep["airtime"]):
            return
        shows = [{"ended_at": round(self.wall(), 1), "report": rep}] + self.past_shows()
        try:
            write_atomic(self._shows_path(), json.dumps(shows[:self.SHOWS_KEPT]))
        except OSError:
            pass                                       # history is a nicety: never let it break stopping a show

    def show_report(self) -> dict:
        """Numbers for the end-of-show sheet: length, cuts, who got how much airtime, how low each phone's battery went."""
        end = self._show_t1 if self._show_t1 is not None else self.now()
        total = sum(self._airtime.values()) or 1.0
        air = [{"name": self._guest_names.get(k) or self._name_of(k) or k, "seconds": round(v, 1), "pct": round(100 * v / total)}
               for k, v in sorted(self._airtime.items(), key=lambda kv: -kv[1])]
        low = [{"name": a["name"], "pct": self._bat_min[aid]} for aid, a in self.s["angles"].items()
               if aid in self._bat_min and not a.get("guest")]
        return {"running": bool(self.s["show"]), "seconds": round(end - self._show_t0, 1) if self._show_t0 is not None else 0.0,
                "guests": sorted(({"name": nm, "seconds": round(self._airtime.get(g, 0.0), 1)} for g, nm in self._guest_names.items()),
                                 key=lambda x: -x["seconds"]),
                "cuts": self._cuts, "airtime": air, "lowest_battery": sorted(low, key=lambda x: x["pct"])}

    RIG_HOT_C = 75.0
    RIG_LATE_S, RIG_LATE_FOR_S = 1.5, 5.0      # a stage holding more than this for this long: the picture is late
    RIG_CPU_MAX, RIG_CPU_FOR_S = 360.0, 10.0   # percent of ONE core (400 = all four) for this long: the CPU is maxed
    RIG_FEED_RISE, RIG_FEED_WINDOW_S = 3, 30.0 # this many new relay stalls inside this window: the sound feed is stalling
    RIG_LATE = (("lag_mux_s", "mux"), ("lag_hls_s", "HLS"), ("lag_webrtc_s", "WebRTC"), ("q_engine_s", "engine queue"))
    RIG_JOBS = ("usb", "phones", "guests", "logo", "mux", "hls", "webrtc", "mediamtx", "lights", "hdmi", "app", "short_jobs")

    def _rig_for(self, key: str, bad: bool, seconds: float) -> bool:
        """True once `key` has been bad for `seconds` running; any good reading restarts the clock."""
        since = self._rig_since
        if not bad:
            since.pop(key, None)
            return False
        t = since.setdefault(key, self.now())
        return self.now() - t >= seconds

    def guest_name(self) -> str:
        """The real name the guests' links and QR codes use, or "" (no real certificate set up, or it cannot be used right now)."""
        rc = self.real_cert
        return rc.name if rc is not None and rc.usable() else ""

    def name_networks(self) -> list:
        """The networks this machine is on, asked at most every 30 s (the health line asks often)."""
        now = time.time()
        if now - self._nn_at > namecheck.TTL_S:
            self._nn, self._nn_at = net.networks(), now
        return self._nn

    def guest_name_hint(self) -> str:
        """"<name> is not set up on this network ..." when the real name is in use but no network's DNS gives it this machine's address."""
        name = self.guest_name()
        return self.name_check.hint(name, self.name_networks()) if name else ""

    def guest_cert_view(self) -> Optional[dict]:
        rc = self.real_cert
        return rc.view() if rc is not None else None

    def guest_cert_text(self) -> str:
        v = self.guest_cert_view()
        return v["text"] if v else ""

    def rig_health(self) -> dict:
        """The machine itself (the Pi also runs the lights). 2026-11-30: chips name the EFFECT (picture late, CPU maxed, sound feed
        stalling, throttled, hot), not the load average, which counts USB waits and swung 4 to 9 while the glitches did not follow it."""
        try:
            r = self.read_rig()
        except Exception:
            return {"load": None, "temp_c": None, "warn": []}
        warn: List[str] = []
        t, load = r.get("temp_c"), r.get("load")
        h = getattr(self.health, "latest", None) or {}
        if t is not None and t >= self.RIG_HOT_C:
            warn.append(f"the Pi is hot ({t:.0f} C)")
        th = h.get("throttled")
        if th is not None and int(th) & 0xF:                 # bits 0-3 are NOW (under-voltage, capped, throttled, hot); 16+ is history
            warn.append("the Pi is slowing itself down (power or heat)")
        late = [(h[k], name) for k, name in self.RIG_LATE if h.get(k) is not None and h[k] > self.RIG_LATE_S]
        if self._rig_for("late", bool(late), self.RIG_LATE_FOR_S):
            x, name = max(late)
            warn.append(f"the picture is running late ({name} {x:.1f} s)")
        cpu = h.get("cpu_total")
        if self._rig_for("cpu", cpu is not None and cpu > self.RIG_CPU_MAX, self.RIG_CPU_FOR_S):
            jobs = [(h.get(f"cpu_{j}") or 0.0, j) for j in self.RIG_JOBS]
            top = max(jobs)
            warn.append(f"the Pi's CPU is maxed ({cpu / (r.get('cpus') or 4):.0f}%" + (f", mostly {top[1]}" if top[0] > 0 else "") + ")")
        if self._sound_feed_stalling():
            warn.append("the show sound's feed is stalling")
        if self.tls_note:
            warn.append(self.tls_note)
        nh = self.guest_name_hint()
        if nh:
            warn.append(nh)
        gc = self.guest_cert_view()
        if gc and gc["level"] != "ok":                       # amber from 20 days out, red when it ended or cannot be read
            warn.append(gc["text"].replace("Guest certificate: ", "the guest certificate for "))
        return {"load": None if load is None else round(load, 2), "temp_c": None if t is None else round(t, 1), "warn": warn}

    def _sound_feed_stalling(self) -> bool:
        """New relay dropouts (the buffer ran dry) while the lights' feed is on. A dead feed is audio_check's job, so no feed = no chip.
        2026-12-20: gaps between packets are NOT counted: the aux dongles deliver in ~0.5 s lumps, so ~2 gaps a second is their normal rhythm
        (nothing lost, nothing audible), and counting them made this chip show all the time, even with no sound playing."""
        relay = getattr(self.engine, "show_audio", None)
        if relay is None:
            return False
        try:
            rs = relay.status()
        except Exception:
            return False
        now, n = self.now(), int(rs.get("dry") or 0)
        hist = [(t, c) for t, c in self._feed_hist if now - t <= self.RIG_FEED_WINDOW_S] + [(now, n)]
        self._feed_hist = hist
        return bool(rs.get("source")) and n - min(c for _, c in hist) >= self.RIG_FEED_RISE

    READY_BATTERY = 20      # % a phone not on a charger gets a warning below (advisory: the phone itself records down to 1%)
    READY_STORAGE_MIN = 60  # minutes of 4K a phone needs room for

    def readiness(self) -> dict:
        """Is the rig fit to start? Names every problem with the phone it belongs to (guests and kept-out phones don't count)."""
        problems: List[str] = []
        # only phones that came this power-up: one from last time that has not shown up is not a problem (2026-11-19)
        phones = [(aid, a) for aid, a in self.s["angles"].items() if not a.get("guest") and not a.get("usb") and a.get("enabled", True)
                  and self.registry.view(aid, False, "idle") is not None]
        if not phones:
            problems.append("no phones connected yet")
        for aid, a in sorted(phones, key=lambda kv: kv[1].get("order", 0)):
            v = self.registry.view(aid, False, "idle", a.get("tilt_zero", 0.0))
            n = a["name"]
            if v is None or v.get("offline"):
                problems.append(f"{n}: not connected"); continue
            pct, sm = v.get("battery_pct"), v.get("storage_minutes_left")
            if pct is not None and not v.get("charging") and pct < self.READY_BATTERY:
                problems.append(f"{n}: battery {pct}% and not charging")
            if sm is not None and sm < self.READY_STORAGE_MIN:
                problems.append(f"{n}: storage for only {int(sm)} min")
            if (v.get("thermal") or 0) >= 2 or (v.get("temp_c") or 0) >= 40:
                problems.append(f"{n}: hot")
            if v.get("wifi_rssi") is not None and v["wifi_rssi"] < -75:
                problems.append(f"{n}: weak Wi-Fi")
            if v.get("tilt_deg") is not None and abs(v["tilt_deg"]) > 25:
                problems.append(f"{n}: tipped over")
            pv, mine = _ver(v.get("app")), _ver(APP_VERSION)
            if pv and mine and pv < mine:
                problems.append(f"{n}: app {v['app']} is older than {APP_VERSION} (update it)")
        if not self.s["band"]:
            problems.append("no band chosen")
        try:
            hdmi = (self.engine.status().get("sinks") or {}).get("hdmi") or {}
        except Exception:
            hdmi = {}
        if hdmi.get("configured") and not hdmi.get("on") and self.hdmi_mode() == "auto":
            problems.append("the TVs' HDMI player is not running (cable out, or no TV switched on?)")
        try:
            if (self.engine.status().get("show_sound") or {}).get("bypassed"):
                problems.append("the show's sound is not in the program (the picture is fine): restart the video app to try again")
        except Exception:
            pass
        free = self.disk_free_mb()
        if free is not None and free < 100:
            problems.append(f"almost no space left for the web view ({free:.0f} MB)")
        if self.tls_port and not self._relay_ok():
            problems.append("guests cannot film: the camera relay (MediaMTX) is not running")
        def fix_for(p: str) -> str:                     # what the control room can offer next to a problem ("" = nothing it can do)
            return "band" if p == "no band chosen" else "install" if "is older than" in p else ""
        return {"ok": not problems, "problems": problems, "fix": [fix_for(p) for p in problems]}

    def _name_of(self, aid: Optional[str]) -> Optional[str]:
        if aid == LOGO:
            q = self._quiet()
            return f"{self.s['band']}: {q['name']}" if q else f"{self.s['band']} logo"
        a = self.s["angles"].get(aid or "")
        return a["name"] if a else aid
