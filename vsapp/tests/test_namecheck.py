"""vsapp/namecheck.py: the named guest link goes first only when the network's own DNS gives the name this machine's address."""
import json
import os
import socket
import struct
import tempfile
import threading
import unittest
import urllib.request

from vsapp.app import App
from vsapp.namecheck import NameCheck, ask, build_query, parse_a
from vsapp.registry import Registry
from vsapp.server import serve
from vsapp.tests.test_app import FakeAudio, FakeEngine
from vsapp.tests.test_realcert import NAME, DAY, Clock, RealCert, make_cert

IP = "192.168.8.161"
NETS = [{"iface": "eth0", "ip": IP, "name": "the rig's router"}]


def answer(query: bytes, addrs):
    """A DNS reply to `query` with these A records."""
    qid = struct.unpack(">H", query[:2])[0]
    head = struct.pack(">HHHHHH", qid, 0x8180, 1, len(addrs), 0, 0)
    q = query[12:]
    rrs = b"".join(b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(a) for a in addrs)
    return head + q + rrs


class FakeDns:
    """A DNS server on localhost: replies with `addrs`, or stays silent when addrs is None."""
    def __init__(self, addrs):
        self.addrs = addrs
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.sock.bind(("127.0.0.1", 0)); self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]; self.stop = False
        self.asked = []
        self.t = threading.Thread(target=self.run, daemon=True); self.t.start()

    def run(self):
        while not self.stop:
            try:
                q, frm = self.sock.recvfrom(512)
            except OSError:
                continue
            self.asked.append(q)
            if self.addrs is not None:
                self.sock.sendto(answer(q, self.addrs), frm)

    def close(self):
        self.stop = True; self.t.join(); self.sock.close()


class PacketTests(unittest.TestCase):
    def test_question_and_answer_round_trip(self):
        q = build_query(NAME, 77)
        self.assertEqual(["10.0.0.5", "10.0.0.6"], parse_a(answer(q, ["10.0.0.5", "10.0.0.6"]), 77))
        self.assertIsNone(parse_a(answer(q, ["10.0.0.5"]), 78))              # someone else's answer
        self.assertEqual([], parse_a(answer(q, []), 77))
        self.assertIsNone(parse_a(b"junk", 77))

    def test_no_such_name_is_an_empty_answer(self):
        q = build_query(NAME, 5)
        reply = bytearray(answer(q, [])); reply[3] |= 3                       # NXDOMAIN
        self.assertEqual([], parse_a(bytes(reply), 5))


class AskTests(unittest.TestCase):
    def test_a_server_that_answers(self):
        d = FakeDns([IP]); self.addCleanup(d.close)
        self.assertEqual([IP], ask(NAME, "127.0.0.1", port=d.port, timeout=1))

    def test_a_server_that_stays_silent_times_out(self):
        d = FakeDns(None); self.addCleanup(d.close)
        self.assertIsNone(ask(NAME, "127.0.0.1", port=d.port, timeout=0.3))


class StatusTests(unittest.TestCase):
    def check(self, resolver, clock=None):
        return NameCheck(resolver=resolver, clock=clock or Clock(), sync=True)

    def test_the_network_gives_this_machines_address(self):
        self.assertEqual({IP: "ok"}, self.check(lambda n, ip, i: [ip]).status(NAME, NETS))

    def test_the_network_gives_another_address(self):
        c = self.check(lambda n, ip, i: ["192.168.8.99"])
        self.assertEqual({IP: "wrong"}, c.status(NAME, NETS)); self.assertIn("wrong address", c.hint(NAME, NETS))

    def test_no_answer(self):
        c = self.check(lambda n, ip, i: None)
        self.assertEqual({IP: "none"}, c.status(NAME, NETS))
        self.assertEqual(f"{NAME} is not set up on this network (the router needs the name): using the IP link", c.hint(NAME, NETS))

    def test_no_name_set_asks_nothing(self):
        asked = []
        c = self.check(lambda n, ip, i: asked.append(n))
        self.assertEqual({}, c.status("", NETS)); self.assertEqual("", c.hint("", NETS)); self.assertEqual([], asked)

    def test_the_answer_is_kept_for_30_seconds_then_asked_again(self):
        clock, asked = Clock(), []
        c = self.check(lambda n, ip, i: asked.append(n) or [ip], clock)
        c.status(NAME, NETS); c.status(NAME, NETS); self.assertEqual(1, len(asked))
        clock.t += 31; c.status(NAME, NETS); self.assertEqual(2, len(asked))

    def test_until_answered_it_is_unknown_and_never_blocks(self):
        gate = threading.Event()
        c = NameCheck(resolver=lambda n, ip, i: (gate.wait(5), [ip])[1])      # background mode
        self.assertEqual({IP: "unknown"}, c.status(NAME, NETS))               # returns at once
        self.assertEqual("", c.hint(NAME, NETS))                              # no hint while unknown
        gate.set()
        for _ in range(100):
            if c.status(NAME, NETS)[IP] == "ok":
                break
            threading.Event().wait(0.05)
        self.assertEqual("ok", c.status(NAME, NETS)[IP])


class LinksTests(unittest.TestCase):
    def setUp(self):
        import vsapp.net as net
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.app.tls_port = 443; self.app.public_port = 80; self.app.s["film_code"] = "ilovetone"
        self.srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        old = net.networks, net.local_ips
        net.networks = lambda: list(NETS); net.local_ips = lambda: [IP]
        self.addCleanup(lambda: (setattr(net, "networks", old[0]), setattr(net, "local_ips", old[1])))
        cert, key = make_cert(self.dir, NAME, "real"); clock = Clock()
        self.app.real_cert = RealCert(cert, key, NAME, log=lambda m: None, clock=clock, end_date=lambda p: clock.t + 60 * DAY)

    def addr(self):
        with urllib.request.urlopen(self.base + "/api/addresses?room=1", timeout=5) as r:
            return json.loads(r.read())

    def test_when_the_network_knows_the_name_it_goes_first(self):
        self.app.name_check = NameCheck(resolver=lambda n, ip, i: [ip], sync=True)
        a = self.addr()
        self.assertEqual(f"https://{NAME}/film?code=ilovetone", a["join"][0]); self.assertIn("named", a["networks"][0])
        self.assertNotIn("not set up", " ".join(self.app.rig_health()["warn"]))

    def test_when_the_network_does_not_the_ip_link_goes_first_and_the_health_line_says_why(self):
        for got in (None, ["192.168.8.99"]):
            self.app.name_check = NameCheck(resolver=lambda n, ip, i, g=got: g, sync=True); self.app._nn_at = 0
            a = self.addr()
            self.assertEqual([f"https://{IP}/film?code=ilovetone"], a["join"])
            self.assertNotIn("named", a["networks"][0]); self.assertEqual({}, a["named"])
            self.assertEqual(f"https://{IP}/film?code=ilovetone", a["networks"][0]["join"])
            self.assertTrue(any(NAME in w and "IP link" in w for w in self.app.rig_health()["warn"]), got)

    def test_without_a_real_name_nothing_is_asked(self):
        asked = []
        self.app.real_cert = None
        self.app.name_check = NameCheck(resolver=lambda n, ip, i: asked.append(n), sync=True)
        a = self.addr(); self.assertEqual([f"https://{IP}/film?code=ilovetone"], a["join"])
        self.assertEqual([], [w for w in self.app.rig_health()["warn"] if "IP link" in w]); self.assertEqual([], asked)


if __name__ == "__main__":
    unittest.main()
