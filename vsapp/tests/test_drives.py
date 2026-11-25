import json
import os
import unittest

from vsapp.drives import (DriveManager, DriveScanner, list_drives, parse_lsblk, parse_mounts, PI_RECORD_MOUNT, GUEST_MOUNT)

# What `lsblk -J -b -o NAME,LABEL,UUID,FSTYPE,SIZE,RM,TRAN,MOUNTPOINT,RO` prints on the Pi with: the SD card it boots from, PI RECORD,
# the 2TB (FAT32 audio partition + Mac HFS+), a customer's exFAT stick and a write-protected card reader.
LSBLK = {"blockdevices": [
    {"name": "mmcblk0", "label": None, "uuid": None, "fstype": None, "size": 63864569856, "rm": False, "tran": None, "mountpoint": None, "ro": False,
     "children": [
         {"name": "mmcblk0p1", "label": "bootfs", "uuid": "4EF5-6F55", "fstype": "vfat", "size": 536870912, "rm": False, "tran": None, "mountpoint": "/boot/firmware", "ro": False},
         {"name": "mmcblk0p2", "label": "rootfs", "uuid": "ce208fd3-38a8", "fstype": "ext4", "size": 63327698944, "rm": False, "tran": None, "mountpoint": "/", "ro": False}]},
    {"name": "sda", "label": None, "uuid": None, "fstype": None, "size": 1000204886016, "rm": False, "tran": "usb", "mountpoint": None, "ro": False,
     "children": [{"name": "sda1", "label": "PI RECORD", "uuid": "AAAA-1111", "fstype": "exfat", "size": 1000203837440, "rm": False, "tran": None,
                   "mountpoint": "/mnt/vs/pirecord", "ro": False}]},
    {"name": "sdb", "label": None, "uuid": None, "fstype": None, "size": 2000398934016, "rm": False, "tran": "usb", "mountpoint": None, "ro": False,
     "children": [
         {"name": "sdb1", "label": "EFI", "uuid": "67E3-17ED", "fstype": "vfat", "size": 209715200, "rm": False, "tran": None, "mountpoint": None, "ro": False},
         {"name": "sdb2", "label": "2TB AUDIO", "uuid": "5D1E-0A11", "fstype": "vfat", "size": 200000000000, "rm": False, "tran": None, "mountpoint": None, "ro": False},
         {"name": "sdb3", "label": "2TB Storage", "uuid": "9a1b-hfs", "fstype": "hfsplus", "size": 1800000000000, "rm": False, "tran": None, "mountpoint": None, "ro": False}]},
    {"name": "sdc", "label": None, "uuid": None, "fstype": None, "size": 128043712512, "rm": True, "tran": "usb", "mountpoint": None, "ro": False,
     "children": [{"name": "sdc1", "label": "SANDISK", "uuid": "C0FF-EE01", "fstype": "exfat", "size": 128042663936, "rm": True, "tran": None, "mountpoint": None, "ro": False}]},
    {"name": "sdd", "label": None, "uuid": None, "fstype": None, "size": 32000000000, "rm": True, "tran": "usb", "mountpoint": None, "ro": True,
     "children": [{"name": "sdd1", "label": "LOCKED", "uuid": "BEEF-0001", "fstype": "vfat", "size": 31999000000, "rm": True, "tran": None, "mountpoint": None, "ro": True}]},
    {"name": "zram0", "label": None, "uuid": None, "fstype": None, "size": 512000000, "rm": False, "tran": None, "mountpoint": "[SWAP]", "ro": False},
]}
MOUNTS = """/dev/mmcblk0p2 / ext4 rw,noatime 0 0
/dev/mmcblk0p1 /boot/firmware vfat rw,noatime 0 0
/dev/sda1 /mnt/vs/pirecord exfat rw,nosuid,nodev,noatime,uid=1000,gid=1000,fmask=0022,dmask=0022 0 0
tmpfs /run tmpfs rw,nosuid,nodev 0 0
"""


def drives(lsblk=LSBLK, mounts=MOUNTS, approved=(), free=lambda p: 500 * 10 ** 9):
    return {d["uuid"]: d for d in list_drives(lsblk=lambda: json.dumps(lsblk), mounts=lambda: mounts, free=free, approved=approved)}


class ClassifyTests(unittest.TestCase):
    def test_each_drive_gets_its_role(self):
        d = drives()
        self.assertEqual("pi_record", d["AAAA-1111"]["role"])
        self.assertEqual("system", d["ce208fd3-38a8"]["role"]); self.assertEqual("system", d["4EF5-6F55"]["role"])
        self.assertEqual("mac_format", d["9a1b-hfs"]["role"])
        self.assertEqual("guest_new", d["C0FF-EE01"]["role"])
        self.assertEqual("readonly", d["BEEF-0001"]["role"])
        self.assertNotIn(None, d)                                            # swap and whole disks without a filesystem are not drives

    def test_every_partition_of_the_mac_drive_is_left_alone_even_its_fat32_one(self):
        d = drives()
        self.assertEqual("mac_format", d["5D1E-0A11"]["role"])              # the 2TB's audio partition: the Pi never writes the 2TB at all
        self.assertEqual("mac_format", d["67E3-17ED"]["role"])

    def test_the_efi_partition_macos_adds_to_a_disk_it_formats_is_not_a_drive(self):
        """2026-11-24: PI RECORD, formatted by the Mac, came with a 200 MB FAT32 "EFI" partition; it showed as a new drive to approve."""
        import copy
        lb = copy.deepcopy(LSBLK)
        lb["blockdevices"][1]["children"].insert(0, {"name": "sda1", "label": "EFI", "uuid": "67E3-0001", "fstype": "vfat", "size": 209715200,
                                                     "rm": False, "tran": None, "mountpoint": None, "ro": False})
        lb["blockdevices"][1]["children"][1]["name"] = "sda2"
        d = drives(lb, MOUNTS.replace("/dev/sda1", "/dev/sda2"))
        self.assertNotIn("67E3-0001", d)
        self.assertEqual("pi_record", d["AAAA-1111"]["role"])

    def test_an_approved_guest_drive_is_known_by_its_uuid(self):
        self.assertEqual("guest_approved", drives(approved={"C0FF-EE01"})["C0FF-EE01"]["role"])
        self.assertEqual("readonly", drives(approved={"BEEF-0001"})["BEEF-0001"]["role"])     # approving cannot make a locked card writable

    def test_the_record_carries_size_free_mount_and_flags(self):
        r = drives()["AAAA-1111"]
        self.assertEqual(("PI RECORD", "exfat", "/mnt/vs/pirecord", False, "/dev/sda1"), (r["label"], r["fstype"], r["mountpoint"], r["read_only"], r["device"]))
        self.assertEqual(1000.2, r["size_gb"]); self.assertEqual(500.0, r["free_gb"])
        self.assertIsNone(drives()["C0FF-EE01"]["free_gb"])                  # not mounted: nothing to measure
        self.assertTrue(drives()["C0FF-EE01"]["removable"])

    def test_pi_record_with_an_underscore_counts_but_a_fat32_one_does_not(self):
        lb = json.loads(json.dumps(LSBLK))
        lb["blockdevices"][1]["children"][0]["label"] = "PI_RECORD"
        self.assertEqual("pi_record", drives(lb)["AAAA-1111"]["role"])
        lb["blockdevices"][1]["children"][0]["fstype"] = "vfat"
        self.assertEqual("guest_new", drives(lb)["AAAA-1111"]["role"])

    def test_a_drive_mounted_read_only_is_read_only(self):
        r = drives(mounts=MOUNTS.replace("exfat rw,", "exfat ro,"))["AAAA-1111"]
        self.assertTrue(r["read_only"]); self.assertEqual("pi_record", r["role"])

    def test_a_new_drive_mounted_read_only_for_a_look_is_still_a_guest_drive_not_a_locked_one(self):
        r = drives(mounts=MOUNTS + "/dev/sdc1 /mnt/vs/preview exfat ro,nosuid 0 0\n")["C0FF-EE01"]
        self.assertEqual(("guest_new", True, "/mnt/vs/preview"), (r["role"], r["read_only"], r["mountpoint"]))

    def test_old_lsblk_strings_for_flags_are_understood(self):
        lb = json.loads(json.dumps(LSBLK).replace('"rm": true', '"rm": "1"').replace('"rm": false', '"rm": "0"')
                        .replace('"ro": true', '"ro": "1"').replace('"ro": false', '"ro": "0"'))
        d = drives(lb)
        self.assertEqual("guest_new", d["C0FF-EE01"]["role"]); self.assertEqual("readonly", d["BEEF-0001"]["role"])

    def test_a_non_usb_internal_disk_is_a_system_disk(self):
        lb = {"blockdevices": [{"name": "nvme0n1", "size": 1, "rm": False, "tran": "nvme", "ro": False,
                                "children": [{"name": "nvme0n1p1", "label": "DATA", "uuid": "N1", "fstype": "ext4", "size": 10 ** 11, "rm": False, "ro": False}]}]}
        self.assertEqual("system", drives(lb, "")["N1"]["role"])

    def test_a_broken_reader_gives_no_drives_not_an_error(self):
        self.assertEqual([], list_drives(lsblk=lambda: "not json", mounts=lambda: ""))
        self.assertEqual({}, parse_mounts("garbage"))
        self.assertEqual([], parse_lsblk("{}"))


class ScannerTests(unittest.TestCase):
    class _App:
        def __init__(self): self.seen = []
        def drives_update(self, ds): self.seen.append(sorted(d["uuid"] for d in ds))

    def test_new_drives_are_told_at_once_and_an_unplug_only_after_two_empty_scans(self):
        app, now = self._App(), [[{"uuid": "A"}, {"uuid": "B"}]]
        sc = DriveScanner(app, lambda: now[0])
        sc.scan(); self.assertEqual(["A", "B"], app.seen[-1])
        now[0] = [{"uuid": "A"}]
        sc.scan(); self.assertEqual(["A", "B"], app.seen[-1])               # one missing scan: a USB hiccup, B is kept
        sc.scan(); self.assertEqual(["A"], app.seen[-1])
        now[0] = [{"uuid": "A"}, {"uuid": "B"}]
        sc.scan(); self.assertEqual(["A", "B"], app.seen[-1])               # plugged back in: at once

    def test_a_scan_error_never_stops_the_scanner(self):
        import threading
        app, n = self._App(), [0]
        def boom():
            n[0] += 1
            if n[0] == 1:
                raise OSError("lsblk failed")
            return [{"uuid": "A"}]
        stop = threading.Event()
        sc = DriveScanner(app, boom)
        t = threading.Thread(target=sc.run, args=(stop, 0.01)); t.start()
        for _ in range(200):
            if app.seen:
                break
            stop.wait(0.01)
        stop.set(); t.join(2)
        self.assertEqual(["A"], app.seen[0])


def rec(uuid, role, label="", mount=None, ro=False, free=500.0, fstype="exfat"):
    return {"uuid": uuid, "label": label or uuid, "fstype": fstype, "size_gb": 1000.0, "free_gb": free if mount else None, "mountpoint": mount,
            "read_only": ro, "removable": True, "role": role, "device": "/dev/sdx1", "disk": "/dev/sdx"}


class ManagerTests(unittest.TestCase):
    PI = rec("AAAA", "pi_record", "PI RECORD", PI_RECORD_MOUNT)
    GUEST = rec("C0FF", "guest_approved", "SANDISK", GUEST_MOUNT)

    def m(self, sd=True):
        return DriveManager(sd_root="/home/stefan/vs_store/guests" if sd else "", floor_gb=20)

    def test_pi_record_first_then_an_approved_guest_then_the_sd_card(self):
        m = self.m()
        m.update([self.GUEST, self.PI]); self.assertEqual("AAAA", m.active)
        self.assertEqual(("Recording to PI RECORD", "ok"), (m.view()["banner"], m.view()["level"]))
        m.update([self.GUEST]); self.assertEqual("C0FF", m.active)
        self.assertEqual(("PI RECORD missing: recording to SANDISK", "warn"), (m.view()["banner"], m.view()["level"]))
        m.update([]); self.assertEqual("sd", m.active)
        self.assertEqual("PI RECORD missing: recording to the SD card (short shows only)", m.view()["banner"])
        m.update([self.PI]); self.assertEqual("AAAA", m.active)              # back as soon as it is back

    def test_no_drive_and_no_sd_card_says_the_pi_is_not_recording(self):
        m = self.m(sd=False); m.update([])
        self.assertEqual(("", "bad"), (m.active, m.view()["level"])); self.assertIn("not recording", m.view()["banner"])

    def test_a_read_only_full_or_unmounted_pi_record_is_red_and_not_used(self):
        m = self.m()
        for bad, why in ((rec("AAAA", "pi_record", "PI RECORD", PI_RECORD_MOUNT, ro=True), "read-only"),
                         (rec("AAAA", "pi_record", "PI RECORD", PI_RECORD_MOUNT, free=3.0), "full"),
                         (rec("AAAA", "pi_record", "PI RECORD", None), "not mounted")):
            m.update([bad])
            self.assertEqual("sd", m.active, why)
            d = m.view()["drives"][0]
            self.assertEqual("red", d["state"]); self.assertIn(why, d["reason"])
            self.assertIn(why, m.view()["banner"])

    def test_states_green_in_use_amber_fallback_and_the_mac_drive_is_named_but_never_used(self):
        m = self.m()
        mac = rec("HFS", "mac_format", "2TB Storage", None, fstype="hfsplus")
        m.update([self.PI, self.GUEST, mac])
        v = {d["uuid"]: d for d in m.view()["drives"]}
        self.assertEqual("green", v["AAAA"]["state"]); self.assertTrue(v["AAAA"]["in_use"])
        self.assertEqual("", v["C0FF"]["state"]); self.assertFalse(v["C0FF"]["in_use"])
        self.assertIn("never writes", v["HFS"]["reason"])
        m.update([self.GUEST, mac])
        v = {d["uuid"]: d for d in m.view()["drives"]}
        self.assertEqual("amber", v["C0FF"]["state"])
        m.update([mac])
        self.assertEqual("amber", {d["uuid"]: d for d in m.view()["drives"]}["sd"]["state"])

    def test_a_new_guest_drive_is_never_used_until_approved(self):
        m = self.m(); m.update([rec("C0FF", "guest_new", "SANDISK", GUEST_MOUNT)])
        self.assertEqual("sd", m.active)
        self.assertTrue(m.view()["drives"][0]["ask"])

    def test_the_root_follows_the_choice(self):
        m = self.m(); m.update([self.PI])
        self.assertEqual(PI_RECORD_MOUNT + "/video_streamer/guests", m.root())
        m.update([]); self.assertEqual("/home/stefan/vs_store/guests", m.root())
        self.assertEqual("sd", m.store())

    def test_update_says_when_the_choice_changed(self):
        m = self.m()
        self.assertTrue(m.update([self.PI])); self.assertFalse(m.update([self.PI])); self.assertTrue(m.update([]))

    def test_format_tokens_are_per_drive_and_expire(self):
        t = [1000.0]
        m = DriveManager(sd_root="", now=lambda: t[0])
        tok = m.issue_token("C0FF")
        self.assertFalse(m.token_ok("AAAA", tok)); self.assertFalse(m.token_ok("C0FF", "nope"))
        self.assertTrue(m.token_ok("C0FF", tok))
        t[0] += 301
        self.assertFalse(m.token_ok("C0FF", tok))


class RunToolTests(unittest.TestCase):
    def test_the_last_json_line_is_the_answer_and_a_failure_says_why(self):
        from unittest import mock
        import subprocess
        import vsapp.drives as dr
        done = lambda rc, out, err="": subprocess.CompletedProcess([], rc, out, err)
        with mock.patch.object(dr.subprocess, "run", return_value=done(0, "mounting\n{\"ok\": true, \"mountpoint\": \"/mnt/vs/guest\"}\n")) as run:
            self.assertEqual({"ok": True, "mountpoint": "/mnt/vs/guest"}, dr.run_tool(["mount", "C0FF"], "/x/tool"))
            self.assertEqual(["sudo", "-n", "/x/tool", "mount", "C0FF"], run.call_args[0][0])
        with mock.patch.object(dr.subprocess, "run", return_value=done(3, "", "refused: system disk")):
            r = dr.run_tool(["format", "/dev/mmcblk0"])
            self.assertFalse(r["ok"]); self.assertIn("system disk", r["error"])
        with mock.patch.object(dr.subprocess, "run", side_effect=OSError("no sudo")):
            self.assertFalse(dr.run_tool(["umount", "x"])["ok"])

    def test_format_passes_the_uuid_bound_confirmation_to_the_script(self):
        from unittest import mock
        import vsapp.drives as dr
        with mock.patch.object(dr, "run_tool", return_value={"ok": True}) as rt:
            dr.format_with_tool("/dev/sdc1", "C0FF-EE01", "SANDISK", "/x/tool")
        self.assertEqual(["format", "/dev/sdc1", "--label", "SANDISK", "--confirm", "ERASE:C0FF-EE01"], rt.call_args[0][0])


UI_CHECK = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const grab = (re) => { const m = src.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const code = [grab(/const esc = [^\n]*\n/), grab(/const driveLevel = [^\n]*\n/), grab(/const driveLook = [^\n]*\n/),
              grab(/function driveSummary\(lk\)\{[\s\S]*?\n\}\n/), grab(/function drivesHtml\(dv(, part)?\)\{[\s\S]*?\n\}\n/)].join("\n");
const {drivesHtml, driveLook} = new Function(code + "; return {drivesHtml, driveLook};")();
const dv = {banner: "PI RECORD missing: recording to the SD card (short shows only)", level: "warn", drives: [
  {uuid: "HFS", name: "2TB Storage", role: "mac_format", fstype: "hfsplus", state: "", reason: "Mac format"},
  {uuid: "SYS", name: "rootfs", role: "system", fstype: "ext4", state: "", reason: "System"},
  {uuid: "C0FF", name: "SAN<b>DISK", role: "guest_new", fstype: "vfat", size_gb: 128, free_gb: 100, ask: true, state: "", reason: "New"}]};
let h = drivesHtml(dv);
for (const want of ["pill warn", "Use as is", "Reformat to exFAT", "Ignore", "FAT32", "Looking inside", "2TB Storage"])
  if (!h.includes(want)) throw new Error("missing " + want);
if (h.includes("SAN<b>DISK") || h.includes("rootfs")) throw new Error("not escaped, or the system disk is shown");
driveLook["C0FF"] = {items: [{name: "Wedding", dir: true}, {name: "a.mov"}], more: 0, used_gb: 12.5};
if (!drivesHtml(dv).includes("2 items (12.5 GB used): Wedding, a.mov")) throw new Error("summary");
if (drivesHtml(null) !== "") throw new Error("no drive manager: nothing shown");
"""


class UiTests(unittest.TestCase):
    PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")

    def setUp(self):
        import shutil
        self.node = shutil.which("node")
        if not self.node:
            self.skipTest("node is not installed")

    def test_the_page_script_parses(self):
        import re, subprocess, tempfile
        js = "\n".join(re.findall(r"<script>(.*?)</script>", open(self.PAGE).read(), re.S))
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(js)
        r = subprocess.run([self.node, "--check", fh.name], capture_output=True, text=True)
        self.assertEqual(0, r.returncode, r.stderr)

    def test_the_drive_panel_names_the_drive_escapes_names_and_offers_the_three_choices(self):
        import subprocess
        r = subprocess.run([self.node, "-e", UI_CHECK, self.PAGE], capture_output=True, text=True)
        self.assertEqual(0, r.returncode, r.stderr)


if __name__ == "__main__":
    unittest.main()
