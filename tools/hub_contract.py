"""Contract check for a phone control room (the 0.27 app's HubServer, port 9200): drives it with the same JSON a real camera phone
sends (tools/fake_phone.py conventions) and checks every answer. Stdlib only. Not part of the pytest run.

    python3 tools/hub_contract.py --server http://192.168.43.1:9200      # a control-room phone on its hotspot
    python3 tools/hub_contract.py --server http://127.0.0.1:9200         # a HubServer started by a unit test or adb forward

It presses Start and Stop on that control room (and leaves it stopped), and adds two fake phones ("contract-a", "contract-b") to its
tiles: run it before a show, never during one. Exit code 0 = everything as expected.
"""
import argparse
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"


def status(pid, recording=False, follows=True, **kw):
    """What a 0.27 phone posts (StatusReport.toJson), with fake_phone.py's numbers."""
    s = {"id": pid, "model": "Fake phone", "app": "contract", "battery_pct": 77, "charging": True, "minutes_left": None,
         "temp_c": 31.0, "thermal": 0, "free_gb": 50.0, "storage_minutes_left": 120, "wifi_rssi": -50, "wifi_mbps": 300,
         "recording": recording, "rec_seconds": 0, "streaming": False, "stream_ok": False, "zoom": 1.0, "tilt_deg": 0,
         "orientation": "landscape", "error": None, "stream_size": "1920x1080", "zoom_min": 0.5, "zoom_max": 10.0,
         "feature": False, "charge_rate": None, "files": [{"id": 1, "name": "VS_20261121_200000.mp4", "size": 1000, "t": 0}],
         "uploads": []}
    if follows:
        s["follows_record"] = True
    s.update(kw)
    return s


class Hub:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def call(self, method, path, body=None, ctype="application/json", timeout=10):
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, {"Content-Type": ctype} if data is not None else {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers.get("Content-Type", "")

    def js(self, method, path, body=None, **kw):
        code, raw, _ = self.call(method, path, body, **kw)
        return code, (json.loads(raw) if raw else None)


class Check:
    def __init__(self):
        self.failed = 0

    def __call__(self, ok, what):
        print(("ok   " if ok else "FAIL ") + what, flush=True)
        if not ok:
            self.failed += 1


def cmds(reply):
    return [c.get("cmd") for c in reply.get("commands", [])]


def run(base):
    h, check = Hub(base), Check()
    code, r = h.js("POST", "/api/phone/report", status("contract-a"))
    check(code == 200 and r.get("ok") is True, "report answers ok")
    for k in ("ok", "stream", "record", "live", "snapshot_every", "commands", "addresses", "collect", "mode"):
        check(k in r, f"reply has {k}")
    check(r.get("stream") is False and r.get("live") is False, "never asks for a stream")
    check(r.get("collect") == [], "never asks for a file")

    code, r = h.js("POST", "/api/mode", {"mode": "record"})
    check(code == 200 and r.get("show") is True, "Start (mode record)")
    _, r = h.js("POST", "/api/phone/poll?wait=0", status("contract-a"))
    check(r.get("record") is True, "after Start the reply says record")
    check("level" in cmds(r), "Start levels the phone")

    # long-poll: wakes on Stop within about a second
    got, took = {}, {}

    def waiter():
        t0 = time.monotonic()
        got["r"] = h.js("POST", "/api/phone/poll?wait=20", status("contract-a", recording=True), timeout=30)[1]
        took["s"] = time.monotonic() - t0

    _, _ = h.js("POST", "/api/phone/poll?wait=0", status("contract-a", recording=True))     # nothing new after this
    th = threading.Thread(target=waiter); th.start(); time.sleep(0.5)
    code, r = h.js("POST", "/api/mode", {"mode": "logo"})
    check(code == 200 and r.get("show") is False, "Stop (mode logo)")
    th.join(25)
    check(got.get("r", {}).get("record") is False, "a waiting long-poll hears Stop")
    check(took.get("s", 99) < 1.6, f"... within a second of it ({took.get('s', 99):.2f} s incl. the 0.5 s head start)")

    _, r = h.js("POST", "/api/phone/report", status("contract-b", recording=True, follows=False))
    check(r.get("record") is False, "an old app hears record false")
    h.js("POST", "/api/mode", {"mode": "record"}); h.js("POST", "/api/mode", {"mode": "logo"})
    _, r = h.js("POST", "/api/phone/report", status("contract-b", recording=True, follows=False))
    check("rec_stop" in cmds(r), "Stop sends rec_stop for old apps")

    code, _, _ = h.call("POST", "/api/phone/snapshot?id=contract-a", JPEG, "image/jpeg")
    check(code == 200, "photo upload")
    code, raw, ctype = h.call("GET", "/snapshot/contract-a.jpg")
    check(code == 200 and raw == JPEG and ctype.startswith("image/jpeg"), "photo comes back the same")
    code, _, _ = h.call("POST", "/api/phone/snapshot?id=contract-a", b"not a jpeg", "image/jpeg")
    check(code == 400, "a non-JPEG photo is refused (400)")

    code, s = h.js("GET", "/state")
    check(code == 200 and isinstance(s.get("angles"), list), "/state lists the angles")
    a = next((x for x in s.get("angles", []) if x.get("id") == "contract-a"), {})
    for k in ("name", "battery_pct", "charging", "recording", "free_gb", "offline", "snapshot_age", "alerts", "files_n"):
        check(k in a, f"/state angle has {k}")
    for k in ("show", "mode", "server_time"):
        check(k in s, f"/state has {k}")
    _, r = h.js("POST", "/api/phone/report", status("contract-a"))
    check(r.get("snapshot_every") == 1, "photos every second while someone watches")

    for body, what in ((b"{not json", "bad JSON"), (b"[1,2]", "a JSON list"), (json.dumps({"model": "x"}).encode(), "no id")):
        code, _, _ = h.call("POST", "/api/phone/report", body)
        check(code == 400, f"{what} -> 400")
    check(h.call("POST", "/api/phone/report", b"a" * 600_000)[0] == 413, "a huge body -> 413")
    check(h.call("GET", "/nope")[0] == 404, "unknown route -> 404")
    check(h.call("POST", "/api/mode", {"mode": "stream"})[0] == 400, "mode stream -> 400 (phones only record)")
    u = urllib.parse.urlsplit(base)
    with socket.create_connection((u.hostname, u.port or 80), timeout=5) as sk:
        sk.sendall(b"HELLO\r\n\r\n")
        check(sk.recv(64).startswith(b"HTTP/1.1 400"), "a broken request line -> 400")
    code, r = h.js("POST", "/api/phone/report", status("contract-a"))
    check(code == 200, "still answering after all that")
    return check.failed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--server", default="http://127.0.0.1:9200")
    a = ap.parse_args(argv)
    failed = run(a.server)
    print("all good" if not failed else f"{failed} check(s) failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
