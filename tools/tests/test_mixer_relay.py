"""tools/mixer_relay.py: the home network reaches the mixer (192.168.8.200, the rig's router side only) through the Pi's :8200.
It pipes bytes both ways, so the mixer page's websocket works without the relay knowing anything about HTTP."""
import os
import socket
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mixer_relay


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def recv_until(sock, want, timeout=3.0):
    sock.settimeout(timeout); buf = b""
    while want not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


class Target:
    """A fake mixer: answers an upgrade request, then echoes every later message back with 'echo:' in front."""

    def __init__(self):
        self.srv = socket.socket(); self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0)); self.srv.listen(5); self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(c,), daemon=True).start()

    def one(self, c):
        with c:
            req = recv_until(c, b"\r\n\r\n")
            if b"Upgrade: websocket" in req:
                c.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
                while True:
                    d = c.recv(4096)
                    if not d:
                        return
                    c.sendall(b"echo:" + d)
            else:
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nmixer")

    def close(self):
        self.srv.close()


class RelayTests(unittest.TestCase):
    def start_relay(self, to_port):
        port = free_port()
        relay = mixer_relay.Relay(("127.0.0.1", port), ("127.0.0.1", to_port), connect_timeout=1.0)
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        self.addCleanup(relay.close)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close(); break
            except OSError:
                time.sleep(0.02)
        return port

    def test_a_page_request_comes_back_through_the_relay(self):
        t = Target(); self.addCleanup(t.close)
        port = self.start_relay(t.port)
        with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
            c.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            self.assertTrue(recv_until(c, b"mixer").endswith(b"mixer"))

    def test_a_websocket_keeps_talking_both_ways_after_the_upgrade(self):
        t = Target(); self.addCleanup(t.close)
        port = self.start_relay(t.port)
        with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
            c.sendall(b"GET /socket.io/ HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n")
            self.assertIn(b"101", recv_until(c, b"\r\n\r\n"))
            for msg in (b"fader1=0.5", b"mute2=1"):
                c.sendall(msg)
                self.assertEqual(recv_until(c, msg), b"echo:" + msg)

    def test_an_unreachable_mixer_closes_the_client_and_the_relay_keeps_working(self):
        dead = free_port()                                  # nothing listens here
        port = self.start_relay(dead)
        with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
            c.settimeout(3)
            self.assertEqual(c.recv(10), b"")               # closed, not hung
        with socket.create_connection(("127.0.0.1", port), timeout=3) as c:   # still accepting
            c.settimeout(3); self.assertEqual(c.recv(10), b"")

    def test_addresses_parse(self):
        self.assertEqual(mixer_relay.addr("0.0.0.0:8200"), ("0.0.0.0", 8200))
        self.assertEqual(mixer_relay.addr("192.168.8.200:80"), ("192.168.8.200", 80))


if __name__ == "__main__":
    unittest.main()
