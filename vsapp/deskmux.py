"""The desk's show mix inside the USB camera's file, made on the Pi right after Stop (2026-11-30, the owner: "add channels 7 and 8 to the USB
Camera on the Pi ... then the file will be processed if I want to send it somewhere else").

The Pi records the USB camera as `<show>/usb.ts` with no sound, and the desk's channels beside it as `<show> Audio/ChNN.wav`. The Mac used to
repackage the .ts as .mp4 and add the show mix (channels 7 and 8) afterwards. Here the same is done once on the Pi, in ONE ffmpeg run:
the picture is copied (never re-encoded), channels 7 and 8 become a stereo AAC track, and the result is `usb.mp4`. The `.ts` is removed only
after the new file has been checked (same number of pictures, a sound track present). Any doubt leaves the `.ts` exactly as it was, and the Mac's
own repackaging and desk-sound step still handle it. Standard library + ffmpeg only; it runs niced and stops at once when a show starts."""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, Optional, Tuple

from .autosend import show_start

MIX = (7, 8)                       # the show mix's mixer channels when the set names none (vsapp/setnames.py MIX_USB; a set's own come from its "audio")
MAX_EARLY_S = 5.0                  # a camera whose first picture is further BEFORE the show's start than this is not trusted: left to the Mac
USB_SOURCE = re.compile(r"usb\d*")  # the recorder's source names of the USB cameras ("usb", "usb2"): guests and screens have their own sound
FRAME_SLACK = 2                    # pictures that may differ between the .ts and the .mp4 (as tools/mac_filer.remux)


NICE = 10                          # 2026-12-12: was 19 + idle disk class (-c3): the two camera files took 27 s and 17 s, one after the other, for what an idle
IONICE = ("-c2", "-n6")            # computer does in under a second. The work only ever runs between shows and stops at once when one starts, so it may
WORKERS = 2                        # have a normal-ish share (the rig's own work is never lower than the lowest ordinary class), and the cameras go in parallel


def _low() -> List[str]:
    """Run beneath the live rig, but not starved: a low CPU priority and the lowest ordinary disk class (a stalled drive broke the sound
    on 2026-11-29, when the work still ran during a show; it no longer can, it stops the moment a show starts)."""
    if os.name != "posix":
        return []
    return ["nice", "-n", str(NICE)] + (["ionice", *IONICE] if shutil.which("ionice") else [])


def _probe(args: List[str], timeout: float = 600) -> Optional[str]:
    """The tool's output, or None when it could not run or failed: "cannot tell" must never read as "nothing there"."""
    try:
        r = subprocess.run(_low() + args, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout or b"").decode("utf-8", "replace") if r.returncode == 0 else None


def has_audio(path: str, ffprobe: str = "ffprobe") -> bool:
    """True when it has a sound track. True also when that cannot be told (the file is then left alone)."""
    out = _probe([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", path], 120)
    return out is None or bool(out.strip())


def packets(path: str, ffprobe: str = "ffprobe") -> Optional[int]:
    out = _probe([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", path])
    try:
        return int((out or "").strip().split()[0].strip(",")) or None
    except (ValueError, IndexError):
        return None


def leading_nonkey(path: str, ffprobe: str = "ffprobe", look: int = 900) -> int:
    """Pictures before the first keyframe (a .ts starting mid-group): an .mp4 leaves them out, so they are not a loss."""
    flags = (_probe([ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+#{look}", "-show_entries", "packet=flags", "-of", "csv=p=0", path], 120) or "").split()
    for i, f in enumerate(flags):
        if "K" in f:
            return i
    return 0


def camera_offset(show_dir: str, name: str) -> Optional[float]:
    """Seconds the camera's first picture came after the show started (the desk's sound starts with the show), read from the recorder's own
    manifest.json for THIS file. None = do not touch the file: it is not the first and only piece of a USB camera's clip (a camera that came
    back, a recovered or split file starts at another time of the show), or its start is unknown."""
    try:
        with open(os.path.join(show_dir, "manifest.json")) as fh:
            sources = json.load(fh)["sources"]
        start = show_start(os.path.basename(os.path.normpath(show_dir)))
        for n, src in sources.items():
            if USB_SOURCE.fullmatch(n) and src.get("file") == name and list(src.get("pieces") or [name]) == [name]:
                off = float(src["first"]) - start
                return off if off >= -MAX_EARLY_S else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def clean_stale(show_dir: str) -> int:
    """A `<name>.mp4.part` left by a power cut or a restart in the middle of a run: removed (call only when no run is going). Returns how many."""
    n = 0
    try:
        names = os.listdir(show_dir)
    except OSError:
        return 0
    for f in names:
        if f.endswith(".mp4.part") and not f.startswith("."):
            try:
                os.remove(os.path.join(show_dir, f)); n += 1
            except OSError:
                pass
    return n


def pending(show_dir: str, sent: Optional[set] = None, ffprobe: str = "ffprobe", skip: Optional[set] = None,
            mix: Tuple[int, ...] = MIX) -> List[Tuple[str, str, str, str, float]]:
    """[(ts, mp4, wav7, wav8, offset)] of this show that still need their mixer sound: a USB camera's first clip (a top-level .ts with no sound
    that the recorder's manifest names as a "usb" source; never a guest's or a screen's), no .mp4 yet, not sent before
    (a file the Mac already has is never changed), and the show mix's two channels finished (no .part, no second piece). `skip` {(path, size)}
    remembers files that need nothing (they have sound) or failed, so they are not probed again every few seconds. `mix`: the set's show-mix
    channels (2026-12-02, the shared channel list); a one-channel mix is heard on both sides."""
    show = os.path.basename(os.path.normpath(show_dir))
    adir = os.path.join(show_dir, f"{show} Audio")
    mix = tuple(mix or MIX)[:2]
    wavs = [os.path.join(adir, f"Ch{c:02d}.wav") for c in mix]
    if not all(os.path.isfile(w) and os.path.getsize(w) > 44 for w in wavs):
        return []
    if any(os.path.exists(w + ".part") or os.path.exists(os.path.join(adir, f"Ch{c:02d}-2.wav")) for w, c in zip(wavs, mix)):
        return []                                          # still being written, or in pieces: the Mac's way handles it
    try:
        names = sorted(os.listdir(show_dir))
    except OSError:
        return []
    out = []
    for n in names:
        if not n.lower().endswith(".ts") or n.startswith(".") or (sent and n in sent):
            continue
        ts, mp4 = os.path.join(show_dir, n), os.path.join(show_dir, os.path.splitext(n)[0] + ".mp4")
        if not os.path.isfile(ts) or os.path.getsize(ts) == 0 or os.path.exists(mp4) or os.path.exists(mp4 + ".part"):
            continue
        key = (ts, os.path.getsize(ts))
        if skip is not None and key in skip:
            continue
        off = camera_offset(show_dir, n)
        if off is None:
            continue                                       # not a USB camera's whole first clip: the Mac's way handles it
        if has_audio(ts, ffprobe):
            if skip is not None:
                skip.add(key)
            continue                                       # a guest's file has its own sound
        out.append((ts, mp4, wavs[0], wavs[-1], off))
    return out


def mux(ts: str, mp4: str, wav7: str, wav8: str, offset: float = 0.0, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
        stop: Callable[[], bool] = lambda: False, nice: bool = True, timing: Optional[dict] = None) -> str:
    """One .ts + the two mix channels -> `mp4`, checked. '' when done (the .ts is removed), else why not (nothing was changed).
    `offset`: the camera's first picture is that many seconds after the desk's sound began; the sound is cut by it (or, if negative, delayed)."""
    part = mp4 + ".part"
    tm = timing if timing is not None else {}
    t_ = time.monotonic()

    def lap(key: str) -> None:                               # 2026-12-12: where the seconds go, per phase (logged with deskmux_done)
        nonlocal t_
        now = time.monotonic(); tm[key] = round(tm.get(key, 0.0) + now - t_, 2); t_ = now
    if has_audio(ts, ffprobe):
        return "the .ts has sound of its own (or it could not be checked)"
    lap("probe_s")
    cmd = (_low() if nice else []) + [ffmpeg, "-v", "error", "-y", "-fflags", "+genpts", "-i", ts]
    for w in (wav7, wav8):
        cmd += (["-ss", f"{offset:.3f}"] if offset > 0 else []) + ["-i", w]
    late = f",adelay={int(round(-offset * 1000))}:all=1" if offset < 0 else ""        # a camera that began before the show: the sound starts later
    cmd += ["-filter_complex", f"[1:a][2:a]amerge=inputs=2{late}[a]", "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", "-f", "mp4", part]

    def drop(why: str) -> str:
        try:
            os.remove(part)
        except OSError:
            pass
        return why
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as e:
        return f"ffmpeg did not run: {e}"
    while True:
        try:
            _, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if stop():
                p.kill(); p.communicate()
                return drop("stopped: a show started")
    lap("ffmpeg_s")
    if p.returncode != 0 or not os.path.isfile(part):
        return drop("ffmpeg refused: " + (err or b"").decode("utf-8", "replace").strip()[-200:])
    if stop():
        return drop("stopped: a show started")
    n0 = packets(ts, ffprobe)
    lap("count_ts_s")
    if stop():
        return drop("stopped: a show started")
    n1 = packets(part, ffprobe)
    lap("count_mp4_s")
    if n0:
        n0 -= leading_nonkey(ts, ffprobe)
    lap("lead_s")
    if not n0 or not n1 or abs(n0 - n1) > FRAME_SLACK:
        return drop(f"the .mp4 does not match the .ts ({n0} vs {n1} pictures)")
    if not _probe([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", part], 120):
        return drop("the .mp4 has no sound")
    lap("verify_s")
    if stop():
        return drop("stopped: a show started")
    try:
        with open(part, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(part, mp4)
        fd = os.open(os.path.dirname(mp4), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.remove(ts)                                      # only now: the checked .mp4 is in place and on the disk
    except OSError as e:
        return drop(f"could not finish: {e}")
    lap("finish_s")
    return ""


def process(show_dir: str, sent: Optional[set] = None, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe", log: Callable = lambda *a, **k: None,
            stop: Callable[[], bool] = lambda: False, skip: Optional[set] = None, mix: Tuple[int, ...] = MIX) -> int:
    """Give every sound-less camera file of this show its mixer sound. Returns how many became .mp4. `skip` (a set of (path, size)) remembers
    files that already failed this run, so a bad one is not tried again every few seconds."""
    jobs = []
    for ts, mp4, w7, w8, off in pending(show_dir, sent, ffprobe, skip, mix):
        key = (ts, os.path.getsize(ts))
        if stop():
            break
        if skip is not None and key in skip:
            continue
        jobs.append((ts, mp4, w7, w8, off, key))
    done = [0]
    lock = threading.Lock()

    def one(job):
        ts, mp4, w7, w8, off, key = job
        if stop():
            return
        t0 = time.monotonic()
        timing: dict = {}
        why = mux(ts, mp4, w7, w8, off, ffmpeg, ffprobe, stop, timing=timing)
        if why:
            if skip is not None and not why.startswith("stopped"):
                with lock:
                    skip.add(key)
            log("deskmux_failed", file=os.path.basename(ts), why=why)
        else:
            with lock:
                done[0] += 1
            log("deskmux_done", file=os.path.basename(mp4), seconds=round(time.monotonic() - t0, 1), size_mb=round(os.path.getsize(mp4) / 1e6, 1), **timing)
    workers = max(1, min(WORKERS, len(jobs)))
    if workers == 1:
        for j in jobs:
            one(j)
    else:                                              # 2026-12-12: the cameras' files are independent: both at once
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="deskmux-job") as pool:
            list(pool.map(one, jobs))
    return done[0]
