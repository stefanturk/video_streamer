"""Filters (2026-12-07; "Looks" until then): live picture effects on the program, Mac only, stream only (recordings tap every source before the switcher and never see them).

A filter is a branch of the same ffmpeg that carries the corner logo (overlay.LogoStage / ProgramStage). The stage's graph holds ONLY the filter in use (the engine builds a new
stage beside the running one when the choice changes, so the picture never stops), with its filters switched off (timeline `enable=0`) until told: switching on and off,
and every slider, are typed commands, so nothing restarts for them. One filter is on at a time. Green screen is a filter of another kind and has its own row.

Every filter has the same settings (all saved in settings.json under "filters", one entry per filter): `strength` (the slider, 0..1: how much of the effect shows), `bounce` ("Beat Bounce",
on unless turned off: the effect follows the music's beat; off: it is just on at its strength) and `hold` (derived: the pulsing filters hold when bounce is off, the steady ones always) and its tuning options (TUNING: pulse length, speeds, colours...). Every slider has a left and a right
word (`strength_lo`/`strength_hi`, and `lo`/`hi` on each option) and sits on a row of its own on the page; an effect has at most three.
An option is either live (a typed command, nothing restarts) or baked into the graph (`graph=True`: changing it builds a new stage beside the running one).
2026-12-21: Border and Echo trails were removed; Neon, Warp, RGB split and Melt were remade (see each graph below).

Two kinds:
- steady: on while it is selected (neon, cycle). Always held.
- curve: builds over CURVE_S seconds and settles back to normal (warp, rgb, melt), unless `hold` is on. A tap starts it again. Warp bends the picture with a lens whose bulge the
  stage types in ten times a second (`anim_commands`: a moving wobble, its size = strength); the others crossfade the plain picture with the effect: `blend all_mode=normal` whose
  `all_opacity` the stage steps from Python ten times a second (ffmpeg's own `all_expr` formula costs 0.38x real time and cannot be changed while running; measured 2026-12-06).
  The weight of the plain picture is always 1 - strength * curve.
- Looks (2026-12-21: Soft glow, Sparks; `look: True`, steady): the light around the people. Not an ffmpeg filter alone: the stage's graph hands out a small copy of the picture (`LOOK_TAP`), a feeder
  thread (vsapp/looks.py: Apple Vision finds the people, the look is drawn from the beat) sends back one RGBA layer per copy on a second input, and the graph dims the picture, adds the layer's
  light and lays the real people back on top through its alpha (`_look`). They glow on the music's beat (the app's detector); with no beat they glow gently. Strength = how bright (live: dims the
  picture by `looks.dim`, scales the light by `looks.gain`). The stage's graph needs `LOOK_PRIME` blank layers to start (see there).
- Colour maths is done in gbrp (planar RGB): a blend in a non-`normal` mode on yuv adds the chroma planes too and floods the picture magenta (seen 2026-12-21). `format=gbrp` goes AFTER
  an `eq` (eq cannot take gbrp, ffmpeg would convert back to yuv between the two).

This file is pure: graph text and command bytes, no I/O."""
import math
import re
from typing import Dict, List, Optional, Tuple

CURVE_S = 9.0                      # a curve filter builds and settles back over this many seconds
STEP_S = 0.1                       # how often a crossfade's opacity is stepped
SWELL_IDS = ("neon", "cycle")      # the steady effects that swell on the beat with Beat Bounce (the looks follow the beat by themselves; the curve ones pulse)
SWELL_FLOOR = 0.35                 # between beats they settle to this share of their strength
SWELL_IDLE_S = 6.0                 # no beat for this long and they sit at their full strength again
MAX_OPACITY = 0.999                # ffmpeg ignores an all_opacity of exactly 1 once it has been lower
SIZES = {"1080p": (1920, 1080), "720p": (1280, 720)}


def bump(x: float, d: float = CURVE_S) -> float:
    """0 at x=0, 1 at the middle, 0 at x=d: the build-up and return shared by every curve filter (0 outside 0..d)."""
    if x <= 0 or x >= d:
        return 0.0
    return math.sin(math.pi * x / d) ** 2


# id, name, kind, the filter instances switched on with it (in order), the blend that shows it (None: the gates alone), its starting strength, and the words at the ends of its Strength slider
FILTERS = [
    {"id": "neon", "name": "Cartoon", "kind": "steady", "gates": ["eq@neon_d", "edgedetect@neon", "colorchannelmixer@neon_g"], "show": "blend@neon", "strength": 0.9, "lo": "Faint", "hi": "Vivid"},
    {"id": "cycle", "name": "Wash", "kind": "steady", "gates": [], "show": "blend@wash", "strength": 0.6, "lo": "Subtle", "hi": "Strong"},
    {"id": "warp", "name": "Warp", "kind": "curve", "gates": ["lenscorrection@warp"], "show": None, "strength": 0.7, "lo": "Small", "hi": "Huge"},
    {"id": "rgb", "name": "RGB", "kind": "curve", "gates": ["overlay@rgb_r", "overlay@rgb_b"], "show": "blend@rgb_x", "strength": 1.0, "lo": "Subtle", "hi": "Strong"},
    {"id": "melt", "name": "Melt", "kind": "curve", "gates": [], "show": "blend@melt_x", "strength": 0.85, "lo": "Subtle", "hi": "Full"},
    # the looks that glow around the people (2026-12-21; vsapp/looks.py): steady while selected, their light comes from a second input the stage's feeder thread fills
    {"id": "softglow", "name": "Glow", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
    {"id": "ripple", "name": "Ripple", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
    {"id": "ring", "name": "Ring", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
    {"id": "aura", "name": "Aura", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
    {"id": "bloom", "name": "Flares", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
    {"id": "sparks", "name": "Sparks", "kind": "steady", "look": True, "gates": ["blend@lk_add"], "show": None, "strength": 0.7, "lo": "Faint", "hi": "Bright"},
]
LOOK_IDS = tuple(l["id"] for l in FILTERS if l.get("look"))
LOOK_W, LOOK_H, LOOK_FPS = 480, 270, 15       # the small picture a look's feeder gets (raw RGB) and the layer it sends back (raw RGBA): size and pictures a second
LOOK_PRIME = 2                                # blank layers the stage starts with. One is needed for ffmpeg to build its graph; with only one the first small picture never comes out (ffmpeg's
                                              # filter thread reads only the input a blend is waiting for, so the picture that would feed it is never read). Costs LOOK_PRIME pictures of lag in the mask.
BY_ID = {l["id"]: l for l in FILTERS}
HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _o(key: str, label: str, default, lo=0.0, hi=1.0, step=0.01, graph: bool = False, kind: str = "num", lo_word: str = "", hi_word: str = "") -> dict:
    """One tuning option: its settings key, the name on the page, default, range, slider step, whether it is baked into the graph (a new stage) or live, its kind ("num",
    "int" or "color") and the words at the left and right ends of its slider."""
    return {"key": key, "label": label, "default": default, "min": lo, "max": hi, "step": step, "graph": graph, "kind": kind, "lo": lo_word, "hi": hi_word}


TUNING: Dict[str, List[dict]] = {
    # Dim: 0 = the picture as it is, 1 = nearly black (2026-12-21: it ran the other way round)
    "neon": [_o("dim", "Dim the picture", 0.15, 0.0, 0.9, 0.01, lo_word="Clear", hi_word="Dim")],
    "cycle": [_o("speed", "Speed", 1.0, 0.2, 4.0, 0.1, graph=True, lo_word="Slow", hi_word="Fast"), _o("blur", "Softness", 3, 1, 12, 1, graph=True, kind="int", lo_word="Sharp", hi_word="Soft"),
              _o("c1", "Colour 1", "#FF2060", graph=True, kind="color"), _o("c2", "Colour 2", "#2080FF", graph=True, kind="color"),
              _o("c3", "Colour 3", "#FFC020", graph=True, kind="color"), _o("c4", "Colour 4", "#20D080", graph=True, kind="color")],
    "warp": [_o("speed", "Speed", 1.0, 0.2, 3.0, 0.1, lo_word="Slow", hi_word="Fast")],
    # the split's push turns all the time: one knob for how far, one for how fast it turns (turns per second)
    "rgb": [_o("amount", "How far apart", 40, 2, 100, 1, graph=True, kind="int", lo_word="Close", hi_word="Wide"),
            _o("spin", "How fast it turns", 0.05, 0.0125, 0.25, 0.0125, graph=True, lo_word="Slow", hi_word="Fast")],
    "melt": [_o("drip", "Drip speed", 0.0025, 0.0005, 0.008, 0.0005, graph=True, lo_word="Slow", hi_word="Fast")],
    "sparks": [_o("amount", "How many sparks", 0.5, 0.0, 1.0, 0.05, lo_word="Few", hi_word="Lots")],
}
for _f in FILTERS:                 # every pulse can be made longer or shorter
    if _f["kind"] == "curve":
        TUNING[_f["id"]].append(_o("seconds", "Pulse length (s)", CURVE_S, 3.0, 30.0, 0.5, lo_word="Short", hi_word="Long"))


def swell(x: float, d: float) -> float:
    """The level (SWELL_FLOOR..1) of a swelling steady effect `x` seconds after a beat pulse that lasts `d` seconds."""
    return SWELL_FLOOR + (1.0 - SWELL_FLOOR) * bump(x, d)


def clean_color(v, default: str = "#FF2D95") -> str:
    m = HEX.match(str(v or "").strip())
    return "#" + m.group(1).upper() if m else default


def _clean_opt(o: dict, v):
    """One saved option value made safe (the default when it is missing or not a number / colour)."""
    if o["kind"] == "color":
        return clean_color(v, o["default"])
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = float(o["default"])
    x = min(float(o["max"]), max(float(o["min"]), x))
    return int(round(x)) if o["kind"] == "int" else round(x, 4)


def params(fid: str, saved: Optional[dict] = None) -> dict:
    """The filter's settings: what was saved over the defaults, made safe. {"strength": 0..1, "hold": bool, and each TUNING option by its key}. Steady
    filters are always held."""
    l = BY_ID[fid]
    s = saved or {}
    try:
        st = float(s.get("strength", l["strength"]))
    except (TypeError, ValueError):
        st = l["strength"]
    # Beat Bounce (2026-12-21): on = the effect follows the beat, off = it is just on at its strength. A curve effect used to have "Always on" (hold): bounce is its opposite.
    if "bounce" in s:
        bounce = bool(s["bounce"])
    elif l["kind"] == "curve" and "hold" in s:
        bounce = not bool(s["hold"])
    else:
        bounce = False                         # 2026-12-22: Beat Bounce starts off for every effect (just on); tick it to follow the beat
    out = {"strength": round(min(1.0, max(0.0, st)), 3), "bounce": bounce, "hold": True if l["kind"] == "steady" else not bounce}
    for o in TUNING.get(fid, []):
        v = s.get(o["key"], o["default"])
        if fid == "neon" and o["key"] == "dim":
            try:
                v = abs(float(v)) if float(v) < 0 else v        # before 2026-12-21 the slider was negative (-0.9..0): the same dimming, turned the right way round
            except (TypeError, ValueError):
                v = o["default"]
        out[o["key"]] = _clean_opt(o, v)
    return out


def option_keys(fid: str) -> List[str]:
    """Every settings key a filter accepts."""
    return ["strength", "bounce", "hold"] + [o["key"] for o in TUNING.get(fid, [])]


def graph_sig(fid: Optional[str], p: Optional[dict] = None) -> tuple:
    """The settings baked into the filter's graph (a change builds a new stage; the others are typed commands). () for none."""
    if fid is None:
        return ()
    p = p or params(fid)
    return tuple(p.get(o["key"], o["default"]) for o in TUNING.get(fid, []) if o["graph"])


def seconds(fid: str, p: Optional[dict] = None) -> float:
    """How long a pulse of this filter takes (its own setting; CURVE_S when it has none)."""
    return float(params(fid, p).get("seconds", CURVE_S))


def public(saved: Optional[Dict[str, dict]] = None) -> List[dict]:
    """The filters for the page: name, kind, each one's settings and the options to show (with their current values)."""
    saved = saved or {}
    out = []
    for l in FILTERS:
        p = params(l["id"], saved.get(l["id"]))
        out.append({"id": l["id"], "name": l["name"], "kind": l["kind"], "look": bool(l.get("look")), "strength_lo": l.get("lo", "Less"), "strength_hi": l.get("hi", "More"), **p,
                    "options": [{k: o[k] for k in ("key", "label", "min", "max", "step", "kind", "lo", "hi")} | {"value": p[o["key"]]} for o in TUNING.get(l["id"], [])]})
    return out


def _crossfade(i: str, o: str, name: str, fx: str) -> str:
    """The plain picture [i] against the same picture through `fx` (one chain), mixed by blend@<name>_x (blend's all_opacity is the weight of its FIRST input, the plain picture: 0.999 =
    plain, 0 = the effect)."""
    return _xfade(i, o, name, lambda src, dst: f"[{src}]{fx}[{dst}]")


def _xfade(i: str, o: str, name: str, build) -> str:
    """The same, for an effect that needs a graph of its own: `build(src_label, dst_label)` returns its segments."""
    return (f"[{i}]split[{name}_a][{name}_b];{build(name + '_b', name + '_e')};"
            f"[{name}_a][{name}_e]blend@{name}_x=all_mode=normal:all_opacity=0.999:enable=0[{o}]")


def _wash(i: str, o: str, p: dict) -> str:
    """Colour wash: two slow, different-coloured gradients turning in opposite directions (one mirrored), averaged and laid on the picture with hard light, so colours drift
    across the screen instead of the whole picture changing hue. The gradients are tiny and scaled to the picture's own size. Speed, softness and the four colours are settings.
    Hard light, in planar RGB (2026-12-21): the soft light on yuv it used was too faint to see on a dark stage."""
    a, b = 0.005 * p["speed"], 0.0035 * p["speed"]
    c = {k: "0x" + p[k][1:] for k in ("c1", "c2", "c3", "c4")}
    return (f"gradients=s=64x36:r=30:speed={a:.5f}:nb_colors=3:c0={c['c1']}:c1={c['c2']}:c2={c['c1']}:type=linear,hflip[wa];"
            f"gradients=s=64x36:r=30:speed={b:.5f}:nb_colors=3:c0={c['c3']}:c1={c['c4']}:c2={c['c3']}:type=linear,vflip[wb];"
            f"[wa][wb]blend=all_mode=average,gblur=sigma={p['blur']},format=gbrp[w];"
            f"[w][{i}]scale2ref=flags=bilinear[ws][wp];[wp]format=gbrp[wpg];[wpg][ws]blend@wash=all_mode=hardlight:all_opacity=0.6:enable=0[{o}]")


def _neon(i: str, o: str, p: dict) -> str:
    """Neon edges: the outlines of everything (found on a small copy, scaled back up) glow in the picture's own colours, made vivid, and are ADDED to the picture, which can be dimmed
    (its colours stay: nothing goes grey). The edge copy is small and scaled to the picture's own size (scale2ref), so any stream size works (a phone's 4K, a 720p guest). The dim, the
    glow's gain (strength) and the glow's weight (strength) are typed commands."""
    del p
    return (f"[{i}]split=3[neon_o][neon_c][neon_v];"
            f"[neon_c]scale=trunc(iw/8)*2:trunc(ih/8)*2,format=gray,edgedetect@neon=mode=wires:high=0.08:low=0.027:enable=0[neon_w];"
            f"[neon_w][neon_v]scale2ref=flags=bilinear[neon_ws][neon_vv];"
            f"[neon_ws]format=gbrp,colorchannelmixer@neon_g=rr=1:gg=1:bb=1:enable=0,gblur=sigma=1.2[neon_wg];"
            f"[neon_vv]eq=saturation=3:brightness=0.25:contrast=1.3,format=gbrp[neon_vc];[neon_vc][neon_wg]blend=all_mode=multiply[neon_glow];"
            f"[neon_o]eq@neon_d=brightness=0:enable=0,format=gbrp[neon_dim];"
            f"[neon_dim][neon_glow]blend@neon=all_mode=addition:all_opacity=0.9:enable=0[{o}]")


def _rgb_fx(src: str, dst: str, p: dict) -> str:
    """The red and blue pictures pushed apart in opposite directions, the push turning round all the time (so the sideways and the vertical push take turns at being the larger),
    the green one staying: the planes are split out, each one is laid over its own copy at an offset worked out per frame from the picture's time, and put back together. How far and
    how fast it turns are baked in (a change builds a new stage)."""
    amp, w = p["amount"], 6.28318 * p["spin"]
    return (f"[{src}]format=gbrp,extractplanes=r+g+b[rgb_r][rgb_g][rgb_b];[rgb_r]split[rgb_r1][rgb_r2];[rgb_b]split[rgb_b1][rgb_b2];"
            f"[rgb_r1][rgb_r2]overlay@rgb_r=x='{amp}*cos({w:.4f}*t)':y='{amp}*sin({w:.4f}*t)':eval=frame:shortest=1:enable=0[rgb_sr];"
            f"[rgb_b1][rgb_b2]overlay@rgb_b=x='-{amp}*cos({w:.4f}*t)':y='-{amp}*sin({w:.4f}*t)':eval=frame:shortest=1:enable=0[rgb_sb];"
            f"[rgb_g][rgb_sb][rgb_sr]mergeplanes=0x001020:gbrp[{dst}]")


def _melt_fx(src: str, dst: str, p: dict) -> str:
    """The picture in black and white with its colours melting out of it: a vivid, very blurred copy (made small, so it is cheap) whose hue turns round with time and which drips down
    the screen, laid over the black and white picture with `screen`. How fast it drips is baked in. The colours are scrolled as a picture stacked with its own mirror image: a plain scroll wraps
    the bottom round to the top, and that join was a hard line crossing the picture and climbing it (seen 2026-12-21); a mirrored join has no seam, so the colours just drift."""
    return (f"[{src}]split[melt_p][melt_q];[melt_p]hue=s=0,format=gbrp[melt_bw];"
            f"[melt_q]scale=trunc(iw/8)*2:trunc(ih/8)*2,eq=saturation=3:contrast=1.4:brightness=0.1,hue=h='70*t',gblur=sigma=6,split[melt_u][melt_v];[melt_v]vflip[melt_vf];"
            f"[melt_u][melt_vf]vstack,scroll=v={p['drip']},crop=iw:ih/2:0:0,format=gbrp[melt_cs];"
            f"[melt_cs][melt_bw]scale2ref=flags=bilinear[melt_c][melt_b2];[melt_b2][melt_c]blend=all_mode=screen:all_opacity=0.55[{dst}]")


LOOK_TAP = "lk_tap"                 # the label of the small picture the stage hands to the look's feeder (the stage maps it to its own output)


def _look(i: str, o: str, look_in: str) -> str:
    """Soft glow / Sparks (vsapp/looks.py). The program picture [i] is re-timed to start at 0 (the look's second input, the layer the feeder sends back, starts at 0 too: with a second
    picture in the stage the inputs keep their own clocks), then split three ways: a small copy for the feeder (`LOOK_TAP`: raw RGB, LOOK_W x LOOK_H, LOOK_FPS a second, one layer comes back for
    each), the picture to dim, and the picture the people are cut from. The layer is RGBA: its colour is light, ADDED to the dimmed picture (scaled up from 480x270 to the picture's size);
    its alpha is where the people are, and through it the undimmed picture is laid back on top so the people stay sharp and the world around them glows. Both the dimming
    (`eq@lk_dim`: a multiply on the brightness only, so the two typed commands never leave a frame with a colour cast, which three separate red, green and blue commands did) and the adding (`blend@lk_add`) are off until told, so an idle look passes the picture on. Colour maths in planar RGB (a non-normal blend on yuv floods magenta)."""
    return (f"[{i}]setpts=PTS-STARTPTS,split=3[lk_a][lk_b][lk_t];"
            f"[lk_t]fps={LOOK_FPS},scale={LOOK_W}:{LOOK_H}:flags=fast_bilinear,format=rgb24[{LOOK_TAP}];"
            f"[{look_in}]format=rgba,split[lk_l1][lk_l2];"
            "[lk_l1]format=gbrp[lk_g0];[lk_l2]alphaextract[lk_m0];"
            "[lk_a]eq@lk_dim=contrast=1:brightness=0:saturation=0.85,format=gbrp[lk_d];"
            "[lk_g0][lk_d]scale2ref=flags=bilinear[lk_g][lk_d2];"
            "[lk_d2][lk_g]blend@lk_add=all_mode=addition:enable=0[lk_lit];"
            "[lk_m0][lk_b]scale2ref=flags=bilinear[lk_m][lk_b2];"
            "[lk_b2]eq@lk_p=saturation=1.12:brightness=0.02,format=yuva420p[lk_pp0];[lk_pp0][lk_m]alphamerge[lk_pp];"
            f"[lk_lit]format=yuv420p[lk_v];[lk_v][lk_pp]overlay=format=yuv420[{o}]")


def filters_graph(src: str, out: str, size: Tuple[int, int] = SIZES["1080p"], only: Optional[str] = None, saved: Optional[dict] = None, look_in: Optional[str] = None) -> str:
    """The filter chain from the label `src` to the label `out`. `only` is the filter in use: its branch alone, switched off (the picture passes through untouched); None
    builds every filter (the tests). Nothing is computed for a filter that is not there. `saved` is the filter's settings (the graph-baked ones matter here). `look_in` is the label of
    the stage's extra input the looks (Soft glow, Sparks) take their light from; without it they are not built (they need it)."""
    del size                       # kept for callers: the graph adapts to the picture's own size
    parts = []
    nxt = [src]

    def link(fid, text_fn):
        if only is not None and only != fid:
            return
        o = f"lk{len(parts)}"
        parts.append(text_fn(nxt[0], o, params(fid, saved))); nxt[0] = o

    link("neon", _neon)
    link("cycle", _wash)
    link("warp", lambda i, o, p: f"[{i}]lenscorrection@warp=k1=0:k2=0:i=1:enable=0[{o}]")
    link("rgb", lambda i, o, p: _xfade(i, o, "rgb", lambda s_, d_: _rgb_fx(s_, d_, p)))
    link("melt", lambda i, o, p: _xfade(i, o, "melt", lambda s_, d_: _melt_fx(s_, d_, p)))
    if look_in is not None:
        for fid in LOOK_IDS:
            link(fid, lambda i, o, p: _look(i, o, look_in))
    parts.append(f"[{nxt[0]}]null[{out}]")
    return ";".join(parts)


def _line(target: str, cmd: str, arg: str) -> bytes:
    """What ffmpeg's interactive prompt takes: the key `c`, then `<target> <time> <command> <argument>` ("-1" = now)."""
    return f"c{target} -1 {cmd} {arg}\n".encode()


WARP_MAX = 0.5                       # the lens's strongest bend (k1) at full Strength (it was about 1.0 before 2026-12-22)
_GRID = [(i / 23.0, j / 13.0) for i in range(24) for j in range(14)]      # a coarse grid of the picture (pure Python: this runs ten times a second, 2000 sums each)


def warp_black(k1: float, k2: float, cx: float, cy: float) -> bool:
    """Would ffmpeg's lenscorrection leave black at the edge of a 16:9 picture with these settings? (Its rule, measured against the real filter: each pixel takes its colour from the point
    centre + (pixel - centre) * (1 + k1 r^2 + k2 r^4), r = distance from the centre / half the diagonal; a point outside the picture is black.)"""
    w, h, dd = 16.0, 9.0, 337.0 / 4.0        # (w*w + h*h) / 4: r squared is the distance squared over this
    for gx, gy in _GRID:
        dx, dy = (gx - cx) * w, (gy - cy) * h
        r2 = (dx * dx + dy * dy) / dd
        m = 1.0 + k1 * r2 + k2 * r2 * r2
        sx, sy = cx * w + dx * m, cy * h + dy * m
        if sx < 0 or sx > w or sy < 0 or sy > h:
            return True
    return False


def warp_state(p: dict, clock: float, elapsed: Optional[float] = None) -> Tuple[float, float, float, float]:
    """The lens at the wall-clock time `clock`: (k1, k2, cx, cy). Not a round bulge in the middle any more (2026-12-22): the lens's centre wanders about the picture and both of its bend
    factors wobble and change sign, so the picture sways and ripples a different way each moment; whatever it works out to is shrunk until no black comes in at the edges (warp_black), so
    the picture always fills the screen. Its size is the strength (at most WARP_MAX). Pulsed, it also rises and falls once over the pulse length (`elapsed` seconds in); held (`elapsed`
    None) it just keeps moving."""
    p = params("warp", p)
    sp = p["speed"]
    env = 1.0 if elapsed is None or p["hold"] else bump(elapsed, p["seconds"])
    amp = WARP_MAX * p["strength"] * env
    k1 = -amp * (0.35 + 0.65 * (0.5 + 0.5 * math.sin(1.3 * sp * clock)))
    k2 = amp * 0.9 * math.sin(1.9 * sp * clock + 1.0) * (0.6 + 0.4 * math.sin(0.7 * sp * clock))
    wander = min(1.0, 3.0 * env)
    cx = 0.5 + 0.2 * wander * math.sin(0.9 * sp * clock + 0.5) * math.cos(0.37 * sp * clock)
    cy = 0.5 + 0.2 * wander * math.sin(1.3 * sp * clock + 2.0)
    # Black only comes in where a pixel would take its colour from OUTSIDE the picture, i.e. where the factor m = 1 + k1 r^2 + k2 r^4 is above 1. k1 is never positive, so keeping
    # k1 + k2 r^2 at or below 0 out to the farthest corner (r2max) keeps m at or below 1 everywhere: the picture always fills the screen. And m must not fall near 0 (the picture would fold).
    r2max = (max(cx, 1 - cx) ** 2 * 256.0 + max(cy, 1 - cy) ** 2 * 81.0) / 84.25
    k2 = min(k2, 0.95 * -k1 / r2max)
    f = 1.0
    low = min(1.0 + f * (k1 * r2 + k2 * r2 * r2) for r2 in (r2max * i / 12.0 for i in range(13)))
    if low < 0.3:
        f = (1.0 - 0.3) / (1.0 - low)
    k1, k2 = k1 * f, k2 * f
    if warp_black(k1, k2, cx, cy):          # (belt and braces: cannot happen by the reasoning above)
        k1 = k2 = 0.0
    return round(k1, 4), round(k2, 4), round(cx, 4), round(cy, 4)


def warp_k(p: dict, clock: float, elapsed: Optional[float] = None) -> Tuple[float, float]:
    """The lens's two bend factors (k1, k2) at `clock` (see warp_state)."""
    return warp_state(p, clock, elapsed)[:2]


def anim_commands(fid: str, p: Optional[dict], clock: float, elapsed: Optional[float] = None) -> List[bytes]:
    """What moves by itself while a filter is on, typed in about ten times a second (only Warp: the lens). Nothing for the others."""
    if fid != "warp":
        return []
    k1, k2, cx, cy = warp_state(p, clock, elapsed)
    return [_line("lenscorrection@warp", c, "%.4f" % v) for c, v in (("k1", k1), ("k2", k2), ("cx", cx), ("cy", cy))]


def _opacity(strength: float, level: float) -> str:
    """The weight of the PLAIN picture (first input of the blend) when the effect is `strength * level` strong (level 0..1)."""
    return "%.3f" % min(MAX_OPACITY, max(0.0, 1.0 - strength * level))


def _weight(strength: float) -> str:
    """all_opacity of a blend in a mode other than `normal` (lighten, softlight): there it is the weight of the EFFECT (0 = the picture untouched; measured 2026-12-07, the
    reverse of the crossfade's `normal` blend, where it is the weight of the plain picture)."""
    return "%.3f" % min(MAX_OPACITY, max(0.0, strength))


def param_commands(fid: str, p: dict, pic_t0: float = 0.0) -> List[bytes]:
    """The commands that put a filter's settings into the running ffmpeg (while it is on: a slider moved, or just switched on). `pic_t0` is kept for callers (nothing needs it now)."""
    del pic_t0
    l = BY_ID[fid]
    p = params(fid, p)                     # a partial dict gets its defaults
    if fid == "neon":
        s = p["strength"]
        return [_line("blend@neon", "all_opacity", _weight(0.3 + 0.7 * s)), _line("colorchannelmixer@neon_g", "rr", "%.3f" % (0.7 + 1.3 * s)),
                _line("colorchannelmixer@neon_g", "gg", "%.3f" % (0.7 + 1.3 * s)), _line("colorchannelmixer@neon_g", "bb", "%.3f" % (0.7 + 1.3 * s)),
                _line("eq@neon_d", "brightness", "%.3f" % (0.0 - p["dim"]))]
    if fid == "cycle":
        return [_line("blend@wash", "all_opacity", _weight(p["strength"]))]
    if fid in LOOK_IDS:
        from .looks import dim
        d = dim(p["strength"], fid)
        return [_line("eq@lk_dim", "contrast", "%.3f" % d), _line("eq@lk_dim", "brightness", "%.3f" % (-0.5 * (1.0 - d)))]       # y * d, written as eq's (y - 0.5) * c + 0.5 + b
    if l["show"] and p["hold"]:
        return [_line(l["show"], "all_opacity", _opacity(p["strength"], 1.0))]
    return []


def swell_commands(fid: str, p: dict, level: float) -> List[bytes]:
    """A swelling steady effect (Cartoon, Wash) at `level` (SWELL_FLOOR..1) of its strength: its settings again with the strength scaled."""
    p = params(fid, p)
    return param_commands(fid, {**p, "strength": p["strength"] * level})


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
    if fid in LOOK_IDS:                                        # the picture is not dimmed any more
        out += [_line("eq@lk_dim", "contrast", "1"), _line("eq@lk_dim", "brightness", "0")]
    return out


def step_command(fid: str, elapsed: float, p: Optional[dict] = None) -> Optional[bytes]:
    """The opacity of a pulsing, crossfading filter `elapsed` seconds in; None for the others (warp's formula runs by itself; held and steady filters are not stepped). It is the
    weight of the PLAIN picture (first input of the blend): 1 - strength * the curve, so the effect is at full strength in the middle of the curve (checked with ffmpeg:
    all_opacity 0.2 on white over black = 20% white)."""
    l = BY_ID[fid]
    p = params(fid, p)
    if l["kind"] != "curve" or fid == "warp" or p["hold"]:
        return None
    return _line(l["show"], "all_opacity", _opacity(p["strength"], bump(elapsed, seconds(fid, p))))


def step_commands(fid: str, elapsed: float, p: Optional[dict], clock: float) -> List[bytes]:
    """Everything the stage types in each step (about ten times a second) while a curve filter is on: a pulse's crossfade opacity (not when held) and whatever moves by itself."""
    p = params(fid, p)
    out = []
    c = step_command(fid, elapsed, p)
    if c is not None:
        out.append(c)
    return out + anim_commands(fid, p, clock, None if p["hold"] else elapsed)
