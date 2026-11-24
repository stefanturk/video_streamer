#!/usr/bin/env python3
"""render_tunnel.py TUNNEL_ID HOSTNAME CREDENTIALS_FILE [OUT]: the tunnel's config from the template (stdout when no OUT)."""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def render(tunnel_id: str, hostname: str, credentials: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", tunnel_id):
        raise ValueError("that does not look like a tunnel id (a UUID)")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", hostname):
        raise ValueError("bad host name")
    if not re.fullmatch(r"[\w./~-]+", credentials):
        raise ValueError("bad credentials path")
    t = open(os.path.join(HERE, "config.yml.template")).read()
    return t.replace("__TUNNEL_ID__", tunnel_id).replace("__CREDENTIALS__", credentials).replace("__HOSTNAME__", hostname)


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    text = render(sys.argv[1], sys.argv[2], sys.argv[3])
    if len(sys.argv) > 4:
        open(sys.argv[4], "w").write(text)
    else:
        sys.stdout.write(text)
