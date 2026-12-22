"""Green screen (2026-12-07): the camera on air is keyed over another source or a flat colour, on the stream only (Mac only; recordings never see it).

It lives in the stage's ffmpeg (overlay.LogoStage), in front of the looks and the logo, and is a second picture input ("aux") when the background is another source.
Measured on the real ffmpeg (Opus review): keying at full size costs 15 CPU-s per 10 s of 1080p, keying a quarter-size copy and scaling only its mask back costs ~4;
`despill` needs RGB and turns unkeyed green black (left out). Only `chromakey@gs` is switched: with it off the mask is opaque, so the overlay shows the program.

This file is pure: graph text and command bytes."""
import re
from typing import List

SIM_MIN, SIM_MAX = 0.01, 0.6        # chromakey "similarity" (Match; the page's Remove slider reaches it at the far end: 0.31 was as far as it went before 2026-12-22)
BLEND_MIN, BLEND_MAX = 0.0, 0.2     # "blend" (Soft edge): wider than this makes dark parts of the subject see-through (0.5 was the old maximum)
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


NEUTRAL_SPREAD = 0x30               # keys whose R, G, B differ by less than this are black/white/grey: they have no colour for chromakey to look at


def key_kind(key: str) -> str:
    """"chroma" for a coloured key (green, blue: `chromakey` looks at colour only, so shadows on the screen still key), "colour" for a black, white or grey one.
    `chromakey` ignores brightness, so with a black key EVERY grey, white and dark pixel matched and almost the whole frame was replaced (measured 2026-12-07);
    `colorkey` measures the RGB distance, brightness included, so only pixels near the chosen colour go."""
    v = int(str(key).lower().replace("0x", "").lstrip("#") or "0", 16)
    r, g, b = (v >> 16) & 255, (v >> 8) & 255, v & 255
    return "colour" if max(r, g, b) - min(r, g, b) < NEUTRAL_SPREAD else "chroma"


HARDEN = "lut=y='clip((val-38)*1.6,0,255)'"      # the matte: below ~15% fully transparent, above ~78% fully solid, only the ramp between stays soft (cheap: a small grey picture)


def _key_filter(key: str, similarity: float, blend: float) -> str:
    if key_kind(key) == "colour":
        return f"colorkey@gs=color={key}:similarity={similarity:.3f}:blend={blend:.3f}:enable=0,format=rgba,alphaextract,format=gray,{HARDEN}"
    return f"chromakey@gs=color={key}:similarity={similarity:.3f}:blend={blend:.3f}:enable=0,format=yuva420p,alphaextract,format=gray,{HARDEN}"


def gs_graph(src: str, out: str, bg: str, key: str = "0x00FF00", similarity: float = 0.2, blend: float = 0.1, aux_idx: int = 1, aux_label: str = "") -> str:
    """Chain from the label `src` to `out`. `bg` = "aux" (the second input, input number `aux_idx`) or "0xRRGGBB" (a flat colour). Everything is scaled to the picture's own size."""
    # scale2ref hands its reference back as its second output: that copy of the program is what the mask is laid over (no unused output, no nullsink)
    if bg == "aux":
        bgpart = f"[{aux_label or str(aux_idx) + ':v'}][gs_r]scale2ref=flags=bilinear[gs_bg][gs_a]"
    else:
        bgpart = f"color=c={bg}:r=30[gs_c];[gs_c][gs_r]scale2ref=flags=bilinear[gs_bg][gs_a]"
    return (f"[{src}]split[gs_b][gs_r];"
            f"{bgpart};"
            f"[gs_b]scale=trunc(iw/8)*2:trunc(ih/8)*2,{_key_filter(key, similarity, blend)}[gs_ms];"
            f"[gs_ms][gs_a]scale2ref=flags=bilinear[gs_m][gs_a2];[gs_a2][gs_m]alphamerge[gs_k];"
            f"[gs_bg][gs_k]overlay@gsi=format=yuv420[{out}]")


def _line(target: str, cmd: str, arg: str) -> bytes:
    return f"c{target} -1 {cmd} {arg}\n".encode()


def _target(key: str) -> str:
    return "colorkey@gs" if key_kind(key) == "colour" else "chromakey@gs"


def enable_command(on: bool, key: str = "0x00FF00") -> bytes:
    return _line(_target(key), "enable", "1" if on else "0")


def param_commands(key: str, similarity: float, blend: float) -> List[bytes]:
    tg = _target(key)
    return [_line(tg, "color", key), _line(tg, "similarity", "%.3f" % similarity), _line(tg, "blend", "%.3f" % blend)]
