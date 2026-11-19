"""The USB camera / HDMI capture dongle on the Pi: finding it, and which size it should run at."""
import glob
import os

BY_ID = "/dev/v4l/by-id"
HD, UHD = (1920, 1080), (3840, 2160)


def find_webcams(by_id: str = BY_ID) -> list:
    """The capture node of every camera plugged in (`...-video-index0`; index1 is its metadata node). [] if none, or no v4l at all."""
    return sorted(glob.glob(os.path.join(by_id, "*-video-index0")))


def size_for(recording: bool, drive_ok: bool) -> tuple:
    """4K only while the show is recording AND the Pi has a drive to put it on; every other time 1080p (a 4K picture on the live
    program with nowhere to keep it is just load on the Pi and on the Wi-Fi)."""
    return UHD if recording and drive_ok else HD


class Scanner:
    """Looks for the camera and tells the app. Two empty scans in a row (20 s) before it is called unplugged: a USB hiccup is not an unplug."""

    def __init__(self, app, find=find_webcams, pinned: str = ""):
        self.app, self.find, self.pinned = app, find, pinned
        self.missing, self.told_gone = 0, True

    def scan(self):
        found = [self.pinned] if self.pinned else self.find()
        if found:
            self.missing, self.told_gone = 0, False
            self.app.usb_seen(found[0])
            return
        self.missing += 1
        if self.missing >= 2 and not self.told_gone:
            self.told_gone = True
            self.app.usb_gone()

    def run(self, stop, every: float = 10.0):
        while not stop.is_set():
            try:
                self.scan()
            except Exception as e:                  # the scanner must never take the server down
                print("webcam scan error:", e, flush=True)
            stop.wait(every)
