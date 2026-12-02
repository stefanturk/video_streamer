"""2026-12-01: Splitter is pure Python and every byte of every camera goes through it (about one core on the Pi during a show). The fast
version must give exactly the frames the plain one gave: same packets, keyframes, times and PSI, for any chunking and with junk in the stream."""
import random
import shutil
import subprocess
import unittest

from vsswitch import ts
from vsswitch.core import Frame, Splitter

FFMPEG = shutil.which("ffmpeg")


class PlainSplitter(Splitter):
    """The packet-at-a-time version as it was before 2026-12-01 (the reference)."""

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(b"\x47")
            if i < 0:
                self.buf.clear(); break
            if i:
                del self.buf[:i]
            if len(self.buf) < ts.PKT:
                break
            if len(self.buf) >= 2 * ts.PKT and self.buf[ts.PKT] != 0x47:
                del self.buf[:1]; continue
            p = bytes(self.buf[:ts.PKT]); del self.buf[:ts.PKT]
            f = self._packet(p)
            if f:
                out.append(f)
        return out


def run(cls, data, chunks):
    sp = cls(); out = []; i = 0
    for n in chunks:
        out += sp.feed(data[i:i + n]); i += n
    out += sp.feed(data[i:]) + sp.flush()
    return [(f.packets, f.key, f.pts, f.psi) for f in out]


@unittest.skipUnless(FFMPEG, "ffmpeg needed")
class SplitterEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=30", "-t", "4", "-c:v", "libx264",
                                   "-preset", "ultrafast", "-g", "30", "-bf", "0", "-f", "mpegts", "-"], capture_output=True, check=True).stdout

    def chunks(self, seed, n):
        r = random.Random(seed)
        return [r.choice([1, 7, 187, 188, 189, 1000, 188 * 64, 4096]) for _ in range(n)]

    def test_any_chunking_gives_the_same_frames(self):
        want = run(PlainSplitter, self.data, [188 * 64] * 400)
        self.assertGreater(len(want), 100)
        for seed in range(6):
            c = self.chunks(seed, 400)
            self.assertEqual(want, run(Splitter, self.data, c), seed)

    def test_junk_and_a_lost_packet_resync_the_same_way(self):
        d = bytearray(self.data)
        for pos in (188 * 300 + 5, 188 * 700, 188 * 900 + 100):
            d[pos:pos] = b"\x00\x13\x47\x01" * 3                      # bytes that are not packets, one containing a stray sync byte
        del d[188 * 500:188 * 500 + 188]                               # a whole packet lost
        d = bytes(d)
        for seed in range(6):
            c = self.chunks(seed, 600)
            self.assertEqual(run(PlainSplitter, d, c), run(Splitter, d, c), seed)

    def test_it_is_clearly_faster(self):
        import time
        big = self.data * 20
        t = time.perf_counter(); run(PlainSplitter, big, [188 * 64] * 20000); plain = time.perf_counter() - t
        t = time.perf_counter(); run(Splitter, big, [188 * 64] * 20000); fast = time.perf_counter() - t
        self.assertLess(fast, plain * 0.7, (plain, fast))


if __name__ == "__main__":
    unittest.main()
