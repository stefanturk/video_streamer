"""Filters (2026-12-07; "Looks" until then): live picture effects on the program, Mac only, stream only (recordings tap every source before the switcher and never see them).

A filter is a branch of the same ffmpeg that carries the corner logo (overlay.LogoStage / ProgramStage). The stage's graph holds ONLY the filter in use (the engine builds a new
stage beside the running one when the choice changes, so the picture never stops), with its filters switched off (timeline `enable=0`) until told: switching on and off,
and every slider, are typed commands, so nothing restarts for them. One filter is on at a time. Green screen is a filter of another kind and has its own row.

Every filter has the same three settings (saved in settings.json under "filters"): `strength` (the slider, 0..1: how much of the effect shows), `hold` ("Always on": stays at that
strength until turned off; only the pulsing filters can be pulses) and, for Border only, `color`.

Two kinds:
- steady: on while it is selected (neon, cycle, border). Always held.
- curve: builds over CURVE_S seconds and settles back to normal (warp, echo, rgb, melt), unless `hold` is on. A tap starts it again. Warp turns the picture with a wobble whose size
  varies; the others crossfade the plain picture with the effect: `blend all_mode=normal` whose `all_opacity` the stage steps from Python ten times a second (ffmpeg's own
  `all_expr` formula costs 0.38x real time and cannot be changed while running; measured 2026-12-06). The weight of the plain picture is always 1 - strength * curve.

This file is pure: graph text and command bytes, no I/O."""
import math
import re
from typing import Dict, List, Optional, Tuple

CURVE_S = 9.0                      # a curve filter builds and settles back over this many seconds
STEP_S = 0.1                       # how often a crossfade's opacity is stepped
MAX_OPACITY = 0.999                # ffmpeg ignores an all_opacity of exactly 1 once it has been lower
SIZES = {"1080p": (1920, 1080), "720p": (1280, 720)}


def bump(x: float, d: float = CURVE_S) -> float:
    """0 at x=0, 1 at the middle, 0 at x=d: the build-up and return shared by every curve filter (0 outside 0..d)."""
    if x <= 0 or x >= d:
        return 0.0
    return math.sin(math.pi * x / d) ** 2


# id, name, kind, the filter instances switched on with it (in order), the blend that shows it (None: the gates alone), its starting strength, whether it has a colour
FILTERS = [
    {"id": "neon", "name": "Neon edges", "kind": "steady", "gates": ["eq@neon_d", "edgedetect@neon"], "show": "blend@neon", "strength": 0.8},
    {"id": "cycle", "name": "Colour wash", "kind": "steady", "gates": [], "show": "blend@wash", "strength": 0.6},
    {"id": "border", "name": "Border", "kind": "steady", "gates": ["drawbox@bd"], "show": None, "strength": 0.5, "color": "#FF2D95"},
    {"id": "warp", "name": "Warp", "kind": "curve", "gates": ["rotate@warp"], "show": None, "strength": 0.7},
    {"id": "echo", "name": "Echo trails", "kind": "curve", "gates": ["lagfun@echo"], "show": "blend@echo_x", "strength": 1.0},
    {"id": "rgb", "name": "RGB split", "kind": "curve", "gates": ["rgbashift@rgb"], "show": "blend@rgb_x", "strength": 1.0},
    {"id": "melt", "name": "Melt", "kind": "curve", "gates": ["tmix@melt"], "show": "blend@melt_x", "strength": 0.45},
]
BY_ID = {l["id"]: l for l in FILTERS}
HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def clean_color(v, default: str = "#FF2D95") -> str:
    m = HEX.match(str(v or "").strip())
    return "#" + m.group(1).upper() if m else default


def params(fid: str, saved: Optional[dict] = None) -> dict:
    """The filter's settings: what was saved over the defaults, made safe. {"strength": 0..1, "hold": bool, ["color": "#RRGGBB"]}. Steady filters are always held."""
    l = BY_ID[fid]
    s = saved or {}
    try:
        st = float(s.get("strength", l["strength"]))
    except (TypeError, ValueError):
        st = l["strength"]
    out = {"strength": round(min(1.0, max(0.0, st)), 3), "hold": True if l["kind"] == "steady" else bool(s.get("hold", False))}
    if "color" in l:
        out["color"] = clean_color(s.get("color"), l["color"])
    return out


def public(saved: Optional[Dict[str, dict]] = None) -> List[dict]:
    """The filters for the page: name, kind, and each one's settings."""
    saved = saved or {}
    return [{"id": l["id"], "name": l["name"], "kind": l["kind"], **params(l["id"], saved.get(l["id"]))} for l in FILTERS]


def _crossfade(i: str, o: str, name: str, fx: str) -> str:
    """The plain picture [i] against the same picture through `fx`, mixed by blend@<name>_x (blend's all_opacity is the weight of its FIRST input, the plain picture: 0.999 = plain, 0 = the effect)."""
    return (f"[{i}]split[{name}_a][{name}_b];[{name}_b]{fx}[{name}_e];"
            f"[{name}_a][{name}_e]blend@{name}_x=all_mode=normal:all_opacity=0.999:enable=0[{o}]")


def _wash(i: str, o: str) -> str:
    """Colour wash: two slow, different-coloured gradients turning in opposite directions (one mirrored), averaged and laid on the picture with soft light, so colours drift
    across the screen instead of the whole picture changing hue. The gradients are tiny and scaled to the picture's own size."""
    return (f"gradients=s=64x36:r=30:speed=0.005:nb_colors=3:c0=0xFF2060:c1=0x2080FF:c2=0xFF2060:type=linear,hflip[wa];"
            f"gradients=s=64x36:r=30:speed=0.0035:nb_colors=3:c0=0xFFC020:c1=0x20D080:c2=0xFFC020:type=linear,vflip[wb];"
            f"[wa][wb]blend=all_mode=average,gblur=sigma=3,format=rgb24[w];"
            f"[w][{i}]scale2ref=flags=bilinear[ws][wp];[wp][ws]blend@wash=all_mode=softlight:all_opacity=0.6:enable=0[{o}]")


def filters_graph(src: str, out: str, size: Tuple[int, int] = SIZES["1080p"], only: Optional[str] = None) -> str:
    """The filter chain from the label `src` to the label `out`. `only` is the filter in use: its branch alone, switched off (the picture passes through untouched); None
    builds every filter (the tests). Nothing is computed for a filter that is not there."""
    del size                       # kept for callers: the graph adapts to the picture's own size
    parts = []
    nxt = [src]

    def link(fid, text_fn):
        if only is not None and only != fid:
            return
        o = f"lk{len(parts)}"
        parts.append(text_fn(nxt[0], o)); nxt[0] = o

    # the edge copy is made small and scaled to the picture's own size (scale2ref), so any stream size works (a phone's 4K, a 720p guest)
    link("neon", lambda i, o: (f"[{i}]split[neon_o][neon_c];[neon_c]scale=trunc(iw/8)*2:trunc(ih/8)*2,"
                               f"edgedetect@neon=mode=colormix:high=0.15:low=0.03:enable=0[neon_s];"
                               f"[neon_s][neon_o]scale2ref=flags=bilinear[neon_x][neon_o2];[neon_o2]eq@neon_d=brightness=-0.35:saturation=0:enable=0[neon_dim];"
                               f"[neon_dim][neon_x]blend@neon=all_mode=lighten:all_opacity=0.8:enable=0[{o}]"))
    link("cycle", _wash)
    link("border", lambda i, o: f"[{i}]drawbox@bd=x=0:y=0:w=iw:h=ih:t=ih*0.05:color=0xFF2D95@0.9:enable=0[{o}]")
    link("warp", lambda i, o: f"[{i}]rotate@warp=a=0:ow=iw:oh=ih:c=black:bilinear=0:enable=0[{o}]")
    link("echo", lambda i, o: _crossfade(i, o, "echo", "lagfun@echo=decay=0.985:enable=0"))
    link("rgb", lambda i, o: _crossfade(i, o, "rgb", "rgbashift@rgb=rh=-36:rv=-6:bh=36:bv=6:enable=0"))
    link("melt", lambda i, o: _crossfade(i, o, "melt", "tmix@melt=frames=6:enable=0"))
    parts.append(f"[{nxt[0]}]null[{out}]")
    return ";".join(parts)


def _line(target: str, cmd: str, arg: str) -> bytes:
    """What ffmpeg's interactive prompt takes: the key `c`, then `<target> <time> <command> <argument>` ("-1" = now)."""
    return f"c{target} -1 {cmd} {arg}\n".encode()


def warp_angle(t0: float, p: Optional[dict] = None) -> str:
    """The rotate angle (radians) as an ffmpeg formula of the picture time `t`: a wobble whose size swells and fades (and whose speed drifts) as the picture runs, so it never
    shakes the same way twice. Pulsed, it also rises and falls once over CURVE_S from the picture time t0; held, it just keeps varying."""
    p = p or params("warp")
    amp = 0.22 * p["strength"]
    x = f"(t-{t0:.3f})"
    env = "1" if p["hold"] else f"pow(sin(PI*clip({x}/{CURVE_S:g},0,1)),2)"
    return f"{amp:.4f}*{env}*(0.55+0.45*sin(0.9*{x}))*sin(2.4*{x}+0.8*sin(0.5*{x}))"


def _opacity(strength: float, level: float) -> str:
    """The weight of the PLAIN picture (first input of the blend) when the effect is `strength * level` strong (level 0..1)."""
    return "%.3f" % min(MAX_OPACITY, max(0.0, 1.0 - strength * level))


def _weight(strength: float) -> str:
    """all_opacity of a blend in a mode other than `normal` (lighten, softlight): there it is the weight of the EFFECT (0 = the picture untouched; measured 2026-12-07, the
    reverse of the crossfade's `normal` blend, where it is the weight of the plain picture)."""
    return "%.3f" % min(MAX_OPACITY, max(0.0, strength))


def param_commands(fid: str, p: dict, pic_t0: float = 0.0) -> List[bytes]:
    """The commands that put a filter's settings into the running ffmpeg (while it is on: a slider moved, or just switched on)."""
    l = BY_ID[fid]
    if fid == "neon":
        return [_line("blend@neon", "all_opacity", _weight(p["strength"]))]
    if fid == "cycle":
        return [_line("blend@wash", "all_opacity", _weight(p["strength"]))]
    if fid == "border":
        thick = "ih*%.4f" % (0.012 + 0.10 * p["strength"])
        return [_line("drawbox@bd", "t", thick), _line("drawbox@bd", "color", "0x%s@0.9" % p["color"][1:])]
    if fid == "warp":
        return [_line("rotate@warp", "a", warp_angle(pic_t0, p))]
    if l["show"] and p["hold"]:
        return [_line(l["show"], "all_opacity", _opacity(p["strength"], 1.0))]
    return []


def on_commands(fid: str, p: Optional[dict] = None, pic_t0: float = 0.0) -> List[bytes]:
    """Turn a filter on: its settings, then the filters it needs, then the thing that shows it."""
    l = BY_ID[fid]
    p = p or params(fid)
    out = param_commands(fid, p, pic_t0)
    out += [_line(g, "enable", "1") for g in l["gates"]]
    if l["show"]:
        out.append(_line(l["show"], "enable", "1"))
    return out


def off_commands(fid: str) -> List[bytes]:
    """Turn a filter off: what shows it first (the picture is plain at once), then its filters (they stop working)."""
    l = BY_ID[fid]
    out = [_line(l["show"], "enable", "0")] if l["show"] else []
    out += [_line(g, "enable", "0") for g in reversed(l["gates"])]
    return out


def step_command(fid: str, elapsed: float, p: Optional[dict] = None) -> Optional[bytes]:
    """The opacity of a pulsing, crossfading filter `elapsed` seconds in; None for the others (warp's formula runs by itself; held and steady filters are not stepped). It is the
    weight of the PLAIN picture (first input of the blend): 1 - strength * the curve, so the effect is at full strength in the middle of the curve (checked with ffmpeg:
    all_opacity 0.2 on white over black = 20% white)."""
    l = BY_ID[fid]
    p = p or params(fid)
    if l["kind"] != "curve" or fid == "warp" or p["hold"]:
        return None
    return _line(l["show"], "all_opacity", _opacity(p["strength"], bump(elapsed)))
