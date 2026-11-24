#!/usr/bin/env python3
"""preflight.py: is the Pi safe to put on the internet through the tunnel? Read-only. Exit 0 = every check passed.

    preflight.py [--config ~/.cloudflared/config.yml] [--turn-file ~/.config/video_streamer/cloudflare_turn.json]
                 [--mediamtx /run/video_mediamtx/mediamtx.yml] [--settings ~/video_streamer/settings.json]

Each check returns (ok, text). Only the tunnel's own target, the relay key's file permissions, MediaMTX's publish rule and the show code
are looked at: nothing here talks to Cloudflare or changes anything."""
import json
import os
import re
import sys

BAD_PORTS = {"80", "9200", "9000", "8889", "8554", "9997", "22", "8890", "9410", "9100"}


def check_ingress(text: str):
    """Every ingress service must be the https door on :443 (or a status page); nothing else, whatever the host name."""
    svcs = re.findall(r"^\s*-?\s*service:\s*(\S+)", text, re.M)
    if not svcs:
        return False, "the tunnel config has no ingress service"
    bad = []
    for s in svcs:
        if s.startswith("http_status:"):
            continue
        m = re.fullmatch(r"https://(localhost|127\.0\.0\.1)(?::(\d+))?/?", s)
        if not m or (m.group(2) or "443") != "443":
            bad.append(s)
    if bad:
        return False, "the tunnel points at " + ", ".join(bad) + ": only https://localhost:443 (the guest door) may be public"
    if not any(re.fullmatch(r"https://(localhost|127\.0\.0\.1)(:443)?/?", s) for s in svcs):
        return False, "the tunnel has no https://localhost:443 target"
    if not re.search(r"^\s*-?\s*service:\s*http_status:404\s*$", text, re.M):
        return False, "the tunnel needs the catch-all `service: http_status:404` last"
    return True, "the tunnel only reaches https://localhost:443"


def check_turn_file(path: str):
    if not os.path.isfile(path):
        return False, f"no relay key file at {path} (internet guests would get no relay)"
    mode = os.stat(path).st_mode & 0o777
    if mode & 0o077:
        return False, f"{path} is readable by others (mode {oct(mode)}): chmod 600 it"
    try:
        d = json.load(open(path))
    except (OSError, ValueError):
        return False, f"{path} is not valid JSON"
    if not (d.get("cloudflare_turn_key_id") or d.get("key_id")) or not (d.get("cloudflare_turn_api_token") or d.get("api_token")):
        return False, f"{path} needs cloudflare_turn_key_id and cloudflare_turn_api_token"
    return True, "the relay key file is private and complete"


def check_mediamtx(path: str):
    if not os.path.isfile(path):
        return False, f"MediaMTX has no running config at {path} (is video_mediamtx started with the new unit?)"
    t = open(path).read()
    if not re.search(r"(?m)^authInternalUsers:", t) or not re.search(r"ips: \['127\.0\.0\.1', '::1'\]\n  permissions:\n  - action: publish", t):
        return False, "MediaMTX still lets anyone on the Wi-Fi publish (no authInternalUsers rule)"
    if re.search(r"ips: \[\]\n  permissions:\n(  - action: \w+\n)*  - action: (publish|api)", t):
        return False, "MediaMTX gives publish or api to every address"
    if "webrtcICEServers2: []" in t:
        return False, "MediaMTX has no relay servers (no key when it started, or Cloudflare was down): restart video_mediamtx"
    return True, "MediaMTX publishes from this machine only and has the relay servers"


def check_settings(path: str):
    try:
        s = json.load(open(path))
    except (OSError, ValueError):
        return False, f"cannot read {path}"
    if not (s.get("film_code") or "").strip():
        return False, "no show code is set (the Internet control makes one when you turn it on)"
    return True, "a show code is set; the Internet control is " + ("ON" if s.get("public_open") else "off")


def main(argv) -> int:
    h = os.path.expanduser("~")
    a = {"--config": f"{h}/.cloudflared/config.yml", "--turn-file": f"{h}/.config/video_streamer/cloudflare_turn.json",
         "--mediamtx": "/run/video_mediamtx/mediamtx.yml", "--settings": f"{h}/video_streamer/settings.json"}
    for i in range(1, len(argv) - 1, 2):
        a[argv[i]] = argv[i + 1]
    try:
        cfg = open(a["--config"]).read()
        ing = check_ingress(cfg)
    except OSError:
        ing = (False, f"no tunnel config at {a['--config']} (run pi_tunnel.sh)")
    results = [("tunnel target", ing), ("relay key file", check_turn_file(a["--turn-file"])),
               ("MediaMTX", check_mediamtx(a["--mediamtx"])), ("show code", check_settings(a["--settings"]))]
    for name, (ok, text) in results:
        print(("  ok   " if ok else "  FAIL ") + f"{name}: {text}")
    return 0 if all(ok for _, (ok, _) in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
