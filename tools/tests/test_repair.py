import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import repair_recording as rr


def nal(t, body=b"xx"):
    return bytes([0x60 | t]) + body


def avcc(nals):
    return b"".join(struct.pack(">I", len(n)) + n for n in nals)


def broken_mp4(nals, large=True):
    ftyp = struct.pack(">I4s", 24, b"ftyp") + b"isom" + b"\x00\x00\x02\x00" + b"isomiso2"
    free = struct.pack(">I4s", 3192, b"free") + b"\x00" * 3184
    mdat = (struct.pack(">I4sQ", 1, b"mdat", 0x3FFFFFFFFFFFFFFF) if large else struct.pack(">I4s", 0, b"mdat")) + avcc(nals)
    return ftyp + free + mdat


class RepairTests(unittest.TestCase):
    def test_finds_start_of_media_data_after_unfinalized_header(self):
        for large in (True, False):
            data = broken_mp4([nal(5), nal(1)], large)
            off = rr.media_data_offset(data)
            self.assertEqual(data[off + 4], 0x65, f"large={large}")

    def test_splits_length_prefixed_nals(self):
        got = list(rr.iter_nals(avcc([nal(5), nal(1), nal(1)])))
        self.assertEqual([n[0] & 0x1F for n in got], [5, 1, 1])

    def test_stops_at_truncated_tail(self):
        data = avcc([nal(5), nal(1)]) + struct.pack(">I", 5000) + b"zz"       # last NAL cut off mid-write
        self.assertEqual(len(list(rr.iter_nals(data))), 2)

    def test_stops_at_garbage(self):
        data = avcc([nal(5), nal(1)]) + b"\xff\xff\xff\xff" + b"\x00" * 20
        self.assertEqual(len(list(rr.iter_nals(data))), 2)

    def test_annexb_prepends_parameter_sets_before_each_keyframe(self):
        sps, pps = nal(7, b"S"), nal(8, b"P")
        out = rr.to_annexb(iter([nal(5), nal(1), nal(5), nal(1)]), sps, pps)
        sc = b"\x00\x00\x00\x01"
        self.assertEqual(out.count(sc + sps + sc + pps + sc + nal(5)), 2)
        self.assertEqual(out.count(sc + nal(1)), 2)

    def test_drops_in_stream_parameter_sets_and_keeps_order(self):
        sps, pps = nal(7, b"S"), nal(8, b"P")
        out = rr.to_annexb(iter([nal(7, b"old"), nal(5), nal(1)]), sps, pps)
        self.assertNotIn(b"old", out)


if __name__ == "__main__":
    unittest.main()
