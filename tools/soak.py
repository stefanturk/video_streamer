"""Soak test: run host.local with N phones for a while, drive it like a person (Auto, taps, holds, mode changes) and check that
nothing gets stuck, leaks or breaks. Exits 1 if any check fails.

    python3 tools/soak.py --minutes 10                    # 8 sim phones (no network video; Director/App/engine paths)
    python3 tools/soak.py --minutes 5 --fake 4 --docker   # 4 fake phones over real SRT (Mac: needs Docker)

Ports: HTTP 9202, SRT 9400+ (OBS keeps 9000/9001; mac_show.sh uses 9100/9200; the dev sim 9300/9201).
"""
import argparse
import glob
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def api(base, path, body=None, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def rss_kb(pid):
    try:
        return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)]).strip())
    except Exception:
        return None


def threads(pid):
    if os.path.isdir("/proc/%d/task" % pid):                 # Linux (the Pi)
        return len(os.listdir("/proc/%d/task" % pid))
    try:                                                     # macOS
        return max(0, len(subprocess.check_output(["ps", "-M", "-p", str(pid)]).splitlines()) - 1)
    except Exception:
        return None


class Soak:
    def __init__(self, a):
        self.a = a
        self.base = f"http://127.0.0.1:{a.port}"
        self.dir = tempfile.mkdtemp(prefix="vs-soak-")
        self.hls = os.path.join(self.dir, "hls")
        self.procs = []
        self.problems = []
        self.taps = []            # seconds from tap to on air
        self.holds = []           # seconds from hold to on air
        self.auto_gaps = []       # seconds between auto cuts
        self.max_streaming = 0
        self.stuck = 0

    # --- setup
    def start(self):
        cmd = [sys.executable, "-m", "vsapp", "--port", str(self.a.port), "--srt-base", str(self.a.srt_base),
               "--settings", os.path.join(self.dir, "settings.json"), "--hls-dir", self.hls,
               "--lights", "http://127.0.0.1:9/none"]
        if self.a.fake:
            cmd += ["--assets", os.path.join(self.dir, "assets")] + (["--docker"] if self.a.docker else [])
        else:
            cmd += ["--sim", "--sim-phones", str(self.a.phones)]          # reuses the clips in out/sim
        self._log = open(os.path.join(self.dir, "server.log"), "w")
        self.server = subprocess.Popen(cmd, cwd=HERE, stdout=self._log, stderr=subprocess.STDOUT)
        self.procs.append(self.server)
        for _ in range(120):
            try:
                api(self.base, "/health"); break
            except Exception:
                time.sleep(0.5)
        else:
            raise SystemExit("server did not start; see " + self.dir + "/server.log")
        for i in range(self.a.fake):
            p = subprocess.Popen([sys.executable, os.path.join(HERE, "tools", "fake_phone.py"), "--server", self.base,
                                  "--id", f"soak-{i}", "--hue", str(i * 45)] + (["--docker"] if self.a.docker else []),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.procs.append(p)
        n = self.a.fake or self.a.phones
        t_end = time.time() + 60
        while time.time() < t_end and len(self.state()["angles"]) < n:
            time.sleep(0.5)
        api(self.base, "/api/show", {"on": True})
        api(self.base, "/api/output", {"mode": "hdmi"})      # program on (no player is configured, so this feeds HLS only)
        api(self.base, "/api/control", {"mode": "auto"})
        api(self.base, "/api/interval", {"seconds": self.a.interval})

    def stop(self):
        for p in reversed(self.procs):
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in self.procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()

    def state(self):
        return api(self.base, "/state")

    def problem(self, msg):
        print("  !", msg, flush=True)
        self.problems.append(msg)

    # --- checks during the run
    def wait_on_air(self, aid, limit=5.0):
        t0 = time.time()
        self.seen = []
        while time.time() - t0 < limit:
            st = self.state()
            d = st["director"]
            snap = (st["on_air"], d["target"], d["landed"], tuple(d["failed"]), st["audio"]["silent"])
            if not self.seen or self.seen[-1][1:] != snap:
                self.seen.append((round(time.time() - t0, 2),) + snap)
            if st["on_air"] == aid:
                return time.time() - t0
            time.sleep(0.05)
        return None

    def live_ids(self, st):
        return [x["id"] for x in st["angles"] if x["phone"] and not x["failed"] and x["enabled"] and (x["phone"].get("age") or 0) <= 10
                and x["phone_mode"] == "record_stream"]

    def sample(self, st, last):
        n = len(st["engine"].get("streaming", []))
        self.max_streaming = max(self.max_streaming, n)
        if n > 3:
            self.problem(f"{n} phones streaming at once: {st['engine'].get('streaming')}")
        d = st["director"]
        quiet = st["audio"]["silent"] or d.get("held") or st["control"] != "auto"
        if st["on_air"] == last.get("air") and not quiet:
            last["same"] = last.get("same", 0) + 0.25
        else:
            last["same"] = 0
        last["air"] = st["on_air"]
        if last.get("same", 0) > max(3 * self.a.interval, 12):
            self.stuck += 1
            self.problem(f"auto stuck on {st['on_air']} for {last['same']:.0f} s (director {d})")
            last["same"] = 0

    def hls_check(self):
        segs = sorted(glob.glob(os.path.join(self.hls, "*.ts")), key=os.path.getmtime)
        idx = os.path.join(self.hls, "index.m3u8")
        if not os.path.exists(idx):
            return self.problem("no HLS playlist")
        age = time.time() - os.path.getmtime(idx)
        if age > 5:
            self.problem(f"HLS playlist is {age:.0f} s old")
        bad = 0
        for s in segs[-6:-1]:      # skip the one being written
            r = subprocess.run(["ffmpeg", "-v", "error", "-i", s, "-f", "null", "-"], capture_output=True, text=True)
            if r.stderr.strip():
                bad += 1
        if bad:
            self.problem(f"{bad} of the last 5 HLS segments had decode errors")
        return len(segs)

    # --- the run
    def run(self):
        self.start()
        pid = self.server.pid
        rss0, thr0 = None, None
        t_end = time.time() + self.a.minutes * 60
        last, last_air, last_cut_t = {}, None, None
        next_act = time.time() + 15
        warm = time.time() + 20                      # let it settle before taking baselines
        act_n = 0
        print(f"soak: {self.a.minutes} min, {self.a.fake or self.a.phones} {'fake' if self.a.fake else 'sim'} phones, "
              f"auto every {self.a.interval} s, work dir {self.dir}", flush=True)
        while time.time() < t_end:
            st = self.state()
            if rss0 is None and time.time() > warm + (t_end - warm) / 2:      # second half only: the sim's warm-up is ~2.5 min
                rss0, thr0 = rss_kb(pid), threads(pid)
            if st["on_air"] != last_air:
                if last_air is not None and last_cut_t and st["control"] == "auto" and not st["director"].get("held"):
                    self.auto_gaps.append(time.time() - last_cut_t - st["interval"])     # lateness vs the set interval
                last_air, last_cut_t = st["on_air"], time.time()
            self.sample(st, last)
            if time.time() >= next_act:
                act_n += 1
                live = self.live_ids(st)
                kind = (self.a.only or random.choice(["tap", "tap", "hold", "mode", "interval"])) if live else "none"
                if kind == "tap":
                    aid = random.choice(live)
                    api(self.base, "/api/pick", {"angle": aid})
                    # under the logo the tap shows when the music is back: nothing to time
                    dt = self.wait_on_air(aid) if not st["audio"]["silent"] else -1
                    if dt == -1:
                        dt = None; aid = None
                    if dt is None and aid and aid in self.live_ids(self.state()) and not self.state()["audio"]["silent"]:
                        self.problem(f"tap {aid}: never went on air")
                    elif dt is not None:
                        self.taps.append(dt)
                        if dt > 1.5:
                            s2 = self.state()
                            print(f"  slow tap {aid}: {dt:.2f} s; before: on_air={st['on_air']} silent={st['audio']['silent']} "
                                  f"director={st['director']}; after: {s2['director']}", flush=True)
                elif kind == "hold":
                    aid = random.choice(live)
                    before = st["on_air"]
                    api(self.base, "/api/hold", {"angle": aid})
                    dt = self.wait_on_air(aid)
                    if dt is not None:
                        self.holds.append(dt)
                    time.sleep(random.uniform(0.5, 3))
                    api(self.base, "/api/release", {"keep": False})
                    if before and before != aid and before in self.live_ids(self.state()) and self.wait_on_air(before) is None \
                            and not any(x[5] for x in self.seen):                   # logo at any point: it lands later, rightly
                        self.problem(f"hold {aid}: did not go back to {before}; seen (t, on_air, target, landed, failed, silent): "
                                     f"{self.seen}")
                elif kind == "mode":
                    m = random.choice(["manual", "auto", "auto"])
                    api(self.base, "/api/control", {"mode": m})
                    if m == "manual":
                        time.sleep(5)
                        api(self.base, "/api/control", {"mode": "auto"})
                elif kind == "interval":
                    api(self.base, "/api/interval", {"seconds": random.choice([3, 4, 6])})
                last["same"] = 0                        # an action restarts the auto timer on purpose
                next_act = time.time() + (random.uniform(1, 4) if self.a.only else random.uniform(4, 12))
                last_cut_t = None                       # do not count the gap around a manual action as an auto gap
            time.sleep(0.25)
        nseg = self.hls_check()
        rss1, thr1 = rss_kb(pid), threads(pid)
        if self.server.poll() is not None:
            self.problem(f"server exited with {self.server.returncode}")
        log = open(os.path.join(self.dir, "server.log")).read()
        tracebacks = log.count("Traceback")
        if tracebacks:
            self.problem(f"{tracebacks} tracebacks in server.log")
        self.stop()
        if self.a.docker:
            left = subprocess.run(["docker", "ps", "-q", "--filter", "name=vs-srt-", "--filter", "name=vs-fake-soak"],
                                  capture_output=True, text=True).stdout.split()
            if left:
                self.problem(f"{len(left)} Docker containers left running")

        def pct(xs, p):
            xs = sorted(xs); return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None
        print("\n=== soak report ===")
        print(f"taps: {len(self.taps)}  median {pct(self.taps, .5) and round(pct(self.taps, .5), 2)} s  "
              f"worst {self.taps and round(max(self.taps), 2)} s")
        print(f"holds: {len(self.holds)}  median {pct(self.holds, .5) and round(pct(self.holds, .5), 2)} s")
        gaps = [g for g in self.auto_gaps if abs(g) < 20]
        print(f"auto cuts: {len(gaps)}  median late by {pct(gaps, .5) and round(pct(gaps, .5), 2)} s  "
              f"(90%: {pct(gaps, .9) and round(pct(gaps, .9), 2)} s)")
        print(f"most phones streaming at once: {self.max_streaming}")
        print(f"HLS segments: {nseg}")
        if rss0 and rss1:
            grow = (rss1 - rss0) / 1024
            print(f"server memory, 2nd half: {rss0 // 1024} -> {rss1 // 1024} MB ({grow:+.1f}), threads {thr0} -> {thr1}")
            if self.a.minutes >= 8 and grow > 20 + 2 * self.a.minutes:        # shorter runs are still warming up
                self.problem(f"server memory grew {grow:.0f} MB")
            if thr0 and thr1 and thr1 > thr0 + 20:
                self.problem(f"threads grew {thr0} -> {thr1}")
        if self.taps and pct(self.taps, .5) > self.a.max_tap:
            self.problem(f"median tap {pct(self.taps, .5):.2f} s is over {self.a.max_tap} s")
        print("RESULT:", "PASS" if not self.problems else f"FAIL ({len(self.problems)} problems)")
        return 0 if not self.problems else 1


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--phones", type=int, default=8, help="sim phones (ignored with --fake)")
    ap.add_argument("--fake", type=int, default=0, help="use this many fake_phone.py phones over real SRT instead of the sim")
    ap.add_argument("--docker", action="store_true")
    ap.add_argument("--interval", type=float, default=3)
    ap.add_argument("--only", choices=["tap", "hold", "mode", "interval"], help="do just this action, often")
    ap.add_argument("--port", type=int, default=9202)
    ap.add_argument("--srt-base", type=int, default=9400)
    ap.add_argument("--max-tap", type=float, default=1.0, help="fail if the median tap-to-on-air is slower than this")
    a = ap.parse_args(argv)
    s = Soak(a)
    try:
        return s.run()
    finally:
        s.stop()


if __name__ == "__main__":
    sys.exit(main())
