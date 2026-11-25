"""The Pi's drives: which USB drive the show records to, and what each plugged-in drive is.

the owner's method (2026-11-21): a dedicated exFAT SSD labelled PI RECORD is where the Pi records guests and where phones send their 4K.
The 2TB stays Mac format and the Pi never writes it (Linux cannot safely write journaled HFS+, and it holds the only copy). A customer
may lend a drive: nothing is written to it until the owner says Use as is or Reformat. The order is PI RECORD -> an approved guest drive ->
the SD card (last resort, short shows only), and the iPad always names the one in use.

Reading only: `lsblk` and /proc/mounts are injected, so every test runs on fixtures. Mounting and formatting go through
tools/pi_drive.sh (sudo, one sudoers line), never from here."""
import json
import os
import shutil
import subprocess
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional

PI_RECORD_LABELS = ("PI RECORD", "PI_RECORD")
MAC_FS = ("hfsplus", "hfs", "apfs")
FAT32_FS = ("vfat", "msdos", "fat", "fat32")
MOUNT_ROOT = "/mnt/vs"
PI_RECORD_MOUNT = MOUNT_ROOT + "/pirecord"        # its fstab line (tools/pi_drive.sh setup) mounts it here, by UUID, nofail
GUEST_MOUNT = MOUNT_ROOT + "/guest"               # one lent drive at a time is used, always mounted here
PREVIEW_MOUNT = MOUNT_ROOT + "/preview"           # a new drive mounted read-only, only to show what is on it
SYSTEM_MOUNTS = ("/", "/boot", "/boot/firmware")
SUBDIR = "video_streamer"                         # everything we write on a drive lives in this folder
TOKEN_S = 300.0                                   # a reformat confirmation phrase is good for this long after the preview
LSBLK_CMD = ["lsblk", "-J", "-b", "-o", "NAME,LABEL,UUID,FSTYPE,SIZE,RM,TRAN,MOUNTPOINT,RO"]
STORE_FOR = {"pi_record": "pirecord", "guest_approved": "guest", "sd": "sd"}   # which storage helper (--store id) serves which drive


def read_lsblk() -> str:
    return subprocess.run(LSBLK_CMD, capture_output=True, text=True, timeout=10).stdout


def read_mounts() -> str:
    try:
        with open("/proc/mounts") as fh:
            return fh.read()
    except OSError:
        return ""


def free_bytes(path: str) -> int:
    return shutil.disk_usage(path).free


TOOL = "/usr/local/sbin/vs-pi-drive"      # tools/pi_drive.sh, installed root-owned by `pi_drive.sh setup --apply` (the sudoers line names it)


def run_tool(args: List[str], tool: str = TOOL, timeout: float = 180.0) -> dict:
    """sudo -n <tool> <args>: its last line is JSON ({"ok": true, "mountpoint": ...}). Never raises."""
    try:
        r = subprocess.run(["sudo", "-n", tool] + [str(a) for a in args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)}
    out: dict = {}
    for line in reversed((r.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                out = json.loads(line)
                break
            except ValueError:
                pass
    if r.returncode != 0:
        out["ok"] = False
        out.setdefault("error", ((r.stderr or "") + (r.stdout or "")).strip()[-300:] or f"exit {r.returncode}")
    else:
        out.setdefault("ok", True)
    return out


def format_with_tool(device: str, uuid: str, label: str, tool: str = TOOL) -> dict:
    """The one place a disk is ever erased. The script checks everything again itself (not the system disk, not the SD card, USB
    only, the UUID still matches) before it runs mkfs.exfat."""
    return run_tool(["format", device, "--label", label, "--confirm", "ERASE:" + uuid], tool, timeout=900.0)


def _flag(v) -> bool:
    """lsblk prints booleans as true/false (new) or "0"/"1" (old)."""
    return v is True or str(v).strip().lower() in ("1", "true")


def parse_mounts(text: str) -> Dict[str, dict]:
    """/proc/mounts -> {device: {mountpoint, fstype, ro}} (the first mount of each device)."""
    out: Dict[str, dict] = {}
    for line in (text or "").splitlines():
        p = line.split()
        if len(p) < 4 or not p[0].startswith("/dev/"):
            continue
        where = p[1].replace("\\040", " ")
        out.setdefault(p[0], {"mountpoint": where, "fstype": p[2], "ro": "ro" in p[3].split(",")})
    return out


def parse_lsblk(text: str) -> List[dict]:
    """lsblk -J output -> one flat entry per filesystem, each knowing the disk it is on."""
    try:
        devs = json.loads(text).get("blockdevices") or []
    except (ValueError, AttributeError):
        return []
    out = []
    for disk in devs:
        if not isinstance(disk, dict):
            continue
        name = str(disk.get("name") or "")
        if name.startswith(("loop", "zram", "ram", "sr")):
            continue
        parts = [c for c in (disk.get("children") or []) if isinstance(c, dict)] or [disk]
        for p in parts:
            out.append({"name": str(p.get("name") or ""), "disk": name, "label": p.get("label") or "", "uuid": p.get("uuid") or "",
                        "fstype": (p.get("fstype") or "").lower(), "size": int(p.get("size") or 0),
                        "rm": _flag(disk.get("rm")) or _flag(p.get("rm")), "tran": (disk.get("tran") or "").lower(),
                        "mountpoint": p.get("mountpoint") or ((p.get("mountpoints") or [None])[0]), "ro": _flag(p.get("ro")) or _flag(disk.get("ro"))})
    return out


def list_drives(lsblk: Callable[[], str] = read_lsblk, mounts: Callable[[], str] = read_mounts,
                free: Callable[[str], int] = free_bytes, approved: Iterable[str] = ()) -> List[dict]:
    """Every filesystem the Pi can see, each with a role:
    pi_record (ours), guest_approved / guest_new (someone's drive), system (the SD card, /, /boot: never used),
    mac_format (HFS+/APFS, and every other partition of that disk: the Pi never writes it), readonly (write-protected)."""
    try:
        parts = parse_lsblk(lsblk())
        mnt = parse_mounts(mounts())
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    approved = set(approved or ())
    by_disk: Dict[str, List[dict]] = {}
    for p in parts:
        p["mount"] = mnt.get("/dev/" + p["name"])
        by_disk.setdefault(p["disk"], []).append(p)
    out = []
    for p in parts:
        if not p["fstype"] or not p["uuid"] or p["fstype"] == "swap":
            continue
        sibs = by_disk.get(p["disk"], [])
        if (p["fstype"] == "vfat" and (p["label"] or "").upper() == "EFI" and (p.get("size") or 0) <= 600 * 10 ** 6 and len(sibs) > 1
                and not p["mountpoint"] and not any(x["fstype"] in MAC_FS for x in sibs)):
            continue                     # the EFI System Partition macOS adds to every disk it formats (GPT): empty, never ours or a guest's
        m = p["mount"] or {}
        where = m.get("mountpoint") or (p["mountpoint"] if p["mountpoint"] and p["mountpoint"].startswith("/") else None)
        ro = bool(p["ro"] or m.get("ro"))
        usb = p["tran"] == "usb" or p["rm"]
        system = (p["disk"].startswith("mmcblk") or not usb
                  or any(((s["mount"] or {}).get("mountpoint") or s["mountpoint"]) in SYSTEM_MOUNTS for s in sibs))
        if system:
            role = "system"
        elif any(s["fstype"] in MAC_FS for s in sibs):
            role = "mac_format"
        elif p["label"] in PI_RECORD_LABELS and p["fstype"] == "exfat":
            role = "pi_record"
        elif p["ro"]:
            role = "readonly"                        # the device itself is write-protected (a mount read-only for a look is not)
        elif p["uuid"] in approved:
            role = "guest_approved"
        else:
            role = "guest_new"
        fb = None
        if where and role != "system":
            try:
                fb = round(free(where) / 1e9, 1)
            except OSError:
                fb = None
        out.append({"uuid": p["uuid"], "label": p["label"], "fstype": p["fstype"], "size_gb": round(p["size"] / 1e9, 1), "free_gb": fb,
                    "mountpoint": where, "read_only": ro, "removable": bool(usb), "role": role,
                    "device": "/dev/" + p["name"], "disk": "/dev/" + p["disk"]})
    return out


class DriveScanner:
    """Looks at the drives every few seconds and tells the app. A new drive is told at once; a drive missing from two scans in a row is
    gone (a USB hiccup is not an unplug), like the webcam scanner."""

    def __init__(self, app, find: Callable[[], List[dict]]):
        self.app, self.find = app, find
        self.known: Dict[str, dict] = {}
        self.missing: Dict[str, int] = {}
        self.lock = threading.Lock()                 # the app may ask for a scan right after an approve, while the thread scans too

    def scan(self):
        with self.lock:
            found = {d["uuid"]: d for d in self.find()}
            for u, d in found.items():
                self.known[u] = d; self.missing.pop(u, None)
            for u in list(self.known):
                if u not in found:
                    self.missing[u] = self.missing.get(u, 0) + 1
                    if self.missing[u] >= 2:
                        self.known.pop(u); self.missing.pop(u)
            self.app.drives_update(list(self.known.values()))

    def run(self, stop, every: float = 5.0):
        while not stop.is_set():
            try:
                self.scan()
            except Exception as e:                  # the scanner must never take the server down
                print("drive scan error:", e, flush=True)
            stop.wait(every)


def name_of(d: Optional[dict]) -> str:
    if not d:
        return "the drive"
    return d.get("label") or ("drive " + str(d.get("uuid", ""))[:4])


class DriveManager:
    """Chooses where the show records: PI RECORD, else an approved guest drive, else the SD card. Says which in plain words, and why
    a drive that is there is not used. Holds the reformat confirmations it handed out."""

    def __init__(self, sd_root: str = "", floor_gb: float = 20.0, now: Callable[[], float] = time.time, sd_name: str = "the SD card"):
        self.sd_root, self.floor_gb, self.now, self.sd_name = sd_root, floor_gb, now, sd_name
        self.drives: List[dict] = []
        self.active: Optional[str] = None   # uuid of the drive in use, "sd", or "" for nowhere (None until the first scan: it always applies)
        self.switched_at: Optional[float] = None
        self._tokens: Dict[str, tuple] = {}

    # --- what is wrong with a drive we would use ('' = nothing) ---------------------------------------------------------------
    def problem(self, d: dict) -> str:
        if not d.get("mountpoint"):
            return "not mounted"
        if d.get("read_only"):
            return "read-only"
        if d.get("free_gb") is not None and d["free_gb"] < self.floor_gb:
            return f"full (under {self.floor_gb:g} GB free)"
        return ""

    def _usable(self, d: dict) -> bool:
        return d["role"] in ("pi_record", "guest_approved") and not self.problem(d)

    def choose(self) -> str:
        for role in ("pi_record", "guest_approved"):
            for d in self.drives:
                if d["role"] == role and self._usable(d):
                    return d["uuid"]
        return "sd" if self.sd_root else ""

    def update(self, drives: List[dict]) -> bool:
        """New scan. True if the drive in use changed (the caller moves the recording and says so)."""
        self.drives = sorted(drives, key=lambda d: ({"pi_record": 0, "guest_approved": 1, "guest_new": 2}.get(d["role"], 3), d["uuid"]))
        pick = self.choose()
        if pick != self.active:
            self.active, self.switched_at = pick, self.now()
            return True
        return False

    def drive(self, uuid: str) -> Optional[dict]:
        return next((d for d in self.drives if d["uuid"] == uuid), None)

    def root(self) -> str:
        """The folder the show records into right now ('' = nowhere)."""
        if self.active == "sd":
            return self.sd_root
        d = self.drive(self.active)
        return os.path.join(d["mountpoint"], SUBDIR, "guests") if d and d.get("mountpoint") else ""

    def store(self) -> str:
        """The storage helper (--store id) for the drive in use."""
        if self.active == "sd":
            return STORE_FOR["sd"]
        d = self.drive(self.active)
        return STORE_FOR.get(d["role"], "") if d else ""

    def fstype(self) -> str:
        d = self.drive(self.active)
        return d["fstype"] if d else ""

    def in_use_name(self) -> str:
        if self.active == "sd":
            return self.sd_name
        return name_of(self.drive(self.active)) if self.active else ""

    # --- for the iPad ----------------------------------------------------------------------------------------------------------
    def _state(self, d: dict) -> tuple:
        """(state, reason) of one drive: green in use, amber fallback in use, red problem, '' nothing to do."""
        role, use = d["role"], d["uuid"] == self.active
        if role == "pi_record":
            p = self.problem(d)
            return ("green", "In use: the show records here and phones send their videos here") if use else \
                   ("red", f"PI RECORD is {p}: not used") if p else ("", "Ready")
        if role == "guest_approved":
            p = self.problem(d)
            if use:
                return "amber", "In use instead of PI RECORD"
            return ("red", f"Approved, but {p}") if p else ("", "Approved: used if PI RECORD is missing")
        if role == "guest_new":
            return "", "New drive: nothing is written to it until you choose"
        if role == "mac_format":
            return "", "Mac format: the Pi only reads it and never writes to it"
        if role == "readonly":
            return "red", "Read-only (write-protected): cannot be used"
        return "", "System disk: never used for recordings"

    def view(self) -> dict:
        rows = []
        for d in self.drives:
            st, why = self._state(d)
            rows.append(dict(d, name=name_of(d), state=st, reason=why, in_use=d["uuid"] == self.active, ask=d["role"] == "guest_new"))
        if self.sd_root:
            rows.append({"uuid": "sd", "name": "SD card", "label": "SD card", "role": "sd", "in_use": self.active == "sd", "ask": False,
                         "state": "amber" if self.active == "sd" else "", "mountpoint": None, "free_gb": None, "fstype": "", "read_only": False,
                         "reason": "In use: short shows only (the SD card is small and wears out)" if self.active == "sd" else "Last resort"})
        pi = next((d for d in self.drives if d["role"] == "pi_record"), None)
        why_not = f"PI RECORD is {self.problem(pi)}" if pi and self.problem(pi) else "PI RECORD missing"
        d = self.drive(self.active)
        if d is not None and d["role"] == "pi_record":
            banner, level = f"Recording to {name_of(d)}", "ok"
        elif d is not None:
            banner, level = f"{why_not}: recording to {name_of(d)}", "warn"
        elif self.active == "sd":
            banner, level = f"{why_not}: recording to {self.sd_name} (short shows only)", "warn"
        else:
            banner, level = f"{why_not}: the Pi is not recording", "bad"
        return {"drives": rows, "active": self.active, "active_name": self.in_use_name(), "banner": banner, "level": level,
                "switched_at": self.switched_at}

    # --- reformat confirmations ------------------------------------------------------------------------------------------------
    def issue_token(self, uuid: str, label: str = "") -> str:
        """The phrase the owner types to confirm erasing this drive. Good for a few minutes, for this drive only."""
        d = self.drive(uuid)
        name = (label or (d or {}).get("label") or "DRIVE").upper()
        phrase = f"ERASE {name}"
        self._tokens[uuid] = (phrase, self.now())
        return phrase

    def token_ok(self, uuid: str, typed) -> bool:
        t = self._tokens.get(uuid)
        if not t or not isinstance(typed, str) or self.now() - t[1] > TOKEN_S:
            return False
        return typed.strip() == t[0]

    def spend_token(self, uuid: str):
        self._tokens.pop(uuid, None)
