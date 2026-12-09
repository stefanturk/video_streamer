"""Addresses where TVs, phones and computers can open the program (/watch). Shown on the iPad; no DNS needed for the IPs."""
import os
import re
import socket
import subprocess
from typing import Callable, List, Optional, Tuple


SKIP_IFACES = ("lo", "docker", "br-", "veth", "virbr", "tailscale", "tun")      # not a network anyone films or watches on


def parse_networks(addr_out: str, default_dev: Optional[str]) -> List[dict]:
    """Every real IPv4 interface from `ip -4 -o addr show scope global`: [{"iface", "ip"}], the default-route interface's first
    (that is the network the Pi mostly lives on). Container bridges and loopback are skipped."""
    first: List[dict] = []; rest: List[dict] = []
    for line in addr_out.splitlines():
        m = re.match(r"\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
        if not m or m.group(1).startswith(SKIP_IFACES) or m.group(2).startswith("127."):
            continue
        (first if m.group(1) == default_dev else rest).append({"iface": m.group(1), "ip": m.group(2)})
    return first + rest


def parse_ips(addr_out: str, default_dev: Optional[str]) -> List[str]:
    return [n["ip"] for n in parse_networks(addr_out, default_dev)]


def wifi_name(iface: str) -> str:
    """The Wi-Fi network an interface is joined to (NetworkManager), or "" when unknown."""
    try:
        return subprocess.run(["nmcli", "-g", "GENERAL.CONNECTION", "dev", "show", iface], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def name_network(iface: str, ip: str, wifi: Callable[[str], str] = wifi_name) -> str:
    """What to call a network on the iPad: its Wi-Fi name; the wired one at the show is the the rig's router's; otherwise the interface."""
    if iface.startswith(("wl", "wlan")):
        return wifi(iface) or iface
    return "the rig's router" if ip.startswith("192.168.8.") else "Wired"


MAC_SKIP_IFACES = ("lo", "utun", "awdl", "llw", "bridge", "gif", "stf", "anpi", "ap", "vmenet", "vnic")   # loopback, VPNs, AirDrop, Internet-sharing bridges


def parse_mac_networks(ifconfig_out: str, ports: dict, default_dev: Optional[str]) -> List[dict]:
    """Every real IPv4 network of a Mac from `ifconfig`: [{"iface", "ip", "port"}] (port = the hardware port's name, e.g. "Wi-Fi"), the
    default-route interface's first. Loopback, VPN tunnels, AirDrop, link-local (169.254) and Internet-sharing bridges are skipped."""
    first: List[dict] = []; rest: List[dict] = []
    dev = ""
    for line in ifconfig_out.splitlines():
        m = re.match(r"([A-Za-z]+\d*):\s+flags=", line)
        if m:
            dev = m.group(1)
            continue
        m = re.match(r"\s+inet\s+(\d+\.\d+\.\d+\.\d+)\s", line)
        if not m or not dev or dev.startswith(MAC_SKIP_IFACES) or m.group(1).startswith(("127.", "169.254.")):
            continue
        (first if dev == default_dev else rest).append({"iface": dev, "ip": m.group(1), "port": ports.get(dev, "")})
    return first + rest


def wifi_name_mac(dev: str) -> str:
    """The Wi-Fi network a Mac interface is joined to, or "" (macOS may hide it, or it is not Wi-Fi)."""
    try:
        out = subprocess.run(["networksetup", "-getairportnetwork", dev], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.match(r"Current Wi-Fi Network:\s*(.+)$", out)
    return m.group(1).strip() if m else ""


def name_mac_network(iface: str, ip: str, port: str, wifi: Callable[[str], str] = wifi_name_mac) -> str:
    """What to call a Mac's network on the QR page: the rig's router when on its address, else the Wi-Fi name (or "Wi-Fi"), "Wired", or the interface."""
    if ip.startswith("192.168.8."):
        return "the rig's router"
    if port == "Wi-Fi":
        return wifi(iface) or "Wi-Fi"
    return "Wired" if port.startswith("Ethernet") else iface


def mac_networks() -> Optional[List[dict]]:
    """[{"iface", "ip", "name"}] for a Mac (no `ip` command), or None when `ifconfig` can't be read."""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
        hw = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True, timeout=3).stdout
        route = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    ports = {dev: port for port, dev in re.findall(r"Hardware Port:\s*(.+)\nDevice:\s*(\S+)", hw)}
    m = re.search(r"interface:\s*(\S+)", route)
    got = parse_mac_networks(out, ports, m.group(1) if m else None)
    return [{"iface": n["iface"], "ip": n["ip"], "name": name_mac_network(n["iface"], n["ip"], n["port"], lambda i: wifi_name_mac(i))} for n in got] or None


def networks() -> List[dict]:
    """[{"iface", "ip", "name"}] for every network this machine is on now (the Pi may be wired AND on a Wi-Fi), the default-route one first."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"], capture_output=True, text=True, timeout=3).stdout
        route = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(r"\bdev\s+(\S+)", route)
        got = parse_networks(out, m.group(1) if m else None)
    except (OSError, subprocess.SubprocessError):
        got = []
    if not got:                                                      # no `ip` (the Mac): every network it is on, named, from ifconfig
        mac = mac_networks()
        if mac:
            return mac
        got = [{"iface": "", "ip": ip} for ip in local_ips()]
    return [{**n, "name": name_network(n["iface"], n["ip"]) if n["iface"] else "This network"} for n in got]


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
    mac = mac_networks()
    if mac:
        return [n["ip"] for n in mac]
    ips: List[str] = []
    for probe in ("8.8.8.8",):                                      # the address the default route leaves from; no packet is sent by a UDP connect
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
    """The Viewer page on each of this machine's real addresses (never a name, never localhost): the QR codes and lists show these."""
    real = [ip for ip in ips if not ip.startswith("127.")]
    return [f"http://{ip}/watch" if port == 80 else f"http://{ip}:{port}/watch" for ip in real]


def join_urls(port: int, ips: List[str]) -> List[str]:
    """The guests' camera page (https: browsers only allow the camera on a secure page)."""
    real = [ip for ip in ips if not ip.startswith("127.")]
    return [f"https://{ip}/film" if port == 443 else f"https://{ip}:{port}/film" for ip in real]


def ensure_cert(state_dir: str, ips: List[str], hostname: Optional[str] = None) -> Tuple[str, str]:
    """A self-signed certificate for the Video Streamer server, this machine's own .local name and these IPs, made once with openssl (guests tap through the warning).
    Only ever ADDED to: an address seen before stays in it, so joining a second network adds that address and going back to the first
    does not make a new certificate (a guest who already accepted it is not asked again). Made again only when a new address appears."""
    os.makedirs(state_dir, exist_ok=True)
    cert, key, names = (os.path.join(state_dir, f) for f in ("tls-cert.pem", "tls-key.pem", "tls-names.txt"))
    want = ["DNS:localhost"] + ([f"DNS:{hostname}.local"] if hostname else []) + [f"IP:{ip}" for ip in sorted(set(ips) | {"127.0.0.1"})]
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
        fh.write("[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=Video Streamer\n"
                 f"[ext]\nsubjectAltName={san}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\n"
                 "extendedKeyUsage=serverAuth\n")
    # 825 days: the longest iPhones accept for a certificate
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "825",
                    "-config", cnf], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(key, 0o600)
    with open(names, "w") as fh:
        fh.write(san)
    return cert, key
