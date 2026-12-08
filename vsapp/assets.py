"""Band assets: assets/<band>/{logos,loops}/*.ts, 30 fps H.264 with a keyframe every second, at the stream size (1080p default).
`make_clip` turns a logo image (or any video) into such a clip: a logo is centred on black."""
import os
import subprocess
from typing import Dict, List, Optional

FPS = 30
SIZES = {"1080p": (1920, 1080, "6M"), "720p": (1280, 720, "3M")}


def clip_cmd(src: str, out: str, seconds: float = 10.0, ffmpeg: str = "ffmpeg", size: str = "1080p") -> List[str]:
    W, H, rate = SIZES.get(size, SIZES["1080p"])
    still = src.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"))
    pre = ["-loop", "1", "-framerate", str(FPS), "-i", src, "-t", str(seconds)] if still else ["-i", src, "-t", str(seconds)]
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,format=rgba,"
          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p,fps={FPS}")
    return [ffmpeg, "-v", "error", "-y"] + pre + ["-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
            "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0", "-bf", "0", "-b:v", rate, "-maxrate", rate,
            "-bufsize", rate, "-pix_fmt", "yuv420p", "-f", "mpegts", out]


def make_clip(src: str, out: str, seconds: float = 10.0, ffmpeg: str = "ffmpeg", size: str = "1080p") -> str:
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    subprocess.run(clip_cmd(src, out, seconds, ffmpeg, size), check=True)
    return out


def _probe_seconds(path: str, ffmpeg: str) -> float:
    ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe") if os.path.dirname(ffmpeg) else "ffprobe"
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def _probe_bitrate(path: str, ffmpeg: str) -> str:
    """The clip's own video bitrate (so the reversed half looks the same); 4M when it can't be read."""
    ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe") if os.path.dirname(ffmpeg) else "ffprobe"
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=bit_rate", "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
        return str(max(500_000, int(r.stdout.strip())))
    except Exception:
        return "4M"


def boomerang(clip: str, ffmpeg: str = "ffmpeg", seg_s: float = 5.0) -> bool:
    """Make a loop video play forward then backward (2026-11-19), in place, so its loop never jumps back to the start. Reversing
    needs every frame of a piece in memory, so it goes in `seg_s` pieces (5 s of 1080p is about 0.5 GB), joined in reverse order.
    A `<clip>.bounce` marker says it is done; a second call does nothing and returns False."""
    marker = clip + ".bounce"
    if os.path.exists(marker):
        return False
    import shutil
    import tempfile
    total, rate = _probe_seconds(clip, ffmpeg), _probe_bitrate(clip, ffmpeg)
    enc = ["-an", "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0",
           "-bf", "0", "-b:v", rate, "-maxrate", rate, "-bufsize", rate, "-pix_fmt", "yuv420p", "-r", str(FPS)]
    tmp = tempfile.mkdtemp(prefix="boomerang-", dir=os.path.dirname(os.path.abspath(clip)))
    try:
        parts, t, i = [], 0.0, 0
        while t < total - 1e-3:
            out = os.path.join(tmp, "r%04d.ts" % i)
            subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "%.3f" % t, "-t", "%.3f" % min(seg_s, total - t), "-i", clip,
                            "-vf", "reverse"] + enc + ["-f", "mpegts", out], check=True)
            parts.append(out); t += seg_s; i += 1
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w") as f:
            for p in [clip] + parts[::-1]:
                f.write("file '%s'\n" % os.path.abspath(p).replace("'", "'\\''"))
        joined = os.path.join(tmp, "joined.ts")
        # one re-encode of the whole thing: the forward and reversed pieces share one clean timeline and keyframe rhythm
        subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst] + enc + ["-f", "mpegts", joined], check=True)
        os.replace(joined, clip)
        open(marker, "w").write("forward then backward\n")
        return True
    finally:
        shutil.rmtree(tmp, True)


def default_loop_cmd(out: str, ffmpeg: str = "ffmpeg", size: str = "1080p", seconds: int = 10) -> List[str]:
    """The bundled generic backdrop: slowly moving soft colour, its hue turning once round in `seconds` so the loop's colour is seamless. Made with ffmpeg on the machine
    (nothing is committed to git); no words, no logo."""
    W, H, rate = SIZES.get(size, SIZES["1080p"])
    src = f"gradients=s={W}x{H}:r={FPS}:speed=0.015:nb_colors=3:c0=0x1a1a40:c1=0x6a2fa0:c2=0xd0507a:type=radial,hue=H=2*PI*t/{seconds}"
    return [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", src, "-t", str(seconds), "-an", "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
            "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0", "-bf", "0", "-b:v", rate, "-maxrate", rate, "-bufsize", rate, "-pix_fmt", "yuv420p",
            "-f", "mpegts", out]


def make_default_loop(out: str, ffmpeg: str = "ffmpeg", size: str = "1080p") -> str:
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    subprocess.run(default_loop_cmd(out, ffmpeg, size), check=True, stdin=subprocess.DEVNULL)
    boomerang(out, ffmpeg)                   # forward then backward, like the band's own logo clips: the loop never jumps
    make_thumb(out, ffmpeg)
    return out


def make_thumb(clip: str, ffmpeg: str = "ffmpeg") -> str:
    """The tile photo (`<clip minus .ts>.jpg`, 320 wide) the Backdrops screen shows."""
    jpg = os.path.splitext(clip)[0] + ".jpg"
    for ss in ("1", "0"):                    # a clip shorter than a second has nothing at 1 s
        subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", ss, "-i", clip, "-frames:v", "1", "-vf", "scale=320:-2", jpg], stdin=subprocess.DEVNULL)
        if os.path.isfile(jpg) and os.path.getsize(jpg) > 0:
            return jpg
    raise RuntimeError("no picture in the clip")


VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".ts", ".mts", ".m2ts", ".mxf", ".wmv", ".flv", ".3gp", ".gif")
PICTURE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")   # .heic: ffmpeg cannot read it, the Mac converts it first (see add_backdrop)
MAX_VIDEO_SECONDS = 600              # a dropped video is kept whole up to 10 minutes; a longer one is cut to its first 10 (it is stored at the stream size)
PICTURE_SECONDS = 30                 # a still picture becomes a 30 s clip of itself (it loops)


def scan(root: str) -> Dict[str, Dict[str, List[str]]]:
    """{band: {"logos": [paths], "loops": [paths]}} from the assets folder."""
    out: Dict[str, Dict[str, List[str]]] = {}
    if not os.path.isdir(root):
        return out
    for band in sorted(os.listdir(root)):
        bdir = os.path.join(root, band)
        if not os.path.isdir(bdir) or band.startswith("."):
            continue
        entry = {"dir": root}
        for kind in ("logos", "loops"):
            d = os.path.join(bdir, kind)
            entry[kind] = sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".ts")) if os.path.isdir(d) else []
        out[band] = entry
    return out


def scan_all(roots) -> Dict[str, Dict[str, List[str]]]:
    """Several asset folders as one: the first that has a band wins (a real band's own folder beats a made text logo, 2026-11-25)."""
    out: Dict[str, Dict[str, List[str]]] = {}
    for r in roots:
        for band, entry in scan(r).items():
            out.setdefault(band, entry)
    return out


def list_shared(root: str) -> List[str]:
    """The backdrops shared by every band: *.ts straight in `root` (outside the repo, next to the band logos)."""
    if not os.path.isdir(root):
        return []
    return sorted(os.path.join(root, f) for f in os.listdir(root) if f.endswith(".ts") and not f.startswith("."))


def sources(assets: Dict[str, Dict[str, List[str]]], band: Optional[str], shared: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """The band's non-camera tiles: logos first, then videos, then the shared ones. id = "<folder>/<file>" (stable across Macs and the Pi); shared = "shared/<file>"."""
    out = []
    for folder, kind in (("logos", "logo"), ("loops", "video")):
        for p in (assets.get(band or "", {}) or {}).get(folder, []):
            name = os.path.splitext(os.path.basename(p))[0]
            out.append({"id": f"{folder}/{os.path.basename(p)}", "kind": kind, "name": name, "path": p})
    for p in shared or []:
        out.append({"id": f"shared/{os.path.basename(p)}", "kind": "video", "name": os.path.splitext(os.path.basename(p))[0], "path": p, "shared": True})
    return out


def clip_files(clip: str) -> List[str]:
    """Every file that belongs to one clip: the clip, its tile photo, and the forward-then-backward marker and the forward-only original."""
    stem = os.path.splitext(clip)[0]
    return [f for f in (clip, stem + ".jpg", clip + ".bounce", clip + ".fwd") if os.path.exists(f)]


def can_bounce(clip: str) -> bool:
    """A clip can be switched between a plain loop and forward-then-backward when it is plain (so it can be made) or keeps its forward original (so it can be undone)."""
    return not os.path.exists(clip + ".bounce") or os.path.exists(clip + ".fwd")


def bounce_clip(clip: str, ffmpeg: str = "ffmpeg") -> bool:
    """Make a plain loop play forward then backward. The forward original is kept as `<clip>.fwd` so `unbounce_clip` can undo it."""
    import shutil
    if os.path.exists(clip + ".bounce"):
        return False
    shutil.copy2(clip, clip + ".fwd")
    try:
        return boomerang(clip, ffmpeg)
    except Exception:
        os.replace(clip + ".fwd", clip)
        raise


def unbounce_clip(clip: str) -> bool:
    """Back to a plain loop: the forward original replaces the doubled clip. False when there is nothing to go back to."""
    if not os.path.exists(clip + ".fwd"):
        return False
    os.replace(clip + ".fwd", clip)
    try:
        os.remove(clip + ".bounce")
    except OSError:
        pass
    return True


def logo_for(assets: Dict[str, Dict[str, List[str]]], band: Optional[str]) -> Optional[str]:
    if band and band in assets and assets[band]["logos"]:
        return assets[band]["logos"][0]
    return None
