import unittest

from vsapp.net import watch_urls


class WatchUrlTests(unittest.TestCase):
    def test_on_port_80_it_is_the_real_address_and_never_a_name(self):
        self.assertEqual(watch_urls(80, ["192.168.8.161"]), ["http://192.168.8.161/watch"])

    def test_dev_port_uses_ip_and_port_only(self):
        self.assertEqual(watch_urls(9200, ["10.0.0.5", "127.0.0.1"]), ["http://10.0.0.5:9200/watch"])

    def test_no_ips_gives_nothing_rather_than_localhost(self):
        self.assertEqual(watch_urls(9200, []), [])


class JoinTests(unittest.TestCase):
    def test_join_urls_are_the_real_address_with_a_port_unless_443(self):
        from vsapp.net import join_urls
        self.assertEqual(["https://192.168.8.161/film"], join_urls(443, ["192.168.8.161", "127.0.0.1"]))
        self.assertEqual(["https://10.0.0.5:9443/film"], join_urls(9443, ["10.0.0.5"]))

    def test_the_certificate_is_made_once_and_again_when_the_address_changes(self):
        import os, subprocess, tempfile
        from vsapp.net import ensure_cert
        d = tempfile.mkdtemp()
        cert, key = ensure_cert(d, ["10.0.0.5"])
        text = subprocess.run(["openssl", "x509", "-in", cert, "-noout", "-text"], capture_output=True, text=True).stdout
        self.assertNotIn(".lan", text); self.assertIn("10.0.0.5", text)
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


class MacNetworkTests(unittest.TestCase):
    IFCONFIG = ("lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n\tinet 127.0.0.1 netmask 0xff000000\n"
                "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n\tether 5a:a1:6a:cc:d5:fe\n\tinet6 fe80::1%en0 prefixlen 64\n"
                "\tinet 192.168.8.104 netmask 0xffffff00 broadcast 192.168.8.255\n"
                "en1: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n\tinet 192.168.68.40 netmask 0xffffff00 broadcast 192.168.68.255\n"
                "en5: flags=8863<UP> mtu 1500\n\tinet 169.254.7.7 netmask 0xffff0000 broadcast 169.254.255.255\n"
                "utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380\n\tinet 10.9.0.2 --> 10.9.0.2 netmask 0xffffffff\n"
                "bridge100: flags=8863<UP> mtu 1500\n\tinet 192.168.2.1 netmask 0xffffff00 broadcast 192.168.2.255\n")
    PORTS = {"en0": "Ethernet Adapter (en3)", "en1": "Wi-Fi"}

    def test_every_real_mac_network_is_found_and_the_default_route_one_is_first(self):
        from vsapp.net import parse_mac_networks
        got = parse_mac_networks(self.IFCONFIG, self.PORTS, "en1")
        self.assertEqual([("en1", "192.168.68.40"), ("en0", "192.168.8.104")], [(n["iface"], n["ip"]) for n in got])
        self.assertEqual("Wi-Fi", got[0]["port"])
        self.assertEqual("en0", parse_mac_networks(self.IFCONFIG, self.PORTS, None)[0]["iface"])

    def test_loopback_tunnels_link_local_and_sharing_bridges_are_not_offered(self):
        from vsapp.net import parse_mac_networks
        ips = [n["ip"] for n in parse_mac_networks(self.IFCONFIG, self.PORTS, None)]
        for bad in ("127.0.0.1", "169.254.7.7", "10.9.0.2", "192.168.2.1"):
            self.assertNotIn(bad, ips)

    def test_a_mac_network_is_named_by_its_wifi_name_the_rigs_router_or_wired(self):
        from vsapp.net import name_mac_network
        self.assertEqual("HomeNet", name_mac_network("en1", "192.168.68.40", "Wi-Fi", lambda i: "HomeNet"))
        self.assertEqual("Wi-Fi", name_mac_network("en1", "192.168.68.40", "Wi-Fi", lambda i: ""))       # macOS hides the name: still not "This network"
        self.assertEqual("the rig's router", name_mac_network("en1", "192.168.8.9", "Wi-Fi", lambda i: "RigNet"))
        self.assertEqual("Wired", name_mac_network("en0", "10.0.0.5", "Ethernet Adapter (en3)", lambda i: ""))
        self.assertEqual("en7", name_mac_network("en7", "10.0.0.5", "", lambda i: ""))

    def test_the_mac_listing_is_used_where_there_is_no_ip_command(self):
        from unittest import mock
        from vsapp import net
        def run(cmd, **kw):
            out = {"ip": None, "ifconfig": self.IFCONFIG, "networksetup": "Hardware Port: Wi-Fi\nDevice: en1\n\nHardware Port: Ethernet Adapter (en3)\nDevice: en0\n",
                   "route": "   interface: en1\n"}[cmd[0]]
            if out is None:
                raise FileNotFoundError("ip")
            return mock.Mock(stdout=out)
        with mock.patch.object(net.subprocess, "run", run), mock.patch.object(net, "wifi_name_mac", lambda i: "HomeNet"):
            got = net.networks()
        self.assertEqual([("192.168.68.40", "HomeNet"), ("192.168.8.104", "the rig's router")], [(n["ip"], n["name"]) for n in got])
        with mock.patch.object(net.subprocess, "run", run), mock.patch.object(net, "wifi_name_mac", lambda i: "HomeNet"):
            self.assertEqual(["192.168.68.40", "192.168.8.104"], net.local_ips())


if __name__ == "__main__":
    unittest.main()
