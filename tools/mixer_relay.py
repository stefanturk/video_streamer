#!/usr/bin/env python3
"""Let the home network reach the mixer mixer, which only lives on the the rig's router side (192.168.8.200).

Runs on the Pi as video_mixer_relay.service (installed by tools/pi_install.sh). The Pi has both networks, so
http://<the Pi's Wi-Fi address>:8200 is the mixer's own page. It is a plain TCP relay: bytes go both ways untouched,
so the mixer page's websocket (faders, meters) works the same as on the the rig's router Wi-Fi.

    python3 mixer_relay.py --listen 0.0.0.0:8200 --to 192.168.8.200:80
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading

CHUNK = 65536


def addr(text: str) -> tuple:
    host, _, port = text.rpartition(":")
    return host, int(port)


def _pipe(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(CHUNK)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:                    # one side ended: end both, so neither thread hangs on a half-open socket
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Relay:
    def __init__(self, listen: tuple, to: tuple, connect_timeout: float = 5.0):
        self.to, self.connect_timeout = to, connect_timeout
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(listen)
        self.srv.listen(64)

    def serve_forever(self) -> None:
        while True:
            try:
                client, peer = self.srv.accept()
            except OSError:
                return              # closed
            threading.Thread(target=self._one, args=(client, peer), daemon=True).start()

    def _one(self, client: socket.socket, peer) -> None:
        try:
            upstream = socket.create_connection(self.to, timeout=self.connect_timeout)
        except OSError as e:
            print("%s: mixer %s:%d unreachable (%s)" % (peer[0], self.to[0], self.to[1], e), flush=True)
            client.close()
            return
        upstream.settimeout(None)
        for s in (client, upstream):
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        print("%s: connected" % peer[0], flush=True)
        back = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
        back.start()
        _pipe(client, upstream)
        back.join()
        client.close(); upstream.close()

    def close(self) -> None:
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.srv.close()


def main(argv: list) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--listen", default="0.0.0.0:8200")
    p.add_argument("--to", default="192.168.8.200:80")
    a = p.parse_args(argv)
    relay = Relay(addr(a.listen), addr(a.to))
    print("mixer relay: %s -> %s" % (a.listen, a.to), flush=True)
    relay.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
