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
import signal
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
MIX_CODER = "fast"                 # 2026-12-12: AAC "fast" coder: about 45% less CPU than the default on a 3 min test (the Pi took 11.7 s for the 57 s mix), the
MIX_BITRATE = "192k"               # same bitrate and size; it is the camera file's scratch sound, the real mix stays in the channel files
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


def audio_streams(path: str, ffprobe: str = "ffprobe") -> Optional[bool]:
    """True: it has a sound track. False: it has none. None: that could not be told (a file the recorder is still closing, a busy drive)."""
    out = _probe([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", path], 120)
    return None if out is None else bool(out.strip())


def has_audio(path: str, ffprobe: str = "ffprobe") -> bool:
    """True when it has a sound track. True also when that cannot be told (the file is then left alone)."""
    r = audio_streams(path, ffprobe)
    return True if r is None else r


AUX_NAMES = ("aux-L.wav", "aux-R.wav")   # 2026-12-20: the show sound the Pi itself heard (the USB aux input), kept only when no mixer channel was recorded


def _ch_files(show_dir: str, mix: Tuple[int, ...]) -> List[str]:
    show = os.path.basename(os.path.normpath(show_dir))
    adir = os.path.join(show_dir, f"{show} Audio")
    return [os.path.join(adir, f"Ch{c:02d}.wav") for c in tuple(mix or MIX)[:2]]


def aux_files(show_dir: str) -> List[str]:
    show = os.path.basename(os.path.normpath(show_dir))
    adir = os.path.join(show_dir, f"{show} Audio")
    return [os.path.join(adir, n) for n in AUX_NAMES]


def _any(paths: List[str]) -> bool:
    return any(os.path.exists(p + s) for p in paths for s in ("", ".part"))


def mixer_mix_exists(show_dir: str, mix: Tuple[int, ...] = MIX) -> bool:
    """Were the mixer's own show-mix channels recorded for this show (finished or not)? Then the aux copy is not needed."""
    return _any(_ch_files(show_dir, mix))


def mix_wavs(show_dir: str, mix: Tuple[int, ...] = MIX) -> List[str]:
    """The two files the show's sound comes from: the mixer's show-mix channels when any of them was recorded, else the aux pair the Pi kept."""
    ch = _ch_files(show_dir, mix)
    return ch if _any(ch) or not _any(aux_files(show_dir)) else aux_files(show_dir)


def mix_files_exist(show_dir: str, mix: Tuple[int, ...] = MIX) -> bool:
    """Is there any file of the show mix (finished or still being written)? With none, this step has nothing to add and the cameras need not wait."""
    return _any(mix_wavs(show_dir, mix))


def camera_clips(show_dir: str) -> List[str]:
    """The top-level .ts files of this show that are a USB camera's whole first clip (the ones that get the show mix), by name."""
    try:
        names = sorted(os.listdir(show_dir))
    except OSError:
        return []
    return [n for n in names if n.lower().endswith(".ts") and not n.startswith(".") and camera_offset(show_dir, n) is not None]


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


def is_usb_source(name: str, src: dict) -> bool:
    """Is this manifest entry a USB camera? By what the recorder saw (2026-12-13, the owner: whatever is plugged in, whatever it is called):
    the camera was a plugged-in USB camera when its clip began. Only a manifest from before that flag (no "usb" key) falls back to the
    source name."""
    flag = src.get("usb") if isinstance(src, dict) else None
    return bool(flag) if isinstance(flag, bool) else bool(USB_SOURCE.fullmatch(name))


def camera_offset(show_dir: str, name: str) -> Optional[float]:
    """Seconds the camera's first picture came after the show started (the desk's sound starts with the show), read from the recorder's own
    manifest.json for THIS file. None = do not touch the file: it is not the first and only piece of a USB camera's clip (a camera that came
    back, a recovered or split file starts at another time of the show), or its start is unknown."""
    try:
        with open(os.path.join(show_dir, "manifest.json")) as fh:
            sources = json.load(fh)["sources"]
        start = show_start(os.path.basename(os.path.normpath(show_dir)))
        for n, src in sources.items():
            if is_usb_source(n, src) and src.get("file") == name and list(src.get("pieces") or [name]) == [name]:
                off = float(src["first"]) - start
                return off if off >= -MAX_EARLY_S else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


MIX_PART = ".deskmux-mix.part"       # the shared mix while it is being made: never sent (a .part), removed at the end of a run and by clean_stale


def clean_stale(show_dir: str) -> int:
    """A `<name>.mp4.part` left by a power cut or a restart in the middle of a run: removed (call only when no run is going). Returns how many."""
    n = 0
    try:
        names = os.listdir(show_dir)
    except OSError:
        return 0
    for f in names:
        if (f.endswith(".mp4.part") and not f.startswith(".")) or f == MIX_PART:       # (the shared mix of a run that a power cut stopped)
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
    wavs = mix_wavs(show_dir, mix)
    if not all(os.path.isfile(w) and os.path.getsize(w) > 44 for w in wavs):
        return []
    if any(os.path.exists(w + ".part") for w in wavs) or (wavs == _ch_files(show_dir, mix) and any(
            os.path.exists(os.path.join(adir, f"Ch{c:02d}-2.wav")) for c in mix)):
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
        hs = audio_streams(ts, ffprobe)
        if hs is None:
            continue                                       # 2026-12-12: could not be read just now (still being closed, busy drive): look again next time, never "done"
        if hs:
            if skip is not None:
                skip.add(key)
            continue                                       # a guest's file has its own sound
        out.append((ts, mp4, wavs[0], wavs[-1], off))
    return out


def _run_lines(args: List[str], stop: Callable[[], bool], on_line: Callable[[str], None]) -> Optional[bool]:
    """Run a tool (at the low priority) and hand each output line to `on_line` as it comes, so nothing is held in memory. Killed the moment
    `stop()` is true. True when it ran to the end and succeeded, None when it was stopped, False when it failed."""
    try:
        p = subprocess.Popen(_low() + args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=(os.name == "posix"))
    except OSError:
        return False
    killed = threading.Event()

    def watch():
        while p.poll() is None:
            if stop():
                killed.set()
                try:
                    os.killpg(p.pid, signal.SIGKILL) if os.name == "posix" else p.kill()      # the tool and anything it started
                except (OSError, ProcessLookupError):
                    p.kill()
                return
            time.sleep(0.25)
    threading.Thread(target=watch, daemon=True, name="deskmux-watch").start()
    try:
        for raw in p.stdout:
            on_line(raw.decode("utf-8", "replace").strip())
    finally:
        p.stdout.close(); p.wait()
    return None if killed.is_set() else p.returncode == 0


def scan_ts(ts: str, ffprobe: str = "ffprobe", stop: Callable[[], bool] = lambda: False) -> Optional[dict]:
    """One streamed read of the .ts (2026-12-12; it was three): {"audio": bool, "packets": pictures the .mp4 will hold, "lead": pictures before
    the first keyframe}. The flags are read line by line (a 2 h 4K show is about 200,000 of them, never held in memory) and the tool is killed
    the moment a show starts. None when it could not run or was stopped: "cannot tell" is never "fine"."""
    audio = has_audio(ts, ffprobe)                           # one quick look at the streams (True also when that cannot be told)
    n, lead = [0], [None]

    def on_line(line: str):
        line = line.strip().rstrip(",").strip()          # ffprobe 5.1 prints "K_," and then an EMPTY line per packet; 9.0 prints "K_": count each packet once
        if not line:
            return
        if lead[0] is None and "K" in line:
            lead[0] = n[0]
        n[0] += 1
    ok = _run_lines([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=flags", "-of", "csv=p=0", ts], stop, on_line)
    if not ok or not n[0]:
        return None
    lead_n = lead[0] or 0
    return {"audio": audio, "packets": n[0] - lead_n, "lead": lead_n}


def check_mp4(path: str, ffprobe: str = "ffprobe") -> Optional[dict]:
    """ONE look at the finished .mp4 (it was two): {"packets": its pictures, "audio": it has a sound track}. None when it could not be read."""
    out = _probe([ffprobe, "-v", "error", "-count_packets", "-show_entries", "stream=codec_type,nb_read_packets", "-of", "json", path], 600)
    try:
        streams = json.loads(out or "").get("streams") or []
        v = next((s for s in streams if s.get("codec_type") == "video"), None)
        return {"packets": int(v["nb_read_packets"]), "audio": any(s.get("codec_type") == "audio" for s in streams)} if v else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def encode_mix(wav7: str, wav8: str, dst: str, ffmpeg: str = "ffmpeg", stop: Callable[[], bool] = lambda: False, nice: bool = True) -> str:
    """The show mix (two channels as stereo AAC) made ONCE for the whole show into `dst` (2026-12-12: each camera used to encode its own copy,
    18-23 s each on the Pi, and the AAC encode is what that time was). Each camera then takes its part with `-ss`, no second encode. '' when
    done, else why not (nothing is left behind)."""
    cmd = (_low() if nice else []) + [ffmpeg, "-v", "error", "-y", "-i", wav7, "-i", wav8, "-filter_complex", "[0:a][1:a]amerge=inputs=2[a]",
                                      "-map", "[a]", "-c:a", "aac", "-aac_coder", MIX_CODER, "-b:a", MIX_BITRATE, "-f", "mp4", dst]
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
                break
    if stop() or p.returncode != 0 or not os.path.isfile(dst):
        try:
            os.remove(dst)
        except OSError:
            pass
        return "stopped: a show started" if stop() else "ffmpeg refused the mix: " + (err or b"").decode("utf-8", "replace").strip()[-200:]
    return ""


def mux(ts: str, mp4: str, wav7: str, wav8: str, offset: float = 0.0, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
        stop: Callable[[], bool] = lambda: False, nice: bool = True, timing: Optional[dict] = None, mix: str = "",
        scan: Optional[Callable[[], Optional[dict]]] = None) -> str:
    """One .ts + the two mix channels -> `mp4`, checked. '' when done (the .ts is removed), else why not (nothing was changed).
    `offset`: the camera's first picture is that many seconds after the desk's sound began; the sound is cut by it (or, if negative, delayed)."""
    part = mp4 + ".part"
    tm = timing if timing is not None else {}
    t_ = time.monotonic()

    def lap(key: str) -> None:                               # 2026-12-12: where the seconds go, per phase (logged with deskmux_done)
        nonlocal t_
        now = time.monotonic(); tm[key] = round(tm.get(key, 0.0) + now - t_, 2); t_ = now
    # the .ts is final: read it ONCE on another thread while ffmpeg builds the .mp4 (sound present? pictures, keyframes)
    scanned: dict = {}
    scanner = threading.Thread(target=lambda: scanned.update(r=(scan or (lambda: scan_ts(ts, ffprobe, stop)))()), daemon=True, name="deskmux-scan")
    scanner.start()
    if mix and offset >= 0:                                  # the shared mix: copy it in, trimmed to this camera's start (exact to a millisecond)
        cmd = (_low() if nice else []) + [ffmpeg, "-v", "error", "-y", "-fflags", "+genpts", "-i", ts] + (["-ss", f"{offset:.3f}"] if offset > 0 else []) + [
               "-i", mix, "-map", "0:v", "-map", "1:a", "-c", "copy", "-movflags", "+faststart", "-f", "mp4", part]
    else:                                                    # a camera that began before the show (sound delayed), or no shared mix: its own encode
        cmd = (_low() if nice else []) + [ffmpeg, "-v", "error", "-y", "-fflags", "+genpts", "-i", ts]
        for w in (wav7, wav8):
            cmd += (["-ss", f"{offset:.3f}"] if offset > 0 else []) + ["-i", w]
        late = f",adelay={int(round(-offset * 1000))}:all=1" if offset < 0 else ""        # a camera that began before the show: the sound starts later
        cmd += ["-filter_complex", f"[1:a][2:a]amerge=inputs=2{late}[a]", "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-aac_coder", MIX_CODER, "-b:a", MIX_BITRATE,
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
    while scanner.is_alive():                                # the read of the .ts is killed by stop() itself; this only waits for it to end
        scanner.join(0.5)
        if stop():
            scanner.join(5.0)
            return drop("stopped: a show started")
    lap("count_ts_s")                                        # what was left of the .ts read when ffmpeg was done
    s0 = scanned.get("r")
    if s0 is None:
        return drop("the .ts has sound of its own (or it could not be checked)")
    if s0["audio"]:
        return drop("the .ts has sound of its own (or it could not be checked)")
    if p.returncode != 0 or not os.path.isfile(part):
        return drop("ffmpeg refused: " + (err or b"").decode("utf-8", "replace").strip()[-200:])
    if stop():
        return drop("stopped: a show started")
    s1 = check_mp4(part, ffprobe)
    lap("count_mp4_s")
    n0, n1 = s0["packets"], (s1 or {}).get("packets")
    if not n0 or not n1 or abs(n0 - n1) > FRAME_SLACK:
        return drop(f"the .mp4 does not match the .ts ({n0} vs {n1} pictures)")
    if not s1["audio"]:
        return drop("the .mp4 has no sound")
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
    # 2026-12-12: the .ts of each camera is read for its checks while the shared mix is being encoded, and the mix is encoded ONCE
    scans: dict = {}
    for j in jobs:
        box: dict = {}
        th = threading.Thread(target=lambda b=box, f=j[0]: b.update(r=scan_ts(f, ffprobe, stop)), daemon=True, name="deskmux-scan")
        th.start(); scans[j[0]] = (th, box)
    mixes: dict = {}                                       # (wav7, wav8) -> shared mix file ("" when there is none or it failed)
    t_mix = time.monotonic()
    for ts, mp4, w7, w8, off, key in jobs:
        if off >= 0 and (w7, w8) not in mixes:
            if stop():
                break
            dst = os.path.join(show_dir, MIX_PART)
            why = encode_mix(w7, w8, dst, ffmpeg, stop)
            mixes[(w7, w8)] = "" if why else dst
            if why:
                log("deskmux_mix_failed", why=why)
    mix_s = round(time.monotonic() - t_mix, 2)

    def scan_of(f):
        th, box = scans[f]
        return lambda: (th.join(), box.get("r"))[1]

    def one(job):
        ts, mp4, w7, w8, off, key = job
        if stop():
            return
        t0 = time.monotonic()
        timing: dict = {"mix_s": mix_s}
        why = mux(ts, mp4, w7, w8, off, ffmpeg, ffprobe, stop, timing=timing, mix=mixes.get((w7, w8), "") if off >= 0 else "", scan=scan_of(ts))
        if why:
            if skip is not None and not why.startswith("stopped"):
                with lock:
                    skip.add(key)
            log("deskmux_failed", file=os.path.basename(ts), why=why)
        else:
            with lock:
                done[0] += 1
            log("deskmux_done", file=os.path.basename(mp4), seconds=round(mix_s + time.monotonic() - t0, 1), size_mb=round(os.path.getsize(mp4) / 1e6, 1), **timing)
    try:
        workers = max(1, min(WORKERS, len(jobs)))
        if workers == 1:
            for j in jobs:
                one(j)
        else:                                              # 2026-12-12: the cameras' files are independent: both at once
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="deskmux-job") as pool:
                list(pool.map(one, jobs))
    finally:
        for f in {m for m in mixes.values() if m}:
            try:
                os.remove(f)
            except OSError:
                pass
    return done[0]
