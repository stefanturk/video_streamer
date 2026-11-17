import unittest

from vsapp.net import watch_urls


class WatchUrlTests(unittest.TestCase):
    def test_behind_nginx_on_port_80_names_come_first(self):
        self.assertEqual(watch_urls(80, ["192.168.8.161"]),
                         ["http://watch.lan", "http://host.local/watch", "http://192.168.8.161/watch"])

    def test_dev_port_uses_ip_and_port_only(self):
        self.assertEqual(watch_urls(9200, ["10.0.0.5", "127.0.0.1"]), ["http://10.0.0.5:9200/watch"])

    def test_no_ips_still_gives_localhost(self):
        self.assertEqual(watch_urls(9200, []), ["http://localhost:9200/watch"])


class JoinTests(unittest.TestCase):
    def test_join_urls_use_the_name_on_443_and_ip_port_otherwise(self):
        from vsapp.net import join_urls
        self.assertEqual(["https://host.local/film", "https://192.168.8.161/film"], join_urls(443, ["192.168.8.161", "127.0.0.1"]))
        self.assertEqual(["https://10.0.0.5:9443/film"], join_urls(9443, ["10.0.0.5"]))

    def test_the_certificate_is_made_once_and_again_when_the_address_changes(self):
        import os, subprocess, tempfile
        from vsapp.net import ensure_cert
        d = tempfile.mkdtemp()
        cert, key = ensure_cert(d, ["10.0.0.5"])
        text = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-text"], capture_output=True, text=True).stdout
        self.assertIn("DNS:host.local", text); self.assertIn("10.0.0.5", text)
        t = os.path.getmtime(cert)
        self.assertEqual((cert, key), ensure_cert(d, ["10.0.0.5"]))
        self.assertEqual(t, os.path.getmtime(cert))                 # same address: the same certificate (no new warning)
        ensure_cert(d, ["10.0.0.9"])
        text = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-text"], capture_output=True, text=True).stdout
        self.assertIn("10.0.0.9", text)


if __name__ == "__main__":
    unittest.main()
