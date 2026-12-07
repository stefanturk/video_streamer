"""Green screen (2026-12-07): the camera on air is keyed over another source or a flat colour, on the stream only (Mac only; recordings never see it).

It lives in the stage's ffmpeg (overlay.LogoStage), in front of the looks and the logo, and is a second picture input ("aux") when the background is another source.
Measured on the real ffmpeg (Opus review): keying at full size costs 15 CPU-s per 10 s of 1080p, keying a quarter-size copy and scaling only its mask back costs ~4;
`despill` needs RGB and turns unkeyed green black (left out). Only `chromakey@gs` is switched: with it off the mask is opaque, so the overlay shows the program.

This file is pure: graph text and command bytes."""
import re
from typing import List

SIM_MIN, SIM_MAX = 0.01, 0.5        # chromakey "similarity" (Match)
BLEND_MIN, BLEND_MAX = 0.0, 0.5     # chromakey "blend" (Soft edge)
HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def clean_hex(v, default: str = "00FF00") -> str:
    """'#aabbcc' / 'AABBCC' -> '0xAABBCC' (what ffmpeg takes); anything else is refused."""
    m = HEX.match(str(v or ""))
    if not m:
        raise ValueError("a colour is six hex digits, like 00FF00")
    return "0x" + m.group(1).upper()


def clamp(v, lo: float, hi: float) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError("a number is needed")
    if v != v:
        raise ValueError("a number is needed")
    return min(hi, max(lo, v))


def gs_graph(src: str, out: str, bg: str, key: str = "0x00FF00", similarity: float = 0.2, blend: float = 0.1, aux_idx: int = 1, aux_label: str = "") -> str:
    """Chain from the label `src` to `out`. `bg` = "aux" (the second input, input number `aux_idx`) or "0xRRGGBB" (a flat colour). Everything is scaled to the picture's own size."""
    # scale2ref hands its reference back as its second output: that copy of the program is what the mask is laid over (no unused output, no nullsink)
    if bg == "aux":
        bgpart = f"[{aux_label or str(aux_idx) + ':v'}][gs_r]scale2ref=flags=bilinear[gs_bg][gs_a]"
    else:
        bgpart = f"color=c={bg}:r=30[gs_c];[gs_c][gs_r]scale2ref=flags=bilinear[gs_bg][gs_a]"
    return (f"[{src}]split[gs_b][gs_r];"
            f"{bgpart};"
            f"[gs_b]scale=trunc(iw/8)*2:trunc(ih/8)*2,chromakey@gs=color={key}:similarity={similarity:.3f}:blend={blend:.3f}:enable=0,"
            f"format=yuva420p,alphaextract,format=gray[gs_ms];"
            f"[gs_ms][gs_a]scale2ref=flags=bilinear[gs_m][gs_a2];[gs_a2][gs_m]alphamerge[gs_k];"
            f"[gs_bg][gs_k]overlay@gsi=format=yuv420[{out}]")


def _line(target: str, cmd: str, arg: str) -> bytes:
    return f"c{target} -1 {cmd} {arg}\n".encode()


def enable_command(on: bool) -> bytes:
    return _line("chromakey@gs", "enable", "1" if on else "0")


def param_commands(key: str, similarity: float, blend: float) -> List[bytes]:
    return [_line("chromakey@gs", "color", key), _line("chromakey@gs", "similarity", "%.3f" % similarity),
            _line("chromakey@gs", "blend", "%.3f" % blend)]
