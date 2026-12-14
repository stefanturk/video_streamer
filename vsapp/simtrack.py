"""The simulated tracker (2026-12-13): posts positions to the video app as if a phone's tracker had seen the tagged person, so the whole chain
(video app -> lights' /api/follow/position) can be tested with no phone. A dev tool: it changes nothing but what the lights are told.

    python3 -m vsapp.simtrack --angle <angle id> --person p1 [--url http://127.0.0.1:9200] [--seconds 20] [--fps 8] [--pattern sweep|jump|lost]

Patterns: sweep = walks left to right and back (a sine); jump = hops between 0.2 and 0.8 every 2 s (to see the speed limit); lost = sweeps for a
few seconds, then goes quiet for the same time (to see hold, then drift home).
"""
import argparse
import json
import math
import time
import urllib.request
from typing import Callable, Iterator, List


def positions(pattern: str, seconds: float, fps: float) -> Iterator[tuple]:
    """(time offset, x or None) for every frame. None = the tracker has lost the person: nothing is sent."""
    n = int(seconds * fps)
    for i in range(n):
        t = i / fps
        if pattern == "jump":
            x = 0.2 if int(t // 2) % 2 == 0 else 0.8
        elif pattern == "lost":
            x = 0.5 + 0.4 * math.sin(2 * math.pi * t / 10.0) if (t % 12.0) < 6.0 else None
        else:
            x = 0.5 + 0.4 * math.sin(2 * math.pi * t / 10.0)
        yield t, x


def run(post: Callable[[dict], None], angle: str, person: str, pattern: str = "sweep", seconds: float = 20.0, fps: float = 8.0,
        sleep: Callable[[float], None] = time.sleep, conf: float = 0.9) -> List[dict]:
    sent = []
    last = 0.0
    for t, x in positions(pattern, seconds, fps):
        sleep(max(0.0, t - last)); last = t
        if x is None:
            continue
        body = {"id": angle, "track": [{"id": person, "x": round(x, 4), "conf": conf}]}
        post(body); sent.append(body)
    return sent


def http_post(url: str) -> Callable[[dict], None]:
    def go(body: dict):
        req = urllib.request.Request(url.rstrip("/") + "/api/phone/track", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=2).read()
        except OSError as e:
            print("simtrack: not delivered:", e, flush=True)
    return go


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:9200"); ap.add_argument("--angle", required=True); ap.add_argument("--person", default="p1")
    ap.add_argument("--pattern", choices=("sweep", "jump", "lost"), default="sweep")
    ap.add_argument("--seconds", type=float, default=20.0); ap.add_argument("--fps", type=float, default=8.0)
    a = ap.parse_args(argv)
    n = len(run(http_post(a.url), a.angle, a.person, a.pattern, a.seconds, a.fps))
    print(f"simtrack: sent {n} positions")


if __name__ == "__main__":
    main()
