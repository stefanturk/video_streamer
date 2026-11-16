import unittest
from vsswitch import ts


def video_packet(pusi, pts=None, pcr=None, rai=False, cc=0, payload=b""):
    """Build one 188-byte TS packet on the video PID, the way the phone's muxer does."""
    pes = b""
    if pusi:
        pes = bytes([0, 0, 1, 0xE0, 0, 0, 0x80, 0x80, 5]) + ts.encode_pts(0x2, pts or 0)
    body = pes + payload
    af = b""
    if pcr is not None or rai:
        flags = (0x40 if rai else 0) | (0x10 if pcr is not None else 0)
        af = bytes([flags]) + (ts.encode_pcr(pcr, 0) if pcr is not None else b"")
    stuff_len = 184 - (len(af) + 1 if af else 0) - len(body)
    if stuff_len > 0:
        af = (af or bytes([0])) + b"\xff" * (stuff_len - (0 if af else 1) if not af else stuff_len)
    p = bytearray(188)
    p[0] = 0x47
    p[1] = (0x40 if pusi else 0) | (ts.PID_VIDEO >> 8)
    p[2] = ts.PID_VIDEO & 0xFF
    p[3] = (0x30 if af else 0x10) | (cc & 15)
    pos = 4
    if af:
        p[pos] = len(af); pos += 1
        p[pos:pos + len(af)] = af; pos += len(af)
    p[pos:pos + len(body)] = body
    return bytes(p)


class TsHelpers(unittest.TestCase):
    def test_pts_roundtrip(self):
        for v in (0, 1, 90_000, 2**33 - 1, 123456789):
            self.assertEqual(ts.decode_pts(ts.encode_pts(0x2, v)), v)

    def test_pcr_roundtrip(self):
        for v in (0, 90_000, 2**33 - 1):
            self.assertEqual(ts.decode_pcr(ts.encode_pcr(v, 0)), (v, 0))

    def test_shift_wraps_at_33_bits(self):
        self.assertEqual(ts.shift33(2**33 - 10, 20), 10)
        self.assertEqual(ts.shift33(5, -10), 2**33 - 5)

    def test_parse_video_packet_fields(self):
        p = video_packet(True, pts=9000, pcr=7000, rai=True, payload=b"\x00\x00\x00\x01\x09\xf0")
        info = ts.parse(p)
        self.assertEqual(info.pid, ts.PID_VIDEO)
        self.assertTrue(info.pusi); self.assertTrue(info.rai)
        self.assertEqual(info.pts, 9000); self.assertEqual(info.pcr, 7000)

    def test_rewrite_shifts_pts_and_pcr_and_sets_cc(self):
        p = video_packet(True, pts=9000, pcr=7000, rai=True, cc=3, payload=b"abc")
        q = ts.rewrite(p, delta=1000, cc=9)
        info = ts.parse(q)
        self.assertEqual(info.pts, 10000); self.assertEqual(info.pcr, 8000); self.assertEqual(info.cc, 9)
        self.assertEqual(len(q), 188)

    def test_cc_not_advanced_by_adaptation_only_packet(self):
        p = bytearray(188); p[0] = 0x47; p[1] = 1; p[2] = 0; p[3] = 0x20  # adaptation only, no payload
        p[4] = 183
        self.assertFalse(ts.has_payload(bytes(p)))

    def test_keyframe_detected_by_rai_or_idr_nal(self):
        pk = video_packet(True, pts=1, rai=True, payload=b"\x00\x00\x00\x01\x41zz")
        self.assertTrue(ts.is_keyframe_start(ts.parse(pk), pk))
        pk = video_packet(True, pts=1, rai=False, payload=b"\x00\x00\x00\x01\x09\xf0\x00\x00\x00\x01\x65zz")
        self.assertTrue(ts.is_keyframe_start(ts.parse(pk), pk))
        pk = video_packet(True, pts=1, rai=False, payload=b"\x00\x00\x00\x01\x41zz")
        self.assertFalse(ts.is_keyframe_start(ts.parse(pk), pk))


if __name__ == "__main__":
    unittest.main()
