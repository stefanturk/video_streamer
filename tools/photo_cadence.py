"""Read-only: how often does each angle's tile photo really refresh? Run it where the app is (the Pi: python3 tools/photo_cadence.py), with an
iPad open on the control room. Samples /state twice a second for N seconds and prints, per angle, the gaps between new photos.
Usage: python3 tools/photo_cadence.py [seconds=60] [base=http://localhost:9200]"""
import json, sys, time, urllib.request

secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0
base = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:9200"
last, gaps = {}, {}
t_end = time.time() + secs
while time.time() < t_end:
    try:
        s = json.load(urllib.request.urlopen(base + "/state", timeout=3))
    except Exception as e:
        print("state:", e); time.sleep(1); continue
    now = s.get("server_time") or time.time()
    for a in s.get("angles", []):
        p = a.get("phone") or {}
        age = p.get("snapshot_age")
        if age is None:
            continue
        stamp = round(now - age, 1)
        if a["id"] in last and stamp != last[a["id"]]:
            gaps.setdefault((a["id"], "guest" if a.get("guest") else a.get("kind", "phone")), []).append(round(stamp - last[a["id"]], 1))
        last[a["id"]] = stamp
    time.sleep(0.5)
for (aid, kind), g in sorted(gaps.items()):
    print(f"{aid:16s} {kind:6s} photos={len(g) + 1:3d}  gap s: min {min(g)} median {sorted(g)[len(g) // 2]} max {max(g)}")
if not gaps:
    print("no photo changes seen (is an iPad open? is any angle sending photos?)")
