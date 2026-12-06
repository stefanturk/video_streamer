"""The desk's channel names, so a set's WAVs say "11 KICK.wav" (2026-11-25).

The Ui24R's web page talks to the mixer over a web socket at ws://<mixer>/socket.io/1/websocket. On connecting the mixer
sends its whole state, one `SETS^<path>^<value>` or `SETD^...` per line; an input's name is `SETS^i.<n>.name^KICK` with n from 0
(checked live from the Pi, 2026-11-25). This only listens for a few seconds and never sends a change. A channel nobody named comes
as an empty value and is left out (setnames then uses the desk's own "CH 4")."""
import base64
import os
import re
import socket
import time
from typing import Callable, Dict, List, Optional, Tuple

from .setnames import FIRST_INPUT_USB, LAST_INPUT_USB

DESK = "192.168.8.200"
LISTEN_S = 3.0                 # the full state arrives within about a second of connecting
_NAME = re.compile(rb"SETS\^i\.(\d+)\.name\^([^\n\r]*)")


def frames(buf: bytes) -> Tuple[List[bytes], bytes]:
    """Whole web-socket frames (server to client: never masked) out of `buf`, and what is left for the next read."""
    out = []
    while len(buf) >= 2:
        n, i = buf[1] & 127, 2
        if n == 126:
            if len(buf) < 4:
                break
            n, i = int.from_bytes(buf[2:4], "big"), 4
        elif n == 127:
            if len(buf) < 10:
                break
            n, i = int.from_bytes(buf[2:10], "big"), 10
        if len(buf) < i + n:
            break
        out.append(buf[i:i + n]); buf = buf[i + n:]
    return out, buf


def parse_names(data: bytes) -> Dict[int, str]:
    """{mixer input (1-based): name} for every named input in `data`; the last value of each wins."""
    got: Dict[int, str] = {}
    for m in _NAME.finditer(data):
        n, v = int(m.group(1)) + 1, m.group(2).decode("utf-8", "replace").strip()
        if v:
            got[n] = v
        else:
            got.pop(n, None)
    return got


def usb_names(inputs: Dict[int, str]) -> Dict[int, str]:
    """{mixer input: name} -> {USB channel: name} for the inputs the USB carries (USB 11-32 = inputs 1-22)."""
    span = LAST_INPUT_USB - FIRST_INPUT_USB + 1
    return {FIRST_INPUT_USB + i - 1: v for i, v in inputs.items() if 1 <= i <= span}


def read_names(host: str = DESK, connect: Callable = socket.create_connection, wait_s: float = LISTEN_S,
               timeout: float = 3.0) -> Optional[Dict[int, str]]:
    """The desk's input names, or None when the mixer can't be reached or isn't a Ui24 (never raises)."""
    try:
        s = connect((host, 80), timeout=timeout)
    except OSError:
        return None
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /socket.io/1/websocket HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = s.recv(4096)
            if not d:
                return None
            buf += d
            if len(buf) > 65536:
                return None
        head, buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            return None
        data = b""
        end = time.monotonic() + wait_s
        while True:
            got, buf = frames(buf)
            data += b"\n".join(got) + b"\n"
            if time.monotonic() >= end and wait_s > 0:
                break
            try:
                d = s.recv(65536)
            except socket.timeout:
                break
            if not d:
                break
            buf += d
        return parse_names(data)
    except OSError:
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass
