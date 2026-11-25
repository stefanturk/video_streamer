"""tools/pi_drive.sh, run with fixtures (VS_FIXTURE_DIR) and so always as a dry run: nothing here mounts, unmounts or formats anything."""
import json
import os
import re
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "pi_drive.sh")


def key(*a):
    return re.sub(r"[^A-Za-z0-9_-]", "_", " ".join(a))


class PiDriveTests(unittest.TestCase):
    def setUp(self):
        self.fx = tempfile.mkdtemp()
        dev = lambda name, pk, tran="", rm="0", fs="", label="", uuid="", typ="part": \
            f'NAME="{name}" PKNAME="{pk}" TYPE="{typ}" TRAN="{tran}" RM="{rm}" RO="0" FSTYPE="{fs}" LABEL="{label}" UUID="{uuid}"'
        self.put("devinfo", "/dev/mmcblk0p2", dev("mmcblk0p2", "mmcblk0", fs="ext4", label="rootfs", uuid="ROOT"))
        self.put("devinfo", "/dev/mmcblk0p1", dev("mmcblk0p1", "mmcblk0", fs="vfat", label="bootfs", uuid="BOOT"))
        self.put("devinfo", "/dev/sda1", dev("sda1", "sda", fs="exfat", label="PI RECORD", uuid="AAAA-1111"))
        self.put("devinfo", "/dev/sdb2", dev("sdb2", "sdb", fs="vfat", label="2TB AUDIO", uuid="5D1E-0A11"))
        self.put("devinfo", "/dev/sdb3", dev("sdb3", "sdb", fs="hfsplus", label="2TB Storage", uuid="HFS"))
        self.put("devinfo", "/dev/sdc1", dev("sdc1", "sdc", fs="exfat", label="SANDISK", uuid="C0FF-EE01"))
        self.put("devinfo", "/dev/nvme0n1p1", dev("nvme0n1p1", "nvme0n1", fs="ext4", label="DATA", uuid="NV"))
        for d, tran, rm in (("sda", "usb", "0"), ("sdb", "usb", "0"), ("sdc", "usb", "1"), ("nvme0n1", "nvme", "0"), ("mmcblk0", "", "0")):
            self.put("diskinfo", d, f'NAME="{d}" TRAN="{tran}" RM="{rm}"')
        self.put("diskfs", "sdb", "\nvfat\nvfat\nhfsplus\n"); self.put("diskfs", "sdc", "\nexfat\n"); self.put("diskfs", "sda", "\nexfat\n")
        self.put("src", "/", "/dev/mmcblk0p2"); self.put("src", "/boot/firmware", "/dev/mmcblk0p1")
        for d in ("/dev/mmcblk0p2", "/dev/sda1", "/dev/sdb2", "/dev/sdc1", "/dev/nvme0n1p1"):
            self.put("isblock", d, "yes")
        self.put("uuidof", "/dev/sdc1", "C0FF-EE01"); self.put("uuidof", "/dev/sda1", "AAAA-1111"); self.put("uuidof", "/dev/sdb2", "5D1E-0A11")
        self.put("uuidof", "/dev/mmcblk0p2", "ROOT"); self.put("uuidof", "/dev/nvme0n1p1", "NV")
        self.put("byuuid", "C0FF-EE01", "/dev/sdc1"); self.put("byuuid", "AAAA-1111", "/dev/sda1"); self.put("byuuid", "HFS", "/dev/sdb3")
        self.put("bylabel", "PI RECORD", "/dev/sda1")
        self.put("uid", "stefan", "1000"); self.put("gid", "stefan", "1000")
        self.put("srcat", "/mnt/vs/pirecord", "/dev/sda1"); self.put("fstypeat", "/mnt/vs/pirecord", "exfat")
        self.put("opts", "/mnt/vs/pirecord", "rw,nosuid,nodev,noatime,uid=1000"); self.put("avail", "/mnt/vs/pirecord", "     Avail\n812345678901")
        self.put("mounted", "/dev/sda1", "/mnt/vs/pirecord")

    def put(self, name, arg, text):
        with open(os.path.join(self.fx, f"{name}.{key(arg)}"), "w") as fh:
            fh.write(text + "\n")

    def run_it(self, *args, fixtures=True):
        env = dict(os.environ, VS_FIXTURE_DIR=self.fx) if fixtures else {k: v for k, v in os.environ.items() if k != "VS_FIXTURE_DIR"}
        r = subprocess.run(["bash", SCRIPT] + list(args), capture_output=True, text=True, env=env, timeout=30)
        last = [l for l in r.stdout.splitlines() if l.startswith("{")]
        return r.returncode, (json.loads(last[-1]) if last else {}), r.stdout + r.stderr

    def refused(self, *args, why):
        code, j, out = self.run_it(*args)
        self.assertEqual(3, code, out); self.assertFalse(j["ok"]); self.assertIn(why, j["error"], out)
        self.assertNotIn("mkfs", out)

    def test_the_pis_system_tools_are_found_without_sudo(self):
        """2026-11-24 on the Pi: `pi_drive.sh setup` (the look-first dry run, as stefan) said no PI RECORD was plugged in, because blkid
        lives in /sbin and a normal user's PATH has no sbin."""
        src = open(SCRIPT).read()
        line = next((l for l in src.splitlines() if l.startswith("export PATH=")), "")
        self.assertIn("/usr/sbin", line); self.assertIn("/sbin:", line)
        self.assertLess(src.index(line), src.index("q() {"))

    def test_the_script_parses(self):
        self.assertEqual(0, subprocess.run(["bash", "-n", SCRIPT]).returncode)

    # --- format: every refusal ------------------------------------------------------------------------------------------------------
    def test_format_refuses_the_sd_card(self):
        self.refused("format", "/dev/mmcblk0p2", "--label", "X", "--confirm", "ERASE:ROOT", why="SD card")

    def test_format_refuses_the_disk_the_pi_boots_from_even_on_usb(self):
        self.put("src", "/", "/dev/sda1")                                                 # a Pi that boots from a USB SSD
        self.refused("format", "/dev/sda1", "--label", "X", "--confirm", "ERASE:AAAA-1111", why="system disk")

    def test_format_refuses_anything_not_on_usb(self):
        self.refused("format", "/dev/nvme0n1p1", "--label", "X", "--confirm", "ERASE:NV", why="not a USB")

    def test_format_refuses_every_partition_of_the_mac_drive(self):
        self.refused("format", "/dev/sdb2", "--label", "X", "--confirm", "ERASE:5D1E-0A11", why="Mac format")

    def test_format_refuses_a_drive_mounted_somewhere_else(self):
        self.put("mounted", "/dev/sdc1", "/media/stefan/SANDISK")
        self.refused("format", "/dev/sdc1", "--label", "X", "--confirm", "ERASE:C0FF-EE01", why="mounted at /media/stefan/SANDISK")

    def test_format_refuses_without_a_label_or_with_a_bad_one(self):
        self.refused("format", "/dev/sdc1", "--confirm", "ERASE:C0FF-EE01", why="--label")
        self.refused("format", "/dev/sdc1", "--label", "a/b;rm -rf", "--confirm", "ERASE:C0FF-EE01", why="1 to 11")

    def test_format_refuses_a_wrong_or_missing_confirmation(self):
        self.refused("format", "/dev/sdc1", "--label", "SANDISK", why="confirmation")
        self.refused("format", "/dev/sdc1", "--label", "SANDISK", "--confirm", "ERASE:AAAA-1111", why="confirmation")   # another drive's
        self.refused("format", "/dev/sdc1", "--label", "SANDISK", "--confirm", "ERASE SANDISK", why="confirmation")

    def test_format_refuses_a_write_protected_drive(self):
        self.put("devinfo", "/dev/sdc1", 'NAME="sdc1" PKNAME="sdc" TYPE="part" TRAN="" RM="1" RO="1" FSTYPE="exfat" LABEL="SANDISK" UUID="C0FF-EE01"')
        self.refused("format", "/dev/sdc1", "--label", "X", "--confirm", "ERASE:C0FF-EE01", why="read-only")

    def test_format_refuses_something_that_is_not_a_device(self):
        self.refused("format", "/dev/sdz9", "--label", "X", "--confirm", "ERASE:x", why="not a block device")

    def test_a_right_format_only_says_what_it_would_do(self):
        self.put("mounted", "/dev/sdc1", "/mnt/vs/guest")
        code, j, out = self.run_it("format", "/dev/sdc1", "--label", "SANDISK", "--confirm", "ERASE:C0FF-EE01")
        self.assertEqual(0, code, out); self.assertTrue(j["ok"]); self.assertTrue(j["dry_run"])
        self.assertEqual(["sync", "umount /mnt/vs/guest", "mkfs.exfat -L SANDISK /dev/sdc1"], j["would"])

    def test_fixtures_always_mean_a_dry_run(self):
        code, j, out = self.run_it("format", "/dev/sdc1", "--label", "SANDISK", "--confirm", "ERASE:C0FF-EE01")
        self.assertTrue(j["dry_run"]); self.assertIn("would run: mkfs.exfat", out)

    # --- setup, check, mount, umount -----------------------------------------------------------------------------------------------
    def test_setup_prints_the_fstab_line_by_uuid_and_the_sudoers_line_and_changes_nothing(self):
        code, j, out = self.run_it("setup")
        self.assertEqual(0, code, out)
        self.assertEqual("UUID=AAAA-1111 /mnt/vs/pirecord exfat nofail,noatime,uid=1000,gid=1000,umask=0022,x-systemd.device-timeout=10s 0 0", j["fstab"])
        self.assertTrue(j["sudoers"].startswith("stefan ALL=(root) NOPASSWD: /usr/local/sbin/vs-pi-drive mount *")); self.assertIn("vs-pi-drive format *", j["sudoers"])
        self.assertIn("umount *", j["sudoers"]); self.assertFalse(j["applied"]); self.assertEqual([], j["would"])
        self.assertIn("mkdir -p /mnt/vs/pirecord", out)

    def test_setup_apply_in_a_dry_run_lists_every_change(self):
        code, j, out = self.run_it("setup", "--apply")
        self.assertEqual(0, code, out); self.assertFalse(j["applied"])
        w = " | ".join(j["would"])
        for bit in ("cp /etc/fstab /etc/fstab.vs-drive-backup", ">> /etc/fstab", "mkdir -p /mnt/vs/pirecord", "install -o root", "visudo -cf", "mount /mnt/vs/pirecord"):
            self.assertIn(bit, w)

    def test_setup_without_pi_record_says_so(self):
        os.remove(os.path.join(self.fx, "bylabel." + key("PI RECORD")))
        self.refused("setup", why="PI RECORD")

    def test_check_reports_type_read_only_and_free_space(self):
        code, j, out = self.run_it("check")
        self.assertEqual(0, code, out)
        self.assertEqual(("exfat", False, 812.3, "/dev/sda1"), (j["fstype"], j["read_only"], j["free_gb"], j["device"]))
        self.assertIn("skipped", j["fsck"])
        self.put("opts", "/mnt/vs/pirecord", "ro,nosuid")
        self.assertTrue(self.run_it("check")[1]["read_only"])

    def test_check_of_an_unmounted_drive_runs_the_read_only_fsck(self):
        self.put("fsck", "/dev/sdc1", "exfatprogs version : 1.2.0\n/dev/sdc1: clean. directories 4, files 12")
        code, j, out = self.run_it("check", "C0FF-EE01")
        self.assertEqual(0, code, out); self.assertFalse(j["mounted"]); self.assertIn("clean", j["fsck"])

    def test_mount_puts_pi_record_and_a_lent_drive_in_their_places(self):
        os.remove(os.path.join(self.fx, "mounted." + key("/dev/sda1"))); os.remove(os.path.join(self.fx, "srcat." + key("/mnt/vs/pirecord")))
        j = self.run_it("mount", "AAAA-1111")[1]
        self.assertEqual("/mnt/vs/pirecord", j["mountpoint"])
        j = self.run_it("mount", "C0FF-EE01")[1]
        self.assertEqual("/mnt/vs/guest", j["mountpoint"])
        self.assertIn("mount -o nofail,noatime,uid=1000,gid=1000,umask=0022 /dev/sdc1 /mnt/vs/guest", j["would"])
        j = self.run_it("mount", "C0FF-EE01", "--ro")[1]
        self.assertEqual("/mnt/vs/preview", j["mountpoint"]); self.assertTrue(j["would"][-1].startswith("mount -o ro,"))

    def test_mount_refuses_the_mac_drive_and_a_taken_slot(self):
        self.refused("mount", "HFS", why="Mac format")
        self.put("srcat", "/mnt/vs/guest", "/dev/sdd1"); self.put("isblock", "/dev/sdd1", "yes")     # a live drive, not a stale mount
        self.refused("mount", "C0FF-EE01", why="already mounted at /mnt/vs/guest")

    def test_a_pulled_drives_stale_mount_is_cleared_when_it_comes_back(self):
        os.remove(os.path.join(self.fx, "mounted." + key("/dev/sda1")))
        self.put("byuuid", "AAAA-1111", "/dev/sdb1")                                     # back under a new name
        self.put("devinfo", "/dev/sdb1", 'NAME="sdb1" PKNAME="sdb" TYPE="part" TRAN="" RM="0" RO="0" FSTYPE="exfat" LABEL="PI RECORD" UUID="AAAA-1111"')
        self.put("diskinfo", "sdb", 'NAME="sdb" TRAN="usb" RM="0"'); self.put("diskfs", "sdb", "\nexfat\n")
        os.remove(os.path.join(self.fx, "isblock." + key("/dev/sda1")))                  # the old device is gone; its mount is still there
        code, j, out = self.run_it("mount", "AAAA-1111")
        self.assertEqual(0, code, out)
        self.assertEqual("umount -l /mnt/vs/pirecord", j["would"][0]); self.assertEqual("/mnt/vs/pirecord", j["mountpoint"])

    def test_umount_is_a_safe_eject_only_under_mnt_vs(self):
        code, j, out = self.run_it("umount")
        self.assertEqual(0, code, out); self.assertEqual(["sync", "umount /mnt/vs/pirecord"], j["would"])
        self.refused("umount", "/", why="only drives under /mnt/vs")
        self.refused("umount", "/media/stefan/x", why="only drives under /mnt/vs")

    def test_a_real_run_without_root_refuses_before_doing_anything(self):
        if os.geteuid() == 0:
            self.skipTest("running as root")
        code, j, out = self.run_it("umount", "/mnt/vs/nothing-here", fixtures=False)
        self.assertIn(code, (0, 3), out)                       # nothing mounted there (already ejected) or refused: never a change
        self.assertNotIn("would run", out)


if __name__ == "__main__":
    unittest.main()
