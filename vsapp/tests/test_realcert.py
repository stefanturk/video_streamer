"""vsapp/realcert.py: a real certificate picked by name (SNI) for the guests' https page, with the self-signed one as the fallback."""
import json
import os
import socket
import ssl
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

from vsapp.app import App
from vsapp.net import ensure_cert
from vsapp.namecheck import NameCheck
from vsapp.realcert import RealCert, WARN_DAYS
from vsapp.registry import Registry
from vsapp.server import serve, serve_tls
from vsapp.tests.test_app import FakeAudio, FakeEngine

NAME = "guest.example.org"
# The real certificate is EC P-256 (proven here on OpenSSL 3, like the Pi). This Mac's system Python links LibreSSL 2.8, which cannot swap to an EC
# certificate in the SNI hook (handshake failure), so there the stand-in is RSA: the swap itself is what is tested.
KEY_TYPE = "rsa:2048" if ssl.OPENSSL_VERSION.startswith("LibreSSL") else "ec"
DAY = 86400.0


def make_cert(folder, cn, prefix):
    """A tiny self-signed certificate for CN (stands in for the real one); returns (cert, key)."""
    cert, key = os.path.join(folder, prefix + ".crt"), os.path.join(folder, prefix + ".key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", KEY_TYPE, "-nodes", "-keyout", key, "-out", cert,
                    "-days", "30", "-subj", f"/CN={cn}", "-addext", f"subjectAltName=DNS:{cn}"] + (["-pkeyopt", "ec_paramgen_curve:prime256v1"] if KEY_TYPE == "ec" else []),
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


class Clock:
    def __init__(self, t=1_800_000_000.0): self.t = t
    def __call__(self): return self.t


class RealCertTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cert, self.key = make_cert(self.dir, NAME, "real")
        self.clock = Clock()
        self.lines = []
        self.end = self.clock.t + 60 * DAY
        self.mk = lambda **k: RealCert(k.get("cert", self.cert), k.get("key", self.key), k.get("name", NAME), log=self.lines.append,
                                       clock=self.clock, end_date=lambda p: self.end)

    def test_it_is_off_unless_all_three_settings_are_given(self):
        for kw in ({"cert": ""}, {"key": ""}, {"name": ""}):
            rc = self.mk(**kw)
            self.assertFalse(rc.enabled); self.assertFalse(rc.usable()); self.assertIsNone(rc.view()); self.assertEqual("off", rc.state())
        self.assertEqual([], self.lines)                       # off says nothing

    def test_days_left_and_the_health_text(self):
        rc = self.mk()
        v = rc.view()
        self.assertEqual((60, "ok"), (v["days"], v["level"]))
        self.assertEqual(f"Guest certificate: {NAME}, expires in 60 days", v["text"])
        self.clock.t += 59.5 * DAY
        self.assertEqual("Guest certificate: " + NAME + ", expires in 0 days", rc.view()["text"])

    def test_it_turns_amber_at_twenty_days_and_red_when_it_has_ended(self):
        rc = self.mk()
        self.clock.t = self.end - (WARN_DAYS + 1) * DAY; self.assertEqual("ok", rc.view()["level"])
        self.clock.t = self.end - (WARN_DAYS - 1) * DAY
        v = rc.view(); self.assertEqual(("warn", True), (v["level"], rc.usable()))          # still in use while amber
        self.clock.t = self.end + 1
        v = rc.view(); self.assertEqual(("error", False), (v["level"], rc.usable()))         # ended: the self-signed one takes over
        self.assertIn("EXPIRED", v["text"])

    def test_a_missing_or_garbled_file_falls_back_and_says_so_once(self):
        rc = self.mk(cert=os.path.join(self.dir, "nope.crt"))
        self.assertEqual(("unreadable", False), (rc.state(), rc.usable())); self.assertEqual("error", rc.view()["level"])
        rc.usable(); rc.view(); self.clock.t += 120; rc.usable()
        self.assertEqual(1, len(self.lines)); self.assertNotIn(self.key, " ".join(self.lines))   # one line, and no key path or content
        bad = os.path.join(self.dir, "bad.crt"); open(bad, "w").write("not a certificate")
        rc = self.mk(cert=bad); self.assertEqual("unreadable", rc.state())
        rc = self.mk(key=self.cert); self.assertEqual("unreadable", rc.state())              # a key that is not the certificate's

    def test_a_renewed_file_is_picked_up_without_a_restart(self):
        rc = self.mk(); self.assertEqual(60, rc.view()["days"])
        make_cert(self.dir, NAME, "real")                      # same paths, new file
        self.clock.t += 61; self.end = self.clock.t + 90 * DAY   # a minute later the files are looked at again
        self.assertEqual(90, rc.view()["days"])

    def test_a_file_that_appears_later_is_used(self):
        late = os.path.join(self.dir, "late.crt")
        rc = self.mk(cert=late, key=os.path.join(self.dir, "late.key"))
        self.assertEqual("unreadable", rc.state())
        os.replace(self.cert, late); os.replace(self.key, os.path.join(self.dir, "late.key"))
        self.clock.t += 61
        self.assertTrue(rc.usable())


class SniHandshakeTests(unittest.TestCase):
    """The real thing: a TLS client asks for a name and we look at the certificate that comes back."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.self_cert, self.self_key = ensure_cert(self.dir, ["127.0.0.1"])
        self.cert, self.key = make_cert(self.dir, NAME, "real")
        self.der = lambda path: ssl.PEM_cert_to_DER_cert(open(path).read())
        self.lines = []

    def serve(self, **kw):
        rc = RealCert(kw.get("cert", self.cert), kw.get("key", self.key), kw.get("name", NAME), log=self.lines.append)
        self.app.real_cert = rc
        srv = serve_tls(self.app, 0, self.self_cert, self.self_key, host="127.0.0.1", real=rc)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def peer(self, port, sni):
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s, ctx.wrap_socket(s, server_hostname=sni) as t:
            return t.getpeercert(binary_form=True)

    def test_the_real_name_gets_the_real_certificate_and_everything_else_the_self_signed_one(self):
        port = self.serve()
        self.assertEqual(self.der(self.cert), self.peer(port, NAME))
        self.assertEqual(self.der(self.cert), self.peer(port, NAME.upper()))                 # names are not case sensitive
        self.assertEqual(self.der(self.self_cert), self.peer(port, "127.0.0.1"))             # by address: unchanged
        self.assertEqual(self.der(self.self_cert), self.peer(port, "other.example.org"))
        self.assertEqual(self.der(self.self_cert), self.peer(port, None))                    # no name asked at all

    def test_a_bad_real_file_never_stops_the_server(self):
        port = self.serve(cert=os.path.join(self.dir, "missing.crt"))
        self.assertEqual(self.der(self.self_cert), self.peer(port, NAME))
        self.assertEqual(1, len(self.lines))

    def test_with_the_settings_empty_nothing_changes(self):
        port = self.serve(name="")
        self.assertEqual(self.der(self.self_cert), self.peer(port, NAME))
        self.assertEqual([], self.lines)

    def test_an_expired_real_certificate_is_not_handed_out(self):
        rc = RealCert(self.cert, self.key, NAME, log=self.lines.append, end_date=lambda p: 1.0)    # ended long ago
        self.app.real_cert = rc
        srv = serve_tls(self.app, 0, self.self_cert, self.self_key, host="127.0.0.1", real=rc); self.addCleanup(srv.shutdown)
        self.assertEqual(self.der(self.self_cert), self.peer(srv.server_address[1], NAME))
        self.assertTrue(any("EXPIRED" in l for l in self.lines))


class AddressesAndHealthTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.app.tls_port = 443; self.app.public_port = 80; self.app.s["film_code"] = "ilovetone"
        self.srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        import vsapp.net as net
        old = net.networks, net.local_ips
        net.networks = lambda: [{"iface": "eth0", "ip": "192.168.8.161", "name": "the rig's router"}]
        net.local_ips = lambda: ["192.168.8.161"]
        self.addCleanup(lambda: (setattr(net, "networks", old[0]), setattr(net, "local_ips", old[1])))
        self.cert, self.key = make_cert(self.dir, NAME, "real")
        self.clock = Clock(); self.end = self.clock.t + 60 * DAY
        self.app.name_check = NameCheck(resolver=lambda name, ip, iface: [ip], sync=True)     # the network's DNS knows the name (test_namecheck covers the other cases)

    def real(self, name=NAME, cert=None):
        self.app.real_cert = RealCert(cert or self.cert, self.key, name, log=lambda m: None, clock=self.clock, end_date=lambda p: self.end)

    def addr(self, headers=None):
        req = urllib.request.Request(self.base + "/api/addresses?room=1", headers=headers or {})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    def test_without_the_setting_the_links_are_exactly_as_before(self):
        a = self.addr(); n = a["networks"][0]
        self.assertEqual("http://192.168.8.161/video?code=ilovetone", n["video"])
        self.assertNotIn("named", n); self.assertEqual("", a["guest_name"]); self.assertEqual("", a["guest_cert"])
        self.assertEqual(["https://192.168.8.161/film?code=ilovetone"], a["join"])

    def test_with_the_setting_the_qr_and_links_use_the_name_and_the_ip_stays_as_the_second_line(self):
        self.real()
        a = self.addr(); n = a["networks"][0]
        self.assertEqual(f"https://{NAME}/video?code=ilovetone", n["named"]["video"])
        self.assertEqual(f"https://{NAME}/film?code=ilovetone", n["named"]["film"])
        self.assertEqual(f"https://{NAME}/join?code=ilovetone", n["named"]["join"])
        self.assertTrue(n["named"]["watch"].startswith(f"https://{NAME}/watch"))
        self.assertEqual("http://192.168.8.161/video?code=ilovetone", n["video"])           # the IP link is still there
        self.assertEqual([f"https://{NAME}/film?code=ilovetone", "https://192.168.8.161/film?code=ilovetone"], a["join"])
        self.assertEqual(NAME, a["guest_name"]); self.assertIn("expires in 60 days", a["guest_cert"])

    def test_a_port_other_than_443_is_kept_in_the_named_links(self):
        self.real(); self.app.tls_port = 9443
        self.assertEqual(f"https://{NAME}:9443/film?code=ilovetone", self.addr()["networks"][0]["named"]["film"])

    def test_a_bad_or_expired_certificate_goes_back_to_the_ip_links(self):
        self.real(cert=os.path.join(self.dir, "missing.crt"))
        a = self.addr(); self.assertNotIn("named", a["networks"][0]); self.assertEqual("", a["guest_name"])
        self.assertIn("cannot be read", a["guest_cert"])                                    # but the health text still says why
        self.real(); self.clock.t = self.end + 1
        a = self.addr(); self.assertNotIn("named", a["networks"][0]); self.assertIn("EXPIRED", a["guest_cert"])

    def test_the_internet_door_is_refused_the_control_rooms_address_page(self):
        self.real()
        with self.assertRaises(urllib.error.HTTPError) as cm:                                # a tunnel request never reaches the plain door
            self.addr({"CF-Ray": "abc123"})
        self.assertEqual(403, cm.exception.code)

    def test_the_health_chip_is_quiet_until_twenty_days_then_amber_then_red(self):
        self.real()
        self.assertEqual([], [w for w in self.app.rig_health()["warn"] if "certificate" in w])
        self.clock.t = self.end - 10 * DAY
        self.assertEqual(1, len([w for w in self.app.rig_health()["warn"] if "guest certificate" in w and "10 days" in w]))
        self.clock.t = self.end + 5
        self.assertTrue(any("EXPIRED" in w for w in self.app.rig_health()["warn"]))

    def test_the_guest_page_trusts_the_real_name_as_the_show_network(self):
        page = open(os.path.join(os.path.dirname(__file__), "..", "ui", "video.html")).read()
        self.assertIn("r.guest_name && location.hostname.toLowerCase() === r.guest_name", page)

    def test_the_stream_sheet_shows_the_named_qr_with_the_ip_link_underneath(self):
        page = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")).read()
        self.assertIn("nm.video", page); self.assertIn("If that doesn't open", page); self.assertIn("r.guest_cert", page)


if __name__ == "__main__":
    unittest.main()
