"""Stream out: the program to up to two RTMP/RTMPS destinations (e.g. our own site and Instagram) with ONE ffmpeg.

The program TS is already H.264 with a keyframe about every second (phones, USB camera, clips and the logo stage all encode a 1 s
GOP and the switcher only cuts on keyframes), so the picture is copied, never re-encoded. The sound becomes AAC 128k (Instagram
wants AAC). The two destinations go through ffmpeg's tee muxer with onfail=ignore, so one that drops does not stop the other.

Stream keys are secrets: they live only in a local file (STEEZY_STREAM_KEYS, else ~/.config/steezy/stream_keys.json) that must be
mode 0600 (a looser file is refused, not read). They are never logged and never put in /state: public() shows only a masked tail.
"Go live" is never saved: after a restart every destination is off, and off means no sink and no ffmpeg at all.
"""
import json
import os
import re
import shlex
import stat
import threading
from typing import Dict, List, Optional

MAX_DESTS = 2
DEFAULT_NAMES = ("steezysound", "Instagram")
URL_RE = re.compile(r"^rtmps?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[A-Za-z0-9._~\-/]*)?$")
KEY_RE = re.compile(r"^[A-Za-z0-9._~\-?=&%+@:,;]{1,512}$")     # no space, quote, backslash or | (the tee muxer's own characters)
NAME_MAX = 40


def keys_path() -> str:
    return os.environ.get("STEEZY_STREAM_KEYS") or os.path.expanduser("~/.config/steezy/stream_keys.json")


def mask(key: str) -> str:
    """What a page may see of a key: that there is one, and its last 4 characters if it is long enough to spare them."""
    if not key:
        return ""
    return "•" * 8 + (key[-4:] if len(key) >= 12 else "")


def dest_url(d: dict) -> str:
    return d["url"].rstrip("/") + "/" + d["key"]


def rtmp_cmd(dests: List[dict], ffmpeg: str = "ffmpeg") -> Optional[str]:
    """Program TS on stdin -> every enabled destination (with a URL and a key) as FLV over RTMP/RTMPS. None if none is enabled.
    The video is copied (no re-encode: the program already has ~1 s keyframes); the sound is AAC (-flags:a +global_header: FLV needs
    the AAC header up front and the tee muxer cannot ask for it itself). -tag:v 7: FLV's own tag for H.264; behind tee ffmpeg keeps the
    TS's tag (27) and the FLV muxer refuses it (ffmpeg 9.0, 2026-12-11). -progress lets the Sink count frames sent (the status chip)."""
    live = [d for d in dests if d.get("enabled") and d.get("url") and d.get("key")]
    if not live:
        return None
    for d in live:
        if not URL_RE.match(d["url"]) or not KEY_RE.match(d["key"]):
            raise ValueError("bad stream URL or key")
    tee = "|".join(f"[f=flv:onfail=ignore:flvflags=no_duration_filesize]{dest_url(d)}" for d in live)
    return (f"{ffmpeg} -hide_banner -nostdin -loglevel error -stats_period 0.5 -progress pipe:1 -fflags +genpts -f mpegts -i - "
            f"-map 0:v:0 -map 0:a:0? -c:v copy -tag:v 7 -c:a aac -b:a 128k -ar 48000 -flags:a +global_header -f tee {shlex.quote(tee)}")


class StreamOut:
    """Up to two destinations {name, url, key, enabled}. Name, URL and key are kept in the local key file; enabled is this run only."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or keys_path()
        self.lock = threading.Lock()
        self.error = ""                                   # why the key file could not be read (shown on the page, no secrets in it)
        self.dests: List[dict] = [{"name": n, "url": "", "key": "", "enabled": False} for n in DEFAULT_NAMES]
        self.load()

    # --- the key file -------------------------------------------------------------------------
    def load(self):
        self.error = ""
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return
        except OSError as e:
            self.error = f"can't read the stream key file ({e.strerror})"
            return
        if stat.S_IMODE(st.st_mode) & 0o077:
            self.error = f"the stream key file is readable by others: run  chmod 600 {self.path}"
            return
        try:
            with open(self.path) as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            self.error = "the stream key file is not valid JSON"
            return
        items = raw.get("destinations") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            self.error = "the stream key file has no destinations list"
            return
        for i, it in enumerate(items[:MAX_DESTS]):
            if isinstance(it, dict):
                d = self.dests[i]
                d["name"] = str(it.get("name") or d["name"])[:NAME_MAX]
                d["url"] = str(it.get("url") or "")
                d["key"] = str(it.get("key") or "")

    def save(self):
        """Written to a temp file created 0600, then renamed over the old one (never a moment with the keys world-readable)."""
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        body = json.dumps({"destinations": [{k: d[k] for k in ("name", "url", "key")} for d in self.dests]}, indent=1)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, body.encode())
        finally:
            os.close(fd)
        os.replace(tmp, self.path)
        self.error = ""

    # --- the page -----------------------------------------------------------------------------
    def update(self, i: int, name: Optional[str] = None, url: Optional[str] = None, key: Optional[str] = None,
               enabled: Optional[bool] = None) -> bool:
        """Change destination i. A key of None (or "") keeps the saved one. Returns True if the ffmpeg command changes."""
        if not isinstance(i, int) or not 0 <= i < MAX_DESTS:
            raise ValueError("no such destination")
        if self.error and not (enabled is False and name is None and url is None and not key):
            raise ValueError(self.error)                  # never overwrite (or stream from) a key file we refused to read
        with self.lock:
            before = self.command()
            d = dict(self.dests[i])
            if name is not None:
                d["name"] = str(name).strip()[:NAME_MAX] or DEFAULT_NAMES[i]
            if url is not None:
                url = str(url).strip()
                if url and not URL_RE.match(url):
                    raise ValueError("the URL must start with rtmp:// or rtmps:// (no spaces)")
                d["url"] = url
            if key:
                key = str(key).strip()
                if not KEY_RE.match(key):
                    raise ValueError("that stream key has characters it can't have (spaces, quotes, | or \\)")
                d["key"] = key
            if enabled is not None:
                d["enabled"] = bool(enabled)
            if d["enabled"] and not (d["url"] and d["key"]):
                raise ValueError("give it a URL and a stream key first")
            stored = any(d[k] != self.dests[i][k] for k in ("name", "url", "key"))
            self.dests[i] = d
            if stored:
                self.save()
            return self.command() != before

    def command(self, ffmpeg: str = "ffmpeg") -> Optional[str]:
        return rtmp_cmd(self.dests, ffmpeg)

    def any_enabled(self) -> bool:
        return any(d["enabled"] for d in self.dests)

    def public(self, sink=None) -> Dict:
        """For /state: no keys, only whether one is saved and its masked tail. `sink` is the engine's stream-out Sink (or None)."""
        return {"error": self.error, "status": status(sink, self.any_enabled()),
                "dests": [{"name": d["name"], "url": d["url"], "has_key": bool(d["key"]), "key_mask": mask(d["key"]),
                           "enabled": d["enabled"]} for d in self.dests]}


def status(sink, enabled: bool) -> str:
    """The chip: off | waiting (live, but no program is flowing yet) | connecting | live | retrying."""
    if not enabled or sink is None:
        return "off"
    alive = sink.proc is not None and sink.proc.poll() is None
    if not alive:
        return "retrying" if sink.respawns else "waiting"
    if sink.frames_out:
        return "live"
    return "connecting"
