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
const code = [line("esc"), line("gb"), line("mbps"), line("driveLevel"), "const driveLook = {};", fn("dur"), fn("fileChip"), fn("battIcon"), fn("fmtLen"), fn("fmtLeft"),
              fn("diskIcon"), "const filesOpen = new Set(); let macFormOpen = false;", fn("driveSummary"), fn("drivesHtml"), fn("filesHtml"),
              line("foldOpen"), fn("nowHtml"), fn("videoGroups"), fn("showCardsHtml"), fn("archiveHtml"), fn("deletedHtml"),
              "let curNaming = {}; let newBandOpen = false; let delBandMode = false; const ticked = new Set(); let renameBand = null;",
              fn("bandChips"), fn("namingHtml"), fn("renameBarHtml"), fn("autoCopyHtml"), fn("sheetHtml")].join("\n");
const must = (h, want) => { if (!h.includes(want)) throw new Error("missing: " + want + "\n---\n" + h); };
const mustNot = (h, bad) => { if (h.includes(bad)) throw new Error("should not show: " + bad + "\n---\n" + h); };
const make = new Function("S", code + "; return (j, mode, open, folds, tick, del) => { delBandMode = !!del; ticked.clear(); (tick || []).forEach(x => ticked.add(x)); filesOpen.clear(); (open || []).forEach(x => filesOpen.add(x)); for (const k in foldOpen) delete foldOpen[k]; Object.assign(foldOpen, folds || {}); return filesHtml(j, mode); };");
const diskOf = new Function(code + "; return diskIcon;")();
const sheetHtml = new Function(code + "; return sheetHtml;")();
const sd = {id: "sd", name: "Pi SD card", ready: true, reachable: true, active: true, free_gb: 24};
const file = (n, state) => ({id: "f" + n, name: "clip" + n + ".mov", size: 2e9, state});
const phone = (files, extra) => Object.assign({id: "p1", name: "Pixel 8a", online: true, battery_pct: 80, free_gb: 40, files, uploads: []}, extra || {});
const OPEN = {phones: true, more: true, naming: true};
const settings = (S, extra, open, folds, tick, del) => make(S)(Object.assign({mac: {ready: true, free_gb: 24}, targets: [sd], phones: [phone([file(1, "todo")])],
                                                    unsafe_files: 1, unsafe_gb: 2, drives: null, pin_set: true}, extra || {}), "settings", open, folds || OPEN, tick, del);
const files = (S, extra, open, folds, tick, del) => make(S)(Object.assign({mac: {ready: true, free_gb: 24}, targets: [sd], phones: [phone([file(1, "todo")])],
                                                    unsafe_files: 1, unsafe_gb: 2, drives: null, pin_set: true}, extra || {}), "files", open, folds || OPEN, tick, del);
CHECK
"""


def run(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    r = subprocess.run([node, "-e", HARNESS.replace("CHECK", check), PAGE], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


class FilesMenuTests(unittest.TestCase):
    def check(self, js):
        rc, err = run(js)
        self.assertEqual(0, rc, err)

    def test_a_ready_destination_says_ready_while_live_and_only_collecting_waits(self):
        # the owner, 2026-11-22: "Pi SD card (24 GB free)" was tappable while the box above said "Chosen destination not ready".
        self.check(r"""
            // 2026-11-24: copying runs by itself, so there is no Collect button at all, live or not
            for (const m of ["live", "logo"]) {
              const h = settings({mode: m});
              mustNot(h, "not ready"); must(h, "Pi SD card ready"); mustNot(h, 'id="collectall"'); mustNot(h, "data-collect=");
            }
        """)

    def test_band_and_where_sit_on_top_and_ticked_sets_can_be_renamed_together(self):
        # 2026-11-25 (the owner): pick the band (with its logo) and the venue in Files; fix several sets at once afterwards
        self.check(r"""
            const naming = {next: {band: "Other Band", where: "Boom Boom Room"}, bands: ["The Band", "Another Band", "Other Band"], bands_with_logo: ["The Band"], bands_typed: ["Another Band", "Other Band"],
                            venues: ["Boom Boom Room", "Kilowatt"], recording: null};
            const shows = [{id: "20261124-212149", title: "Other Band at Boom Boom Room", when: "Tue 24 Nov, 21:21", set: "2026-11-24 Boom Boom Room", video: [], audio: null, status: "on_pi"},
                           {id: "Other 2026-11-24", title: "Phone videos from no set", when: "", set: "", video: [], audio: null, status: "on_pi"}];
            let h = settings({mode: "logo"}, {naming, shows});
            must(h, "Next set"); must(h, 'class="nchip on" data-nb="Other Band"'); must(h, 'data-nb="The Band"'); mustNot(h, "<small>logo</small>");
            must(h, 'value="Boom Boom Room"'); must(h, '<option value="Kilowatt">'); must(h, "Logo and backdrop"); must(h, "New band"); must(h, 'id="nbdel"'); must(h, "Delete band");
            h = files({mode: "logo"}, {naming, shows}, [], Object.assign({}, OPEN, {"set:20261124-212149": true}));
            must(h, "Other Band at Boom Boom Room"); must(h, "📁 2026-11-24 Boom Boom Room"); must(h, 'data-tick="20261124-212149"'); mustNot(h, 'data-tick="Other');
            mustNot(h, "sets ticked");
            h = settings({mode: "record"}, {naming: Object.assign({}, naming, {recording: "x"}), shows});
            must(h, "Now recording"); must(h, "renames this set too");
            h = files({mode: "record"}, {naming: Object.assign({}, naming, {recording: "x"}), shows}, null, null, ["20261124-212149"]);
            must(h, "1 set ticked"); must(h, 'id="rbapply"');
        """)

    def test_each_band_is_one_plain_chip_and_only_the_current_one_lights_up(self):
        # 2026-11-30 (the owner): "the band plus a smaller logo text ... highlights both"
        self.check(r"""
            const naming = {next: {band: "Other Band", where: ""}, bands: ["Another Band", "Other Band"], bands_with_logo: ["Other Band"], bands_typed: ["Another Band", "Other Band"], venues: []};
            const h = settings({mode: "logo"}, {naming});
            if ((h.match(/data-nb="Other Band"/g) || []).length !== 1) throw new Error("Other Band twice");
            if ((h.match(/class="nchip on"/g) || []).length !== 1) throw new Error("more than one lit");
            mustNot(h, "<small>logo</small>");
        """)

    def test_delete_band_asks_which_one_then_the_chips_become_delete_buttons(self):
        self.check(r"""
            const naming = {next: {band: "Other Band", where: ""}, bands: ["Another Band", "Other Band"], venues: []};
            let h = settings({mode: "logo"}, {naming});
            must(h, 'data-nb="Another Band"'); mustNot(h, "data-bd="); must(h, "Delete band…");
            h = settings({mode: "logo"}, {naming}, null, null, null, true);
            must(h, 'data-bd="Another Band"'); must(h, 'data-bd="Other Band"'); mustNot(h, "data-nb="); must(h, "Cancel"); must(h, "Tap the band to delete");
            mustNot(h, 'class="nchip on"');
        """)

    def test_naming_copying_and_drives_moved_out_of_files_into_settings(self):
        # the owner, 2026-12-06: settings leave Files; Files keeps files (and a way to the settings)
        self.check(r"""
            const naming = {next: {band: "Other Band", where: ""}, bands: ["Other Band"], venues: []};
            const shows = [{id: "20261124-212149", title: "T", when: "w", set: "", video: [], audio: null, status: "on_pi", state: "held"}];
            const f = files({mode: "logo"}, {naming, shows});
            for (const gone of ["Name the next set", 'id="autocopy"', "Destinations and drives", 'id="macadd"', "Send videos to"]) mustNot(f, gone);
            must(f, 'id="tosettings"'); must(f, "SHOWS");
            const s = settings({mode: "logo"}, {naming, shows});
            must(s, "Naming, copying and drives"); must(s, "Next set"); must(s, 'id="autocopy"'); must(s, 'id="macadd"'); must(s, 'id="backset"'); mustNot(s, "SHOWS");
            must(files({mode: "logo"}, {mac: {ready: false}, targets: []}), "A destination needs attention");
        """)

    def test_the_short_show_setting_is_a_number_of_seconds_and_says_that_such_a_show_is_deleted(self):
        self.check(r"""
            let h = settings({mode: "logo"}, {short_show_s: 10});
            must(h, 'id="shortshow"'); must(h, 'value="10"'); must(h, "deleted for good"); must(h, "0 turns this off");
            h = settings({mode: "logo"}, {short_show_s: 0});
            must(h, 'value="0"');
            h = settings({mode: "logo"}, {});
            must(h, 'value="10"');                                            // not known yet: the default
        """)

    def test_the_auto_copy_switch_says_what_it_does_above_its_buttons_and_shows_the_state(self):
        self.check(r"""
            let h = settings({mode: "logo"}, {auto_copy: false});
            must(h, 'id="autocopy"'); must(h, '<button data-v="0" class="on">Off</button>'); must(h, '<button data-v="1" class="">On</button>');
            if (h.indexOf("Auto copy: when On") > h.indexOf('id="autocopy"')) throw new Error("hint is below the buttons");
            h = settings({mode: "logo"}, {auto_copy: true});
            must(h, '<button data-v="1" class="on">On</button>');
        """)

    def test_this_macs_camera_has_no_lens_buttons_and_no_tilt_button(self):
        self.check(r"""
            const mac = {id: "mac-owner", name: "Mac", kind: "phone", guest: false, screen: false, enabled: true};
            const h = sheetHtml(mac);
            mustNot(h, 's_lens'); mustNot(h, 's_tilt'); must(h, 's_smode');
            must(sheetHtml(Object.assign({}, mac, {id: "p1"})), 's_lens');
        """)

    def test_angle_settings_explain_before_each_control_and_the_stream_choice_is_for_phones_only(self):
        # 2026-11-30 (the owner): no stale "Kept out" note; hints ABOVE the buttons; guests have their own Feature me
        self.check(r"""
            const phoneA = {id: "a", name: "Pixel", kind: "phone", guest: false, screen: false, enabled: true};
            let h = sheetHtml(phoneA);
            mustNot(h, "Kept out"); must(h, "Stream OR Record</b> is for weaker phones"); must(h, "Record Only</b> is for a phone you do not want streamed at all");
            must(h, 'id="s_smode"');
            for (const [hint, ctl] of [["Tap the channels", 's_chs'], ["The phone's own lens buttons", 's_lens'], ["Set the phone up", 's_tilt'], ["Stream AND Record</b> does both", 's_smode']]) {
              const i = h.indexOf(hint), k = h.indexOf('id="' + ctl + '"');
              if (i < 0 || k < 0 || i > k) throw new Error("hint after its control: " + hint);
            }
            h = sheetHtml(Object.assign({}, phoneA, {guest: true, kind: "guest"}));
            mustNot(h, 's_smode'); must(h, 'id="s_enable"'); must(h, "Feature me"); mustNot(h, "Kept out");
        """)

    def test_a_destination_that_is_really_not_ready_still_says_so(self):
        self.check(r"""
            const h = settings({mode: "logo"}, {mac: {ready: false}, targets: [Object.assign({}, sd, {ready: false})]});
            must(h, "Chosen destination not ready"); mustNot(h, 'id="collectall"');
        """)

    def test_there_is_no_lock_button(self):
        # the owner, 2026-11-22: Lock (forget the PIN on this iPad) is not needed.
        self.check(r"""mustNot(files({mode: "logo"}), "lockpin"); mustNot(files({mode: "logo"}), ">Lock<");""")

    def test_adding_a_computer_is_behind_other_destinations_even_with_no_destination(self):
        self.check(r"""
            for (const h of [settings({mode: "logo"}), settings({mode: "logo"}, {mac: {ready: false}, targets: []})]) {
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

    def test_shows_come_first_with_video_and_audio_and_where_each_copy_is(self):
        """2026-11-30 (the owner): the current transfer on top, then the sets: each with Prioritize, its video and ONE multitrack audio package."""
        self.check(r"""
            const shows = [{id: "s2", title: "Other Band at Boom Boom Room", when: "Sun 29 Nov", state: "done", status: "safe", allowed: true,
                            video: [{source: "USB camera", name: "usb.ts", size_gb: 2.1, mac: "2tb", pi: false}],
                            audio: {channels: 32, size_gb: 1.9, gaps: 0, mac: "2tb", pct: 100}},
                           {id: "s1", title: "Another Band at Boom Boom Room", when: "Sun 22 Nov", state: "copying", status: "on_phones", allowed: true, first: false,
                            video: [{source: "Pixel 8a", name: "a.mp4", size_gb: 7, phone: true, pi: false, mac: null, state: "copying", pct: 38},
                                    {source: "Pixel 8a", name: "b.mp4", size_gb: 7, phone: true, pi: false, mac: null, state: "todo", pct: 0}],
                            audio: {channels: 24, size_gb: 0.4, gaps: 113, mac: null, pct: 62}},
                           {id: "s0", title: "The Band", when: "Sun 15 Nov", state: "held", status: "on_phones", allowed: false,
                            video: [{source: "moto", name: "c.mp4", size_gb: 5, phone: true, pi: false, mac: null, state: "todo"}], audio: null}];
            const now = [{from: "phone", set: "Another Band at Boom Boom Room", what: "Pixel 8a", to: "PI RECORD", pct: 38, bps: 31e6, eta_s: 240}];
            const h = files({mode: "logo"}, {shows, now, activity: {state: "copying", line: "Copying", paused: false}}, [], {});
            must(h, "Another Band at Boom Boom Room · Pixel 8a → PI RECORD"); must(h, "38%"); must(h, "31 MB/s"); must(h, ">Pause<"); must(h, "SHOWS");
            must(h, "Start syncing");                                         // a set has not been started
            must(h, 'data-prio="s1"'); must(h, 'data-prio="s0"'); mustNot(h, 'data-prio="s2"');   // nothing to prioritize on a finished set
            must(h, "not started"); must(h, "copying");
            // 2026-11-30 (the owner): every set starts folded, a finished one included; the title row carries what matters
            mustNot(h, "Multitrack audio package"); mustNot(h, "Pixel 8a · 2 videos"); mustNot(h, "VIDEO</div>");
            const o = files({mode: "logo"}, {shows, now, activity: {state: "copying", line: "Copying", paused: false}}, [],
                            Object.assign({}, OPEN, {"set:s1": true, "set:s0": true}));
            must(o, "Multitrack audio package · 24 channels"); must(o, "62%"); must(o, "113 tiny gaps");
            must(o, "Pixel 8a · 2 videos · 14 GB"); must(o, "copying 38%"); must(o, "on the phone only");
            mustNot(o, "Desk audio"); mustNot(o, "safe</span>"); mustNot(o, "Show over");
            mustNot(o, "Multitrack audio package · 32");                      // the finished one was not opened
            mustNot(h, "Pi SD card ready"); mustNot(h, "clip1.mov");
            const none = files({mode: "logo"}, {shows: [{id: "s3", title: "x", state: "waiting", status: "on_pi", video: [], audio: null}]}, [],
                               Object.assign({}, OPEN, {"set:s3": true}));
            must(none, "No audio recorded"); mustNot(none, "Start syncing");
        """)

    def test_the_length_of_a_set_sits_by_its_title_even_when_the_set_is_folded(self):
        """2026-11-30 (the owner): the length tells a lot at a glance, and every source should match: flag the ones that do not."""
        self.check(r"""
            const mk = (id, extra) => Object.assign({id, title: "T" + id, when: "Sun 29 Nov", state: "held", status: "on_pi", video: [], audio: null}, extra);
            const h = files({mode: "logo"}, {shows: [mk("a", {length_s: 112}), mk("b", {length_s: 3750.4, lengths_differ: true}), mk("c", {length_s: null}),
                                                      mk("d", {length_s: 59.6})]}, [], {});
            must(h, "1:52"); must(h, "1:02:30"); must(h, "1:00");                     // 112 s, 3750 s, and 59.6 s rounds up rather than showing 0:60
            mustNot(h, "NaN"); mustNot(h, "null");
            must(h, "lengths differ");                                                // only on the set that has it
            if (h.split("lengths differ").length !== 2) throw new Error("the chip should show once");
            mustNot(h, "Multitrack audio package");                                   // and the set is still folded
            const o = files({mode: "logo"}, {shows: [mk("e", {length_s: 100, video: [{source: "Pixel 8a", name: "a.mp4", size_gb: 1, mac: null, pi: true, dur_s: 98},
                                                                          {source: "USB camera", name: "usb.ts", size_gb: 1, mac: null, pi: true, dur_s: null}]})]}, [],
                            Object.assign({}, OPEN, {"set:e": true}));
            must(o, "1:38");                                                          // a row shows its own length when it is known
        """)

    def test_a_finished_set_leaves_the_list_and_lives_in_a_folded_archive(self):
        self.check(r"""
            const done = {id: "d", title: "Other Band at Boom Boom Room", when: "Sun 29 Nov", state: "done", status: "safe", length_s: 112, video: [], audio: null};
            const live = {id: "l", title: "The Band at Boom Boom Room", when: "Mon 30 Nov", state: "held", status: "on_pi", video: [], audio: null};
            const arch = [{id: "d", title: "Other Band at Boom Boom Room", when: "Sun 29 Nov", length_s: 112, files: ["usb.ts", "Pixel 8a.mp4"], channels: 32},
                          {id: "o", title: "Old set", when: "Thu 1 Jan", length_s: null, files: ["a.mp4"], channels: 0}];
            const h = files({mode: "logo"}, {shows: [live, done], archive: arch}, [], {});
            must(h, "The Band at Boom Boom Room"); must(h, "Archive"); must(h, "2 sets");
            mustNot(h, 'data-fold="set:d"');                                         // the finished set has no card of its own any more
            mustNot(h, "usb.ts"); mustNot(h, "Old set");                             // and the archive is folded
            const o = files({mode: "logo"}, {shows: [live, done], archive: arch}, [], Object.assign({}, OPEN, {archive: true}));
            must(o, "Other Band at Boom Boom Room"); must(o, "Old set"); must(o, "usb.ts"); must(o, "Pixel 8a.mp4"); must(o, "1:52"); must(o, "32 channels");
            mustNot(o, "2TB"); mustNot(o, "Delete set");
            mustNot(files({mode: "logo"}, {shows: [live], archive: []}, [], {}), "Archive");   // nothing archived: no section
        """)

    def test_an_opened_set_offers_delete_set_and_recent_deletes_offer_undo(self):
        self.check(r"""
            const mk = (id, extra) => Object.assign({id, title: "T" + id, when: "Sun 29 Nov", state: "held", status: "on_pi", video: [], audio: null}, extra);
            const folded = files({mode: "logo"}, {shows: [mk("a")]}, [], {});
            mustNot(folded, "data-delset");                                           // folded: nothing destructive in reach
            const o = files({mode: "logo"}, {shows: [mk("a"), mk("Other 2026-11-24")]}, [], Object.assign({}, OPEN, {"set:a": true, "set:Other 2026-11-24": true}));
            must(o, 'data-delset="a"'); mustNot(o, 'data-delset="Other');             // a group of loose phone videos is not a set
            const d = files({mode: "logo"}, {shows: [], deleted: [{show: "a", title: "Other Band at Boom Boom Room", count: 12, gb: 1.5, expires_in_s: 23 * 3600}]}, [], {});
            must(d, "Other Band at Boom Boom Room"); must(d, 'data-undo="a"'); must(d, "23 h"); must(d, "12 files");
            mustNot(files({mode: "logo"}, {shows: [], deleted: []}, [], {}), "data-undo");
            const soon = files({mode: "logo"}, {shows: [], deleted: [{show: "b", title: "x", count: 1, gb: 0, expires_in_s: 40 * 60}]}, [], {});
            must(soon, "40 min");
        """)

    def test_a_set_on_a_mac_but_not_confirmed_on_the_2tb_offers_check_the_2tb_and_never_prioritize(self):
        # 2026-12-11: grey "On Computer" said nothing; two files the 2TB held but could not confirm sat there for good
        self.check(r"""
            const sh = {id: "m", title: "T", state: "mac", status: "on_mac", audio: null,
                        video: [{source: "Pixel 7a", name: "a.mp4", size_gb: 0.6, phone: false, pi: false, mac: "mac"}]};
            const h = files({mode: "logo"}, {shows: [sh]}, [], {"set:m": true});
            must(h, 'data-check="1"'); must(h, "Check the 2TB"); must(h, "On the Mac's disk, not on the 2TB"); mustNot(h, 'data-prio="m"');
            const done = Object.assign({}, sh, {state: "done", status: "safe", video: [Object.assign({}, sh.video[0], {mac: "2tb"})]});
            const h2 = files({mode: "logo"}, {shows: [done]}, [], {"set:m": true});
            mustNot(h2, "Check the 2TB"); mustNot(h2, "not on the 2TB");
        """)

    def test_a_set_whose_send_you_stopped_says_so(self):
        self.check(r"""
            const mk = (id, extra) => Object.assign({id, title: "T" + id, when: "x", state: "waiting", status: "on_pi", video: [], audio: null}, extra);
            const h = files({mode: "logo"}, {shows: [mk("a", {send_held: true}), mk("b")]}, [], {});
            must(h, "send stopped");
            if (h.split("send stopped").length !== 2) throw new Error("only the held set should say it");
        """)

    def test_a_set_already_on_the_macs_disk_is_not_called_not_started(self):
        # found live 2026-11-30: five sets on the Mac showed "not started" + Prioritize with nothing left to copy
        self.check(r"""
            const h = files({mode: "logo"}, {shows: [{id: "m", title: "TEST at Boom Boom Room", state: "mac", status: "on_mac", video: [], audio: null}]}, [], {});
            must(h, "On the Mac's disk"); mustNot(h, "not started"); mustNot(h, "plugged in"); mustNot(h, 'data-prio="m"'); mustNot(h, 'id="syncall"');
            must(files({mode: "logo"}, {shows: [{id: "m", title: "TEST at Boom Boom Room", state: "mac", status: "on_mac", video: [], audio: null}]}, [],
                       Object.assign({}, OPEN, {"set:m": true})), "not on the 2TB yet");
        """)

    def test_start_syncing_shows_only_while_a_set_waits_and_nothing_says_safe(self):
        self.check(r"""
            const done = [{id: "a", title: "A", state: "done", status: "safe", video: [], audio: null}];
            const h = files({mode: "logo"}, {shows: done, activity: {state: "done", line: "Everything is on the 2TB ✓"}}, [], {});
            mustNot(h, "syncall"); mustNot(h, "safe</span>"); mustNot(h, "all safe"); must(h, "Everything is on the 2TB");
            const held = files({mode: "logo"}, {shows: [], activity: {state: "held", line: "2 sets waiting · tap Start syncing"}}, [], {});
            must(held, 'id="syncall"'); must(held, "2 sets waiting");
        """)

    def test_a_phone_that_needs_a_hand_or_no_destination_opens_its_fold(self):
        self.check(r"""
            const stuck = files({mode: "logo"}, {phones: [phone([file(1, "todo")], {blocked: "not connected: open the app"})]}, [], {});
            must(stuck, "not connected: open the app");
            const nodest = settings({mode: "logo"}, {mac: {ready: false}, targets: []}, [], {});
            must(nodest, "No destination yet");
        """)

    def test_free_space_is_a_small_storage_icon_coloured_by_how_much_is_left(self):
        self.check(r"""
            const h = files({mode: "logo"});
            must(h, 'class="disk'); must(h, "40 GB"); mustNot(h, "GB free on the phone");
            must(diskOf(40), "disk ok"); must(diskOf(10), "disk warn"); must(diskOf(3), "disk bad");
        """)


# The viewer's sound (vendor/program.js, used by /watch): loud by default, a refused autoplay falls back to muted and says so,
# the first touch anywhere turns it on, and the viewer's own Mute is never undone by that touch.
SOUND = r"""
const fs = require("fs");
const handlers = {};
global.window = {}; global.document = {addEventListener: (ev, f) => { (handlers[ev] = handlers[ev] || []).push(f); }};
eval(fs.readFileSync(process.argv[1], "utf8"));
let allow = false;                                              // the browser's autoplay rule: unmuted play() refused until a touch
const v = {muted: false, volume: 0.3, paused: true, addEventListener() {},
           play() { if (!this.muted && !allow) return Promise.reject(new Error("NotAllowedError")); this.paused = false; return Promise.resolve(); }};
const seen = [];
const p = window.ProgramPlayer(v, {sound: s => seen.push(s)});
const touch = () => { allow = true; (handlers.pointerdown || []).forEach(f => f()); };
const tick = () => new Promise(r => setTimeout(r, 0));
const must = (ok, what) => { if (!ok) throw new Error(what + " " + JSON.stringify({muted: v.muted, volume: v.volume, sound: p.sound(), seen})); };
(async () => {
  CHECK
  process.exit(0);                                              // the player keeps a stall timer running
})().catch(e => { console.error(e.message); process.exit(1); });
"""


def run_sound(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    js = os.path.join(os.path.dirname(PAGE), "vendor", "program.js")
    r = subprocess.run([node, "-e", SOUND.replace("CHECK", check), js], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


# Block 4 (2026-12-03): "Program Connecting". WebRTC that connects but never brings a picture used to loop forever (a connected
# peer reset the failure count); three such tries now count as failures, so the player falls back to HLS.
STALL = r"""
const fs = require("fs");
const ints = {}, urls = [];
global.setInterval = (f, ms) => { ints[ms] = f; return 1; };
global.document = {addEventListener() {}};
global.location = {hostname: "pi.lan"};
class FakePC {
  constructor() { this.iceGatheringState = "complete"; this.localDescription = {sdp: "o"}; this.connectionState = "new"; }
  addTransceiver() {} async createOffer() { return {}; } async setLocalDescription() {} close() {}
  async setRemoteDescription() { this.connectionState = "connected"; if (this.onconnectionstatechange) this.onconnectionstatechange(); }
}
global.RTCPeerConnection = FakePC; global.window = {RTCPeerConnection: FakePC};
global.fetch = async (u) => { urls.push(u); return {ok: true, status: 200, text: async () => (u.includes("whep") ? "answer" : "#EXTINF\nseg.ts")}; };
eval(fs.readFileSync(process.argv[1], "utf8"));
const v = {muted: true, paused: true, currentTime: 0, play() { return Promise.resolve(); }, addEventListener() {}, removeAttribute() {}, load() {}};
const p = window.ProgramPlayer(v, {webrtc: () => true, silent: true});
const tick = () => new Promise(r => setTimeout(r, 0));
const settle = async () => { for (let i = 0; i < 12; i++) await tick(); };
const stall = async () => { for (let i = 0; i < 6; i++) ints[1000](); await settle(); };      // 6 s of a picture that does not move
const wheps = () => urls.filter(u => u.includes("whep")).length;
const must = (ok, what) => { if (!ok) throw new Error(what + " " + JSON.stringify({mode: p.mode, wheps: wheps(), urls})); };
(async () => {
  CHECK
  process.exit(0);
})().catch(e => { console.error(e.message); process.exit(1); });
"""


def run_stall(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    js = os.path.join(os.path.dirname(PAGE), "vendor", "program.js")
    r = subprocess.run([node, "-e", STALL.replace("CHECK", check), js], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


class StopSharingButtonTests(unittest.TestCase):
    """2026-12-11 (the owner): Stop sharing for a shared screen, in two places: on its tile and in its settings."""
    def check(self, js):
        rc, err = run_fns(["esc", "screenRole"], js)
        self.assertEqual(0, rc, err)

    def test_a_screens_tile_has_a_stop_sharing_button_and_a_phone_has_none(self):
        self.check(r"""
            const h = screenRole({screen: true, screen_role: "backdrop", id: "s1"});
            must(h.includes('data-stopshare="s1"') && h.includes("Stop sharing"), "the tile button");
            must(screenRole({id: "a"}) === "", "a phone has no screen role row");
        """)

    def test_the_settings_sheet_of_a_shared_screen_has_it_too_and_no_other_angle_does(self):
        src = open(PAGE, encoding="utf-8").read()
        sheet = src[src.index("function sheetHtml(a){"):]
        sheet = sheet[:sheet.index("\n}\n")]
        self.assertRegex(sheet, r'a\.screen \? `[^`]*data-stopshare="\$\{esc\(a\.id\)\}"[^`]*Stop sharing')
        self.assertIn('"/api/angle/stop_sharing"', src)


class AnglesMissingChipTests(unittest.TestCase):
    def test_a_set_card_shows_how_many_angles_left_no_video_and_names_them(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertIn("(sh.missing || []).length", src); self.assertIn("missing</span>", src); self.assertIn("No video from: ", src)


class UsbMissingTileTests(unittest.TestCase):
    def test_a_known_camera_that_is_not_plugged_in_shows_grey_with_its_reason_and_is_not_counted_as_here(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertIn('el.classList.toggle("missing", !!a.missing)', src)
        self.assertIn('content:"NOT PLUGGED IN"', src)
        self.assertIn("!a.missing && (a.phone ? !a.phone.offline", src)               # the auto-rotation count and the green-screen picker

    def test_a_camera_that_dropped_says_reconnecting_not_didnt_start(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertIn('el.classList.toggle("reconnecting", !!a.reconnecting)', src)
        self.assertIn(".tile.reconnecting .shot::after{content:\"reconnecting", src)


class StalledCopyShownTests(unittest.TestCase):
    """2026-12-12: a copy that stopped moving says so on the Files card, says why, and offers Retry now beside Pause."""

    def test_the_card_shows_the_stalled_line_the_reason_and_a_retry_button_that_posts_to_the_server(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertIn('id="copyretry">Retry now', src)
        self.assertIn('post("/api/copy/retry"', src)
        self.assertIn("a.stalled", src)                                                  # the stalled line is shown even while bars are
        self.assertIn('stalled: "warn"', src)                                            # the top bar goes amber too
        self.assertIn('S.program_note.why === "default_down"', src)
        self.assertIn("S.program_note.text", src)                                        # 2026-12-12: the program says WHY it is on the logo while live


class WifiHintShownTests(unittest.TestCase):
    def test_both_activity_cards_show_the_slow_copy_hint(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertIn('a.line + (a.hint ? " · " + a.hint : "")', src)
        self.assertIn("(a.hint ? `<div class=\"fsum\">${esc(a.hint)}</div>` : \"\")".replace('\\"','"'), src.replace('\\"','"'))


class ProgramConnectingTests(unittest.TestCase):
    def check(self, js):
        rc, err = run_stall(js)
        self.assertEqual(0, rc, err)

    def test_webrtc_that_connects_but_shows_no_picture_three_times_falls_back_to_hls(self):
        self.check(r"""
            await p.start(); await settle(); must(p.mode === "webrtc" && wheps() === 1, "first try is WebRTC");
            await stall(); must(p.mode === "webrtc" && wheps() === 2, "second try is WebRTC");
            await stall(); must(p.mode === "webrtc" && wheps() === 3, "third try is WebRTC");
            await stall(); must(p.mode === "hls" && wheps() === 3, "after three silent tries it plays HLS");
        """)

    def test_a_picture_that_moves_clears_the_count(self):
        self.check(r"""
            await p.start(); await settle();
            await stall(); await stall();
            v.currentTime = 1; ints[1000]();                  // the picture moved: WebRTC works
            await stall(); await stall();
            must(p.mode === "webrtc" && wheps() === 5, "two more silent tries are still WebRTC");
        """)


class ViewerSoundTests(unittest.TestCase):
    def check(self, js):
        rc, err = run_sound(js)
        self.assertEqual(0, rc, err)

    def test_sound_starts_loud_and_a_refused_autoplay_says_tap_for_sound_until_touched(self):
        self.check(r"""
            p.setMuted(false); await tick(); await tick();
            must(v.muted && p.sound().blocked && !p.sound().muted, "refused autoplay plays muted and says blocked");
            must(seen.length && seen[seen.length - 1].blocked, "the page was told");
            touch(); await tick();
            must(!v.muted && v.volume === 1 && !p.sound().blocked, "a touch turns it on at full volume");
        """)

    def test_sound_is_off_until_the_viewer_asks_for_it(self):
        # 2026-12-11 (the owner): a viewer opening the page must not blast sound; the button turns it on
        self.check(r"""
            must(p.sound().muted && !p.sound().blocked, "muted from the start");
            touch(); await tick();
            must(v.volume === 0.3, "a touch anywhere does not raise the volume");
            must(p.sound().muted, "still the viewer's choice after a touch");
            p.setMuted(false); await tick();
            must(!v.muted && v.volume === 1 && !p.sound().muted, "the button turns it on at full volume");
        """)

    def test_the_viewers_mute_survives_touches_and_unmute_brings_it_back(self):
        self.check(r"""
            allow = true; p.setMuted(false); await tick();
            must(!v.muted && v.volume === 1, "loud when allowed");
            p.setMuted(true); touch(); await tick();
            must(v.muted && p.sound().muted, "a touch does not undo the viewer's mute");
            p.setMuted(false); await tick();
            must(!v.muted && !p.sound().muted, "unmute");
        """)

    def test_a_silent_player_never_makes_a_sound_whatever_is_touched(self):
        # 2026-11-25 (the owner): the control panel must never have sound
        self.check(r"""
            allow = true;
            const v2 = {muted: false, volume: 1, paused: true, addEventListener() {}, play() { this.paused = false; return Promise.resolve(); }};
            const q = window.ProgramPlayer(v2, {silent: true});
            q.setMuted(false); touch(); await tick();
            must(v2.muted, "still muted after unmute and a touch");
        """)

    def test_the_control_panel_uses_a_silent_player(self):
        src = open(PAGE, encoding="utf-8").read()
        self.assertRegex(src, r'<video id="pv"[^>]*\bmuted\b')
        self.assertRegex(src, r"ProgramPlayer\(pv, \{silent: true,")


# Any of the page's own functions, pulled out by name, with `CHECK` run after them.
FNS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const fn = name => {                       // a one-line function, a multi-line one, or a `const name = ...` line
  const m = src.match(new RegExp("^function " + name + "\\([^)]*\\)\\{.*\\}$", "m")) || src.match(new RegExp("function " + name + "\\([^)]*\\)\\{[\\s\\S]*?\\n\\}\\n"))
          || src.match(new RegExp("^const " + name + " = .*$", "m"));
  if (!m) throw new Error("not found: " + name); return m[0]; };
eval(NAMES.map(fn).join("\n"));
const must = (ok, what) => { if (!ok) throw new Error(what); };
CHECK
"""


def run_fns(names, check, page=PAGE):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    js = FNS.replace("NAMES", repr(list(names))).replace("CHECK", check)
    r = subprocess.run([node, "-e", js, page], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


class TileRowTests(unittest.TestCase):
    """The camera tiles under the program view (the owner, 2026-11-22: they ran off to the right and down; 8 is normal, more must
    still fit by putting more in a row, so the program view stays big). iPad landscape: 1156 px wide, ~280 px under the program."""

    def check(self, js):
        rc, err = run_fns(["tileGrid"], js)
        self.assertEqual(0, rc, err)

    def test_seven_tiles_are_one_row_and_eight_are_at_most_two(self):
        self.check(r"""
            const g7 = tileGrid(7, 1156, 282); must(g7.rows === 1 && !g7.scroll, "7 in one row " + JSON.stringify(g7));
            const g8 = tileGrid(8, 1156, 282); must(g8.rows <= 2 && !g8.scroll, "8 in two rows at most " + JSON.stringify(g8));
        """)

    def test_tiles_never_run_off_the_right_edge(self):
        self.check(r"""
            for (let n = 1; n <= 30; n++) for (const [W, H] of [[1156, 282], [1340, 300], [800, 250], [360, 300]]) {
              const g = tileGrid(n, W, H);
              must(g.cols * g.w + 10 * (g.cols - 1) <= W + 0.5, "too wide " + JSON.stringify({n, W, g}));
              must(g.rows === Math.ceil(n / g.cols), "rows " + JSON.stringify({n, g}));
            }
        """)

    def test_many_tiles_add_columns_before_scrolling(self):
        self.check(r"""
            const g = tileGrid(16, 1156, 282);
            must(!g.scroll && g.cols >= 8, "16 fit by adding columns " + JSON.stringify(g));
            const one = tileGrid(1, 1156, 282); must(one.w <= 300, "a lone tile stays a tile " + JSON.stringify(one));
        """)


class TileNameTests(unittest.TestCase):
    """the owner, 2026-11-22: "bring back the names of phones and of guests": the battery text squeezed them down to "Ke…"."""

    def check(self, js):
        rc, err = run_fns(["tileName"], js)
        self.assertEqual(0, rc, err)

    def test_a_phone_shows_its_name_and_model_and_a_guest_just_their_name(self):
        self.check(r"""
            must(tileName({name: "Keys", phone: {model: "Pixel 7a"}}) === "Keys (7a)", tileName({name: "Keys", phone: {model: "Pixel 7a"}}));
            must(tileName({name: "the owner + Noah", guest: true, phone: {model: "iPhone"}}) === "the owner + Noah", "guest");
            must(tileName({name: "Wide 8a", phone: {model: "Pixel 8a"}}) === "Wide 8a", "model already in the name");
            must(tileName({name: "Cam", kind: "usb"}) === "Cam", "no phone");
        """)

    def test_the_name_has_its_own_line_on_the_tile(self):
        src = open(PAGE).read()
        self.assertIn('<div class="name"></div><div class="bat"></div></div>', src)
        self.assertIn(".tile .ftxt{", src)


class TileStatsTests(unittest.TestCase):
    """the owner, 2026-11-22: battery and storage always in small letters on every phone tile; under 60 min left (either) it turns into a
    warning with the time, red under 20. The picture's chips carry the other warnings (they had vanished from phone tiles)."""

    def check(self, js):
        rc, err = run_fns(["esc", "fmtMin", "tileStats", "tileChips"], js)
        self.assertEqual(0, rc, err)

    def test_healthy_is_small_percent_and_gigabytes_with_no_time(self):
        self.check(r"""
            const s = tileStats({battery_pct: 91, minutes_left: 300, free_gb: 38.4, storage_minutes_left: 400, charging: false});
            must(s.level === "" && s.text === "91% · 38 GB", JSON.stringify(s));
            const c = tileStats({battery_pct: 50, charging: true, free_gb: 38, minutes_to_full: 40});
            must(c.level === "" && c.text.startsWith("⚡50%"), JSON.stringify(c));
        """)

    def test_under_an_hour_warns_with_the_time_and_under_20_minutes_is_red(self):
        self.check(r"""
            const b = tileStats({battery_pct: 30, minutes_left: 45, free_gb: 38, storage_minutes_left: 400});
            must(b.level === "warn" && b.text.includes("45 min") && b.text.includes("battery"), JSON.stringify(b));
            const r = tileStats({battery_pct: 9, minutes_left: 12, free_gb: 38, storage_minutes_left: 400});
            must(r.level === "bad" && r.text.includes("12 min"), JSON.stringify(r));
            const st = tileStats({battery_pct: 90, minutes_left: 400, free_gb: 3, storage_minutes_left: 25});
            must(st.level === "warn" && st.text.includes("storage") && st.text.includes("25 min"), JSON.stringify(st));
            const both = tileStats({battery_pct: 20, minutes_left: 50, free_gb: 1, storage_minutes_left: 10});
            must(both.level === "bad" && both.text.startsWith("storage"), "the worse one first " + JSON.stringify(both));
            const ch = tileStats({battery_pct: 9, minutes_left: 12, charging: true, free_gb: 38});
            must(ch.level === "", "charging is not a warning " + JSON.stringify(ch));
        """)

    def test_the_picture_shows_the_other_warnings_but_not_battery_and_storage_twice(self):
        self.check(r"""
            const h = tileChips([{kind: "battery", level: "warn", text: "battery 30%"}, {kind: "heat", level: "bad", text: "too hot"},
                                 {kind: "storage", level: "bad", text: "storage full"}]);
            must(h.includes("too hot") && h.includes("chip bad") && !h.includes("battery 30%") && !h.includes("storage full"), h);
        """)


class ArmedColourTests(unittest.TestCase):
    """the owner, 2026-11-22: the lights' convention. Auto backdrop on: purple while the band plays (armed, video showing), green while it
    is quiet (the backdrop is showing), red when it is on but has no sound to listen to. Same grammar on Auto / Smart."""

    def check(self, js):
        rc, err = run_fns(["armLook"], js)
        self.assertEqual(0, rc, err)

    PRE = r"""
        const cam = (id, extra) => Object.assign({id, enabled: true, phone: {offline: false}}, extra || {});
        const st = (extra) => Object.assign({auto_backdrop: true, control: "auto", live: true, on_air: "a", smart_ok: true,
            audio: {online: true, silent: false, meter: {kick: 900, snare: 800, floor: 500, max: 20000}},
            director: {held: null, featured: []}, angles: [cam("a"), cam("b")]}, extra || {});
    """

    def test_auto_backdrop_is_purple_playing_green_quiet_red_without_sound_and_plain_off(self):
        self.check(self.PRE + r"""
            must(armLook(st()).ab === "armed", "playing = purple");
            must(armLook(st({audio: {online: true, silent: true, meter: {}}, on_air: "logo"})).ab === "active", "quiet = green");
            must(armLook(st({audio: {online: true, silent: false, meter: null}})).ab === "dead", "no levels = red");
            must(armLook(st({audio: {online: false, silent: false, meter: {}}})).ab === "dead", "no sound = red");
            must(armLook(st({auto_backdrop: false})).ab === "", "off = plain");
        """)

    def test_auto_is_green_while_it_cuts_purple_while_paused_and_red_with_nothing_to_rotate(self):
        self.check(self.PRE + r"""
            must(armLook(st()).ctl === "active", "cutting = green");
            must(armLook(st({on_air: "logo"})).ctl === "armed", "on the backdrop = purple");
            must(armLook(st({director: {held: "a", featured: []}})).ctl === "armed", "held = purple");
            must(armLook(st({live: false})).ctl === "armed", "between shows = purple");
            must(armLook(st({angles: [cam("a"), cam("b", {enabled: false})]})).ctl === "dead", "one camera = red");
            must(armLook(st({control: "smart", smart_ok: false})).ctl === "dead", "smart without the mixer = red");
            must(armLook(st({control: "manual"})).ctl === "", "manual = plain");
        """)


class SoundOutMeterTests(unittest.TestCase):
    """Session 3: the control room shows the level actually going to the TVs and viewers (after the auto gain and the quiet gate)."""

    def check(self, js):
        rc, err = run_fns(["outLook", "dbPct"], js)
        self.assertEqual(0, rc, err)

    def test_the_bar_reads_the_level_going_out_and_says_when_it_is_muted_or_missing(self):
        self.check(r"""
            const on = x => Object.assign({on: true, source: "desk", out_db: -12, muted: false}, x || {});
            let L = outLook(on()); must(L.w === 80 && L.text === "-12 dB" && L.cls === "", "playing: " + JSON.stringify(L));
            L = outLook(on({out_db: -1})); must(L.cls === "hot", "near full scale is amber");
            L = outLook(on({out_db: -90})); must(L.w === 0 && L.text === "silence", "nothing going out");
            L = outLook(on({muted: true})); must(L.cls === "muted" && /quiet/.test(L.text), "muted in the quiet");
            L = outLook(on({source: ""})); must(L.cls === "dead" && /nothing/.test(L.text), "no sound arriving");
            L = outLook({on: false}); must(L.cls === "dead" && L.text === "off", "no sound at all");
        """)

    def test_the_bar_and_the_quiet_switch_are_on_the_page(self):
        page = open(PAGE).read()
        self.assertIn('id="omtr"', page.split('<aside class="side left">')[1].split("</aside>")[0])
        self.assertIn('id="omtr2"', page)                      # Sound in and Sound out: two bars
        self.assertIn('id="qmute"', page); self.assertIn("/api/quiet_mute", page)
        self.assertNotIn("snddelay", page); self.assertNotIn("/api/audio_delay", page)    # 2026-11-24: not on the iPad (the API stays)

    def test_one_sound_meter_whose_tap_opens_the_sound_menu_not_the_stream_menu(self):
        page = open(PAGE).read()
        left = page.split('<aside class="side left">')[1].split("</aside>")[0]
        self.assertNotIn('id="qmeter"', left)                          # the quiet meter and Sound out are one bar now
        self.assertIn('id="qline"', left)                              # the quiet line is drawn on it
        self.assertIn('$("#omtr").onclick = () => openSound();', page)
        self.assertNotIn("TVs ≈ 2 s behind", page)
        self.assertNotIn('id="meters"', page)                          # the 32 channel bars are gone
        stream = page.split("function streamHtml")[1].split("async function openWatch")[0]
        self.assertNotIn("snddelay", stream); self.assertNotIn("qmute", stream)   # the sound settings moved to the Sound menu


class MeterScaleTests(unittest.TestCase):
    """Block 3 (2026-12-03): Sound in and Sound out are drawn the lights' way, from dB: a held fill (3 s), the live bar, ticks at -30/-20/-10."""

    def check(self, js):
        rc, err = run_fns(["levelDb", "dbPct", "inPct", "holdPeak", "inLook", "meterLevel", "outLook"], js)
        self.assertEqual(0, rc, err)

    def test_raw_levels_become_db_below_clipping_and_a_percent_of_a_minus_60_to_0_bar(self):
        self.check(r"""
            must(levelDb(32767) === 0, "full scale is 0 dB");
            must(Math.abs(levelDb(3277) + 20) < 0.1, "a tenth is -20 dB");
            must(levelDb(0) === -120 && levelDb(null) === -120 && levelDb(-5) === -120, "nothing is -120");
            must(levelDb(99999) === 0, "over full scale stays at 0");
            must(dbPct(0) === 100 && dbPct(-60) === 0 && dbPct(-30) === 50 && dbPct(-120) === 0 && dbPct(6) === 100, "the bar runs -60..0");
        """)

    def test_the_in_bar_is_the_raw_input_full_at_minus_10_db(self):
        """2026-12-03 (the owner): Sound in shows the raw input, scaled so -10 dB is the top ("where we want people to stay under")."""
        self.check(r"""
            must(inPct(-10) === 100 && inPct(-60) === 0 && inPct(-35) === 50 && inPct(0) === 100 && inPct(-120) === 0, "the in bar runs -60..-10");
            const m = {raw_db: -30, line_db: -45, level: 3277, floor: 1000, max: 20000};
            const L = inLook(m, false);
            must(Math.abs(L.live - 60) < 0.01 && Math.abs(L.w - 60) < 0.01, "-30 dB sits 60% along: " + L.live);
            must(Math.abs(L.line - 30) < 0.01, "the line (-45 dB raw) is 30% along, on the same scale: " + L.line);
            must(/-30 dB/.test(L.text) && /quiet below -45 dB/.test(L.text) && !/3277/.test(L.text), "text is in raw dB: " + L.text);
            must(!L.hot && inLook({raw_db: -9, line_db: -45}, false).hot && inLook({raw_db: -10, line_db: -45}, false).hot, "hot from -10 dB up");
            must(inLook(m, true).text.indexOf("QUIET") >= 0, "says quiet when quiet");
            must(inLook(null, false).w === 0, "no meter: empty bar");
        """)

    def test_an_older_server_without_raw_db_is_lowered_by_the_lights_gain(self):
        self.check(r"""
            const L = inLook({level: 3277, floor: 328, max: 20000}, false);          // -20 dB and -40 dB in the lights' units
            must(Math.abs(L.db + 40) < 0.2 && Math.abs(L.line - inPct(levelDb(328) - 20)) < 0.01, "the line falls back the same way");
            must(Math.abs(L.live - inPct(-40)) < 0.2, "-20 dB lights = -40 dB raw: " + L.live);
        """)

    def test_the_held_fill_keeps_the_peak_for_three_seconds_then_falls_to_the_live_level(self):
        self.check(r"""
            let h = holdPeak("t1", -20, 1000); must(h === -20, "first value");
            h = holdPeak("t1", -40, 2500); must(h === -20, "held 1.5 s later: " + h);
            h = holdPeak("t1", -40, 4100); must(h === -40, "3 s later it drops to the live level: " + h);
            h = holdPeak("t1", -10, 4200); must(h === -10, "a new peak takes over at once");
            h = holdPeak("t2", -50, 4200); must(h === -50, "each bar keeps its own peak");
        """)


class UprightGuestTests(unittest.TestCase):
    """the owner, 2026-11-22: a guest's phone held upright sends nothing (the page says turn it sideways) and picks up again sideways."""
    FILM = os.path.join(os.path.dirname(PAGE), "film.html")

    def check(self, js):
        rc, err = run_fns(["outTrack"], js, self.FILM)
        self.assertEqual(0, rc, err)

    def test_upright_sends_nothing_and_sideways_sends_the_camera_or_the_crop(self):
        self.check(r"""
            globalThis.stream = {}; globalThis.camTrack = "cam"; globalThis.cvTrack = null;
            globalThis.landscape = () => false;
            must(outTrack() === null, "upright: nothing goes out");
            globalThis.landscape = () => true;
            must(outTrack() === "cam", "sideways: the camera");
            globalThis.cvTrack = "crop"; must(outTrack() === "crop", "sideways and zoomed: the crop");
        """)

    def test_every_track_swap_goes_through_it(self):
        src = open(self.FILM).read()
        self.assertEqual(0, src.count("replaceTrack(camTrack)") + src.count("replaceTrack(cvTrack)"), "a swap that skips outTrack()")

class FiltersRowTests(unittest.TestCase):
    def test_the_row_shows_each_filter_and_only_the_selected_ones_settings(self):
        js = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const m0 = src.match(/function renderFilters\(\)\{[\s\S]*?\n\}\n/), sm = src.match(/const sld = [^\n]*\n/); if (!m0 || !sm) throw new Error("renderFilters not found");
const m = [sm[0] + m0[0]];
const row = {dataset: {}, hidden: false, innerHTML: ""};
const $ = sel => sel === "#looks" ? row : (row.innerHTML.includes('id="' + sel.slice(1) + '"') ? {value: "", checked: false} : null);
const esc = s => String(s), document = {activeElement: null};
let S = {}, fsel = null;
const items = [{id: "neon", name: "Neon edges", kind: "steady", strength: 0.8, hold: true, bounce: true, strength_lo: "Faint", strength_hi: "Vivid"},
               {id: "melt", name: "Melt", kind: "curve", strength: 1, hold: false, bounce: true, seconds: 9, strength_lo: "Subtle", strength_hi: "Full",
                options: [{key: "drip", label: "Drip speed", kind: "num", min: 0.001, max: 0.012, step: 0.001, value: 0.004, lo: "Slow", hi: "Fast"}, {key: "c1", label: "Colour 1", kind: "color", value: "#FF0000"}]},
               {id: "wash", name: "Colour wash", kind: "steady", strength: 0.5, hold: true, bounce: true}];
const run = (on, sel) => { S = {filters: {available: true, on: sel, curve_s: 9, items}}; fsel = sel; new Function("S", "$", "esc", "document", m[0] + "; renderFilters(); return 0;")(S, $, esc, document); };
const eq = (a, b) => { if (a !== b) throw new Error(a + " != " + b); };
S = {filters: {available: false}}; new Function("S", "$", "esc", "document", m[0] + "; renderFilters();")(S, $, esc, document); eq(row.hidden, true);   // not the Mac app
row.dataset = {}; run(null, "neon");
eq(row.hidden, false); eq(row.innerHTML.includes(">Neon edges<"), true); eq(row.innerHTML.includes(">Colour wash<"), true); eq(row.innerHTML.includes("Artsy"), false); eq(row.innerHTML.includes(">Looks<"), false);
eq(row.innerHTML.includes('id="fstr"'), true); eq(row.innerHTML.includes('id="fbounce"'), true); eq(row.innerHTML.includes('id="fcol"'), false);   // every effect has Beat Bounce, the steady ones too
eq(row.innerHTML.includes("<small>Faint</small>"), true); eq(row.innerHTML.includes("<small>Vivid</small>"), true);                           // the words at the two ends of the Strength slider
row.dataset = {}; run(null, "melt"); eq(row.innerHTML.includes('id="fbounce"'), true); eq(row.innerHTML.includes('id="fcol"'), false);
row.dataset = {}; run(null, "melt"); eq(row.innerHTML.includes('data-opt="drip"'), true); eq(row.innerHTML.includes('type="color" data-opt="c1"'), true); eq(row.innerHTML.includes("Drip speed"), true);
eq(row.innerHTML.includes("<small>Slow</small>"), true); eq(row.innerHTML.includes("<small>Fast</small>"), true);                              // ... and of each tuning slider
eq((row.innerHTML.match(/<input type="range"/g) || []).length, 2);                                                                              // Strength and Drip speed: each one a row of its own
eq((row.innerHTML.match(/class="rng"[^>]*>[^<]*<small>[^<]*<\/small><input type="range"[^>]*><small>[^<]*<\/small><\/span>/g) || []).length, 2);
// Beat Bounce (2026-12-21, was "Always on") is at the top, above every slider, with the note about the beat on the same row; the colours share ONE line, after the sliders
row.dataset = {}; run(null, "melt"); eq(row.innerHTML.indexOf('id="fbounce"') < row.innerHTML.indexOf('id="fstr"'), true); eq(row.innerHTML.indexOf('id="fbounce"') < row.innerHTML.indexOf('data-opt="drip"'), true);
eq(row.innerHTML.indexOf('id="fbounce"') < row.innerHTML.indexOf('id="fbeat"'), true); eq(row.innerHTML.indexOf('id="fbeat"') < row.innerHTML.indexOf('id="fstr"'), true);   // the note sits right of the checkbox, above the sliders
eq((row.innerHTML.match(/<div class="fbtns">[\s\S]*?<\/div>/) || [""])[0].split("<button").length - 1, 3, "the effect buttons share one line");
items.push({id: "four", name: "Four colours", kind: "steady", strength: 0.5, options: [{key: "speed", label: "Speed", kind: "num", min: 0, max: 1, step: 0.1, value: 0.5, lo: "Slow", hi: "Fast"}].concat([1, 2, 3, 4].map(n => ({key: "c" + n, label: "Colour " + n, kind: "color", value: "#FF0000"})))});
row.dataset = {}; run(null, "four");
eq((row.innerHTML.match(/class="rng crow"/g) || []).length, 1); eq((row.innerHTML.match(/type="color" data-opt="c\d"/g) || []).length, 4); eq(row.innerHTML.includes(">Colours<"), true);
eq(row.innerHTML.indexOf('data-opt="speed"') < row.innerHTML.indexOf('class="rng crow"'), true); eq(row.innerHTML.includes("Colour 1 <input"), false);
items.pop();
row.dataset = {}; run(null, "neon"); eq(row.innerHTML.includes("data-opt"), false);                                                                   // no options: none shown
// 2026-12-22: no On/Off row; the effect that is on is lit and its settings show; with none on there are no settings at all
row.dataset = {}; run(null, "neon"); eq(row.innerHTML.includes("fstate"), false); eq(row.innerHTML.includes("Turn on"), false); eq(row.innerHTML.includes("Turn off"), false);
eq(/data-id="neon" class="on sel"/.test(row.innerHTML), true); eq(/data-id="melt" class=""/.test(row.innerHTML), true);
row.dataset = {}; run(null, null); eq(row.innerHTML.includes('id="fstr"'), false); eq(row.innerHTML.includes('id="fbounce"'), false); eq(row.innerHTML.includes('data-id="melt"'), true);
// Green screen is NOT in the row any more: it has its own section below, with its own switch
const withGs = (sel, on) => { S = {filters: {available: true, on: sel, curve_s: 9, items}, greenscreen: {available: true, on}}; fsel = sel; row.dataset = {};
  new Function("S", "$", "esc", "document", m[0] + "; renderFilters(); return 0;")(S, $, esc, document); };
withGs("neon", false); eq(row.innerHTML.includes('data-id="greenscreen"'), false); eq(row.innerHTML.includes('id="fstr"'), true); eq(row.innerHTML.includes("Green screen"), false);
withGs("neon", true); eq(row.innerHTML.includes('id="fstr"'), true, "the effect keeps its settings while green screen is on");
"""
        r = subprocess.run(["node", "-e", js, PAGE], capture_output=True, text=True, timeout=30)
        self.assertEqual(0, r.returncode, r.stderr)


class GreenScreenTwoSlidersTests(unittest.TestCase):
    """2026-12-22: Remove reaches much further (similarity up to 0.6) and a second slider, Soft edge, sets the edge softness on its own."""
    def test_remove_reaches_the_top_of_the_range_and_soft_edge_is_its_own_slider(self):
        with open(PAGE, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('id="gssim"', src); self.assertIn('id="gssoft"', src)
        self.assertIn("gsSim = v => +(0.01 + 0.59 * v)", src)                                      # the far end of Remove is 0.6
        self.assertIn("blend: gsBlend(+$(\"#gssoft\").value)", src)                               # the edge softness comes from its own slider
        self.assertLess(src.index('id="gssim"'), src.index('id="gssoft"'))


class MacCameraSwitchPageTests(unittest.TestCase):
    def test_the_switch_lives_in_settings_under_the_qr_and_only_shows_in_the_mac_app(self):
        with open(PAGE, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('id="maccam" hidden', src); self.assertIn("api_.mac_camera", src)
        self.assertLess(src.index('id="qrs"'), src.index('id="maccam"'))
        self.assertLess(src.index('id="maccam"'), src.index('id="sout"'))

class LayoutRuleTests(unittest.TestCase):
    """2026-12-09 layout pass: the page's CSS rules that keep small windows usable (checked in the source, since no browser runs here)."""

    def setUp(self):
        self.src = open(PAGE, encoding="utf-8").read()

    def test_a_hidden_effects_row_is_really_hidden(self):
        # .looks is display:flex, which beats the hidden attribute: Green screen's row showed under every other effect
        self.assertIn(".looks[hidden]{display:none}", self.src)

    def test_short_windows_keep_every_side_button_reachable(self):
        self.assertIn(".side{overflow-y:auto;scrollbar-width:none}", self.src)       # a bar that does not fit scrolls, it never hides buttons
        self.assertIn("@media (max-height:800px) and (min-width:761px){#ctl{flex-direction:row}", self.src)
        self.assertIn("@media (max-height:640px) and (min-width:761px){", self.src)

    def test_settings_switches_have_equal_cells(self):
        self.assertIn('class="seg eq" id="${id}" style="--n:${opts.length === 4 ? 2 : opts.length}"', self.src)
        self.assertIn(".seg.eq{display:grid;grid-template-columns:repeat(var(--n,3),minmax(0,1fr))", self.src)


class PulseOnTheBeatPageTests(unittest.TestCase):
    def test_the_effects_row_has_its_sliders_back_and_says_when_the_beat_is_found(self):
        with open(PAGE, encoding="utf-8") as f:
            src = f.read()
        for back in ('id="fstr"', 'id="fbounce"', "data-opt"):
            self.assertIn(back, src, back)                                             # 2026-12-21: Strength, Beat Bounce and the tuning sliders
        for gone in ('id="fevery"', "/api/filter/every"):
            self.assertNotIn(gone, src, gone)                                          # one pulse length: every 4th beat
        self.assertNotIn('id="fcol"', src)                                             # Border's colour went with Border
        self.assertIn("waiting for the beat", src)                                    # no lock: nothing pulses, and it says why
        self.assertIn("no sound to follow: ", src)
        for say in ("bouncing on the beat", "just on", "no beat found yet: glowing gently", "no beat found yet: holding steady"):
            self.assertIn(say, src, say)                                               # the looks and Cartoon / Wash do not wait for a beat: they glow gently / hold steady without one


class EffectsClickingMakesSenseTests(unittest.TestCase):
    """2026-12-21: what the Effects window shows always matches what the server says is on, and the settings are always there for the effect being shown."""
    JS = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const pick = n => { const m = src.match(new RegExp("(?:async )?function " + n + "\\([\\s\\S]*?\n\\}\n")); if (!m) throw new Error(n + " not found"); return m[0]; };
const code = (src.match(/const sld = [^\n]*\n/)[0]) + ["renderFilters", "fxTap"].map(pick).join("\n") + "\nconst fxIsOn = id => (S.filters || {}).on === id;";
const items = [{id: "neon", name: "Neon edges", kind: "steady", strength: 0.8, hold: true, bounce: true},
  {id: "warp", name: "Warp", kind: "curve", strength: 1, hold: false, bounce: true, seconds: 9, options: [{key: "size", label: "Size", kind: "num", min: 0, max: 1, step: 0.01, value: 0.5}]},
  {id: "cycle", name: "Colour wash", kind: "steady", strength: 0.5, hold: true, bounce: true},
  {id: "softglow", name: "Soft glow", kind: "steady", look: true, strength: 0.7, hold: true, bounce: true},
  {id: "sparks", name: "Sparks", kind: "steady", look: true, strength: 0.7, hold: true, bounce: true, options: [{key: "amount", label: "How many sparks", kind: "num", min: 0, max: 1, step: 0.05, value: 0.5, lo: "Few", hi: "Lots"}]}];
const row = {dataset: {}, hidden: false, innerHTML: "", querySelector: () => null};
const calls = [];
// a stand-in server: the same on/off rules as the app (tap an effect that is on = off; id null = all off)
const world = {S: {filters: {available: true, on: null, curve_s: 9, items}, greenscreen: {available: true, on: false}}, fsel: null};
const api = async (path, body) => { calls.push([path, body]); if (path === "/api/filter") { const f = world.S.filters; f.on = body.id === null ? null : (f.on === body.id ? null : body.id); } };
const gsSend = extra => { world.S.greenscreen.on = extra.on; };
const els = {"#looks": row};
const $ = sel => els[sel] || (row.innerHTML.includes('id="' + sel.slice(1) + '"') ? {value: "", checked: false} : null);
const esc = s => String(s), document = {activeElement: null}, toast = () => {};
const renderGreenscreen = () => {};
// build one scope with S and fsel as live variables
const scope = new Function("world", "$", "esc", "document", "api", "gsSend", "toast", "renderGreenscreen",
  "let fsel = null; const g = () => world.S; " + code.replace(/\bS\b/g, "world.S") +
  "; return {renderFilters, fxTap, get fsel(){return fsel;}, set fsel(v){fsel = v;}};")(world, $, esc, document, api, gsSend, toast, renderGreenscreen);
const eq = (a, b, m) => { if (a !== b) throw new Error((m || "") + " got " + a + " want " + b); };
const show = () => { scope.renderFilters(); };
const onBtn = id => new RegExp('data-id="' + id + '" class="[^"]*\\bon\\b').test(row.innerHTML);
const hasSliders = () => row.innerHTML.includes('id="fstr"');
const check = (label) => {                // the screen must match the server, whatever was clicked: the lit button is the effect that is on, and its settings are showing (none on: none showing)
  const on = world.S.filters.on;
  for (const f of world.S.filters.items) eq(onBtn(f.id), on === f.id, label + " button " + f.id);
  eq(hasSliders(), on !== null, label + " sliders only while an effect is on");
  eq(row.innerHTML.includes('id="fbounce"'), on !== null, label + " Beat Bounce with the sliders");
  eq(row.innerHTML.includes("fstate"), false, label + " no On/Off row");
};
const click = async (id) => { scope.fxTap(id); await Promise.resolve(); row.dataset = {}; show(); };
(async () => {
  show(); check("start");
  await click("warp"); check("first tap on Warp"); eq(world.S.filters.on, "warp");           // turns it on, its settings appear
  await click("neon"); check("tap Neon"); eq(world.S.filters.on, "neon");                    // one filter at a time: Warp goes off
  await click("neon"); check("tap Neon again"); eq(world.S.filters.on, null);                 // tapping the one that is on turns it off, and its settings go
  await click("neon"); check("Neon back on");
  await click("cycle"); await click("cycle"); check("wash on then off"); eq(world.S.filters.on, null);
  await click("warp"); await click("cycle"); check("back to Colour wash"); eq(world.S.filters.on, "cycle");
  await click("warp"); await click("neon"); await click("warp"); check("Warp after the round trip");
  world.S.filters.on = null; row.dataset = {}; show(); check("the server turned it off by itself");
  await click("warp"); world.S.filters.items.find(i => i.id === "warp").bounce = false; row.dataset = {}; show(); eq(row.innerHTML.includes('id="fbounce"'), true, "Beat Bounce stays, unticked, when the effect is just on");
  // the looks (Glow, Sparks) behave like every other effect, and follow the beat where there is one
  await click("softglow"); check("first tap on Glow");
  eq(row.innerHTML.includes('id="fbeat"'), true, "the note is always on the Beat Bounce row");
  world.S.filters.beat = {locked: true, bpm: 120}; row.dataset = {}; show();
  eq(row.innerHTML.includes('id="fbeat"'), true, "a look says whether it has the beat");
  await click("sparks"); check("tap Sparks"); eq(onBtn("softglow"), false, "Glow no longer lit");
  eq(row.innerHTML.includes('data-opt="amount"'), true, "Sparks has its own slider");
  eq(row.innerHTML.includes('id="fhold"'), false, "Always on is gone: it is Beat Bounce now");
  await click("neon"); eq(row.innerHTML.includes('id="fbounce"'), true, "Cartoon has Beat Bounce too");
  await click("neon"); check("Cartoon off"); await click("sparks"); await click("sparks"); check("Sparks off");
  world.S.filters.beat = null;
})().catch(e => { console.error(e.message); process.exit(1); });
"""
    def test_the_screen_matches_the_server_after_any_sequence_of_clicks(self):
        r = subprocess.run(["node", "-e", self.JS, PAGE], capture_output=True, text=True, timeout=60)
        self.assertEqual(0, r.returncode, r.stderr)


if __name__ == "__main__":
    unittest.main()


class ScreenShareTileTests(unittest.TestCase):
    """Session 4: a screen share's tile carries the sharer's name and its setting, "Backdrop in silence" or "Show while playing"."""

    def check(self, js):
        rc, err = run_fns(["screenRole", "esc"], js)
        self.assertEqual(0, rc, err)

    def test_the_setting_shows_both_choices_with_the_current_one_lit(self):
        self.check(r"""
            let h = screenRole({id: "guest-s1", screen: true, screen_role: "backdrop"});
            must(/Backdrop in silence/.test(h) && /Show while playing/.test(h), "both choices: " + h);
            must(/class="srole on" data-role="backdrop"/.test(h) && /class="srole" data-role="playing"/.test(h), "backdrop lit: " + h);
            h = screenRole({id: "guest-s1", screen: true, screen_role: "playing"});
            must(/class="srole on" data-role="playing"/.test(h), "playing lit: " + h);
            must(screenRole({id: "p1"}) === "", "a camera has none");
        """)

    def test_a_tap_on_the_setting_is_not_a_cut(self):
        page = open(PAGE).read()
        self.assertIn('e.target.closest(".gear, .srole")', page)
        self.assertIn("screen_role", page)


# The Stream menu (2026-11-22, session 5): drawn by streamHtml(S) so its words and choices can be pinned here.
STREAM = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const grab = (re) => { const m = src.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const fn = name => grab(new RegExp("function " + name + "\\([^)]*\\)\\{[\\s\\S]*?\\n\\}\\n"));
const line = name => grab(new RegExp("const " + name + " = [^\\n]*\\n"));
const code = [line("esc"), fn("relayLine"), grab(/const INTERNET = [\s\S]*?\n(?=async function openWatch)/), fn("soundLine"), fn("streamHtml")].join("\n");
const draw = new Function("S", code + "; return streamHtml();");
const must = (h, want) => { if (!h.includes(want)) throw new Error("missing: " + want + "\n---\n" + h); };
const mustNot = (h, bad) => { if (h.includes(bad)) throw new Error("should not show: " + bad + "\n---\n" + h); };
const base = {live: false, guests_open: true, film_code: "ab12cd", film_no_code: false, internet: "off", sound: {on: false}};
const st = x => draw(Object.assign({}, base, x || {}));
const lit = (h, label) => { const m = h.match(new RegExp('<button data-v="[^"]*" class="on">' + label + "</button>")); if (!m) throw new Error("not lit: " + label + "\n---\n" + h); };
CHECK
"""


def run_stream(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    r = subprocess.run([node, "-e", STREAM.replace("CHECK", check), PAGE], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


class StreamMenuTests(unittest.TestCase):
    def check(self, js):
        rc, err = run_stream(js)
        self.assertEqual(0, rc, err)

    def test_filming_offers_with_the_code_no_code_and_closed(self):
        # the owner, 2026-11-22: "why no open without code?" -> a no-code choice for the Wi-Fi (the internet still needs the code).
        self.check(r"""
            const h = st();
            must(h, ">Open, with the code<"); must(h, ">Open, no code<"); must(h, ">Closed<");
            lit(h, "Open, with the code");
            lit(st({film_no_code: true}), "Open, no code"); must(st({film_no_code: true}), "any Wi-Fi");
            lit(st({guests_open: false}), "Closed");
            lit(st({film_code: ""}), "Open, no code");            // an old settings file with no code was already open on the Wi-Fi
        """)

    def test_the_stream_sheet_is_now_called_settings_and_links_to_naming_copying_and_drives(self):
        self.check(r"""
            must(st(), "<h2>Settings</h2>"); mustNot(st(), "<h2>Stream</h2>"); must(st(), 'id="s_copy"');
            if (!require("fs").readFileSync(process.argv[1], "utf8").includes('id="watchbtn">Settings<')) throw new Error("the button still says Stream");
        """)

    def test_viewing_has_its_own_three_buttons_apart_from_filming(self):
        # the owner, 2026-12-06: viewing access Closed / Open with code / Open (no code)
        self.check(r"""
            must(st(), 'id="v_open"'); must(st(), "Open, no code"); must(st(), ">Viewing<");
            must(st({view_access: "closed"}), "Closed: the Viewer page");
            must(st({view_access: "code", view_code: "sesame"}), "<b>sesame</b>");
        """)

    def test_the_hdmi_row_is_hidden_everywhere_for_now(self):
        # the owner, 2026-12-06: HDMI out never worked: the row is gone (the code stays), on the Pi too
        self.check(r"""
            for (const h of [st(), st({engine: {sinks: {hdmi: {configured: true}}}}), st({hdmi_mode: "on"})]) {
              mustNot(h, "TVs on the Pi's HDMI"); mustNot(h, 'id="hdmi_f"');
            }
        """)

    def test_the_internet_control_says_what_the_relay_is_doing(self):
        self.check(r"""
            mustNot(st(), "relay");                                               // internet off, no key: nothing to say
            must(st({internet: "code"}), "No Cloudflare relay key");              // door open but no key on the Pi
            const on = {internet: "code", turn: {on: true, gb: 12.3, cap: 800, capped: false, guests: 2}};
            must(st(on), "about 12.3 of 800 GB"); must(st(on), "2 guests using it now");
            const one = st({internet: "code", turn: {on: true, gb: 0, cap: 800, capped: false, guests: 1}});
            must(one, "(1 guest using it now)");
            must(st({internet: "off", turn: {on: true, gb: 800, cap: 800, capped: true, guests: 0}}), "used up");
        """)

    def test_no_test_the_tvs_and_no_past_shows(self):
        self.check(r"""
            for (const h of [st(), st({live: true})]) {
              mustNot(h, "Test the TVs"); mustNot(h, "testtv"); mustNot(h, "Past shows"); mustNot(h, "pastshows");
            }
        """)

    def test_the_settings_sit_beside_the_qr(self):
        # One QR left an empty space on its right: Filming and Internet now share the row with it.
        self.check(r"""
            const h = st();
            const top = h.slice(h.indexOf('class="strtop"'), h.indexOf('id="roster"'));
            must(top, 'id="qrs"'); must(top, 'id="g_open"'); must(top, 'id="inet"');
        """)


class ZoomCircleTests(unittest.TestCase):
    """the owner, 2026-11-22: no zoom on the USB camera or the backdrop, "and don't do the circle that makes it look like it works".
    The circle shows only when the picture on air can zoom: a phone, a guest camera, a screen share."""

    def check(self, js):
        rc, err = run_fns(["canZoom"], js)
        self.assertEqual(0, rc, err)

    def test_the_circle_only_where_a_zoom_works(self):
        self.check(r"""
            const S = (d, kind) => ({live: true, director: Object.assign({target: "x", landed: true, logo: false}, d),
                                     angles: [{id: "x", kind: kind || "phone"}]});
            if (!canZoom(S({}))) throw new Error("a phone on air zooms");
            if (!canZoom(S({}, "guest")) || !canZoom(S({}, "screen"))) throw new Error("a guest and a share zoom");
            if (canZoom(S({}, "usb"))) throw new Error("the USB camera does not");
            if (canZoom(S({logo: true}))) throw new Error("the backdrop does not");
            if (canZoom({live: true, director: {target: "mac-x", landed: true, logo: false}, angles: [{id: "mac-x", kind: "phone"}]})) throw new Error("this Mac's camera does not");
            if (canZoom(S({target: null}))) throw new Error("nothing on air: nothing to zoom");
            if (canZoom(S({landed: false}))) throw new Error("not landed yet: the Pi would refuse");
            if (canZoom(Object.assign(S({}), {live: false}))) throw new Error("not live");
        """)


class UsbRecordTileTests(unittest.TestCase):
    def test_a_usb_tile_recording_in_4k_says_it_is_not_live(self):
        # the owner, 2026-11-22: the USB cameras record 4K only while recording, and that 4K never goes live: the tile says so.
        h = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "index.html")).read()
        self.assertIn('function recOnlyChip(a){ return a.rec_only ? `<span class="chip">recording only · not live</span>` : ""; }', h)
        self.assertIn('$(".warns", el).innerHTML = recOnlyChip(a); return;', h)                     # the USB tile
        self.assertIn('$(".warns", el).innerHTML = recOnlyChip(a) + tileChips(p.alerts || []);', h)   # and a phone kept out: same chip (2026-11-25)
        # the "OUT OF STREAM" badge too: a USB camera recording 4K gets it like a camera with the button off
        self.assertIn('else if (a.rec_only) bad.push(`<span class="b">OUT OF STREAM</span>`);', h)


class CornerLogoSwitchTests(unittest.TestCase):
    """2026-12-21: the logo (or band name) in the corner is an Effects setting, next to Fade cuts; only for a band that has a corner logo file. It is not in the Backdrop or Green screen menus."""

    def setUp(self):
        self.html = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html"), encoding="utf-8").read()
        self.menu = self.html[self.html.index("function openBackdrops("):self.html.index("// ── the Sound meter")]
        self.fx = self.html[self.html.index("function openEffects("):self.html.index("function mountFx(")]

    def test_the_switch_is_in_the_effects_window_and_only_when_the_band_has_a_logo(self):
        self.assertIn('id="logobtn"', self.fx)
        self.assertIn("Logo and band name", self.html)
        self.assertIn("lb.hidden = !C.available", self.html)

    def test_it_posts_to_the_logo_route(self):
        self.assertIn('api("/api/logo_on"', self.fx)

    def test_the_backdrop_and_green_screen_pictures_do_not_carry_it_and_the_green_screen_one_has_no_band_row(self):
        for gone in ('id="lgseg"', "Logo in the corner", "/api/logo_on"):
            self.assertNotIn(gone, self.menu, gone)
        self.assertIn('${gs ? "" : `<label style="margin-top:14px">Band</label>', self.menu)


class ViewerNumbersTests(unittest.TestCase):
    """2026-11-24: the viewer's buffer is the CHANGE over the last seconds (the lifetime average hid a 4 s lag), and its lag is measured
    against the Pi's clock."""

    def check(self, js):
        rc, err = run_sound("const M = window.ProgramPlayerMath;\n" + js)
        self.assertEqual(0, rc, err)

    def test_the_buffer_is_what_the_player_holds_now_not_its_average(self):
        self.check(r"""
            const a = M.webrtcNumbers(null, {jitterBufferDelay: 600, jitterBufferEmittedCount: 1000}, 0, 0);   // long ago: 0.6 s average
            must(a.buffer_s === null, "nothing to compare with the first time");
            const b = M.webrtcNumbers(a.next, {jitterBufferDelay: 600 + 60 * 4, jitterBufferEmittedCount: 1060}, 0, 0);
            must(Math.abs(b.buffer_s - 4) < 1e-9, "the last 60 frames waited 4 s each: " + b.buffer_s);
        """)

    def test_a_buffer_that_stays_big_asks_for_a_fresh_connection_but_never_more_than_every_30_seconds(self):
        self.check(r"""
            const need = M.needsResync;
            must(need([3.3, 3.4, 3.3], 40000) === true, "three slow samples in a row after 40 s on this connection");
            must(need([3.3, 3.4, 3.3], 20000) === false, "a connection under 30 s old is left alone: no drop more often than every 30 s");
            must(need([3.3, 0.2, 3.3], 40000) === false, "one good sample in between: it came back by itself");
            must(need([3.3, 3.3], 40000) === false, "not enough samples yet");
            must(need([0.9, 1.0, 0.8], 40000) === false, "under a second is fine");
            must(need([null, 3.3, 3.3], 40000) === false, "an unknown reading is not a big one");
        """)

    def test_the_lag_is_against_the_pis_clock_even_when_this_devices_clock_is_off(self):
        self.check(r"""
            const pi = 1800000000000, ntp = pi - 5000 + 2208988800000;                 // the frame on screen came into MediaMTX 5 s ago
            const r = M.webrtcNumbers(null, {estimatedPlayoutTimestamp: ntp, framesPerSecond: 30}, pi - 60000, 60000);   // device 1 min slow
            must(Math.abs(r.lag_s - 5) < 1e-9 && r.fps === 30, "5 s behind: " + r.lag_s);
            must(M.webrtcNumbers(null, {estimatedPlayoutTimestamp: 12345}, pi, 0).lag_s === null, "a nonsense timestamp is no number");
            must(Math.abs(M.hlsLag(new Date(pi - 3000), pi, 0) - 3) < 1e-9, "HLS: 3 s behind its program date");
            must(M.hlsLag(null, pi, 0) === null, "no program date: unknown");
        """)


class NoPopupAtStopTests(unittest.TestCase):
    def test_stopping_a_show_opens_nothing_and_there_is_no_show_over_sheet(self):
        # 2026-11-30 (the owner): no popup when recording stops; no report button.
        src = open(PAGE).read()
        self.assertNotIn("openShowOver", src)
        self.assertNotIn("seereport", src)


@unittest.skipUnless(shutil.which("node"), "needs node")
class GreenscreenMenuTests(unittest.TestCase):
    def test_the_camera_menus_list_only_what_is_here_and_keep_a_picked_one_marked_offline(self):
        js = r"""
const src = require("fs").readFileSync(process.argv[1], "utf8");
const grab = re => { const m = src.match(re); if (!m) throw new Error("not found: " + re); return m[0]; };
const code = grab(/function gsHere\(a\)\{[^\n]*\n/) + grab(/function gsAngleList\(angles, pick\)\{[\s\S]*?\n\}\n/);
const lst = new Function(code + "; return gsAngleList;")();
const A = [{id: "moto", name: "Moto", kind: "phone", enabled: true, phone: {offline: false}},
           {id: "p7", name: "Pixel 7a", kind: "phone", enabled: true, phone: {offline: true}},
           {id: "p8", name: "Pixel 8a", kind: "phone", enabled: true, away: true, phone: null},
           {id: "usb1", name: "USB cam", kind: "usb", enabled: true, phone: null},
           {id: "g1", name: "Guest", kind: "guest", enabled: true, phone: {offline: false}},
           {id: "off", name: "Switched off", kind: "phone", enabled: false, phone: {offline: false}}];
const names = l => l.map(x => x[1]).join("|");
const eq = (a, b) => { if (a !== b) throw new Error(a + " != " + b); };
eq(names(lst(A, "")), "Moto|USB cam|Guest");                       // no Pixel 7a (offline), no Pixel 8a (not here), no switched-off camera
eq(names(lst(A, "p7")), "Moto|Pixel 7a (offline)|USB cam|Guest");   // already picked: stays, marked
eq(names(lst(undefined, "")), "");
"""
        r = subprocess.run(["node", "-e", js, PAGE], capture_output=True, text=True, timeout=30)
        self.assertEqual(0, r.returncode, r.stderr)


class EffectsLiveInSettingsTests(unittest.TestCase):
    """The Filters and Green screen rows are not on the main page: they sit parked and the Settings window mounts them (and parks them again before any redraw)."""

    def setUp(self):
        self.src = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")).read()

    def test_the_rows_start_parked_out_of_sight_not_in_the_page_flow(self):
        self.assertIn('<div id="fxpark" hidden><div class="looks" id="looks" hidden></div><div class="looks" id="gsrow" hidden></div></div>', self.src)
        self.assertEqual(1, self.src.count('id="looks"')); self.assertEqual(1, self.src.count('id="gsrow"'))

    def test_the_settings_window_has_an_effects_slot_and_mounts_the_rows_after_it_is_drawn(self):
        self.assertNotIn('id="fxslot"', self.src.split("function streamHtml")[1].split("async function openWatch")[0])      # not in Settings any more
        eff = self.src.split("function openEffects")[1].split("$(\"#fxbtn\").onclick")[0]
        self.assertIn('<div id="fxslot"></div>', eff); self.assertIn("mountFx();", eff)
        self.assertIn('id="fxbtn"', self.src)                                          # the left-bar button that opens it, where Fade cuts used to be
        self.assertIn('id="fadebtn"', eff)                                              # Fade cuts moved inside the Effects window
        self.assertNotIn('<button class="btn" id="fadebtn" hidden title="Cuts crossfade from the camera you leave over about a second (stream only)">Fade cuts</button>\n  <div class="slabel">Backdrop', self.src)

    def test_the_effects_window_has_its_own_live_picture_started_and_stopped_with_it(self):
        eff = self.src.split("function openEffects")[1].split("$(\"#fxbtn\").onclick")[0]
        self.assertIn('id="pv2"', eff); self.assertIn("ProgramPlayer(v,", eff); self.assertIn("fxPlayer.start()", eff)
        self.assertIn("function parkFx(){ stopFxLive();", self.src)                  # every redraw or close of a sheet stops it first

    def test_a_redraw_or_close_parks_the_rows_first_so_the_page_does_not_throw_them_away(self):
        self.assertIn("function fillSheet(html){\n  parkFx();", self.src)
        self.assertIn("Done|Cancel|Close|Keep them", self.src)                          # 2026-12-12: the two "Keep them / Delete" confirms are pinned like the rest
        self.assertIn("function closeSheet(){ parkFx();", self.src)


class GreenScreenIsItsOwnSectionTests(unittest.TestCase):
    def test_it_has_its_own_switch_below_the_effects_and_its_settings_show_while_it_is_on(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")).read()
        gs = src.split("function renderGreenscreen")[1].split("function renderFade")[0]
        self.assertIn("el.hidden = !G.available;", gs)                               # a section of its own, not a button in the effects row
        self.assertIn('id="gsswitch"', gs); self.assertIn('$("#gsbody").hidden = !G.on;', gs)
        self.assertIn("works together with the effect above", gs)
        self.assertNotIn('data-id="greenscreen"', src)
        self.assertNotIn('fsel === "greenscreen"', src)

class GuestNoTimeLimitTests(unittest.TestCase):
    """2026-12-08: the no-time-limit switch is also in the guest's own settings sheet, in plain words."""
    def test_the_guest_sheet_has_the_switch_and_the_stream_list_says_it_plainly(self):
        with open(PAGE, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('id="s_unl"', src); self.assertIn("Time on the big screen", src)
        self.assertIn("unlimited: !S.angles.find(x => x.id === id).unlimited", src)
        self.assertIn("No time limit", src)


if __name__ == "__main__":
    unittest.main()


class ProgramViewHiddenTests(unittest.TestCase):
    """2026-12-11: every open control-room page pulled the whole program (about 10 Mbit/s over WebRTC) for as long as it was open, even
    behind another window or on a sleeping iPad, and the Pi's mediamtx spent about 60% of a core on two such pages with no show running."""

    def setUp(self):
        self.html = open(PAGE, encoding="utf-8").read()

    def test_a_hidden_page_does_not_pull_the_program(self):
        self.assertIn("document.hidden", self.html)
        self.assertIn('addEventListener("visibilitychange"', self.html)
        self.assertRegex(self.html, r"setProgram\(\s*!document\.hidden")

    def test_the_program_comes_back_when_the_page_is_shown_again(self):
        i = self.html.index('addEventListener("visibilitychange"')
        self.assertIn("setProgram(", self.html[i:i + 400])
