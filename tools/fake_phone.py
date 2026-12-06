"""A stand-in phone for testing the real network path without a Pixel: long-polls the Video Streamer server like the app does and, when told
to stream, pushes a real SRT stream (ffmpeg test pattern, 1080p30, 1 s GOP) to the address it was given.

    python3 tools/fake_phone.py --server http://127.0.0.1:9200 --id fake-a --hue 0
    python3 tools/fake_phone.py --server http://127.0.0.1:9200 --id fake-b --hue 120 --log   (prints every on/off)
"""
import argparse
import hashlib
import http.client
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def upload(entry, path, chunk=4 << 20, delay=0.0, log=lambda *m: None, stop=lambda: False):
    """What the real app does with a `collect` entry: ask the helper how much it has (HEAD), send the rest in pieces from there,
    the SHA-256 on the last piece. Returns True once the helper says verified (or already has it)."""
    u = urllib.parse.urlparse(entry["url"])
    size = os.path.getsize(path)
    if size != entry["size"]:
        log("upload: file size differs from what was announced"); return False

    def call(method, q, body=None, headers=None):
        c = http.client.HTTPConnection(u.hostname, u.port, timeout=30)
        try:
            c.request(method, u.path + q, body, headers or {})
            r = c.getresponse(); r.read()
            return r.status, int(r.getheader("X-Received") or 0)
        finally:
            c.close()

    code, got = call("HEAD", "")
    if code != 200:
        log("upload: helper says", code); return code == 410
    sha = sha256_file(path)
    with open(path, "rb") as fh:
        while got < size and not stop():
            fh.seek(got); blk = fh.read(chunk)
            last = got + len(blk) >= size
            code, new = call("PUT", f"?offset={got}", blk, {"X-Sha256": sha} if last else {})
            if code == 409:
                got = new; continue                                  # the helper has a different amount: go from there
            if code == 410:
                return True
            if code == 422:
                got = 0; continue                                    # hash mismatch: start the file again
            if code != 200:
                log("upload: PUT", code); return False
            got = new if not last else size
            if delay:
                time.sleep(delay)
    return got >= size


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:9200")
    ap.add_argument("--id", default="fake-a")
    ap.add_argument("--hue", type=float, default=0)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--docker", action="store_true", help="push with the videostreamer-receiver image (the Mac's ffmpeg has no SRT)")
    ap.add_argument("--upload", action="append", default=[], metavar="FILE", help="pretend this video file is a finished 4K recording on the phone (never deleted from disk)")
    ap.add_argument("--chunk-mb", type=float, default=4.0)
    ap.add_argument("--slow", type=float, default=0.0, help="seconds to wait between pieces (so a test can kill the phone mid-file)")
    ap.add_argument("--seconds", type=float, default=0, help="quit after this long (0 = forever)")
    a = ap.parse_args(argv)
    proc = None
    dest = None
    recording = False
    t_end = time.time() + a.seconds if a.seconds else None
    files = {i + 1: p for i, p in enumerate(a.upload)}

    def stop_push():
        nonlocal proc
        if proc:
            proc.kill(); proc.wait(); proc = None
            if a.docker:
                subprocess.run(["docker", "rm", "-f", f"vs-fake-{a.id}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def log(*m):
        if a.log:
            print(f"[{a.id} {time.strftime('%H:%M:%S')}]", *m, flush=True)

    signal.signal(signal.SIGTERM, lambda *_: (stop_push(), sys.exit(0)))     # pkill: take the Docker pusher down too
    while t_end is None or time.time() < t_end:
        sending = proc is not None and proc.poll() is None
        status = {"id": a.id, "model": "Fake phone", "app": "fake", "battery_pct": 77, "charging": True, "recording": recording,
                  "rec_seconds": 0, "streaming": sending, "stream_ok": sending, "tilt_deg": 0, "stream_size": a.size,
                  "temp_c": 31.0, "thermal": 0, "free_gb": 50.0, "wifi_rssi": -50,
                  "files": [{"id": i, "name": os.path.basename(p), "size": os.path.getsize(p), "t": int(os.path.getmtime(p))} for i, p in files.items()]}
        try:
            req = urllib.request.Request(a.server + "/api/phone/poll?wait=4", json.dumps(status).encode(),
                                         {"Content-Type": "application/json"})
            reply = json.load(urllib.request.urlopen(req, timeout=10))
        except Exception as e:
            log("server:", e)
            time.sleep(2)
            continue
        for c in reply.get("commands", []):
            if c["cmd"] == "rec_start":
                recording = True
            elif c["cmd"] == "rec_stop":
                recording = False
            elif c["cmd"] == "delete":
                fid = int(c.get("id", 0))
                if fid in files:
                    log("delete", files.pop(fid), "(forgotten, the real file is left alone)")
        for e in reply.get("collect") or []:
            p = files.get(e["id"])
            if p:
                log("collect", e["name"]); ok = upload(e, p, int(a.chunk_mb * (1 << 20)), a.slow, log); log("collect done" if ok else "collect failed")
        want, to = reply.get("stream"), reply.get("stream_to")
        if want and to and (not sending or to != dest):
            stop_push()
            host, port = to.rsplit(":", 1)
            if a.docker and host in ("127.0.0.1", "localhost"):
                host = "host.docker.internal"
            pre = ["docker", "run", "--rm", "--name", f"vs-fake-{a.id}", "videostreamer-receiver"] if a.docker else []
            lat = int(reply.get("srt_latency_ms", 200)) * 1000
            proc = subprocess.Popen(pre + [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                 f"testsrc2=s={a.size}:r=30,hue=h={a.hue}",      # testsrc2 has a running clock in the corner
                 "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-g", "30", "-keyint_min", "30", "-bf", "0",
                 "-b:v", "6M", "-pix_fmt", "yuv420p", "-f", "mpegts", f"srt://{host}:{port}?mode=caller&latency={lat}&pkt_size=1316"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            dest = to
            log("stream ON  ->", to)
        elif not want and sending:
            stop_push(); dest = None
            log("stream OFF")
    stop_push()


if __name__ == "__main__":
    sys.exit(main())
