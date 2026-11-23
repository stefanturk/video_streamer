"""The USB cameras / HDMI capture dongles on the Pi: finding them. 1080p and live, 4K only while the Pi records: see App._usb_size."""
import glob
import os

BY_ID = "/dev/v4l/by-id"
HD, UHD = (1920, 1080), (3840, 2160)


def find_webcams(by_id: str = BY_ID) -> list:
    """The capture node of every camera plugged in (`...-video-index0`; index1 is its metadata node). [] if none, or no v4l at all."""
    return sorted(glob.glob(os.path.join(by_id, "*-video-index0")))


class Scanner:
    """Looks for the cameras and tells the app about each one. Two empty scans in a row (20 s) before a camera is called unplugged:
    a USB hiccup is not an unplug."""

    def __init__(self, app, find=find_webcams, pinned: str = ""):
        self.app, self.find, self.pinned = app, find, pinned
        self.missing: dict = {}                     # device -> empty scans in a row (only for devices seen and not yet told gone)

    def scan(self):
        found = [self.pinned] if self.pinned else self.find()
        for dev in found:
            self.missing[dev] = 0
            self.app.usb_seen(dev)
        for dev in [d for d in self.missing if d not in found]:
            self.missing[dev] += 1
            if self.missing[dev] >= 2:
                del self.missing[dev]
                self.app.usb_gone(dev)

    def run(self, stop, every: float = 10.0):
        while not stop.is_set():
            try:
                self.scan()
            except Exception as e:                  # the scanner must never take the server down
                print("webcam scan error:", e, flush=True)
            stop.wait(every)
