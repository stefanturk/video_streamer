#!/usr/bin/env python3
"""Turn a band's logos and videos into the Video Streamer server source tiles, on the Mac.

    python3 tools/sync_assets.py --band "The Band" FILE_OR_FOLDER [...]
    tools/pi_install.sh                      # then copy them to the Pi

Images (png/jpg) become logo clips (centred on black, 10 s loop). Videos become short, small loops (first 60 s, 1080p,
4 Mbit/s, no sound), each with a .jpg next to it for the iPad tile. A folder is searched with its subfolders. Anything already
converted and unchanged is skipped, so this can be re-run whenever the band's folder changes (e.g. synced from Drive at
home; the venue may have no internet). Never makes a text placeholder: a band with no logo shows black.
"""
import argparse
import os
import subprocess
import sys
from typing import List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from vsapp import assets as A  # noqa: E402

IMAGES = (".png", ".jpg", ".jpeg", ".webp")
VIDEOS = (".mov", ".mp4", ".m4v", ".webm", ".mkv")
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _files(paths: List[str]) -> List[str]:
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                out += [os.path.join(root, f) for f in sorted(files) if not f.startswith(".")]
        elif os.path.isfile(p):
            out.append(p)
    return out


def plan(paths: List[str], band_dir: str) -> List[Tuple[str, str]]:
    """[(source file, clip to write)] for everything new or changed."""
    todo = []
    for f in _files(paths):
        ext = os.path.splitext(f)[1].lower()
        folder = "logos" if ext in IMAGES else "loops" if ext in VIDEOS else None
        if folder is None:
            continue
        out = os.path.join(band_dir, folder, os.path.splitext(os.path.basename(f))[0] + ".ts")
        if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(f):
            continue
        todo.append((f, out))
    return todo


def video_cmd(src: str, out: str, seconds: float = 60, ffmpeg: str = "ffmpeg") -> List[str]:
    cmd = A.clip_cmd(src, out, seconds, ffmpeg)
    i = cmd.index("-b:v")
    cmd[i + 1] = cmd[i + 3] = cmd[i + 5] = "4M"         # -b:v / -maxrate / -bufsize: small enough for the Pi's SD card
    return [str(c) for c in cmd]


def thumb(clip: str, ffmpeg: str = "ffmpeg"):
    subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "1", "-i", clip, "-frames:v", "1", "-vf", "scale=480:-2",
                    os.path.splitext(clip)[0] + ".jpg"], check=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--band", required=True)
    ap.add_argument("--assets", default=os.path.join(HERE, "assets"))
    ap.add_argument("--seconds", type=float, default=60, help="length of each video loop")
    ap.add_argument("--bounce", action="append", default=[], metavar="NAME",
                    help="make the loop whose file name starts with NAME play forward then backward (repeatable)")
    ap.add_argument("paths", nargs="*", help="new logos/videos (none: just do the --bounce ones)")
    a = ap.parse_args()
    band_dir = os.path.join(a.assets, a.band)
    todo = plan(a.paths, band_dir) if a.paths else []
    for src, out in todo:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        print(f"{os.path.basename(src)} -> {os.path.relpath(out, a.assets)}", flush=True)
        if "/loops/" in out:
            subprocess.run(video_cmd(src, out + ".part", a.seconds), check=True)
        else:
            subprocess.run(A.clip_cmd(src, out + ".part"), check=True)
        os.replace(out + ".part", out)
        thumb(out)
    bounced = bounce_loops(band_dir, a.bounce)
    if not todo and not bounced:
        print("nothing new"); return
    print("done: run tools/pi_install.sh to copy them to the Pi")


def bounce_loops(band_dir: str, names=(), ffmpeg: str = "ffmpeg") -> list:
    """The loops whose file name starts with one of `names` play forward then backward (2026-11-19: only some loops want it,
    The Band first). Already-done ones carry a .bounce marker and are left alone."""
    loops = os.path.join(band_dir, "loops"); done = []
    for f in sorted(os.listdir(loops)) if os.path.isdir(loops) else []:
        p = os.path.join(loops, f)
        if f.endswith(".ts") and any(f.lower().startswith(n.lower()) for n in names or ()) and not os.path.exists(p + ".bounce"):
            print(f"{f}: forward then backward…", flush=True)
            if A.boomerang(p, ffmpeg):
                done.append(p)
    return done


if __name__ == "__main__":
    main()
