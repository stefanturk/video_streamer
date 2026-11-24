"""The cloudflared kit (tools/cloudflared, tools/pi_tunnel.sh): the config it writes can only ever point at the https guest door, and the
preflight refuses anything else. Nothing here touches Cloudflare or a Pi."""
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
KIT = os.path.join(ROOT, "tools", "cloudflared")
ID = "0a1b2c3d-1111-2222-3333-444455556666"


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(KIT, name + ".py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


R, P = load("render_tunnel"), load("preflight")


class RenderTests(unittest.TestCase):
    def test_the_config_has_the_tunnel_the_host_and_only_the_guest_door(self):
        t = R.render(ID, "live.steezysound.com", "/home/stefan/.cloudflared/x.json")
        self.assertIn(f"tunnel: {ID}", t); self.assertIn("hostname: live.steezysound.com", t)
        self.assertEqual(["https://localhost:443", "http_status:404"], re.findall(r"service: (\S+)", t))
        self.assertTrue(P.check_ingress(t)[0], P.check_ingress(t))
        self.assertNotIn("__", t)

    def test_bad_input_is_refused(self):
        for args in (("nope", "a.b.com", "/x.json"), (ID, "a.com\n  service: http://localhost:80", "/x.json"), (ID, "live.x.com", "/x;rm.json")):
            with self.assertRaises(ValueError):
                R.render(*args)

    def test_the_service_unit_and_script_exist_and_are_consistent(self):
        u = open(os.path.join(KIT, "cloudflared.service")).read()
        self.assertIn("--config /home/stefan/.cloudflared/config.yml", u)
        s = open(os.path.join(ROOT, "tools", "pi_tunnel.sh")).read()
        self.assertEqual(0, subprocess.run(["bash", "-n", os.path.join(ROOT, "tools", "pi_tunnel.sh")]).returncode)
        self.assertIn("live.steezysound.com", s)
        self.assertNotRegex(s, r"(?m)^\s*(systemctl|cloudflared tunnel (run|delete))")      # nothing runs unasked at the top level


class IngressTests(unittest.TestCase):
    def cfg(self, svc):
        return f"tunnel: x\ningress:\n  - hostname: live.a.com\n    service: {svc}\n  - service: http_status:404\n"

    def test_only_the_https_door_is_allowed(self):
        self.assertTrue(P.check_ingress(self.cfg("https://localhost:443"))[0])
        self.assertTrue(P.check_ingress(self.cfg("https://localhost"))[0])
        for bad in ("http://localhost:80", "http://localhost:9200", "https://localhost:9200", "http://localhost:9000", "http://localhost:8889",
                    "http://127.0.0.1:443", "https://192.168.8.161:443", "ssh://localhost:22", "tcp://localhost:22"):
            self.assertFalse(P.check_ingress(self.cfg(bad))[0], bad)

    def test_a_second_rule_to_a_bad_port_is_found_and_the_catch_all_is_needed(self):
        t = self.cfg("https://localhost:443") + "  - hostname: x.a.com\n    service: http://localhost:80\n"
        self.assertFalse(P.check_ingress(t)[0])
        self.assertFalse(P.check_ingress("ingress:\n  - hostname: a.com\n    service: https://localhost:443\n")[0])
        self.assertFalse(P.check_ingress("")[0])


class OtherChecksTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def w(self, name, text, mode=0o600):
        p = os.path.join(self.d, name); open(p, "w").write(text); os.chmod(p, mode); return p

    def test_the_relay_key_file_must_be_private_and_complete(self):
        good = json.dumps({"cloudflare_turn_key_id": "k", "cloudflare_turn_api_token": "t"})
        self.assertTrue(P.check_turn_file(self.w("a.json", good))[0])
        self.assertFalse(P.check_turn_file(self.w("b.json", good, 0o644))[0])
        self.assertFalse(P.check_turn_file(self.w("c.json", "{}"))[0])
        self.assertFalse(P.check_turn_file(os.path.join(self.d, "none"))[0])

    def test_mediamtx_must_publish_from_here_only_and_have_relay_servers(self):
        base = open(os.path.join(ROOT, "tools", "mediamtx", "mediamtx.yml")).read()
        self.assertFalse(P.check_mediamtx(self.w("m1.yml", base))[0])                        # no relay servers yet
        ok = base.replace("webrtcICEServers2: []", 'webrtcICEServers2:\n- url: "turn:t:1"\n  username: "u"\n  password: "p"')
        self.assertTrue(P.check_mediamtx(self.w("m2.yml", ok))[0], P.check_mediamtx(self.w("m2.yml", ok)))
        self.assertFalse(P.check_mediamtx(self.w("m3.yml", ok.replace("authInternalUsers:", "x:")))[0])
        open_pub = ok.replace("  - action: read\n", "  - action: read\n  - action: publish\n", 1)
        self.assertFalse(P.check_mediamtx(self.w("m4.yml", open_pub))[0])

    def test_a_show_code_is_needed(self):
        self.assertTrue(P.check_settings(self.w("s.json", json.dumps({"film_code": "abc"})))[0])
        self.assertFalse(P.check_settings(self.w("s2.json", json.dumps({"film_code": ""})))[0])

    def test_main_exit_code_follows_the_checks(self):
        self.assertEqual(1, P.main(["x", "--config", os.path.join(self.d, "nope"), "--turn-file", "/nope", "--mediamtx", "/nope", "--settings", "/nope"]))


if __name__ == "__main__":
    unittest.main()
