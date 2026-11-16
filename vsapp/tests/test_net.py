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


if __name__ == "__main__":
    unittest.main()
