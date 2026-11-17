"""Addresses where TVs, phones and computers can open the program (/watch). Shown on the iPad; no DNS needed for the IPs."""
import os
import socket
import subprocess
from typing import List, Tuple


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


def join_urls(port: int, ips: List[str]) -> List[str]:
    """The guests' camera page (https: browsers only allow the camera on a secure page)."""
    real = [ip for ip in ips if not ip.startswith("127.")]
    if port == 443:
        return ["https://host.local/film"] + [f"https://{ip}/film" for ip in real]
    return [f"https://{ip}:{port}/film" for ip in real] or [f"https://localhost:{port}/film"]


def ensure_cert(state_dir: str, ips: List[str]) -> Tuple[str, str]:
    """A self-signed certificate for host.local and these IPs, made once with openssl (guests tap through the warning).
    Made again only when the addresses change, so a guest who already accepted it is not asked again."""
    os.makedirs(state_dir, exist_ok=True)
    cert, key, names = (os.path.join(state_dir, f) for f in ("tls-cert.pem", "tls-key.pem", "tls-names.txt"))
    san = ",".join(["DNS:host.local", "DNS:localhost"] + [f"IP:{ip}" for ip in sorted(set(ips) | {"127.0.0.1"})])
    try:
        with open(names) as fh:
            if fh.read() == san and os.path.isfile(cert) and os.path.isfile(key):
                return cert, key
    except OSError:
        pass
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
