#!/usr/bin/env python3
"""End to end on this Mac, no phones: sim the Video Streamer server + the Mac helper + a fake phone that "holds" a 40 MB video.
Collect it, kill the phone mid-file, restart it, check it resumes and the SHA-256 matches, then delete it with the PIN.
    python3 tools/storage_e2e.py"""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
P_SRV, P_HELP = 9391, 9390


def post(path, obj, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{P_SRV}{path}", json.dumps(obj).encode(), {"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def state():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{P_SRV}/state", timeout=10))


def wait(cond, secs, what):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return
        time.sleep(0.2)
    raise SystemExit(f"FAIL: timed out waiting for {what}")


def main():
    tmp = tempfile.mkdtemp(prefix="vs_e2e_")
    src = os.path.join(tmp, "VS_20261117_101500.mp4")
    data = os.urandom(40 << 20)
    open(src, "wb").write(data)
    want = hashlib.sha256(data).hexdigest()
    procs = []

    def run(args, out):
        p = subprocess.Popen(args, stdout=open(out, "w"), stderr=subprocess.STDOUT, cwd=ROOT); procs.append(p); return p

    try:
        h = run([sys.executable, "tools/mac_helper.py", "--dest", f"{tmp}/dest", "--state", f"{tmp}/state", "--port", str(P_HELP), "--floor-gb", "0"], f"{tmp}/helper.out")
        wait(lambda: os.path.exists(f"{tmp}/state/key"), 10, "helper key")
        key = open(f"{tmp}/state/key").read().strip()
        run([sys.executable, "-m", "vsapp", "--sim", "--sim-phones", "1", "--port", str(P_SRV), "--sim-dir", f"{tmp}/sim"], f"{tmp}/srv.out")
        wait(lambda: _up(), 90, "sim server")
        phone = lambda extra, out: run([sys.executable, "tools/fake_phone.py", "--server", f"http://127.0.0.1:{P_SRV}", "--id", "fake-store", "--upload", src, "--log"] + extra, out)
        ph = phone(["--chunk-mb", "2", "--slow", "0.4"], f"{tmp}/phone1.out")
        print("mac:", post("/api/mac", {"url": f"http://127.0.0.1:{P_HELP}", "key": key})[0])
        wait(lambda: (state().get("mac") or {}).get("ready"), 20, "the Pi to see the Mac helper")
        wait(lambda: any(a["id"] == "fake-store" and a["phone"] and a["phone"].get("files_n") for a in state()["angles"]), 20, "the phone's file list")
        print("collect:", post("/api/collect", {"id": "fake-store"})[1]["result"])
        wait(lambda: any(f.endswith(".part") and os.path.getsize(os.path.join(f"{tmp}/dest/.parts", f)) > 0 for f in os.listdir(f"{tmp}/dest/.parts")), 30, "first pieces")
        ph.send_signal(signal.SIGKILL); ph.wait()                                 # the phone dies mid-file
        part = [os.path.getsize(os.path.join(f"{tmp}/dest/.parts", f)) for f in os.listdir(f"{tmp}/dest/.parts")]
        print("killed the phone with", part, "bytes on the Mac")
        assert part and part[0] < len(data), "the file should not have been finished yet"
        phone(["--chunk-mb", "8"], f"{tmp}/phone2.out")                           # back, faster; resumes
        out = f"{tmp}/dest/fake-store/{os.path.basename(src)}"
        wait(lambda: os.path.exists(out), 60, "the finished file on the Mac")
        got = hashlib.sha256(open(out, "rb").read()).hexdigest()
        assert got == want, "SHA-256 differs"
        wait(lambda: os.path.exists(f"{tmp}/sim/copied.json") and "fake-store" in open(f"{tmp}/sim/copied.json").read(), 20, "the Pi to mark it copied")
        print("copied and verified:", got[:16])
        assert post("/api/delete", {"id": "fake-store", "ids": [1]})[1]["error"] == "pin_needed"
        assert post("/api/pin/set", {"pin": "4321"})[0] == 200
        code, r = post("/api/delete", {"id": "fake-store", "ids": [1], "pin": "4321"})
        assert code == 200, r
        wait(lambda: "delete" in open(f"{tmp}/phone2.out").read(), 15, "the phone to be told to delete")
        assert os.path.exists(src), "the fake phone must never touch the real file"
        print("PASS: collect, kill, resume, verify, delete with PIN")
    finally:
        for p in procs:
            try:
                p.kill()
            except OSError:
                pass


def _up():
    try:
        state(); return True
    except Exception:
        return False


if __name__ == "__main__":
    main()
