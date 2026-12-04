#!/usr/bin/env python3
"""Writes the MediaMTX config the service actually runs: the repo's base file, with the Cloudflare TURN servers filled in when this
machine has a key (vsapp/turn.py). Run by the service just before MediaMTX starts (ExecStartPre), so the relay credentials are made once
per start and never change while guests are connected (changing them would restart MediaMTX's WebRTC and drop every guest).

    render_conf.py BASE.yml OUT.yml

Never fails the start: with no key, no network or any error, OUT is the base file unchanged (the local door does not need the relay)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from vsapp import turn  # noqa: E402

TTL_S = 24 * 3600          # a show is hours; restart the service (or reboot) before a public show that follows a day of uptime
MARK = "webrtcICEServers2: []"


def render(base: str, servers: list) -> str:
    """`base` with the empty server list replaced by these ({url, username, password}) entries; unchanged when there are none."""
    if not servers or MARK not in base:
        return base
    q = lambda v: '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
    lines = ["webrtcICEServers2:"] + [f"- url: {q(s['url'])}\n  username: {q(s['username'])}\n  password: {q(s['password'])}" for s in servers]
    return base.replace(MARK, "\n".join(lines), 1)


LIST = "webrtcIPsFromInterfacesList: [eth0, wlan0]"


def cable_up(iface: str = "eth0") -> bool:
    """True when this machine's Ethernet has a link (never raises: a machine without that interface just has no cable)."""
    try:
        with open(f"/sys/class/net/{iface}/carrier") as f:
            return f.read().strip() == "1"
    except Exception:
        return False


def prefer_cable(base: str, cable: bool) -> str:
    """With a cable up, offer viewers only the Ethernet address. 2026-12-03: a browser with a second address on the Wi-Fi network was
    routed over the Pi's own Wi-Fi radio, which could not carry ~10 Mbps a viewer (MediaMTX: "reader is too slow, discarding 80 frames"
    every second: choppy picture and sound). A Pi without a cable keeps Wi-Fi: it is its only way to be reached."""
    return base.replace(LIST, "webrtcIPsFromInterfacesList: [eth0]", 1) if cable and LIST in base else base


def main(argv) -> int:
    base_path, out_path = argv[1], argv[2]
    base = prefer_cable(open(base_path).read(), cable_up())
    text = base
    try:
        cred = turn.load_credentials()
        if cred:
            text = render(base, turn.for_mediamtx(turn.TurnClient(*cred).mint(TTL_S)))
    except Exception as e:                 # never the token: TurnError texts carry none
        print("render_conf: no relay servers (%s)" % type(e).__name__, file=sys.stderr)
        text = base
    tmp = out_path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)      # holds the credentials: owner only
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, out_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
