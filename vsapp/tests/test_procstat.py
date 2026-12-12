import os
import shutil
import tempfile
import unittest

from vsapp.procstat import CpuMeter, read_meminfo


def write_proc(root, pid, ppid, utime, stime, cmd="ffmpeg"):
    d = os.path.join(root, str(pid)); os.makedirs(d, exist_ok=True)
    # field 2 is "(comm)" and may contain spaces and ")" ; utime/stime are fields 14/15
    fields = ["S", str(ppid)] + ["0"] * 9 + [str(utime), str(stime)] + ["0"] * 30
    open(os.path.join(d, "stat"), "w").write(f"{pid} (ff mpeg) x) " + " ".join(fields))
    open(os.path.join(d, "cmdline"), "wb").write(cmd.encode().replace(b" ", b"\0"))


def write_total(root, busy, idle):
    open(os.path.join(root, "stat"), "w").write(f"cpu  {busy} 0 0 {idle} 0 0 0 0 0 0\ncpu0 1 1 1 1\n")


class CmdlineScanTests(unittest.TestCase):
    def test_several_jobs_found_by_name_share_one_pass_over_the_processes(self):
        # 2026-12-11: every job read every process's command line every 5 s (the health sampler was 5% of a core on the Pi)
        root = tempfile.mkdtemp(); NAMES = ("ffmpeg a", "ffmpeg b", "mediamtx x", "run.py y")
        try:
            for i, c in enumerate(NAMES):
                write_proc(root, 10 + i, 1, 0, 0, c)
            write_total(root, 0, 0)
            m = CpuMeter(root, clock=lambda: 100.0, hz=100)
            opened = []
            real = open
            import builtins
            def counting(path, *a, **k):
                if str(path).endswith("cmdline"):
                    opened.append(path)
                return real(path, *a, **k)
            builtins.open = counting
            try:
                m.measure({}, by_cmdline={"a": "ffmpeg a", "b": "ffmpeg b", "c": "mediamtx", "d": "run.py"})
            finally:
                builtins.open = real
            self.assertEqual(len(NAMES), len(opened))                  # one read per process, not one per process per job
        finally:
            shutil.rmtree(root)


class CpuMeterTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root)
        self.t = [100.0]
        self.m = CpuMeter(self.root, clock=lambda: self.t[0], hz=100)

    def test_a_job_is_its_process_and_all_its_children_as_percent_of_one_core(self):
        write_proc(self.root, 10, 1, 0, 0, "sh -c v4l2-ctl")
        write_proc(self.root, 11, 10, 0, 0, "v4l2-ctl")
        write_proc(self.root, 12, 10, 0, 0, "ffmpeg")
        write_total(self.root, 0, 0)
        self.assertIsNone(self.m.measure({"usb": [10]})["usb"])          # the first reading has nothing to compare with
        write_proc(self.root, 11, 10, 20, 10, "v4l2-ctl")                 # 30 ticks
        write_proc(self.root, 12, 10, 50, 0, "ffmpeg")                    # 50 ticks
        write_total(self.root, 150, 250)
        self.t[0] += 1.0
        r = self.m.measure({"usb": [10]})
        self.assertAlmostEqual(80.0, r["usb"])                            # 80 ticks in 1 s at 100 Hz = 80 % of a core
        self.assertAlmostEqual(37.5, r["total_pct"])                      # 150 busy of 400 across all cores

    def test_a_job_found_by_its_command_line(self):
        write_proc(self.root, 20, 1, 0, 0, "/usr/bin/python3 -u /home/stefan/stage_lighting/run.py")
        write_proc(self.root, 21, 20, 0, 0, "/usr/bin/python3 -c from multiprocessing.spawn import spawn_main")
        write_total(self.root, 0, 0)
        self.m.measure({}, by_cmdline={"lights": "stage_lighting/run.py"})
        write_proc(self.root, 20, 1, 30, 0, "/usr/bin/python3 -u /home/stefan/stage_lighting/run.py")
        write_proc(self.root, 21, 20, 40, 0, "/usr/bin/python3 -c from multiprocessing.spawn import spawn_main")
        self.t[0] += 2.0
        self.assertAlmostEqual(35.0, self.m.measure({}, by_cmdline={"lights": "stage_lighting/run.py"})["lights"])

    def test_a_process_that_went_away_counts_nothing_and_breaks_nothing(self):
        write_proc(self.root, 30, 1, 0, 0); write_total(self.root, 0, 0)
        self.m.measure({"hls": [30]})
        shutil.rmtree(os.path.join(self.root, "30")); self.t[0] += 1
        self.assertIsNone(self.m.measure({"hls": [30]})["hls"])

    def test_a_restarted_process_is_not_a_negative_number(self):
        write_proc(self.root, 40, 1, 500, 0); write_total(self.root, 0, 0)
        self.m.measure({"mux": [40]})
        shutil.rmtree(os.path.join(self.root, "40")); write_proc(self.root, 41, 1, 5, 0); self.t[0] += 1
        self.assertGreaterEqual(self.m.measure({"mux": [41]})["mux"] or 0, 0)

    def test_no_proc_at_all_gives_none_everywhere(self):
        m = CpuMeter(os.path.join(self.root, "nope"), clock=lambda: self.t[0])
        m.measure({"a": [1]}); self.t[0] += 1
        r = m.measure({"a": [1]})
        self.assertIsNone(r["a"]); self.assertIsNone(r["total_pct"])

    def test_meminfo_in_megabytes(self):
        open(os.path.join(self.root, "meminfo"), "w").write("MemTotal: 1900000 kB\nMemAvailable:    1185540 kB\nCmaFree:   234808 kB\n")
        self.assertEqual({"mem_avail_mb": 1157.8, "cma_free_mb": 229.3}, read_meminfo(self.root))
        self.assertEqual({"mem_avail_mb": None, "cma_free_mb": None}, read_meminfo(os.path.join(self.root, "nope")))


if __name__ == "__main__":
    unittest.main()
