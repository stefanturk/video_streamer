"""Addresses where TVs, phones and computers can open the program (/watch). Shown on the iPad; no DNS needed for the IPs."""
import os
import re
import socket
import subprocess
from typing import List, Optional, Tuple


SKIP_IFACES = ("lo", "docker", "br-", "veth", "virbr", "tailscale", "tun")      # not a network anyone films or watches on


def parse_ips(addr_out: str, default_dev: Optional[str]) -> List[str]:
    """IPv4 addresses from `ip -4 -o addr show scope global`, the default-route interface's first (that is the network the Pi mostly lives on)."""
    first: List[str] = []; rest: List[str] = []
    for line in addr_out.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if not m or m.group(1).startswith(SKIP_IFACES) or m.group(2).startswith("127."):
            continue
        (first if m.group(1) == default_dev else rest).append(m.group(2))
    return first + rest


def local_ips() -> List[str]:
    """IPv4 addresses of this machine, every network it is on (the Pi may be on a second Wi-Fi), the outgoing-route one first.
    Asked each time, not once at start: a network joined later shows up. Falls back to the old guesses where `ip` isn't there (the Mac)."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], capture_output=True, text=True, timeout=3).stdout
        route = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"\bdev\s+(\S+)", route)
        ips = parse_ips(out, m.group(1) if m else None)
        if ips:
            return ips
    except (OSError, subprocess.SubprocessError):
        pass
    ips: List[str] = []
    for probe in ("192.168.8.1", "8.8.8.8"):                       # no packet is sent by a UDP connect
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((probe, 9)); ip = s.getsockname()[0]; s.close()
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
        except OSError:
            pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def watch_urls(port: int, ips: List[str]) -> List[str]:
    """On the Pi (port 80 via nginx) the friendly names work; in development only ip:port does."""
    real = [ip for ip in ips if not ip.startswith("127.")]
    if port == 80:
        return ["http://watch.lan", "http://host.local/watch"] + [f"http://{ip}/watch" for ip in real]
    return [f"http://{ip}:{port}/watch" for ip in real] or [f"http://localhost:{port}/watch"]


def join_urls(port: int, ips: List[str]) -> List[str]:
    """The guests' camera page (https: browsers only allow the camera on a secure page)."""
    real = [ip for ip in ips if not ip.startswith("127.")]
    if port == 443:
        return ["https://host.local/film"] + [f"https://{ip}/film" for ip in real]
    return [f"https://{ip}:{port}/film" for ip in real] or [f"https://localhost:{port}/film"]


def ensure_cert(state_dir: str, ips: List[str], hostname: Optional[str] = None) -> Tuple[str, str]:
    """A self-signed certificate for host.local, the Pi's own .local name and these IPs, made once with openssl (guests tap through the warning).
    Only ever ADDED to: an address seen before stays in it, so joining a second network adds that address and going back to the first
    does not make a new certificate (a guest who already accepted it is not asked again). Made again only when a new address appears."""
    os.makedirs(state_dir, exist_ok=True)
    cert, key, names = (os.path.join(state_dir, f) for f in ("tls-cert.pem", "tls-key.pem", "tls-names.txt"))
    want = ["DNS:host.local", "DNS:localhost"] + ([f"DNS:{hostname}.local"] if hostname else []) + [f"IP:{ip}" for ip in sorted(set(ips) | {"127.0.0.1"})]
    have: List[str] = []
    try:
        with open(names) as fh:
            have = [x for x in fh.read().split(",") if x]
    except OSError:
        pass
    san_list = have + [x for x in want if x not in have]
    if have and san_list == have and os.path.isfile(cert) and os.path.isfile(key):
        return cert, key
    san = ",".join(san_list)
    cnf = os.path.join(state_dir, "tls.cnf")
    with open(cnf, "w") as fh:
        fh.write("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=host.local\n"
                 f"[ext]\nsubjectAltName={san}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n"
                 "extendedKeyUsage=serverAuth\n")
    # 825 days: the longest iPhones accept for a certificate
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "825",
                    "-config", cnf], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(key, 0o600)
    with open(names, "w") as fh:
        fh.write(san)
    return cert, key
