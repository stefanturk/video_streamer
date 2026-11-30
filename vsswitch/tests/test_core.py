import os
import random
import shutil
import subprocess
import tempfile
import unittest

from vsswitch import ts
from vsswitch.core import Splitter, Switcher

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def make_source(path, color, seconds=12, gop=30):
    subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=30", "-t", str(seconds),
                    "-c:v", "libx264", "-preset", "ultrafast", "-profile:v", "baseline", "-g", str(gop), "-bf", "0",
                    "-pix_fmt", "yuv420p", "-f", "mpegts", path], check=True)


def frames_of(data, chunk=1000):
    sp = Splitter(); out = []
    for i in range(0, len(data), chunk):
        out += sp.feed(data[i:i + chunk])
    out += sp.flush()
    return out


@unittest.skipUnless(FFMPEG and FFPROBE, "ffmpeg needed")
class CoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.data = {}
        for c in ("red", "blue", "green"):
            p = os.path.join(cls.dir, c + ".ts"); make_source(p, c)
            with open(p, "rb") as fh: cls.data[c] = fh.read()
        cls.frames = {c: frames_of(d) for c, d in cls.data.items()}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    # --- splitter ---------------------------------------------------------------------------
    def test_splitter_finds_every_frame_and_keyframe(self):
        fr = self.frames["red"]
        self.assertEqual(len(fr), 360)
        self.assertEqual(sum(f.key for f in fr), 12)
        self.assertTrue(all(ts.parse(f.packets[0]).pusi for f in fr))
        self.assertTrue(all(f.pts is not None for f in fr))

    def test_splitter_resyncs_after_garbage_and_odd_chunks(self):
        fr = frames_of(b"\x01\x02\x03garbage" + self.data["red"], chunk=777)
        self.assertEqual(len(fr), 360)

    # --- switching --------------------------------------------------------------------------
    def run_switcher(self, plan, hold=2.0, seed=1, dead_after=2.0, order=("red", "blue", "green")):
        """plan: dict name -> list of frames; frames are fed round-robin at 30 fps on a fake clock."""
        clock = [0.0]
        sw = Switcher(hold=hold, now=lambda: clock[0], rng=random.Random(seed), dead_after=dead_after)
        out = []; n = max(len(v) for v in plan.values())
        for i in range(n):
            for name in order:
                if name in plan and i < len(plan[name]) and plan[name][i] is not None:
                    out += sw.on_frame(name, plan[name][i])
            clock[0] += 1 / 30
        return sw, out

    def analyze(self, packets):
        path = os.path.join(self.dir, "out.ts")
        with open(path, "wb") as fh: fh.write(b"".join(packets))
        err = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-f", "null", "-"], capture_output=True, text=True).stderr
        rows = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time,flags",
                               "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip().splitlines()
        pts = [float(r.split(",")[0]) for r in rows]
        keys = [r.split(",")[1].startswith("K") for r in rows]
        return err, pts, keys, path

    def colors_over_time(self, path):
        raw = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-vf", "scale=2:2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             capture_output=True).stdout
        fsz = 2 * 2 * 3; seq = []
        for i in range(0, len(raw) - fsz + 1, fsz):
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            seq.append("red" if r > 150 and g < 100 else "blue" if b > 150 and r < 100 else "green" if g > 100 and r < 100 and b < 100 else "?")
        return seq

    def test_cuts_between_sources_decode_clean_and_timestamps_continuous(self):
        sw, out = self.run_switcher({"red": self.frames["red"], "blue": self.frames["blue"]})
        err, pts, keys, path = self.analyze(out)
        self.assertEqual(err.strip(), "")
        diffs = [round(b - a, 4) for a, b in zip(pts, pts[1:])]
        self.assertTrue(all(0.02 < d < 0.05 for d in diffs), f"timestamps jump: {sorted(set(diffs))}")
        seq = self.colors_over_time(path)
        runs = [seq[0]] + [b for a, b in zip(seq, seq[1:]) if a != b]
        self.assertIn("red", runs); self.assertIn("blue", runs)
        self.assertGreaterEqual(len(runs), 3)           # at least two cuts in ~12 s with hold=2
        self.assertNotIn("?", seq)

    def test_every_cut_lands_on_a_keyframe(self):
        # hold 1.7 s is deliberately not a multiple of the 1 s keyframe spacing
        sw, out = self.run_switcher({"red": self.frames["red"], "blue": self.frames["blue"]}, hold=1.7)
        _, pts, keys, path = self.analyze(out)
        seq = self.colors_over_time(path)
        # video packets are in decode order == display order here (no B-frames): index i is frame i
        for i in range(1, len(seq)):
            if seq[i] != seq[i - 1]:
                self.assertTrue(keys[i], f"cut at frame {i} is not a keyframe")

    def test_source_change_only_ever_emits_a_keyframe_first(self):
        clock = [0.0]
        sw = Switcher(hold=1.7, now=lambda: clock[0], rng=random.Random(5))
        prev = None; changes = 0
        for i in range(360):
            for name in ("red", "blue"):
                f = self.frames[name][i]
                before = sw.current
                out = sw.on_frame(name, f)
                if out and sw.current != prev:
                    self.assertTrue(f.key, f"switched to {sw.current} on a non-key frame {i}")
                    prev = sw.current; changes += 1
            clock[0] += 1 / 30
        self.assertGreaterEqual(changes, 4)

    def test_hold_time_is_respected(self):
        sw, out = self.run_switcher({"red": self.frames["red"], "blue": self.frames["blue"]}, hold=3.0)
        _, pts, keys, path = self.analyze(out)
        seq = self.colors_over_time(path)
        runs = []; n = 1
        for a, b in zip(seq, seq[1:]):
            if a == b: n += 1
            else: runs.append(n); n = 1
        runs.append(n)
        # every complete run (not the first/last) lasts at least the hold time (3 s = 90 frames) minus one keyframe wait
        for r in runs[1:-1]:
            self.assertGreaterEqual(r, 88, f"run lengths {runs}")
        self.assertLessEqual(len(runs), 5, f"cuts too often: {runs}")

    def test_cc_continuous_per_pid(self):
        sw, out = self.run_switcher({"red": self.frames["red"], "blue": self.frames["blue"]})
        last = {}
        for p in out:
            info = ts.parse(p)
            if ts.has_payload(p):
                if info.pid in last:
                    self.assertEqual(info.cc, (last[info.pid] + 1) & 15, f"pid {info.pid}")
                last[info.pid] = info.cc

    def test_never_cuts_to_a_dead_source(self):
        # blue stops after 1 s; afterwards only red is live
        plan = {"red": self.frames["red"], "blue": self.frames["blue"][:30]}
        sw, out = self.run_switcher(plan, hold=1.0, seed=3)
        _, pts, keys, path = self.analyze(out)
        seq = self.colors_over_time(path)
        self.assertEqual(set(seq[90:]), {"red"})        # after ~3 s blue must be gone

    def test_current_source_dying_moves_to_another(self):
        plan = {"red": self.frames["red"][:60], "blue": self.frames["blue"]}
        sw, out = self.run_switcher(plan, hold=100.0, seed=0, order=("red", "blue"))
        _, pts, keys, path = self.analyze(out)
        seq = self.colors_over_time(path)
        self.assertEqual(seq[0], "red")
        self.assertEqual(seq[-1], "blue")

    def test_current_source_stalling_is_left_after_half_a_second_not_two(self):
        # red feeds 2 s then goes silent but is not yet "dead"; the picture must not freeze for dead_after (2 s)
        clock = [0.0]
        sw = Switcher(hold=100.0, now=lambda: clock[0], rng=random.Random(0), dead_after=2.0)
        last_red = first_blue_after = None
        for i in range(len(self.frames["blue"])):
            clock[0] = i / 30
            if i < 60:
                if sw.on_frame("red", self.frames["red"][i]): last_red = clock[0]
            if sw.on_frame("blue", self.frames["blue"][i]) and last_red is not None and first_blue_after is None \
                    and sw.current == "blue":
                first_blue_after = clock[0]
        self.assertIsNotNone(first_blue_after)
        gap = first_blue_after - last_red
        self.assertLess(gap, 1.6, f"picture froze for {gap:.2f}s when the current source stalled")

    def test_single_live_source_just_passes_through(self):
        sw, out = self.run_switcher({"red": self.frames["red"]}, hold=1.0)
        err, pts, keys, path = self.analyze(out)
        self.assertEqual(err.strip(), ""); self.assertEqual(set(self.colors_over_time(path)), {"red"})
        self.assertEqual(len(pts), 360)

    def test_restarted_source_with_reset_timestamps_stays_continuous(self):
        # red plays 4 s, goes silent 3 s, comes back as a fresh stream whose timestamps restart at the beginning
        a = self.frames["red"][:120]; b = self.frames["red"][:120]
        sw, out = self.run_switcher({"red": a + [None] * 90 + b}, hold=100.0)
        err, pts, keys, path = self.analyze(out)
        self.assertEqual(err.strip(), "")
        diffs = [round(y - x, 4) for x, y in zip(pts, pts[1:])]
        self.assertTrue(all(0.02 < d < 0.05 for d in diffs), f"timestamps jump: {sorted(set(diffs))}")
        self.assertEqual(len(pts), 240)

    def test_status_reports_live_and_current(self):
        sw, _ = self.run_switcher({"red": self.frames["red"][:30], "blue": self.frames["blue"][:30]})
        st = sw.status()
        self.assertIn(st["current"], ("red", "blue"))
        self.assertEqual(set(st["live"]), {"red", "blue"})


if __name__ == "__main__":
    unittest.main()
