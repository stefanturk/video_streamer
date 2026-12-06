"""The names a set and its files get on the 2TB (the owner, 2026-11-25). Pure functions; the Pi decides every name, the Mac only carries them out.

    <Band> Shows/<YYYY-MM-DD> <Where>/                    (no Where: the band's name; neither: "Unnamed set")
      <set> Video/   USB camera.mp4  Front.mp4  Front 2.mp4
      <set> Audio/   11 KICK.wav ... 32 ....wav
      <set> Full Show Audio Stream.wav                    (the stream pair: USB 7+8 on the mixer, 1+2 on a 2-channel input)

Why these names (checked 2026-11-25): movie_maker takes the band from "<Band> Shows" and the venue from the rest of the folder name;
the Ableton loader drops a leading channel number and matches "kick". Times are always the Pacific wall clock, whatever the device says."""
import re
from datetime import datetime, timedelta
from typing import Dict, Iterable, Optional, Set, Tuple
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Los_Angeles")
NIGHT_STARTS_H = 6           # a set starting before 06:00 belongs to the night before
MAX_LEN = 80
UNNAMED_SET = "Unnamed set"
UNNAMED_FOLDER = "Unnamed sets"      # not "... Shows": movie_maker must not take "Unnamed" for a band
FIRST_INPUT_USB = 11                 # USB 11-32 are the desk's inputs 1-22 (docs/multitrack.md)
LAST_INPUT_USB = 32
MIX_USB = (7, 8)                     # the show mix (also streamed with the video): one stereo Full Show file
FULL_SHOW = "Full Show Audio Stream.wav"   # "<set> Full Show Audio Stream.wav": what was streamed (2026-12-03: was "Full Show (mixer).wav")

_UNSAFE = re.compile(r"[/:\\\x00-\x1f]+")
_SPACES = re.compile(r"\s+")


def pacific(t: float) -> datetime:
    return datetime.fromtimestamp(t, TZ)


def night_date(t: float) -> str:
    return (pacific(t) - timedelta(hours=NIGHT_STARTS_H)).strftime("%Y-%m-%d")


def stamp(t: float) -> str:
    """'20261124-214024': a set's internal id (its folder on PI RECORD), on the Pacific clock."""
    return pacific(t).strftime("%Y%m%d-%H%M%S")


def parse_stamp(digits: str) -> Optional[float]:
    """'20261124214024' (the id or a phone's VS_ name without separators) on the Pacific clock -> epoch seconds, or None."""
    try:
        return datetime.strptime(digits, "%Y%m%d%H%M%S").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return None


def title(t: float) -> str:
    """'Tue 24 Nov, 21:40'."""
    return pacific(t).strftime("%a %d %b, %H:%M")


def clock(t: float) -> str:
    """'21.40': a time that can sit in a file name."""
    return pacific(t).strftime("%H.%M")


def safe(name: Optional[str]) -> str:
    """A name Finder (and exFAT) takes: no / : \\ or control characters, no leading dots, one space between words, at most 80 long."""
    s = _SPACES.sub(" ", str(name or ""))             # tabs and newlines are spaces first
    s = _SPACES.sub(" ", _UNSAFE.sub("-", s)).strip().lstrip(".").strip()
    return s[:MAX_LEN].rstrip()


def set_folder(t: float, band: Optional[str], where: Optional[str], taken: Iterable[str] = ()) -> str:
    """'2026-11-24 Boom Boom Room', or '... Boom Boom Room 2' when that name is taken in the band's folder."""
    base = f"{night_date(t)} {safe(where) or safe(band) or UNNAMED_SET}"
    taken = set(taken)
    if base not in taken:
        return base
    n = 2
    while f"{base} {n}" in taken:
        n += 1
    return f"{base} {n}"


def shows_folder(band: Optional[str], override: Optional[str] = None) -> str:
    """The band's folder at the 2TB's root: '<Band> Shows', or the name the band's band.json gives ('The Band Shows')."""
    if safe(override):
        return safe(override)
    return f"{safe(band)} Shows" if safe(band) else UNNAMED_FOLDER


def video_names(items: Iterable[Tuple[str, str, float, str]]) -> Dict[str, str]:
    """(key, camera name, start time, extension) -> {key: 'Front.mp4'}. One camera's clips in time order: 'Front', 'Front 2', ...
    Names are compared ignoring case (macOS does), so two cameras both called Phone still never land on one file."""
    used: Set[str] = set()
    out: Dict[str, str] = {}
    for key, cam, _t, ext in sorted(items, key=lambda x: (x[2], x[0])):
        base = safe(cam) or "Camera"
        ext = (ext or ".mp4").lower()
        name, n = base, 2
        while (name + ext).lower() in used:
            name = f"{base} {n}"; n += 1
        used.add((name + ext).lower())
        out[key] = name + ext
    return out


def input_of(usb: int) -> Optional[int]:
    """USB channel -> the mixer input it carries (USB 11 = input 1), or None for the mix and the rest."""
    return usb - FIRST_INPUT_USB + 1 if FIRST_INPUT_USB <= usb <= LAST_INPUT_USB else None


def channel_name(usb: int, desk_name: Optional[str], part: int = 1) -> str:
    """'11 KICK.wav': the USB number first (the Ableton loader drops it, and it keeps two 'Vox' apart), then the desk's name. A
    channel the mixer left unnamed gets the desk's own default ('CH 4'). A WAV that rotated past 3.9 GB is '11 KICK 2.wav'."""
    name = safe(desk_name)
    if not name:
        i = input_of(usb)
        name = f"CH {i}" if i else f"USB {usb}"
    return f"{usb:02d} {name}{'' if part == 1 else ' ' + str(part)}.wav"
