"""The Pi sends shows to the Mac by itself (2026-11-24, the owner: "turn the rig on and everything moves").

A show on the recording drive is the folder `guests/<show>/` (the USB camera, guests, `<show> Audio`), PLUS the phones' 4K that arrived
in `phones/<phone>/` while nothing recorded. Each phone file joins the show it was filmed in, by the time in its name (VS_YYYYMMDD_HHMMSS,
the phone's clock), so on the Mac a show is one folder: `<show>/Phones/<phone>/VS_….mp4`. A file from no show goes to "Other <day>".
Pure functions here; the app runs them."""
import os
import re
import time
from typing import Dict, List, Optional, Tuple

from .sender import MANIFEST, files_of
from .setnames import night_date, parse_stamp, title

SHOW_RE = re.compile(r"(\d{8})-(\d{6})")
NAME_TIME = re.compile(r"(\d{8})_(\d{6})")
EARLY_S = 120          # a phone may start this much before the show's own start (clocks drift, the phone starts first)
LONGEST_S = 3 * 3600   # a phone file starting later than this after a show's start is not that show's
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".ts", ".mkv")
NOT_WORK = {"manifest.json", MANIFEST}


def retry_delay(rel: str, tries: int) -> float:
    """Seconds before a file that failed `tries` times is tried again. A big file waits longer each time (so newer shows go meanwhile);
    show.json is tiny and the Mac files nothing of a set without it, so it is tried again almost at once."""
    if os.path.basename(rel) == "show.json":
        return 5.0
    return min(3600, 60 * 2 ** (max(tries, 1) - 1))


def show_start(name: str) -> Optional[float]:
    m = SHOW_RE.fullmatch(name)
    if not m:
        return None
    return parse_stamp(m.group(1) + m.group(2))


def phone_files(phones_dir: str) -> List[Tuple[str, str, str, float]]:
    """(phone, file name, path, start time) for every finished video under phones/<phone>/ (dot folders such as .parts skipped)."""
    out = []
    try:
        pids = sorted(os.listdir(phones_dir))
    except OSError:
        return out
    for pid in pids:
        d = os.path.join(phones_dir, pid)
        if pid.startswith(".") or not os.path.isdir(d):
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            if n.startswith(".") or not n.lower().endswith(VIDEO_EXT) or not os.path.isfile(p):
                continue
            m = NAME_TIME.search(n)
            t = None
            if m:
                t = parse_stamp(m.group(1) + m.group(2))
            if t is None:
                try:
                    t = os.path.getmtime(p)
                except OSError:
                    continue                          # gone meanwhile (the sender cleared it)
            out.append((pid, n, p, t))
    return out


def assign(shows: List[str], files) -> Tuple[Dict[str, Dict[str, str]], Dict[str, Dict[str, str]]]:
    """Phone files -> ({show: {"Phones/<phone>/<name>": path}}, {"Other <day>": {...}}). A file belongs to the latest show that started
    no more than EARLY_S after it, if it began within LONGEST_S of that start and before the next show."""
    starts = sorted((t, s) for s in shows for t in [show_start(s)] if t is not None)
    got: Dict[str, Dict[str, str]] = {s: {} for _, s in starts}
    other: Dict[str, Dict[str, str]] = {}
    for pid, name, path, t in files:
        rel = f"Phones/{pid}/{name}"
        home = None
        for i, (st, s) in enumerate(starts):
            nxt = starts[i + 1][0] if i + 1 < len(starts) else None
            if st - EARLY_S <= t <= st + LONGEST_S and (nxt is None or t < nxt - EARLY_S):
                home = s
        if home is not None:
            got[home][rel] = path
        else:
            other.setdefault("Other " + night_date(t), {})[rel] = path
    return got, other


def done_record(record: Dict[str, list], archive: bool) -> Dict[str, list]:
    """The entries that count as sent now: [size, mtime, on_archive]. One sent to a Mac's own disk counts only while no archive (the 2TB)
    is there; once it is, the file goes again so it lands on the 2TB and the Pi may clear its copy."""
    return {k: v for k, v in record.items() if not archive or (len(v) >= 3 and v[2])}    # no mark (before 2026-11-24 late): unknown, so again


def pending_files(show_dir: str, extras: Dict[str, str], record: Dict[str, list], archive: bool = False) -> List[Tuple[str, int]]:
    """(rel, size) of everything in this show not yet sent as it is now (size and modification time as recorded when the helper
    verified it). The show's own notes (manifest.json, vs-manifest.json) are not work by themselves."""
    record = done_record(record, archive)
    out = []
    def add(rel, path):
        try:
            st = os.stat(path)
        except OSError:
            return
        if st.st_size == 0:
            return                                    # an empty file (a camera that died at the start): nothing to send, never "work"
        r = record.get(rel)
        if not r or r[0] != st.st_size or abs(r[1] - st.st_mtime) > 1e-3:
            out.append((rel, st.st_size))
    for rel in files_of(show_dir) if os.path.isdir(show_dir) else []:
        if rel not in NOT_WORK:
            add(rel, os.path.join(show_dir, rel))
    for rel, p in sorted(extras.items()):
        add(rel, p)
    return out


def work_left(show_dir: str, extras: Dict[str, str], record: Dict[str, list], archive: bool = False) -> bool:
    return bool(pending_files(show_dir, extras, record, archive))


def name_time(name: str) -> Optional[float]:
    m = NAME_TIME.search(name or "")
    if not m:
        return None
    return parse_stamp(m.group(1) + m.group(2))


def show_title(show: str) -> str:
    """'20261124-220315' -> 'Tue 24 Nov, 22:03'; anything else as it is."""
    t = show_start(show)
    return title(t) if t is not None else show
