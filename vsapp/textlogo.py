"""A band typed in Files with no logo of its own gets its name as one (2026-11-25, the owner: "text version of that name, in a relatively
cool font (but cheap). But it could still be disabled in the usual way").

    <out>/<band>/corner-logo.png        white letters on see-through, for the corner of live cameras (overlay.py)
    <out>/<band>/logos/<band>.ts         a 1080p title card that breathes slowly, for the logo screen and the backdrop
    <out>/<band>/logos/<band>.jpg        its tile picture

Made once with ffmpeg's drawtext and Anton (SIL Open Font License, vsapp/fonts/OFL.txt), at the lowest priority. `out` is NOT the
assets folder: tools/pi_install.sh replaces that on every install, and a made logo must survive it. Nothing half-made is ever left."""
import os
import shutil
import subprocess
import sys
import tempfile
from typing import List

from .setnames import safe

FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts", "Anton-Regular.ttf")
CARD_FS, CORNER_FS = 230, 200          # font sizes (px) before a long name is made to fit
CARD_W, CORNER_MAX_W = 1700, 2400
EM = 0.52                              # Anton's average letter width, in font sizes (upper case): to fit and to size the PNG


def _nice() -> List[str]:
    return ["nice", "-n", "19"] if sys.platform.startswith("linux") and shutil.which("nice") else []


def _run(argv, cwd) -> str:
    try:
        r = subprocess.run(_nice() + argv, cwd=cwd, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return f"ffmpeg did not run: {e}"
    return "" if r.returncode == 0 else "ffmpeg: " + (r.stderr or b"").decode("utf-8", "replace").strip()[-300:]


def make(band: str, out_dir: str, ffmpeg: str = "ffmpeg", seconds: int = 10) -> str:
    """Make the band's text logo in <out_dir>/<band>/. '' when done (or already there), else why not."""
    name = safe(band)
    if not name:
        return "no name"
    final = os.path.join(out_dir, name)
    if os.path.isfile(os.path.join(final, "corner-logo.png")):
        return ""
    text = name.upper()
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="vs_textlogo_")          # the filter graph reads the font and the words from here: no quoting
    stage = tempfile.mkdtemp(prefix=".making-", dir=out_dir)
    try:
        shutil.copyfile(FONT, os.path.join(work, "font.ttf"))
        with open(os.path.join(work, "name.txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
        n = max(1, len(text))
        cfs = min(CORNER_FS, int(CORNER_MAX_W / (n * EM)))
        w, h = min(CORNER_MAX_W + 80, int(n * EM * cfs) + 80), int(cfs * 1.5)
        os.makedirs(os.path.join(stage, "logos"))
        png = os.path.join(stage, "corner-logo.png")
        why = _run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=black@0.0:s={w}x{h},format=rgba",
                    "-vf", f"drawtext=fontfile=font.ttf:textfile=name.txt:fontsize={cfs}:fontcolor=white:x=(w-tw)/2:y=(h-th)/2:"
                           "shadowcolor=black@0.55:shadowx=4:shadowy=4",
                    "-frames:v", "1", png], work)
        if why:
            return why
        fs = min(CARD_FS, int(CARD_W / (n * EM)))
        ts = os.path.join(stage, "logos", name + ".ts")
        why = _run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x0d0d12:s=1920x1080:r=30:d={seconds}",
                    "-vf", "vignette=PI/4," + f"drawtext=fontfile=font.ttf:textfile=name.txt:fontsize={fs}:fontcolor=white:"
                           "x=(w-tw)/2:y=(h-th)/2:alpha='0.82+0.18*sin(2*PI*t/5)':shadowcolor=black@0.6:shadowx=6:shadowy=6",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p", "-f", "mpegts", ts], work)
        if why:
            return why
        why = _run([ffmpeg, "-v", "error", "-y", "-ss", "1", "-i", ts, "-frames:v", "1", "-vf", "scale=640:-2",
                    os.path.join(stage, "logos", name + ".jpg")], work)
        if why:
            return why
        if os.path.exists(final):
            shutil.rmtree(final)
        os.rename(stage, final)
        return ""
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(stage, ignore_errors=True)
