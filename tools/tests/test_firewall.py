"""The Pi's Wi-Fi-side firewall (tools/pi_nftables.conf). nft itself only runs on the Pi, so these read the rules as text: what the Wi-Fi may reach,
what it may not, and that eth0 (the show's own network) and loopback are never mentioned, so a mistake cannot lock the Pi's own network out."""
import os
import re
import subprocess
import unittest

TOOLS = os.path.join(os.path.dirname(__file__), "..")
CONF = open(os.path.join(TOOLS, "pi_nftables.conf")).read()
RULES = [re.sub(r"#.*", "", l).strip() for l in CONF.splitlines()]
RULES = [l for l in RULES if l]


def accepted(proto):
    """Every port number an `iifname "wlan0" <proto> dport {...} accept` rule lets through (ranges expanded)."""
    ports = set()
    for l in RULES:
        m = re.fullmatch(r'iifname "wlan0" %s dport \{?\s*([\d\s,\-]+?)\s*\}? accept' % proto, l)
        if m:
            for part in m.group(1).split(","):
                part = part.strip()
                if "-" in part:
                    a, b = part.split("-"); ports.update(range(int(a), int(b) + 1))
                elif part:
                    ports.add(int(part))
    return ports


class WifiGuardTests(unittest.TestCase):
    def test_the_wifi_may_reach_the_pages_the_control_room_and_the_video_ports(self):
        self.assertTrue({80, 443, 9200, 8889, 9300} <= accepted("tcp"))                 # 9300: phones send their 4K to the Pi's SD helper
        # 2026-11-24: a phone that reached the Pi over the Wi-Fi uploaded to PI RECORD's helper on that same address and hung (dropped)
        self.assertTrue({9301, 9302} <= accepted("tcp"))
        self.assertTrue({8189, 5353} <= accepted("udp"))
        self.assertTrue(set(range(9100, 9132)) <= accepted("udp"))                    # SRT ports for up to 32 angles

    def test_ssh_is_not_open_to_the_wifi(self):
        self.assertNotIn(22, accepted("tcp")); self.assertNotIn(22, accepted("udp"))

    def test_the_lights_and_the_mixer_relay_are_open_to_the_wifi(self):
        # the owner, 2026-11-19: lights (9000) and the mixer (8200 -> tools/mixer_relay.py -> 192.168.8.200) from the home network
        self.assertTrue({9000, 8200} <= accepted("tcp"))

    def test_the_ports_the_live_pi_has_open_on_the_wifi_are_all_in_the_generator_so_a_rerun_never_closes_one(self):
        # 2026-12-12: the live /etc/nftables.d/vs_wifi_guard.nft was hand-edited to {80, 443, 8889, 9000, 9200, 9300}: the Mac lights app finds the
        # Pi from the house Wi-Fi through 9000. Re-running tools/pi_firewall.sh must keep every one of them (it adds 9301, 9302 and 8200 on top).
        self.assertTrue({80, 443, 8889, 9000, 9200, 9300} <= accepted("tcp"))

    def test_everything_else_from_the_wifi_is_dropped_after_the_accepts(self):
        wl = [l for l in RULES if l.startswith('iifname "wlan0"')]
        self.assertTrue(wl[-1].endswith("drop"))
        self.assertTrue(all(l.endswith("accept") for l in wl[:-1]))                  # one final drop, accepts before it

    def test_only_the_wifi_is_ever_named_so_the_show_s_own_network_cannot_be_locked_out(self):
        text = " ".join(RULES)
        for other in ("eth0", "lo ", '"lo"', "eth1"):
            self.assertNotIn(other, text)
        self.assertIn("policy accept", text)                                          # anything not from the Wi-Fi is let through as before

    def test_established_replies_and_dhcp_are_allowed_so_the_wifi_itself_keeps_working(self):
        text = " ".join(RULES)
        self.assertIn("established", text); self.assertIn(68, accepted("udp"))

    def test_ipv6_neighbour_discovery_and_dhcpv6_are_allowed_so_a_v6_wifi_keeps_working(self):
        text = " ".join(RULES)
        self.assertIn("nd-neighbor-solicit", text); self.assertIn("nd-router-advert", text); self.assertIn("packet-too-big", text)
        self.assertIn(546, accepted("udp"))

    def test_the_chain_filters_input_and_is_a_dual_stack_table(self):
        text = " ".join(RULES)
        self.assertIn("table inet vs_wifi_guard {", text); self.assertIn("hook input", text)

    def test_nft_itself_accepts_the_ruleset_when_nft_is_installed(self):
        import shutil
        if not shutil.which("nft"):
            self.skipTest("nft is only on the Pi")
        self.assertEqual(0, subprocess.run(["nft", "-c", "-f", os.path.join(TOOLS, "pi_nftables.conf")]).returncode)

    def test_the_script_undoes_the_firewall_unless_keep_is_typed(self):
        sh = open(os.path.join(TOOLS, "pi_firewall.sh")).read()
        self.assertIn('= keep', sh)                                                    # only typed input keeps it
        self.assertNotIn("|| A=''", sh)                                                # a timeout or a dropped session must not mean "keep"
        self.assertIn("/usr/sbin/nft", sh); self.assertNotIn("command -v nft", sh)     # a plain ssh PATH has no /usr/sbin
        self.assertIn("reset-failed", sh)
        self.assertIn("rejected", sh)                                                  # a bad ruleset stops the script before anything is loaded
        keep = sh.index("= keep")
        self.assertGreater(keep, sh.index("\\$NFT -f /tmp/vs_wifi_guard.nft"))             # it is loaded for the 90 s test first...
        self.assertGreater(sh.index("/etc/nftables.d/vs_wifi_guard.nft", keep), keep)  # ...and only installed for boot after "keep"

    def test_the_scripts_are_valid_shell(self):
        for name in ("pi_firewall.sh", "pi_firewall_check.sh", "pi_mixer_relay.sh", "pi_install.sh"):
            path = os.path.join(TOOLS, name)
            self.assertEqual(0, subprocess.run(["bash", "-n", path]).returncode, name)


if __name__ == "__main__":
    unittest.main()
