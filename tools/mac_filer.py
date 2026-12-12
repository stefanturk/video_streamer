#!/usr/bin/env python3
"""The filer: puts each checked file of a set at its final name and place (2026-11-25, the owner: "wake up with everything on the
drive, ready to make movies"). Standard library only; it runs inside the Mac helper (tools/mac_helper.py --file-into ROOT), never on
the Pi.

The Pi decides every name and sends it in the set's show.json (vsapp/showfile.py); this only carries it out:

    <root>/<shows_folder>/<set>/<set> Video/Front.mp4      ("Video/x"  in show.json)
    <root>/<shows_folder>/<set>/<set> Audio/11 KICK.wav    ("Audio/x")
    <root>/<shows_folder>/<set>/<set> Full Show Audio Stream.wav (a top-level "x"; the stream pair made into one stereo WAV; none when the USB camera's .mp4 carries it)
    <root>/<shows_folder>/<set>/.video_streamer/...        (the Pi's own notes)

- A file waits where it was received until its set's show.json is here.
- A camera's .ts is repackaged as .mp4 (no re-encode), and kept only when its frames and length match.
- A file is never overwritten: a different file with a taken name gets " 2"; an identical one is not stored twice.
- A new set or band folder in show.json moves the set's folder, unless an app already worked in it (movie_maker's "<set> Data",
  Ableton's "<set> Project" or an .als, a Final Cut library): then it stays and the refusal is reported.
- A record is "filed" only once the file is at its final place: only then may the Pi or a phone clear its copy (X-Archive)."""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import wave
from typing import Callable, Dict, List, Optional, Tuple

SHOW_JSON = "show.json"


def hide_file(path: str) -> None:
    """Finder hides it (macOS "hidden" flag); the name is unchanged, so every tool that reads it still finds it. Never fatal."""
    try:
        subprocess.run(["chflags", "hidden", path], check=False, capture_output=True, timeout=5)
    except Exception:
        pass


def _is_hidden(path: str) -> bool:
    return bool(getattr(os.stat(path), "st_flags", 0) & getattr(stat, "UF_HIDDEN", 0))


_SHOW_JSON = re.compile(r"show(_\d+)?\.json")    # a second copy saved by a receiver that never overwrites (2026-11-25)
RETIME_FPS = 30                                    # the Pi's USB camera runs at 30 fps
HIDDEN = ".video_streamer/"
APP_WORK = re.compile(r"( Data| Project)$|\.(als|fcpbundle)$", re.I)
_SAFE = re.compile(r"[^A-Za-z0-9._-]")
CHUNK = 1 << 20
MIX_FRAMES = 1 << 16


def sent_name(rel: str) -> str:
    """The name the Pi's sender gives a file (vsapp/sender.py sent_name: the two must agree; tools/tests check they do)."""
    return _SAFE.sub("_", rel.replace("/", "__"))[:96].lstrip(".") or "file"


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(CHUNK), b""):
            h.update(blk)
    return h.hexdigest()


def _fsync_dir(path: str):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def place(set_name: str, to: str) -> str:
    """show.json's relative 'to' -> the path inside the set's folder."""
    if to.startswith(HIDDEN):
        return to
    if to.startswith("Video/"):
        return f"{set_name} Video/" + to[len("Video/"):]
    if to.startswith("Audio/"):
        return f"{set_name} Audio/" + to[len("Audio/"):]
    return f"{set_name} {to}"


def free_name(path: str) -> str:
    """'x.mp4' when free, else 'x 2.mp4', 'x 3.mp4' ..."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{stem} {n}{ext}"):
        n += 1
    return f"{stem} {n}{ext}"


def _frames(path: str, ffprobe: str) -> Tuple[Optional[int], Optional[float]]:
    """(video packets, duration in s) of a file, or (None, None)."""
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                            "stream=nb_read_packets:format=duration", "-of", "json", path], capture_output=True, timeout=600)
        j = json.loads(r.stdout or b"{}")
        n = int((j.get("streams") or [{}])[0].get("nb_read_packets") or 0) or None
        d = float((j.get("format") or {}).get("duration") or 0) or None
        return n, d
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return None, None


def leading_nonkey(path: str, ffprobe: str = "ffprobe", look: int = 900) -> int:
    """How many video packets come before the first keyframe (looks at the first `look`). 2026-11-29: a guest's .ts from the Pi starts
    part-way through a group of pictures; ffmpeg cannot decode those pictures and an .mp4 leaves them out, so they must not count as lost."""
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+#{look}", "-show_entries", "packet=flags",
                            "-of", "csv=p=0", path], capture_output=True, timeout=120)
        flags = (r.stdout or b"").decode().split()
    except (OSError, subprocess.SubprocessError):
        return 0
    for i, f in enumerate(flags):
        if "K" in f:
            return i
    return 0


def stale_first_stamp(src: str, ffprobe: str = "ffprobe") -> Optional[int]:
    """2026-11-25: the Pi's USB camera .ts has a wrong time on its FIRST frame only (26 hours before the rest) and real times after it.
    The second frame's decode time in 90 kHz ticks when that is the case (the first frame is more than an hour from it), else None."""
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#3", "-show_entries", "packet=dts",
                            "-of", "csv=p=0", src], capture_output=True, timeout=120)
        v = [int(x.strip(",")) for x in (r.stdout or b"").decode().split() if x.strip(",").lstrip("-").isdigit()]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if len(v) >= 2 and abs(v[1] - v[0]) > 3600 * 90000 and (len(v) < 3 or abs(v[2] - v[1]) < 5 * 90000):
        return v[1]
    return None


def remux(src: str, dst: str, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe", retime: bool = False) -> str:
    """The .ts repackaged as .mp4 at `dst` (same pictures and sound, no re-encode). '' when done and checked, else why not.
    `retime`: for a .ts whose times are broken (2026-11-25: the USB camera's claimed 26 hours and ffmpeg refused it), the picture
    only, each frame stamped at a steady 30 fps keeping its own small display offset (B-frames), the corrupt ones clamped."""
    part = dst + ".part.mp4"
    if retime:
        f = f"(1/({RETIME_FPS}*TB))"
        d1 = stale_first_stamp(src, ffprobe)
        if d1 is not None:      # only the first frame's stamp is wrong: keep every other frame's real time (it stays in step with the mixer)
            how = ["-fflags", "+genpts+igndts", "-copyts", "-i", src, "-map", "0:v", "-c", "copy",     # -copyts: ffmpeg must not "repair" the jump itself
                   "-bsf:v", f"setts=dts=if(eq(N\\,0)\\,-{f}\\,DTS-{d1}):pts=if(eq(N\\,0)\\,0\\,PTS-{d1})"]
        else:
            how = ["-fflags", "+genpts+igndts", "-i", src, "-map", "0:v", "-c", "copy",
                   "-bsf:v", f"setts=dts=N*{f}:pts=N*{f}+clip(PTS-DTS\\,0\\,5*{f})"]
    else:
        how = ["-fflags", "+genpts", "-i", src, "-map", "0", "-c", "copy", "-dn", "-sn"]
    try:
        r = subprocess.run([ffmpeg, "-v", "error", "-y"] + how + ["-movflags", "+faststart", part], capture_output=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as e:
        return f"ffmpeg did not run: {e}"
    if r.returncode != 0 or not os.path.isfile(part):
        try:
            os.remove(part)
        except OSError:
            pass
        return "ffmpeg refused: " + (r.stderr or b"").decode("utf-8", "replace").strip()[-200:]
    (n0, d0), (n1, d1) = _frames(src, ffprobe), _frames(part, ffprobe)
    if n0:
        n0 -= leading_nonkey(src, ffprobe)               # pictures before the first keyframe cannot be in the .mp4: not a loss
    if not n0 or not n1 or abs(n0 - n1) > 2 or (not retime and d0 and d1 and abs(d0 - d1) > 2.0):
        os.remove(part)
        return f"the .mp4 does not match the .ts ({n0} vs {n1} frames)"
    with open(part, "rb+") as fh:
        os.fsync(fh.fileno())
    os.rename(part, dst)
    _fsync_dir(os.path.dirname(dst))
    return ""


def has_audio(path: str, ffprobe: str = "ffprobe") -> bool:
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", path],
                           capture_output=True, timeout=120)
        return bool((r.stdout or b"").strip())
    except (OSError, subprocess.SubprocessError):
        return True                                                      # cannot tell: leave the file alone


def add_desk_sound(mp4: str, wav: str, offset: float = 0.0, ffmpeg: str = "ffmpeg") -> str:
    """The desk's Full Show sound as the audio of a camera file that has none (a USB camera). The picture is copied, not re-encoded.
    `offset`: seconds the camera's first frame came after the show started (the sound starts with the show; negative = before it). '' when done, else why not."""
    part = mp4 + ".part.mp4"
    off = max(-5.0, min(5.0, offset))
    # Same rule as the Pi's vsapp/deskmux.py: a camera that began AFTER the show has its sound cut by that much from the start; one that
    # began before it gets the sound later. (-itsoffset here was the wrong tool: the clap came out 1 s off for a 1 s offset, 2 s the other way.)
    cmd = [ffmpeg, "-v", "error", "-y", "-i", mp4] + (["-ss", f"{off:.3f}"] if off > 0 else []) + ["-i", wav]
    late = ["-af", f"adelay={int(round(-off * 1000))}:all=1"] if off < 0 else []
    cmd += ["-map", "0:v", "-map", "1:a", "-c:v", "copy"] + late + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", part]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as e:
        return f"ffmpeg did not run: {e}"
    if r.returncode != 0 or not os.path.isfile(part):
        try:
            os.remove(part)
        except OSError:
            pass
        return "ffmpeg refused: " + (r.stderr or b"").decode("utf-8", "replace").strip()[-200:]
    with open(part, "rb+") as fh:
        os.fsync(fh.fileno())
    os.replace(part, mp4)
    _fsync_dir(os.path.dirname(mp4))
    return ""


def stereo(left: str, right: str, dst: str) -> str:
    """Two mono WAVs of the same format -> one stereo WAV at `dst`. '' when done, else why not."""
    part = dst + ".part.wav"
    try:
        with wave.open(left, "rb") as L, wave.open(right, "rb") as R:
            if (L.getnchannels(), R.getnchannels()) != (1, 1) or L.getsampwidth() != R.getsampwidth() or L.getframerate() != R.getframerate():
                return "the two show-mix files do not match"
            w = L.getsampwidth()
            with wave.open(part, "wb") as out:
                out.setnchannels(2); out.setsampwidth(w); out.setframerate(L.getframerate())
                while True:
                    a, b = L.readframes(MIX_FRAMES), R.readframes(MIX_FRAMES)
                    if not a and not b:
                        break
                    n = max(len(a), len(b)) // w
                    a, b = a.ljust(n * w, b"\0"), b.ljust(n * w, b"\0")       # one side shorter (a dropped packet): silence
                    buf = bytearray(2 * n * w)
                    for i in range(w):
                        buf[i::2 * w] = a[i::w]
                        buf[w + i::2 * w] = b[i::w]
                    out.writeframes(bytes(buf))
        with open(part, "rb+") as fh:
            os.fsync(fh.fileno())
        os.rename(part, dst)
        _fsync_dir(os.path.dirname(dst))
        return ""
    except (OSError, wave.Error, EOFError) as e:
        try:
            os.remove(part)
        except OSError:
            pass
        return f"could not make the stereo file: {e}"


def move_in(src: str, dst: str) -> str:
    """The file at its final place (a rename on the same drive; across drives a checked copy, then the original goes). The final path."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst):
        if os.path.getsize(dst) == os.path.getsize(src) and _sha(dst) == _sha(src):
            os.remove(src); return dst                                  # already there, identical
        dst = free_name(dst)
    try:
        os.rename(src, dst)
    except OSError:
        part = dst + ".part"
        shutil.copyfile(src, part)
        with open(part, "rb+") as fh:
            os.fsync(fh.fileno())
        if _sha(part) != _sha(src):
            os.remove(part); raise OSError("the copy did not match")
        os.rename(part, dst); os.remove(src)
    _fsync_dir(os.path.dirname(dst))
    return dst


def migrate(src_root: str, dst_root: str, log: Callable = lambda *a: None, skip=("inbox", ".incoming")) -> int:
    """Every set waiting on this Mac's disk (src_root) moved to the 2TB (dst_root) in the same layout: each file renamed or copied
    and SHA-checked, never overwriting (a different file with a taken name gets " 2"), then emptied folders removed. The receiving
    folder is not a set and stays. Returns how many files moved."""
    if not os.path.isdir(src_root) or not os.path.isdir(dst_root):
        return 0
    n = 0
    for top in sorted(os.listdir(src_root)):
        if top in skip or top.startswith(".") or not os.path.isdir(os.path.join(src_root, top)):
            continue
        for root, dirs, files in os.walk(os.path.join(src_root, top), topdown=False):
            for f in files:
                if f.endswith(".part") or f == ".DS_Store":
                    continue
                src = os.path.join(root, f)
                rel = os.path.relpath(src, src_root)
                try:
                    move_in(src, os.path.join(dst_root, rel)); n += 1
                except OSError as e:
                    log("could not move to the 2TB", rel, e)
            for dname in dirs:
                try:
                    os.rmdir(os.path.join(root, dname))
                except OSError:
                    pass
        try:
            os.remove(os.path.join(src_root, top, ".DS_Store"))
        except OSError:
            pass
        try:
            os.rmdir(os.path.join(src_root, top))
        except OSError:
            pass
    return n


class Filer:
    def __init__(self, root: str, state_dir: str, log: Callable = lambda *a: None, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe",
                 mac_camera_dir: str = ""):
        self.root, self.state_dir, self.log, self.ffmpeg, self.ffprobe = root, state_dir, log, ffmpeg, ffprobe
        self.mac_camera_dir = mac_camera_dir                # where the Mac app keeps this Mac's own camera recordings ("" = none)
        self.state_path = os.path.join(state_dir, "filer.json")
        try:
            self.state = json.load(open(self.state_path))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("sets", {})                 # set id -> its folder now (to move it on a rename)
        self.refused: Dict[str, str] = {}                 # set id -> why its folder was not moved
        self.problems: Dict[str, str] = {}                # final path -> what went wrong (a .ts kept as it is)
        self._retried: set = set()                        # kept .ts files already tried again in this run

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.state, fh); fh.flush(); os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    # --- which set a file belongs to ------------------------------------------------------------------------------------
    @staticmethod
    def shows(recs: Dict[str, dict]) -> Dict[str, dict]:
        """{pid the Pi sent the set under: its show.json} from the received records (the newest copy of each)."""
        out = {}
        for r in sorted(recs.values(), key=lambda r: r.get("t") or 0):
            if _SHOW_JSON.fullmatch(r.get("name") or ""):
                p = r.get("src") or r.get("dest")
                try:
                    with open(p) as fh:
                        j = json.load(fh)
                    if isinstance(j, dict) and j.get("set") and j.get("shows_folder"):
                        out[r.get("pid")] = j
                except (OSError, ValueError, TypeError):
                    pass
        return out

    @staticmethod
    def _entry(rec: dict, shows: Dict[str, dict]):
        """(show.json, its entry) for one received file, or (None, None) while its set's show.json is not here yet."""
        pid, name = rec.get("pid"), rec.get("name")
        j = shows.get(pid)
        if j is not None:
            if _SHOW_JSON.fullmatch(name or ""):
                return j, {"to": SHOW_JSON, "kind": "note"}
            names: Dict[str, str] = {}
            for rel in sorted(list((j.get("files") or {}).keys())):
                n, i = sent_name(rel), 2
                while n in names:
                    stem, ext = os.path.splitext(sent_name(rel)); n = f"{stem}_{i}{ext}"; i += 1
                names[n] = rel
            stem, ext = os.path.splitext(name or "")
            base = re.sub(r"_\d+$", "", stem) + ext                    # the helper's own "_2" for a second copy of one name
            rel = names.get(name) or names.get(base)
            if rel:
                return j, j["files"][rel]
        for j in shows.values():
            e = (j.get("direct") or {}).get(f"{pid}/{name}")
            if e:
                return j, e
        return None, None

    def hide_show_files(self, dry: bool = False) -> List[str]:
        """2026-12-11: the set notes (show.json, and the show_2.json a receiver saves instead of overwriting) get the macOS hidden flag, so a
        set's Finder window shows only the footage. Looks in every set the filer knows and two levels under the root (<shows folder>/<set>);
        only a file that parses as a show note (has "id" or "set") is touched, and only its flag: nothing is renamed, moved or deleted. A file
        that is already hidden is left alone, so a pass is safe to repeat and re-hides one an atomic rewrite replaced. `dry` lists and changes
        nothing. Returns the paths hidden (or that would be). Not macOS: nothing to do."""
        if not hasattr(os.stat(self.root), "st_flags"):
            return []
        folders = set(self.state["sets"].values())
        try:
            for a in os.scandir(self.root):
                if a.is_dir(follow_symlinks=False) and not a.name.startswith("."):
                    for b in os.scandir(a.path):
                        if b.is_dir(follow_symlinks=False) and not b.name.startswith("."):
                            folders.add(b.path)
        except OSError:
            pass
        done: List[str] = []
        for folder in sorted(folders):
            try:
                names = [n for n in os.listdir(folder) if _SHOW_JSON.fullmatch(n)]
            except OSError:
                continue
            for n in sorted(names):
                p = os.path.join(folder, n)
                try:
                    if _is_hidden(p):
                        continue
                    with open(p, encoding="utf-8") as fh:
                        d = json.load(fh)
                    if not isinstance(d, dict) or not ("id" in d or "set" in d):
                        continue
                except (OSError, ValueError):
                    continue
                if not dry:
                    hide_file(p)
                done.append(p)
        return done

    def set_folder(self, j: dict) -> str:
        return os.path.join(self.root, j["shows_folder"], j["set"])

    # --- moving a set when it is renamed --------------------------------------------------------------------------------------
    def _rename_set(self, j: dict, recs: Dict[str, dict]) -> str:
        """The set's folder where show.json says now; moved there from its old place if it was renamed. The folder in use."""
        sid, want = j.get("id") or j["set"], self.set_folder(j)
        old = self.state["sets"].get(sid)
        if not old or old == want or not os.path.isdir(old):
            if self.state["sets"].get(sid) != want:
                self.state["sets"][sid] = want; self._save()
            self.refused.pop(sid, None)
            return want
        work = [n for n in os.listdir(old) if APP_WORK.search(n)]
        if work:
            self.refused[sid] = f"already opened in an app ({work[0]}): rename it there"
            return old
        target = free_name(want) if os.path.exists(want) else want
        os.makedirs(os.path.dirname(target), exist_ok=True)
        old_set, new_set = os.path.basename(old), os.path.basename(target)
        os.rename(old, target)
        for n in os.listdir(target):                       # "<old> Video" -> "<new> Video", "<old> Full Show ..." -> "<new> Full Show ..."
            if n.startswith(old_set + " "):
                os.rename(os.path.join(target, n), os.path.join(target, new_set + n[len(old_set):]))
        for r in recs.values():                            # the records follow, so X-Archive still finds each file
            d = r.get("dest") or ""
            if r.get("filed") and d.startswith(old + os.sep):
                rest = d[len(old) + 1:]
                if rest.startswith(old_set + " "):
                    rest = new_set + rest[len(old_set):]
                r["dest"] = os.path.join(target, rest)
        try:
            os.rmdir(os.path.dirname(old))                 # an emptied band folder goes
        except OSError:
            pass
        self.state["sets"][sid] = target; self._save()
        self.refused.pop(sid, None)
        self.log("moved set", old, "->", target)
        return target

    # --- the work ----------------------------------------------------------------------------------------------------------
    def file_all(self, recs: Dict[str, dict]) -> int:
        """File every received record that can be: `recs` {token: {pid, name, dest, size, ...}} is updated in place (dest = the final
        path, filed = True, filed_size). Returns how many were filed now."""
        shows = self.shows(recs)
        folders = {}
        for j in shows.values():
            try:
                folders[id(j)] = self._rename_set(j, recs)
            except OSError as e:
                self.log("rename failed", j.get("set"), e); folders[id(j)] = self.state["sets"].get(j.get("id") or j["set"]) or self.set_folder(j)
        n = 0
        mixes: Dict[Tuple[int, str], Dict[str, Tuple[str, dict]]] = {}
        for tok, r in sorted(recs.items(), key=lambda kv: kv[1].get("t") or 0):
            if r.get("filed"):
                continue
            src = r.get("dest")
            if not src or not os.path.isfile(src):
                continue
            j, e = self._entry(r, shows)
            if j is None:
                continue
            folder = folders[id(j)]
            dst = os.path.join(folder, place(os.path.basename(folder), e["to"]))
            try:
                if e.get("kind") == "mix":
                    mixes.setdefault((id(j), dst), {})[e.get("side", "L")] = (tok, r)
                    continue
                if e["to"] == SHOW_JSON:
                    os.makedirs(folder, exist_ok=True)
                    shutil.copyfile(src, os.path.join(folder, SHOW_JSON))     # the received one stays: it tells the filer about the set
                    hide_file(os.path.join(folder, SHOW_JSON))                # not in the user's Finder window
                    r.update(filed=True, src=src, filed_size=os.path.getsize(src)); n += 1
                    continue
                if e.get("remux") and src.lower().endswith(".ts"):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    final = free_name(dst)
                    why = remux(src, final, self.ffmpeg, self.ffprobe)
                    if not why:
                        os.remove(src)
                        r.update(dest=final, filed=True, filed_size=os.path.getsize(final)); n += 1
                        self.problems.pop(final, None)
                        continue
                    first = why
                    scratch = os.path.join(os.path.dirname(dst), ".retimed.mp4")
                    why = remux(src, scratch, self.ffmpeg, self.ffprobe, retime=True)
                    if not why:                     # steady times made: ONE video file in the folder; the original .ts is kept out of sight
                        mp4 = move_in(scratch, dst)                       # a copy sent again is the same file: not stored twice
                        self.log("broken times in", src, "(", first, "): made the .mp4 with steady 30 fps times, kept the .ts out of sight")
                        self.problems[mp4] = "times rebuilt at 30 fps; the original .ts is in .video_streamer/originals"
                        orig = os.path.join(folder, HIDDEN, "originals", os.path.basename(os.path.splitext(dst)[0]) + ".ts")
                        move_in(src, orig)
                        r.update(dest=mp4, filed=True, filed_size=os.path.getsize(mp4)); n += 1
                        continue
                    self.log("remux failed, keeping the .ts", src, why)
                    dst = os.path.splitext(dst)[0] + ".ts"
                    self.problems[dst] = why
                final = move_in(src, dst)
                if e.get("remux") and final.lower().endswith(".ts"):
                    self._retried.add(final)            # just tried: the next try is after a restart (_retry_ts)
                r.update(dest=final, filed=True, filed_size=os.path.getsize(final)); n += 1
            except OSError as ex:
                self.log("could not file", src, ex)
        for (_, dst), sides in mixes.items():
            if "M" in sides:                                # a one-channel show mix (2026-12-02): it is both sides
                sides = {"L": sides["M"], "R": sides["M"]}
            if "L" not in sides or "R" not in sides:
                for tok, r in sides.values():
                    if os.path.isfile(dst):                 # sent again after the Full Show was made (the Pi had not heard "filed"): it is in there
                        try:
                            os.remove(r["dest"])
                        except OSError:
                            pass
                        r.update(dest=dst, filed=True, filed_size=os.path.getsize(dst)); r.pop("waiting", None); n += 1
                    else:
                        r["waiting"] = True                 # the sender must not wait on this: it is filed when the other side arrives
                continue
            (tl, rl), (tr, rr) = sides["L"], sides["R"]
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            final = free_name(dst)
            why = stereo(rl["dest"], rr["dest"], final)
            if why:
                self.log("full show:", why); self.problems[dst] = why
                continue
            for r in ([rl] if rl is rr else [rl, rr]):
                os.remove(r["dest"]); r.update(dest=final, filed=True, filed_size=os.path.getsize(final)); r.pop("waiting", None)
                n += 1
        n += self._retry_ts(recs, shows)
        self._desk_sound(recs, shows)
        return n

    def _retry_ts(self, recs: Dict[str, dict], shows: Dict[str, dict]) -> int:
        """A camera's .ts the filer had to keep (ffmpeg missing or refusing at the time: 2026-11-29 the guest stayed `Mac.ts`, with no sound)
        is repackaged now, once per run per file. The .ts goes only when the checked .mp4 is in place. Returns how many became .mp4."""
        done = 0
        for r in recs.values():
            src = r.get("dest") or ""
            if not r.get("filed") or not src.lower().endswith(".ts") or src in self._retried or not os.path.isfile(src):
                continue
            j, e = self._entry(r, shows)
            if j is None or not (e.get("kind") == "camera" and e.get("remux")):
                continue
            self._retried.add(src)
            final = free_name(os.path.splitext(src)[0] + ".mp4")
            why = remux(src, final, self.ffmpeg, self.ffprobe)
            if why:
                self.log("still cannot repackage", src, why)
                continue
            try:
                os.remove(src)
            except OSError as ex:
                self.log("repackaged, but the .ts stays", src, ex)
            self.problems.pop(src, None)
            r.update(dest=final, filed=True, filed_size=os.path.getsize(final)); r.pop("desk_sound", None)
            self.log("repackaged the kept .ts", src, "->", final)
            done += 1
        return done

    def _desk_sound(self, recs: Dict[str, dict], shows: Dict[str, dict]) -> None:
        """A camera file with no sound of its own (the USB camera) gets its show's Full Show Audio Stream sound, once."""
        wavs: Dict[int, str] = {}
        for r in recs.values():
            j, e = self._entry(r, shows)
            if j is not None and e.get("kind") == "mix" and r.get("filed") and os.path.isfile(r.get("dest") or ""):
                wavs[id(j)] = r["dest"]
        for r in recs.values():
            if not r.get("filed") or r.get("desk_sound") or not (r.get("dest") or "").lower().endswith(".mp4") or not os.path.isfile(r["dest"]):
                continue
            j, e = self._entry(r, shows)
            if j is None or not (e.get("kind") == "camera" and e.get("remux")) or id(j) not in wavs:
                continue
            if has_audio(r["dest"], self.ffprobe):
                r["desk_sound"] = True; continue
            off = 0.0
            try:
                cam = re.sub(r"_\d+$", "", os.path.splitext(r.get("name") or "")[0])
                folder = os.path.dirname(os.path.dirname(r["dest"]))
                with open(os.path.join(folder, HIDDEN, "manifest.json")) as fh:
                    off = float(json.load(fh)["sources"][cam]["first"]) - float(j["start"])
            except (OSError, ValueError, KeyError, TypeError):
                pass
            why = add_desk_sound(r["dest"], wavs[id(j)], off, self.ffmpeg)
            if why:
                self.log("desk sound not added to", r["dest"], why); self.problems[r["dest"]] = why
            else:
                r["desk_sound"] = True
                r["filed_size"] = os.path.getsize(r["dest"])     # the file grew: the helper's "is it really there" check (is_safe) compares this

    def status(self) -> dict:
        return {"root": self.root, "sets": dict(self.state.get("sets") or {}), "refused": dict(self.refused), "problems": dict(self.problems),
                "mac_camera": self.mac_camera_filed()}

    # --- this Mac's own camera (2026-12-11) -------------------------------------------------------------------------------------
    MAC_CAM = re.compile(r"Mac camera (\d{4}-\d{2}-\d{2} \d{2}\.\d{2}\.\d{2})\.mov")
    CAM_EARLY_S, CAM_LATE_S = 90.0, 10.0       # a recording starts when the show starts; allow for a slow start and clock differences

    def _recordings(self):
        out = []
        try:
            names = sorted(os.listdir(self.mac_camera_dir)) if self.mac_camera_dir else []
        except OSError:
            names = []
        for n in names:
            m = self.MAC_CAM.fullmatch(n)
            if not m:
                continue
            try:
                t0 = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H.%M.%S"))
                out.append((t0, os.path.join(self.mac_camera_dir, n), os.path.getsize(os.path.join(self.mac_camera_dir, n))))
            except (ValueError, OverflowError, OSError):
                continue
        return out

    @staticmethod
    def _video_dir(folder: str) -> str:
        return os.path.join(folder, os.path.basename(folder) + " Video")

    @staticmethod
    def _show_window(folder: str):
        try:
            d = json.load(open(os.path.join(folder, "show.json")))
            return float(d["start"]), float(d["stop"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _sha(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
        return h.hexdigest()

    def carry_mac_camera(self, dry: bool = False):
        """Copy each of this Mac's own camera recordings made during a show into that show's Video folder on the drive as "Mac camera.mov"
        ("Mac camera 2.mov" for a second one), checked by SHA-256. The original is never touched. A recording the drive already holds at the same
        size under any name (filed by hand) is skipped, so asking again copies nothing. Returns [(source, destination)] copied (or, `dry`, that
        would be copied)."""
        recs = self._recordings()
        done = []
        if not recs:
            return done
        for show, folder in sorted((self.state.get("sets") or {}).items()):
            win = self._show_window(folder) if folder and os.path.isdir(folder) else None
            vdir = self._video_dir(folder) if win else ""
            if not win:
                continue
            try:
                if not dry:
                    os.makedirs(vdir, exist_ok=True)       # 2026-12-12: not after the Pi's 4K files arrive (minutes on a weak Wi-Fi): the Mac's own file need not wait
            except OSError:
                continue
            have = {}
            for n in (os.listdir(vdir) if os.path.isdir(vdir) else []):
                try:
                    have.setdefault(os.path.getsize(os.path.join(vdir, n)), []).append(n)
                except OSError:
                    pass
            for t0, src, size in recs:
                if not (win[0] - self.CAM_EARLY_S <= t0 <= win[1] + self.CAM_LATE_S) or size in have:
                    continue
                n, dest = 1, os.path.join(vdir, "Mac camera.mov")
                while os.path.exists(dest):
                    n += 1; dest = os.path.join(vdir, f"Mac camera {n}.mov")
                done.append((src, dest))
                if dry:
                    continue
                part = dest + ".part"
                try:
                    shutil.copyfile(src, part)
                    if os.path.getsize(part) != size or self._sha(part) != self._sha(src):
                        raise OSError("the copy does not match")
                    os.replace(part, dest)
                    have.setdefault(size, []).append(os.path.basename(dest))
                    self.log("filed the Mac camera recording", src, "->", dest)
                except OSError as e:
                    done.pop()
                    self.log("could not file the Mac camera recording", src, e)
                    try:
                        os.remove(part)
                    except OSError:
                        pass
        return done

    def mac_camera_filed(self) -> dict:
        """{show id: [{name, size}]}: this Mac's camera files that are in each show's Video folder (what the Pi's card shows)."""
        out = {}
        for show, folder in (self.state.get("sets") or {}).items():
            vdir = self._video_dir(folder) if folder else ""
            try:
                names = sorted(n for n in os.listdir(vdir) if re.fullmatch(r"Mac camera( \d+)?\.mov", n))
            except OSError:
                continue
            if names:
                out[show] = [{"name": n, "size": os.path.getsize(os.path.join(vdir, n))} for n in names]
        return out
