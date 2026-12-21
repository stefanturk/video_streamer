"""The USB cameras / HDMI capture dongles on the Pi: finding them. 1080p and live, 4K only while the Pi records: see App._usb_size."""
import glob
import os
import re
import subprocess
import time

BY_ID = "/dev/v4l/by-id"
HD, UHD = (1920, 1080), (3840, 2160)


def find_webcams(by_id: str = BY_ID) -> list:
    """The capture node of every camera plugged in (`...-video-index0`; index1 is its metadata node). [] if none, or no v4l at all."""
    return sorted(glob.glob(os.path.join(by_id, "*-video-index0")))


_DEV = re.compile(r"^\d+-\d+(\.\d+)*$")
REVIVE_AFTER_S = 60.0           # a camera missing this long after the app started gets its hub port power-cycled (then once more)
REVIVE_TRIES = 2


def usb_port_of(sysfs_path: str):
    """('2-2.3', 4) for a path through USB device 2-2.3.4 (hub 2-2.3, its port 4); None if it is not on a hub (or not USB at all)."""
    names = [p for p in sysfs_path.split("/") if _DEV.match(p)]
    if not names or "." not in names[-1]:
        return None
    hub, port = names[-1].rsplit(".", 1)
    return hub, int(port)


def port_of_device(dev: str):
    """The hub port a /dev/v4l/by-id camera node hangs on."""
    node = os.path.basename(os.path.realpath(dev))
    return usb_port_of(os.path.realpath(os.path.join("/sys/class/video4linux", node)))


def usb_speed_mbit(dev: str, sys_root: str = "/sys/class/video4linux"):
    """How fast the USB device behind a camera node runs, in Mbit/s (480 = USB 2, 5000 = USB 3), read from the speed file of the camera's own
    USB device in sysfs; None when it cannot be read."""
    try:
        node = os.path.basename(os.path.realpath(dev))
        d = os.path.realpath(os.path.join(sys_root, node))
        while d and d != "/":
            f = os.path.join(d, "speed")
            if os.path.isfile(f):
                return int(float(open(f).read().strip()))
            d = os.path.dirname(d)
    except (OSError, ValueError):
        pass
    return None


def cycle_port(port, run=subprocess.run) -> bool:
    """Cut power to one hub port for 3 s and give it back (uhubctl). The dongle on the Pi's powered hub sometimes does not come up after
    a Pi reboot until this is done (measured 2026-11-29: port 'not attached' for hours, enumerated about 20 s after the cycle)."""
    hub, n = port
    try:
        r = run(["sudo", "-n", "uhubctl", "-l", hub, "-p", str(n), "-a", "cycle", "-d", "3"], capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception as e:
        print("usb port cycle failed:", e, flush=True)
        return False


class Scanner:
    """Looks for the cameras and tells the app about each one. `gone_after` empty scans in a row (about 20 s) before a camera is called
    unplugged: a USB hiccup is not an unplug (the camera's own reader keeps retrying every second meanwhile).

    A camera that never appeared since the app started is given a power cycle of the hub port it was last seen on (`saved_port`,
    kept by `save_port`): after REVIVE_AFTER_S, never while recording, at most REVIVE_TRIES times. A camera seen once is not this problem."""

    def __init__(self, app, find=find_webcams, pinned: str = "", revive=None, recording=lambda: False,
                 saved_port=lambda: None, save_port=lambda p: None, clock=time.monotonic, port_of=port_of_device,
                 gone_after: int = 2):
        self.app, self.find, self.pinned = app, find, pinned
        self.revive, self.recording, self.saved_port, self.save_port = revive, recording, saved_port, save_port
        self.clock, self.port_of, self.gone_after = clock, port_of, gone_after
        self.missing: dict = {}                     # device -> empty scans in a row (only for devices seen and not yet told gone)
        self.ever_seen, self.revives, self.revive_at = False, 0, clock() + REVIVE_AFTER_S

    def _remember(self, dev):
        try:
            port = self.port_of(dev)
        except Exception:
            return
        if port and port != self.saved_port():
            self.save_port(port)

    def _maybe_revive(self):
        if self.ever_seen or self.pinned or self.revive is None or self.revives >= REVIVE_TRIES or self.clock() < self.revive_at:
            return
        port = self.saved_port()
        if not port or self.recording():
            return
        self.revives += 1
        self.revive_at = self.clock() + REVIVE_AFTER_S
        try:
            self.revive(tuple(port))
        except Exception as e:                      # never take the scanner down
            print("usb revive error:", e, flush=True)

    def scan(self):
        found = [self.pinned] if self.pinned else self.find()
        for dev in found:
            self.missing[dev] = 0
            if not self.ever_seen and not self.pinned:
                self._remember(dev)
            self.ever_seen = True
            self.app.usb_seen(dev)
        if not found:
            self._maybe_revive()
        for dev in [d for d in self.missing if d not in found]:
            self.missing[dev] += 1
            if self.missing[dev] >= self.gone_after:
                del self.missing[dev]
                self.app.usb_gone(dev)

    def run(self, stop, every: float = 10.0):
        while not stop.is_set():
            try:
                self.scan()
            except Exception as e:                  # the scanner must never take the server down
                print("webcam scan error:", e, flush=True)
            stop.wait(every)
