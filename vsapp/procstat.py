"""CPU per job on the Pi (2026-11-24), read from /proc: which part of the rig is eating the 4 cores.

A job is a process and every process under it (the USB camera is `sh` -> v4l2-ctl + ffmpeg). Numbers are % of ONE core, so a job
can be over 100 and the whole Pi tops out at 400. Where /proc is missing (the Mac) every number is None."""
import os
import time
from typing import Callable, Dict, Iterable, List, Optional, Tuple


def _stat(root: str, pid: int) -> Optional[Tuple[int, int]]:
    """(ppid, utime+stime ticks) or None. The command name is in brackets and may hold spaces or ')': split after the LAST ')'."""
    try:
        with open(os.path.join(root, str(pid), "stat")) as fh:
            s = fh.read()
    except OSError:
        return None
    try:
        f = s[s.rindex(")") + 2:].split()
        return int(f[1]), int(f[11]) + int(f[12])
    except (ValueError, IndexError):
        return None


class CpuMeter:
    def __init__(self, proc_root: str = "/proc", clock: Callable[[], float] = time.monotonic, hz: Optional[int] = None):
        self.root, self.clock = proc_root, clock
        if hz is None:
            try:
                hz = os.sysconf("SC_CLK_TCK")
            except (ValueError, OSError, AttributeError):
                hz = 100
        self.hz = hz
        self._prev: Dict[str, Tuple[float, Dict[int, int]]] = {}     # job -> (when, {pid: ticks})
        self._prev_total: Optional[Tuple[int, int]] = None
        self._cmd_cache: Dict[str, Tuple[float, List[int]]] = {}

    def _all(self) -> Dict[int, Tuple[int, int]]:
        out = {}
        try:
            names = os.listdir(self.root)
        except OSError:
            return out
        for n in names:
            if n.isdigit():
                st = _stat(self.root, int(n))
                if st:
                    out[int(n)] = st
        return out

    def _tree(self, roots: Iterable[int], procs: Dict[int, Tuple[int, int]]) -> List[int]:
        kids: Dict[int, List[int]] = {}
        for pid, (ppid, _) in procs.items():
            kids.setdefault(ppid, []).append(pid)
        out, todo = [], [p for p in roots if p in procs]
        while todo:
            p = todo.pop()
            if p in out:
                continue
            out.append(p); todo.extend(kids.get(p, []))
        return out

    def _cmdlines(self) -> Dict[int, bytes]:
        """Every process's command line (NULs as spaces), read ONCE per 5 s however many jobs ask: each job used to scan them all."""
        hit = getattr(self, "_cmd_all", None)
        if hit and self.clock() - hit[0] < 5:          # a restarted ffmpeg has a new pid: look again often
            return hit[1]
        out: Dict[int, bytes] = {}
        try:
            names = os.listdir(self.root)
        except OSError:
            names = []
        for n in names:
            if not n.isdigit():
                continue
            try:
                with open(os.path.join(self.root, n, "cmdline"), "rb") as fh:
                    out[int(n)] = fh.read().replace(b"\0", b" ")
            except OSError:
                pass
        self._cmd_all = (self.clock(), out)
        return out

    def _by_cmdline(self, needle: str) -> List[int]:
        key = needle.encode()
        return [pid for pid, cmd in self._cmdlines().items() if key in cmd]

    def _total(self) -> Optional[Tuple[int, int]]:
        try:
            with open(os.path.join(self.root, "stat")) as fh:
                v = [int(x) for x in fh.readline().split()[1:]]
        except (OSError, ValueError):
            return None
        idle = v[3] + (v[4] if len(v) > 4 else 0)
        return sum(v) - idle, idle

    def measure(self, jobs: Dict[str, Iterable[int]], by_cmdline: Optional[Dict[str, str]] = None) -> Dict[str, Optional[float]]:
        """% of one core each job used since the last call (None the first time, or when it has no process). Plus total_pct: the
        whole machine, % of all cores together."""
        procs = self._all()
        now = self.clock()
        roots = {k: list(v) for k, v in jobs.items()}
        for k, needle in (by_cmdline or {}).items():
            roots[k] = self._by_cmdline(needle)
        out: Dict[str, Optional[float]] = {}
        for job, pids in roots.items():
            cur = {p: procs[p][1] for p in self._tree(pids, procs)}
            prev = self._prev.get(job)
            self._prev[job] = (now, cur)
            if not cur or prev is None or now <= prev[0]:
                out[job] = None; continue
            # only processes seen both times: one that restarted in between starts again from its own zero
            ticks = sum(max(0, t - prev[1][p]) for p, t in cur.items() if p in prev[1])
            out[job] = round(100.0 * ticks / self.hz / (now - prev[0]), 1)
        tot = self._total()
        if tot and self._prev_total:
            busy, idle = tot[0] - self._prev_total[0], tot[1] - self._prev_total[1]
            out["total_pct"] = round(100.0 * busy / (busy + idle), 1) if busy + idle > 0 else None
        else:
            out["total_pct"] = None
        self._prev_total = tot
        return out


def read_meminfo(proc_root: str = "/proc") -> Dict[str, Optional[float]]:
    got = {}
    try:
        with open(os.path.join(proc_root, "meminfo")) as fh:
            for line in fh:
                k, _, v = line.partition(":")
                got[k.strip()] = int(v.split()[0])
    except (OSError, ValueError, IndexError):
        pass
    mb = lambda k: round(got[k] / 1024, 1) if k in got else None
    return {"mem_avail_mb": mb("MemAvailable"), "cma_free_mb": mb("CmaFree")}
