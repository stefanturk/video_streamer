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


class AddressTests(unittest.TestCase):
    ADDR = ("2: eth0    inet 192.168.8.161/24 brd 192.168.8.255 scope global dynamic noprefixroute eth0\n"
            "3: wlan0    inet 192.168.68.77/24 brd 192.168.68.255 scope global dynamic noprefixroute wlan0\n"
            "4: docker0    inet 172.17.0.1/16 scope global docker0\n")

    def test_every_real_interface_address_is_found_and_the_default_route_one_is_first(self):
        from vsapp.net import parse_ips
        self.assertEqual(["192.168.8.161", "192.168.68.77"], parse_ips(self.ADDR, "eth0"))
        self.assertEqual(["192.168.68.77", "192.168.8.161"], parse_ips(self.ADDR, "wlan0"))
        self.assertEqual(["192.168.8.161", "192.168.68.77"], parse_ips(self.ADDR, None))

    def test_container_bridges_and_loopback_are_not_offered(self):
        from vsapp.net import parse_ips
        self.assertNotIn("172.17.0.1", parse_ips(self.ADDR, "eth0"))
        self.assertEqual([], parse_ips("1: lo    inet 127.0.0.1/8 scope host lo\n", None))

    def test_a_new_address_is_added_to_the_certificate_without_dropping_the_old_ones(self):
        import subprocess, tempfile
        from vsapp.net import ensure_cert
        d = tempfile.mkdtemp()
        cert, _ = ensure_cert(d, ["192.168.8.161"])
        ensure_cert(d, ["192.168.68.77"])                           # the Pi joined a second network
        text = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-text"], capture_output=True, text=True).stdout
        self.assertIn("192.168.8.161", text); self.assertIn("192.168.68.77", text)

    def test_going_back_to_a_known_address_does_not_make_a_new_certificate(self):
        import os, tempfile
        from vsapp.net import ensure_cert
        d = tempfile.mkdtemp()
        cert, _ = ensure_cert(d, ["192.168.8.161"]); ensure_cert(d, ["192.168.68.77"]); t = os.path.getmtime(cert)
        ensure_cert(d, ["192.168.8.161"])                           # back on the first network only
        self.assertEqual(t, os.path.getmtime(cert))

    def test_the_certificate_also_names_the_pi_s_own_mdns_name(self):
        import subprocess, tempfile
        from vsapp.net import ensure_cert
        cert, _ = ensure_cert(tempfile.mkdtemp(), ["10.0.0.5"], hostname="raspberrypi")
        self.assertIn("DNS:raspberrypi.local", subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-text"], capture_output=True, text=True).stdout)


class NetworkListTests(unittest.TestCase):
    ADDR = AddressTests.ADDR

    def test_each_network_is_listed_with_its_interface_and_the_default_route_first(self):
        from vsapp.net import parse_networks
        got = parse_networks(self.ADDR, "eth0")
        self.assertEqual([("eth0", "192.168.8.161"), ("wlan0", "192.168.68.77")], [(n["iface"], n["ip"]) for n in got])
        self.assertEqual("wlan0", parse_networks(self.ADDR, "wlan0")[0]["iface"])

    def test_networks_are_named_by_the_wifi_name_or_as_the_party_machine_when_wired_there(self):
        from vsapp.net import name_network
        self.assertEqual("HomeNet", name_network("wlan0", "192.168.68.77", lambda i: "HomeNet"))
        self.assertEqual("the rig's router", name_network("eth0", "192.168.8.161", lambda i: ""))
        self.assertEqual("Wired", name_network("eth0", "10.0.0.5", lambda i: ""))
        self.assertEqual("wlan0", name_network("wlan0", "10.0.0.5", lambda i: ""))             # Wi-Fi with no name known: the interface


if __name__ == "__main__":
    unittest.main()
