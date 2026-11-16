"""A stand-in phone for testing the real network path without a Pixel: long-polls host.local like the app does and, when told
to stream, pushes a real SRT stream (ffmpeg test pattern, 1080p30, 1 s GOP) to the address it was given.

    python3 tools/fake_phone.py --server http://127.0.0.1:9200 --id fake-a --hue 0
    python3 tools/fake_phone.py --server http://127.0.0.1:9200 --id fake-b --hue 120 --log   (prints every on/off)
"""
import argparse
import json
import signal
import subprocess
import sys
import time
import urllib.request


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://127.0.0.1:9200")
    ap.add_argument("--id", default="fake-a")
    ap.add_argument("--hue", type=float, default=0)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--log", action="store_true")
    ap.add_argument("--docker", action="store_true", help="push with the videostreamer-receiver image (the Mac's ffmpeg has no SRT)")
    ap.add_argument("--seconds", type=float, default=0, help="quit after this long (0 = forever)")
    a = ap.parse_args(argv)
    proc = None
    dest = None
    recording = False
    t_end = time.time() + a.seconds if a.seconds else None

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
                  "temp_c": 31.0, "thermal": 0, "free_gb": 50.0, "wifi_rssi": -50}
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
