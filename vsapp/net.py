"""Addresses where TVs, phones and computers can open the program (/watch). Shown on the iPad; no DNS needed for the IPs."""
import socket
from typing import List


def local_ips() -> List[str]:
    """IPv4 addresses of this machine, the outgoing-route one first (no packet is sent by the UDP connect)."""
    ips: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.8.1", 9)); ips.append(s.getsockname()[0]); s.close()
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
