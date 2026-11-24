import json
import os
import tempfile
import unittest

from vsapp import turn

ICE = {"iceServers": [{"urls": ["stun:stun.cloudflare.com:3478"]},
                      {"urls": ["turn:turn.cloudflare.com:3478?transport=udp", "turns:turn.cloudflare.com:5349?transport=tcp"],
                       "username": "u123", "credential": "c456"}]}


class Fake:
    def __init__(self, code=200, body=None, raises=None):
        self.calls, self.code, self.body, self.raises = [], code, json.dumps(ICE).encode() if body is None else body, raises

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body))
        if self.raises:
            raise self.raises
        return self.code, self.body


class TurnClientTests(unittest.TestCase):
    def test_mint_request_shape_and_user_agent(self):
        h = Fake(); c = turn.TurnClient("KEYID", "SECRETTOKEN", http=h)
        out = c.mint(3600)
        m, url, hd, body = h.calls[0]
        self.assertEqual(m, "POST")
        self.assertEqual(url, "https://rtc.live.cloudflare.com/v1/turn/keys/KEYID/credentials/generate-ice-servers")
        self.assertEqual(hd["Authorization"], "Bearer SECRETTOKEN")
        self.assertNotIn("python", hd["User-Agent"].lower())          # Cloudflare's error 1010
        self.assertEqual(json.loads(body), {"ttl": 3600})
        self.assertEqual(turn.username_of(out), "u123")

    def test_single_object_answer_is_accepted(self):
        one = json.dumps({"iceServers": ICE["iceServers"][1]}).encode()
        self.assertEqual(turn.username_of(turn.TurnClient("k", "t", http=Fake(body=one)).mint()), "u123")

    def test_failures_never_carry_the_secret(self):
        for h in (Fake(code=403), Fake(body=b"{}"), Fake(body=b"nope"), Fake(raises=RuntimeError("tok SECRETTOKEN k KEYID"))):
            with self.assertRaises(turn.TurnError) as cx:
                turn.TurnClient("KEYID", "SECRETTOKEN", http=h).mint()
            self.assertNotIn("SECRETTOKEN", str(cx.exception)); self.assertNotIn("KEYID", str(cx.exception))

    def test_revoke(self):
        h = Fake(code=204, body=b""); c = turn.TurnClient("K", "T", http=h)
        self.assertTrue(c.revoke("u123"))
        self.assertTrue(h.calls[0][1].endswith("/credentials/u123/revoke"))
        self.assertFalse(c.revoke("../x")); self.assertFalse(c.revoke(""))
        self.assertFalse(turn.TurnClient("K", "T", http=Fake(code=500)).revoke("u"))
        self.assertFalse(turn.TurnClient("K", "T", http=Fake(raises=OSError())).revoke("u"))

    def test_for_mediamtx_gives_turn_urls_only(self):
        self.assertEqual(turn.for_mediamtx(ICE), [
            {"url": "turn:turn.cloudflare.com:3478?transport=udp", "username": "u123", "password": "c456"},
            {"url": "turns:turn.cloudflare.com:5349?transport=tcp", "username": "u123", "password": "c456"}])


class CredentialsFileTests(unittest.TestCase):
    def test_load_and_perms(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            self.assertIsNone(turn.load_credentials(p))
            with open(p, "w") as f:
                json.dump({"cloudflare_turn_key_id": "k", "cloudflare_turn_api_token": "t"}, f)
            os.chmod(p, 0o644); self.assertFalse(turn.file_private(p))
            os.chmod(p, 0o600); self.assertTrue(turn.file_private(p))
            self.assertEqual(turn.load_credentials(p), ("k", "t"))
            with open(p, "w") as f:
                f.write("{")
            self.assertIsNone(turn.load_credentials(p))


if __name__ == "__main__":
    unittest.main()
