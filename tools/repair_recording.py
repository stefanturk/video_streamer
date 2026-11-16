#!/usr/bin/env python3
"""Rebuild a playable MP4 from a recording the phone never finished (battery died, app killed).

An unfinished file has all the video but no index at the end, so players reject it. This reads the length-prefixed H.264
data, adds the SPS/PPS from any GOOD recording made by the same phone/settings, and re-wraps it with ffmpeg (no re-encode).

  tools/repair_recording.py crashed.mp4 --ref good.mp4 [-o repaired.mp4]

Timing is rebuilt at a constant --fps (default 30); there is no audio. Standard library + ffmpeg only."""
import argparse
import mmap
import os
import struct
import subprocess
import sys
import tempfile

SC = b"\x00\x00\x00\x01"


def media_data_offset(data) -> int:
    """Offset of the first byte after the 'mdat' box header (works for the unfinalized 8- and 16-byte headers)."""
    pos = 0
    while pos + 8 <= len(data):
        size, typ = struct.unpack(">I4s", data[pos:pos + 8])
        hdr = 8
        if size == 1:
            hdr = 16; size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
        if typ == b"mdat":
            return pos + hdr
        if size < hdr:
            break
        pos += size
    raise ValueError("no mdat box found")


def iter_nals(data):
    """Yield NAL units from 4-byte-length-prefixed data; stop at a truncated or garbage tail."""
    pos, end = 0, len(data)
    while pos + 4 <= end:
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        if n == 0 or n > 50_000_000 or pos + 4 + n > end:
            return
        nal = bytes(data[pos + 4:pos + 4 + n])
        if nal[0] & 0x80 or not 1 <= (nal[0] & 0x1F) <= 12:
            return
        yield nal
        pos += 4 + n


def write_annexb(nals, sps: bytes, pps: bytes, write) -> int:
    """Write NALs as Annex B, parameter sets before every keyframe; returns the frame count."""
    frames = 0
    for nal in nals:
        t = nal[0] & 0x1F
        if t in (7, 8):
            continue
        if t == 5:
            write(SC + sps + SC + pps)
        write(SC + nal)
        if t in (1, 5):
            frames += 1
    return frames


def to_annexb(nals, sps: bytes, pps: bytes) -> bytes:
    out = bytearray()
    write_annexb(nals, sps, pps, out.extend)
    return bytes(out)


def split_annexb(data: bytes):
    parts = data.split(b"\x00\x00\x01")
    return [p.rstrip(b"\x00") for p in parts[1:] if p]


def param_sets_from(ref: str):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", ref, "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "h264_mp4toannexb",
                          "-frames:v", "1", "-f", "h264", "-"], capture_output=True, check=True).stdout
    sps = pps = None
    for nal in split_annexb(raw):
        t = nal[0] & 0x1F
        if t == 7 and sps is None: sps = nal
        if t == 8 and pps is None: pps = nal
    if not sps or not pps:
        raise ValueError(f"no SPS/PPS found in {ref}")
    return sps, pps


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("crashed"); ap.add_argument("--ref", required=True, help="a good recording from the same phone")
    ap.add_argument("-o", "--out"); ap.add_argument("--fps", type=float, default=30)
    a = ap.parse_args(argv)
    out = a.out or os.path.splitext(a.crashed)[0] + "_repaired.mp4"
    sps, pps = param_sets_from(a.ref)
    with open(a.crashed, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm, \
            tempfile.NamedTemporaryFile(suffix=".h264", delete=False) as tmp:
        off = media_data_offset(mm)
        frames = write_annexb(iter_nals(memoryview(mm)[off:]), sps, pps, tmp.write)
        tmpname = tmp.name
    if frames == 0:
        print("no video frames found"); return 1
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-r", str(a.fps), "-f", "h264", "-i", tmpname, "-c", "copy",
                    "-movflags", "+faststart", out], check=True)
    os.unlink(tmpname)
    print(f"repaired {frames} frames (~{frames / a.fps:.1f} s) -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
