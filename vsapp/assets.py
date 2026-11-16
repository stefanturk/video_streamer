"""Band assets: assets/<band>/{logos,loops}/*.ts, all 1280x720 30 fps H.264 with a keyframe every second.
`make_clip` turns a logo image (or any video) into such a clip: a logo is centred on black."""
import os
import subprocess
from typing import Dict, List, Optional

W, H, FPS = 1280, 720, 30


def clip_cmd(src: str, out: str, seconds: float = 10.0, ffmpeg: str = "ffmpeg") -> List[str]:
    still = src.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp"))
    pre = ["-loop", "1", "-framerate", str(FPS), "-i", src, "-t", str(seconds)] if still else ["-i", src, "-t", str(seconds)]
    vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,format=rgba,"
          f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,format=yuv420p,fps={FPS}")
    return [ffmpeg, "-v", "error", "-y"] + pre + ["-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
            "-g", str(FPS), "-keyint_min", str(FPS), "-sc_threshold", "0", "-bf", "0", "-b:v", "3M", "-maxrate", "3M",
            "-bufsize", "6M", "-pix_fmt", "yuv420p", "-f", "mpegts", out]


def make_clip(src: str, out: str, seconds: float = 10.0, ffmpeg: str = "ffmpeg") -> str:
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    subprocess.run(clip_cmd(src, out, seconds, ffmpeg), check=True)
    return out


def scan(root: str) -> Dict[str, Dict[str, List[str]]]:
    """{band: {"logos": [paths], "loops": [paths]}} from the assets folder."""
    out: Dict[str, Dict[str, List[str]]] = {}
    if not os.path.isdir(root):
        return out
    for band in sorted(os.listdir(root)):
        bdir = os.path.join(root, band)
        if not os.path.isdir(bdir) or band.startswith("."):
            continue
        entry = {}
        for kind in ("logos", "loops"):
            d = os.path.join(bdir, kind)
            entry[kind] = sorted(os.path.join(d, f) for f in os.listdir(d) if f.endswith(".ts")) if os.path.isdir(d) else []
        out[band] = entry
    return out


def logo_for(assets: Dict[str, Dict[str, List[str]]], band: Optional[str]) -> Optional[str]:
    if band and band in assets and assets[band]["logos"]:
        return assets[band]["logos"][0]
    return None
