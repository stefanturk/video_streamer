"""MPEG-TS packet helpers: parse, timestamp rewrite, keyframe detection. Stdlib only (runs on the Pi)."""
from dataclasses import dataclass
from typing import Optional

PID_PAT = 0
PID_PMT = 0x1000
PID_VIDEO = 0x100
MASK33 = (1 << 33) - 1
PKT = 188


def decode_pts(b: bytes) -> int:
    return (((b[0] >> 1) & 7) << 30) | (b[1] << 22) | ((b[2] >> 1) << 15) | (b[3] << 7) | (b[4] >> 1)


def encode_pts(nibble: int, v: int) -> bytes:
    v &= MASK33
    return bytes([
        (nibble << 4) | (((v >> 30) & 7) << 1) | 1,
        (v >> 22) & 0xFF,
        (((v >> 15) & 0x7F) << 1) | 1,
        (v >> 7) & 0xFF,
        ((v & 0x7F) << 1) | 1,
    ])


def encode_pcr(base: int, ext: int) -> bytes:
    base &= MASK33
    return bytes([(base >> 25) & 0xFF, (base >> 17) & 0xFF, (base >> 9) & 0xFF, (base >> 1) & 0xFF,
                  ((base & 1) << 7) | 0x7E | ((ext >> 8) & 1), ext & 0xFF])


def decode_pcr(b: bytes):
    base = (b[0] << 25) | (b[1] << 17) | (b[2] << 9) | (b[3] << 1) | (b[4] >> 7)
    ext = ((b[4] & 1) << 8) | b[5]
    return base, ext


def shift33(v: int, delta: int) -> int:
    return (v + delta) & MASK33


@dataclass
class Info:
    pid: int
    pusi: bool
    cc: int
    afc: int            # adaptation_field_control
    rai: bool
    pcr: Optional[int]  # 90 kHz base
    pts: Optional[int]
    dts: Optional[int]
    payload_off: int


def has_payload(p: bytes) -> bool:
    return bool((p[3] >> 4) & 1)


def _payload_off(p: bytes) -> int:
    afc = (p[3] >> 4) & 3
    if afc in (2, 3):
        return 5 + p[4]
    return 4


def parse(p: bytes) -> Info:
    pid = ((p[1] & 0x1F) << 8) | p[2]
    afc = (p[3] >> 4) & 3
    rai = False; pcr = None
    if afc in (2, 3) and p[4] > 0:
        flags = p[5]
        rai = bool(flags & 0x40)
        if flags & 0x10 and p[4] >= 7:
            pcr = decode_pcr(p[6:12])[0]
    off = _payload_off(p)
    pts = dts = None
    pusi = bool(p[1] & 0x40)
    if pusi and (afc & 1) and off + 14 <= PKT and p[off:off + 3] == b"\x00\x00\x01" and 0xE0 <= p[off + 3] <= 0xEF:
        pf = p[off + 7] >> 6
        if pf & 2:
            pts = decode_pts(p[off + 9:off + 14])
        if pf == 3 and off + 19 <= PKT:
            dts = decode_pts(p[off + 14:off + 19])
    return Info(pid, pusi, p[3] & 15, afc, rai, pcr, pts, dts, off)


def rewrite(p: bytes, delta: int, cc: int) -> bytes:
    """Return a copy with PTS/DTS/PCR shifted by delta (90 kHz ticks) and the continuity counter set."""
    b = bytearray(p)
    info = parse(p)
    if info.pcr is not None:
        _, ext = decode_pcr(p[6:12])
        b[6:12] = encode_pcr(shift33(info.pcr, delta), ext)
    if info.pts is not None:
        o = info.payload_off
        has_dts = info.dts is not None
        b[o + 9:o + 14] = encode_pts(0x3 if has_dts else 0x2, shift33(info.pts, delta))
        if has_dts:
            b[o + 14:o + 19] = encode_pts(0x1, shift33(info.dts, delta))
    b[3] = (b[3] & 0xF0) | (cc & 15)
    return bytes(b)


def is_keyframe_start(info: Info, p: Optional[bytes] = None) -> bool:
    """Random-access flag, or an IDR NAL (type 5) near the start of the first packet's payload."""
    if info.rai:
        return True
    if p is None:
        return False
    body = p[info.payload_off + 9 + p[info.payload_off + 8]:] if info.pts is not None else b""
    i = body.find(b"\x00\x00\x01")
    while 0 <= i < len(body) - 3:
        if body[i + 3] & 0x1F == 5:
            return True
        i = body.find(b"\x00\x00\x01", i + 3)
    return False
