"""The control room's menus (vsapp/ui/index.html), rendered in node from the page's own functions: what the Files menu says and offers.
Layout (full-screen panels, the pinned Done row) is checked on the iPad; these pin the words and the choices."""
import os
import shutil
import subprocess
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")

# Pulls the Files menu's renderer and its helpers out of the page, then runs `CHECK` with them in scope.
HARNESS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const grab = (re) => { const m = src.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const fn = name => grab(new RegExp("function " + name + "\\([^)]*\\)\\{[\\s\\S]*?\\n\\}\\n"));
const line = name => grab(new RegExp("const " + name + " = [^\\n]*\\n"));
const code = [line("esc"), line("gb"), line("mbps"), line("driveLevel"), "const driveLook = {};", fn("dur"), fn("fileChip"), fn("battIcon"),
              fn("diskIcon"), "const filesOpen = new Set(); let macFormOpen = false;", fn("driveSummary"), fn("drivesHtml"), fn("filesHtml")].join("\n");
const must = (h, want) => { if (!h.includes(want)) throw new Error("missing: " + want + "\n---\n" + h); };
const mustNot = (h, bad) => { if (h.includes(bad)) throw new Error("should not show: " + bad + "\n---\n" + h); };
const make = new Function("S", code + "; return (j, mode, open) => { filesOpen.clear(); (open || []).forEach(x => filesOpen.add(x)); return filesHtml(j, mode); };");
const diskOf = new Function(code + "; return diskIcon;")();
const sd = {id: "sd", name: "Pi SD card", ready: true, reachable: true, active: true, free_gb: 24};
const file = (n, state) => ({id: "f" + n, name: "clip" + n + ".mov", size: 2e9, state});
const phone = (files, extra) => Object.assign({id: "p1", name: "Pixel 8a", online: true, battery_pct: 80, free_gb: 40, files, uploads: []}, extra || {});
const files = (S, extra, open) => make(S)(Object.assign({mac: {ready: true, free_gb: 24}, targets: [sd], phones: [phone([file(1, "todo")])],
                                                    unsafe_files: 1, unsafe_gb: 2, drives: null, pin_set: true}, extra || {}), "files", open);
CHECK
"""


def run(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    r = subprocess.run([node, "-e", HARNESS.replace("CHECK", check), PAGE], capture_output=True, text=True)
    return r.returncode, r.stderr


class FilesMenuTests(unittest.TestCase):
    def check(self, js):
        rc, err = run(js)
        self.assertEqual(0, rc, err)

    def test_a_ready_destination_says_ready_while_live_and_only_collecting_waits(self):
        # the owner, 2026-11-22: "Pi SD card (24 GB free)" was tappable while the box above said "Chosen destination not ready".
        self.check(r"""
            const live = files({mode: "live"});
            mustNot(live, "not ready"); must(live, "Pi SD card ready"); must(live, "Collecting waits until you're back on Logo");
            mustNot(live, 'id="collectall"'); mustNot(live, "data-collect=");
            const logo = files({mode: "logo"});
            must(logo, "Pi SD card ready"); must(logo, 'id="collectall"'); mustNot(logo, "Collecting waits");
        """)

    def test_a_destination_that_is_really_not_ready_still_says_so(self):
        self.check(r"""
            const h = files({mode: "logo"}, {mac: {ready: false}, targets: [Object.assign({}, sd, {ready: false})]});
            must(h, "Chosen destination not ready"); mustNot(h, 'id="collectall"');
        """)

    def test_there_is_no_lock_button(self):
        # the owner, 2026-11-22: Lock (forget the PIN on this iPad) is not needed.
        self.check(r"""mustNot(files({mode: "logo"}), "lockpin"); mustNot(files({mode: "logo"}), ">Lock<");""")

    def test_adding_a_computer_is_behind_other_destinations_even_with_no_destination(self):
        self.check(r"""
            for (const h of [files({mode: "logo"}), files({mode: "logo"}, {mac: {ready: false}, targets: []})]) {
              must(h, 'id="macadd"'); must(h, "Other destinations"); must(h, 'id="macform" style="display:none"');
              mustNot(h, ">Add a computer<");
            }
        """)

    def test_a_phone_with_more_than_two_files_is_folded_until_tapped(self):
        self.check(r"""
            const three = {phones: [phone([file(1, "todo"), file(2, "todo"), file(3, "safe")])]};
            const shut = files({mode: "logo"}, three);
            mustNot(shut, "clip1.mov"); must(shut, 'data-expand="p1"'); must(shut, "Show 3 files");
            const open = files({mode: "logo"}, three, ["p1"]);
            must(open, "clip1.mov"); must(open, "clip3.mov"); must(open, "Hide files");
            const two = files({mode: "logo"}, {phones: [phone([file(1, "todo"), file(2, "safe")])]});
            must(two, "clip1.mov"); must(two, "clip2.mov"); mustNot(two, "data-expand");
        """)

    def test_free_space_is_a_small_storage_icon_coloured_by_how_much_is_left(self):
        self.check(r"""
            const h = files({mode: "logo"});
            must(h, 'class="disk'); must(h, "40 GB"); mustNot(h, "GB free on the phone");
            must(diskOf(40), "disk ok"); must(diskOf(10), "disk warn"); must(diskOf(3), "disk bad");
        """)


if __name__ == "__main__":
    unittest.main()
