"""show.json: what every file of a set is called on the 2TB (2026-11-25, approach B).

The Pi keeps its own time-named folders (the copy engine keys on them) and writes this file into the set's folder on PI RECORD at
Record, at Stop and on every rename. It is sent before the set's other files. The Mac's filer reads it and puts each checked file at
`<root>/<shows_folder>/<set>/<to>`, where "Video/x" means "<set> Video/x", "Audio/x" means "<set> Audio/x" and a top-level "x"
means "<set> x". The Pi decides every name; the Mac only carries them out.

    files   {rel on the Pi: {"to", "kind", ...}}       the set's folder, plus its phones' 4K as "Phones/<phone>/<name>"
    direct  {"<phone>/<name>": {"to", "kind"}}         phone files that went straight to the Mac (they arrive under the phone's name)
"""
import json
import os
import re
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from . import setnames as sn
from .sender import MANIFEST, files_of

NAME = "show.json"
VERSION = 1
HIDDEN = ".video_streamer/"                     # the Pi's own notes: in the set's folder, out of movie_maker's and Finder's way
VIDEO_EXT = (".ts", ".mp4", ".mov", ".m4v", ".mkv")
_CHANNEL = re.compile(r"^[^/]* Audio/Ch(\d{2})(?:-(\d+))?\.wav$")
_AUDIO_NOTE = re.compile(r"^[^/]* Audio/(gaps\.log|audio-dropped\.json)$")
_PHONE = re.compile(r"^Phones/([^/]+)/([^/]+)$")
_USB_ANY = re.compile(r"^usb\d*(?:-\d+)?\.(?:ts|mp4|mov|m4v|mkv)$")
_SUFFIX = re.compile(r"(?:-recovered(?:-\d+)?|-p\d+|-\d+)+$")


def _usb_ids(show_dir: str) -> set:
    """The recorder's clip keys that were plugged-in USB cameras (manifest.json "usb": true), so a camera is known by what it is, not its name."""
    try:
        with open(os.path.join(show_dir, "manifest.json")) as fh:
            return {k for k, s in json.load(fh)["sources"].items() if isinstance(s, dict) and s.get("usb") is True}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()


def _camera_of(stem: str, cameras: Dict[str, str]) -> str:
    """'usb-2' -> 'usb': the camera id a recorded file belongs to (known ids first, as an id may hold a dash itself)."""
    for aid in sorted(cameras, key=len, reverse=True):
        if stem == aid or (stem.startswith(aid + "-") and _SUFFIX.fullmatch(stem[len(aid):])):
            return aid
    return _SUFFIX.sub("", stem) or stem


def build(show_id: str, show_dir: str, band: str, where: str, shows_folder: str, set_name: str, cameras: Dict[str, str],
          desk: Dict[str, str], start: Optional[float], stop: Optional[float], extras: Optional[Dict[str, str]] = None,
          direct: Iterable[Tuple[str, str, float]] = (), gone: Iterable[str] = (), mix: Optional[Iterable[int]] = None,
          inputs: Optional[Iterable[int]] = None) -> dict:
    """The show.json of one set. `cameras` {camera id: name on the control panel}, `mixer` {"11": "KICK"}, `extras` {rel: path} its
    phones' files on PI RECORD, `direct` [(phone id, file name, start time)] its phone files already on the Mac. `mix` the set's show-mix
    channels (one or two; default 7+8) and `inputs` its mixer inputs (default 11-32), from the shared channel list it was recorded with."""
    mix = list(mix or sn.MIX_USB)
    inputs = set(inputs) if inputs is not None else set(range(sn.FIRST_INPUT_USB, sn.LAST_INPUT_USB + 1))
    files: Dict[str, dict] = {}
    videos: List[Tuple[str, str, float, str]] = []          # (key, camera name, time, extension) for setnames.video_names
    rels = [r for r in (files_of(show_dir) if os.path.isdir(show_dir) else []) if r != NAME]
    gone = [r for r in gone if r not in rels and r not in (NAME, MANIFEST)]       # sent and cleared from the Pi: still named
    extras = dict(extras or {}, **{r: "" for r in gone if r.startswith("Phones/")})
    rels += [r for r in gone if not r.startswith("Phones/")]
    # 2026-12-03, one copy of the stream: every USB camera file of the set is an .mp4 (deskmux put the stream pair in it), sent
    # and cleared ones included: then there is no separate Full Show file. One clip still a .ts = the Full Show stays.
    usb_ids = _usb_ids(show_dir)
    def _is_usb_video(r):
        stem, ext = os.path.splitext(r)
        return bool(_USB_ANY.match(r)) or ("/" not in r and ext.lower() in VIDEO_EXT and _camera_of(stem, {i: i for i in usb_ids}) in usb_ids)
    usb_video = [r for r in rels if _is_usb_video(r)]
    carried = bool(usb_video) and all(os.path.splitext(r)[1].lower() == ".mp4" for r in usb_video)
    for rel in rels:
        m = _CHANNEL.match(rel)
        if m:
            usb, part = int(m.group(1)), int(m.group(2) or 1)
            if usb in mix and carried:                      # the USB camera's .mp4 carries the stream: these two stay, out of sight, not a 2nd copy
                files[rel] = {"to": HIDDEN + "stream/" + os.path.basename(rel), "kind": "note", "carried": True}
            elif usb in mix:                                # one channel: "M", the Mac makes it both sides of the Full Show
                files[rel] = {"to": sn.FULL_SHOW, "kind": "mix", "side": "M" if len(mix) == 1 else "L" if usb == mix[0] else "R"}
            elif usb not in inputs:                         # not a mixer input (main mix, the lights' beat feed): kept, out of the multitrack
                files[rel] = {"to": "Audio/More channels/" + sn.channel_name(usb, None, part), "kind": "extra", "usb": usb}
            else:
                files[rel] = {"to": "Audio/" + sn.channel_name(usb, desk.get(str(usb)), part), "kind": "channel", "usb": usb}
            continue
        m = _AUDIO_NOTE.match(rel)
        if m:
            files[rel] = {"to": "Audio/" + m.group(1), "kind": "note"}
            continue
        stem, ext = os.path.splitext(rel)
        if "/" not in rel and ext.lower() in VIDEO_EXT:
            aid = _camera_of(stem, cameras)
            try:
                t = os.path.getmtime(os.path.join(show_dir, rel))
            except OSError:
                t = 0.0
            videos.append(("f|" + rel, cameras.get(aid) or aid, t, ".mp4" if ext.lower() == ".ts" else ext))
            continue
        files[rel] = {"to": HIDDEN + rel, "kind": "note"}
    files[MANIFEST] = {"to": HIDDEN + MANIFEST, "kind": "note"}       # the sender's own list, sent last with every set
    for rel in sorted(extras or {}):
        m = _PHONE.match(rel)
        if not m:
            continue
        t = sn.parse_stamp("".join(re.findall(r"\d", m.group(2)))[:14]) or 0.0
        videos.append(("f|" + rel, cameras.get(m.group(1)) or m.group(1), t, os.path.splitext(rel)[1]))
    for pid, name, t in direct:
        videos.append((f"d|{pid}/{name}", cameras.get(pid) or pid, t or 0.0, os.path.splitext(name)[1]))
    out_direct: Dict[str, dict] = {}
    for key, fname in sn.video_names(videos).items():
        where_, rel = key.split("|", 1)
        if where_ == "d":
            out_direct[rel] = {"to": "Video/" + fname, "kind": "phone"}
        elif rel.startswith("Phones/"):
            files[rel] = {"to": "Video/" + fname, "kind": "phone"}
        else:
            files[rel] = {"to": "Video/" + fname, "kind": "camera", "remux": True} if rel.lower().endswith(".ts") else \
                {"to": "Video/" + fname, "kind": "camera"}
    return {"v": VERSION, "id": show_id, "set": set_name, "band": band or "", "where": where or "", "shows_folder": shows_folder,
            "start": start, "stop": stop, "cameras": dict(cameras), "desk_names_missing": not desk,
            "files": dict(sorted(files.items())), "direct": dict(sorted(out_direct.items()))}


def with_people(data: dict, people: Optional[Dict[str, list]]) -> dict:
    """2026-12-13: who plays what, where, on which camera (key = camera id) goes into show.json; no "people" key when nobody is tagged."""
    tags = {k: list(v) for k, v in (people or {}).items() if v}
    if tags:
        data["people"] = tags
    return data


def keep_sent(old: Optional[dict], new: dict) -> dict:
    """The new show.json, but every file the old one named that is no longer on the Pi (sent and cleared) keeps its name, and new
    files are numbered around those: names never shift once a file has gone to the Mac (and the file does not change for nothing)."""
    if not old:
        return new
    out = dict(new)
    for part in ("files", "direct"):
        cur, prev = dict(new.get(part) or {}), old.get(part) or {}
        kept = {k: v for k, v in prev.items() if k not in cur}
        used = {v.get("to", "").lower() for v in kept.values()}
        for k, v in sorted(cur.items()):
            to = v.get("to", "")
            if to.lower() in used and v.get("kind") != "mix":
                stem, ext = os.path.splitext(to)
                n = 2
                while f"{stem} {n}{ext}".lower() in used:
                    n += 1
                v = dict(v, to=f"{stem} {n}{ext}")
            used.add(v.get("to", "").lower()); cur[k] = v
        out[part] = dict(sorted({**kept, **cur}.items()))
    return out


def set_names(sets: Dict[str, dict], folder_of: Callable[[str], str]) -> Dict[str, Tuple[str, str]]:
    """{set id: {start, band, where}} -> {set id: (shows folder, set folder)}: in start order, so a band's second set at a venue that
    night is '... 2' and a rename never takes an older set's name."""
    taken: Dict[str, set] = {}
    out = {}
    for sid, s in sorted(sets.items(), key=lambda kv: (kv[1].get("start") or 0, kv[0])):
        folder = folder_of(s.get("band") or "")
        name = sn.set_folder(s.get("start") or 0, s.get("band"), s.get("where"), taken.get(folder, ()))
        taken.setdefault(folder, set()).add(name)
        out[sid] = (folder, name)
    return out


def write(show_dir: str, data: dict) -> str:
    p = os.path.join(show_dir, NAME)
    with open(p + ".tmp", "w") as fh:
        json.dump(data, fh, indent=1)
        fh.flush(); os.fsync(fh.fileno())
    os.replace(p + ".tmp", p)
    return p


def read(show_dir: str) -> Optional[dict]:
    try:
        with open(os.path.join(show_dir, NAME)) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and d.get("v") == VERSION else None
    except (OSError, ValueError):
        return None
