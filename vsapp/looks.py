"""Looks (2026-12-06): live picture effects on the program, Mac only, stream only (recordings tap every source before the switcher and never see them).

A look is a branch of the same ffmpeg that carries the corner logo (overlay.LogoStage / ProgramStage). Every look sits in the graph from the start with all its
filters switched off (timeline `enable=0`), and is turned on and off by typed commands, so changing look never restarts anything and the stream never breaks.
Only one look is on at a time.

Two kinds:
- steady: on while it is selected (artsy, neon, cycle, border).
- curve: builds over CURVE_S seconds and settles back to normal (warp, echo, rgb, melt). A tap starts it again. Warp turns the picture with a wobble whose size is the
  curve (one command: ffmpeg works the formula out per frame). The others crossfade the plain picture with the effect: `blend all_mode=normal` whose `all_opacity` the stage steps
  from Python ten times a second (ffmpeg's own `all_expr` formula costs 0.38x real time and cannot be changed while running; measured 2026-12-06).

This file is pure: graph text and command bytes, no I/O."""
import math
from typing import List, Optional, Tuple

CURVE_S = 9.0                      # a curve look builds and settles back over this many seconds
STEP_S = 0.1                       # how often a crossfade's opacity is stepped
MAX_OPACITY = 0.999                # ffmpeg ignores an all_opacity of exactly 1 once it has been lower
SIZES = {"1080p": (1920, 1080), "720p": (1280, 720)}


def bump(x: float, d: float = CURVE_S) -> float:
    """0 at x=0, 1 at the middle, 0 at x=d: the build-up and return shared by every curve look (0 outside 0..d)."""
    if x <= 0 or x >= d:
        return 0.0
    return math.sin(math.pi * x / d) ** 2


# id, name, kind, the filter instances switched on with it (in order), the blend that shows it (None: the gates alone)
LOOKS = [
    {"id": "artsy", "name": "Artsy", "kind": "steady", "gates": ["hue@art_g"], "show": "maskedmerge@art"},
    {"id": "neon", "name": "Neon edges", "kind": "steady", "gates": ["eq@neon_d", "edgedetect@neon"], "show": "blend@neon"},
    {"id": "cycle", "name": "Colour cycle", "kind": "steady", "gates": ["hue@cyc"], "show": None},
    {"id": "border", "name": "Border", "kind": "steady", "gates": ["drawbox@bd"], "show": None},
    {"id": "warp", "name": "Warp", "kind": "curve", "gates": ["rotate@warp"], "show": None},
    {"id": "echo", "name": "Echo trails", "kind": "curve", "gates": ["lagfun@echo"], "show": "blend@echo_x"},
    {"id": "rgb", "name": "RGB split", "kind": "curve", "gates": ["chromashift@rgb"], "show": "blend@rgb_x"},
    {"id": "melt", "name": "Melt", "kind": "curve", "gates": ["tmix@melt"], "show": "blend@melt_x"},
]
BY_ID = {l["id"]: l for l in LOOKS}


def public() -> List[dict]:
    return [{"id": l["id"], "name": l["name"], "kind": l["kind"]} for l in LOOKS]


def _crossfade(i: str, o: str, name: str, fx: str) -> str:
    """The plain picture [i] against the same picture through `fx`, mixed by blend@<name>_x (blend's all_opacity is the weight of its FIRST input, the plain picture: 0.999 = plain, 0 = the effect)."""
    return (f"[{i}]split[{name}_a][{name}_b];[{name}_b]{fx}[{name}_e];"
            f"[{name}_a][{name}_e]blend@{name}_x=all_mode=normal:all_opacity=0.999:enable=0[{o}]")


def looks_graph(src: str, out: str, size: Tuple[int, int] = SIZES["1080p"]) -> str:
    """The filter chain from the label `src` to the label `out`: every look in order, all off (the picture passes through untouched)."""
    del size                       # kept for callers: the graph adapts to the picture's own size
    parts = []
    nxt = [src]

    def link(text_fn):
        o = f"lk{len(parts)}"
        parts.append(text_fn(nxt[0], o)); nxt[0] = o

    # the mask and the edge copy are made small and scaled to the picture's own size (scale2ref), so any stream size works (a phone's 4K, a 720p guest)
    link(lambda i, o: (f"[{i}]split[art_o][art_c];"
                       f"gradients=s=64x36:r=30:speed=0.04:nb_colors=4:c0=black:c1=white:c2=black:c3=white:type=linear,"
                       f"gblur=sigma=2,eq=contrast=2.5:brightness=0.1,format=gray[art_s];"
                       f"[art_s][art_c]scale2ref=flags=bilinear[art_m][art_c2];[art_c2]hue@art_g=s=0:enable=0[art_gr];"
                       f"[art_o][art_gr][art_m]maskedmerge@art=enable=0[{o}]"))
    link(lambda i, o: (f"[{i}]split[neon_o][neon_c];[neon_c]scale=trunc(iw/8)*2:trunc(ih/8)*2,"
                       f"edgedetect@neon=mode=colormix:high=0.15:low=0.03:enable=0[neon_s];"
                       f"[neon_s][neon_o]scale2ref=flags=bilinear[neon_x][neon_o2];[neon_o2]eq@neon_d=brightness=-0.35:saturation=0:enable=0[neon_dim];"
                       f"[neon_dim][neon_x]blend@neon=all_mode=lighten:enable=0[{o}]"))
    link(lambda i, o: f"[{i}]hue@cyc=H='2*PI*t/8':enable=0[{o}]")
    link(lambda i, o: f"[{i}]drawbox@bd=x=0:y=0:w=iw:h=ih:t=40:color=0xFF2D95@0.9:enable=0[{o}]")
    link(lambda i, o: f"[{i}]rotate@warp=a=0:ow=iw:oh=ih:c=black:bilinear=0:enable=0[{o}]")
    link(lambda i, o: _crossfade(i, o, "echo", "lagfun@echo=decay=0.95:enable=0"))
    link(lambda i, o: _crossfade(i, o, "rgb", "chromashift@rgb=cbh=-14:crh=14:enable=0"))
    link(lambda i, o: _crossfade(i, o, "melt", "tmix@melt=frames=8:enable=0"))
    parts.append(f"[{nxt[0]}]null[{out}]")
    return ";".join(parts)


def _line(target: str, cmd: str, arg: str) -> bytes:
    """What ffmpeg's interactive prompt takes: the key `c`, then `<target> <time> <command> <argument>` ("-1" = now)."""
    return f"c{target} -1 {cmd} {arg}\n".encode()


def warp_angle(t0: float) -> str:
    """The rotate angle (radians) as an ffmpeg formula of the picture time `t`: a wobble whose size is the curve that began at picture time t0."""
    return f"0.14*pow(sin(PI*clip((t-{t0:.3f})/{CURVE_S:g},0,1)),2)*sin(2.2*(t-{t0:.3f}))"


def on_commands(look_id: str, pic_t0: float = 0.0) -> List[bytes]:
    """Turn a look on: the filters it needs first, then the thing that shows it. Warp is also told when its curve began."""
    l = BY_ID[look_id]
    out = []
    if look_id == "warp":
        out.append(_line("rotate@warp", "a", warp_angle(pic_t0)))
    out += [_line(g, "enable", "1") for g in l["gates"]]
    if l["show"]:
        out.append(_line(l["show"], "enable", "1"))
    return out


def off_commands(look_id: str) -> List[bytes]:
    """Turn a look off: what shows it first (the picture is plain at once), then its filters (they stop working)."""
    l = BY_ID[look_id]
    out = [_line(l["show"], "enable", "0")] if l["show"] else []
    out += [_line(g, "enable", "0") for g in reversed(l["gates"])]
    return out


def step_command(look_id: str, elapsed: float) -> Optional[bytes]:
    """The opacity of a crossfading curve look `elapsed` seconds in; None for looks that are not stepped. It is the weight of the PLAIN picture (first input of the
    blend): 1 - the curve, so the effect is full strength at the middle of the curve (checked with ffmpeg: all_opacity 0.2 on white over black = 20% white)."""
    l = BY_ID[look_id]
    if l["kind"] != "curve" or look_id == "warp":
        return None
    return _line(l["show"], "all_opacity", "%.3f" % min(MAX_OPACITY, 1.0 - bump(elapsed)))
