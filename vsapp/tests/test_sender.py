import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import mac_helper as mh

from vsapp import sender

DATA = bytes(range(256)) * 4096          # 1 MiB of known bytes


class SenderTests(unittest.TestCase):
    """The Pi sends a show from PI RECORD to a helper (on a Mac), by hand, and clears its own copy only once the helper says verified."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.dest, self.state = os.path.join(self.root, "dest"), os.path.join(self.root, "state")
        self.h = mh.Helper(self.dest, self.state, floor_gb=0.0, archive=True)     # the 2TB: the only place the Pi clears its copy for
        self.srv = mh.serve(self.h, 0, "127.0.0.1")
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.show = os.path.join(self.root, "pirecord", "2026-11-21 The Band")
        os.makedirs(os.path.join(self.show, "The Band Video"))
        os.makedirs(os.path.join(self.show, "The Band Audio"))
        self._put("The Band Video/Front.ts", DATA * 2)
        self._put("The Band Audio/Ch01.wav", DATA)
        self._put("show.json", b'{"band": "The Band"}')

    def _put(self, rel, data):
        with open(os.path.join(self.show, rel), "wb") as fh:
            fh.write(data)

    def _send(self, **kw):
        kw.setdefault("piece", 512 * 1024)
        return sender.send_show(self.show, self.base, self.h.key, secret="s3cret", **kw)

    def test_every_file_arrives_verified_and_nothing_is_deleted_by_default(self):
        r = self._send()
        self.assertEqual([], r.failed); self.assertEqual(4, len(r.verified))          # three files and the manifest
        self.assertTrue(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))
        got = {n: open(os.path.join(self.dest, "2026-11-21_The_Band", n), "rb").read() for n in os.listdir(os.path.join(self.dest, "2026-11-21_The_Band"))}
        self.assertIn(DATA * 2, got.values())

    def test_the_manifest_says_where_each_received_file_belongs(self):
        self._send()
        folder = os.path.join(self.dest, "2026-11-21_The_Band")
        m = json.load(open(os.path.join(folder, "vs-manifest.json")))
        self.assertEqual("2026-11-21 The Band", m["show"])
        self.assertEqual({"The Band Video/Front.ts", "The Band Audio/Ch01.wav", "show.json"}, set(m["files"].values()))
        for sent, rel in m["files"].items():
            self.assertEqual(hashlib.sha256(open(os.path.join(self.show, rel), "rb").read()).hexdigest(),
                             hashlib.sha256(open(os.path.join(folder, sent), "rb").read()).hexdigest())

    def test_only_with_delete_after_are_the_verified_files_removed(self):
        r = self._send(delete_after=True)
        self.assertEqual([], r.failed)
        self.assertFalse(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))
        self.assertTrue(os.path.exists(os.path.join(self.show, "vs-manifest.json")))   # the record of what went where stays

    def test_a_shows_phone_files_travel_with_it_and_the_manifest_says_where_they_belong(self):
        """2026-11-24: the phones' 4K arrived in phones/<phone>/ on PI RECORD; on the Mac they belong in the show's folder."""
        ph = os.path.join(self.root, "pirecord", "phones", "pixel-8a"); os.makedirs(ph)
        vid = os.path.join(ph, "VS_20261121_210000.mp4")
        with open(vid, "wb") as fh:
            fh.write(DATA)
        r = self._send(extras={"Phones/pixel-8a/VS_20261121_210000.mp4": vid}, delete_after=True)
        self.assertEqual([], r.failed)
        folder = os.path.join(self.dest, "2026-11-21_The_Band")
        m = json.load(open(os.path.join(folder, "vs-manifest.json")))
        self.assertIn("Phones/pixel-8a/VS_20261121_210000.mp4", m["files"].values())
        self.assertFalse(os.path.exists(vid))                                        # verified on the helper, so cleared here
        self.assertIn("Phones/pixel-8a/VS_20261121_210000.mp4", r.sent)               # what was sent, as it was (size, mtime)

    def test_files_already_sent_unchanged_are_skipped(self):
        r1 = self._send()
        n = len(self.h.done)
        r2 = self._send(skip=r1.sent)
        self.assertEqual(n, len(self.h.done))
        self.assertEqual(["vs-manifest.json"], r2.verified)                           # only the manifest goes again (it may have grown)

    def test_the_pis_copy_is_cleared_only_when_that_files_own_check_says_it_is_on_the_archive(self):
        """2026-11-24 review: the 2TB can go mid-send and the Mac-disk helper take the port; a file verified THERE must stay on the Pi."""
        self.h.archive = False
        r = self._send(delete_after=True)
        self.assertEqual([], r.deleted)
        self.assertTrue(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))
        self.assertTrue(all(v[2] is False for v in r.sent.values()))                  # recorded as NOT on the archive
        self.h.archive = True
        r = self._send(delete_after=True)
        self.assertFalse(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))
        self.assertTrue(r.sent["The Band Video/Front.ts"][2])

    def test_with_the_macs_filer_each_file_is_cleared_in_the_same_pass_once_it_is_at_its_final_place(self):
        """2026-11-25: the Mac answers "safe" only once a file is filed; the Pi waits for that instead of sending it again later."""
        import mac_filer
        from vsapp import showfile
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        self.h.filer = mac_filer.Filer(root, self.state)
        real = self.h.filer.file_all
        def file_all(recs):                                      # a big .ts takes the Mac a while: the Pi must wait for it
            import time; time.sleep(0.4); return real(recs)
        self.h.filer.file_all = file_all; self.h.start_filer()
        j = showfile.build("2026-11-21 The Band", self.show, band="The Band", where="Kilowatt", shows_folder="The Band Shows",
                           set_name="2026-11-21 Kilowatt", cameras={}, desk={}, start=None, stop=None)
        j["files"]["The Band Video/Front.ts"] = {"to": "Video/Front.ts", "kind": "camera"}          # a plain move (no ffmpeg needed here)
        showfile.write(self.show, j)
        r = self._send(delete_after=True)
        self.assertEqual([], r.failed)
        self.assertFalse(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))      # cleared in this pass
        self.assertTrue(os.path.exists(os.path.join(self.show, "show.json")))                       # never cleared
        self.assertTrue(os.path.isfile(os.path.join(root, "The Band Shows", "2026-11-21 Kilowatt", "2026-11-21 Kilowatt Video", "Front.ts")))

    def test_each_sent_file_records_which_drive_holds_it(self):
        """2026-11-25 (the owner): the Pi may clear once a file is safely on the Mac, 2TB or not; the cards still say which."""
        self.h.label = "Mac disk"
        r = self._send()
        self.assertEqual("Mac disk", r.sent["show.json"][3])

    def test_a_second_run_sends_nothing_again_and_still_succeeds(self):
        self._send()
        n = len(self.h.done)
        r = self._send()
        self.assertEqual([], r.failed); self.assertEqual(n, len(self.h.done))

    def test_an_interrupted_file_resumes_from_what_the_helper_already_holds(self):
        sha = hashlib.sha256(DATA).hexdigest()
        tok = sender.token_for("s3cret", "2026-11-21 The Band", "The Band Audio/Ch01.wav", len(DATA), sha)
        self.h.announce(tok, "2026-11-21 The Band", 1, "The_Band_Audio__Ch01.wav", len(DATA), sha)
        os.makedirs(os.path.dirname(self.h.part_path(tok)), exist_ok=True)
        open(self.h.part_path(tok), "wb").write(DATA[:300000])
        r = self._send()
        self.assertEqual([], r.failed)
        self.assertEqual(DATA, open(os.path.join(self.dest, "2026-11-21_The_Band", "The_Band_Audio__Ch01.wav"), "rb").read())

    def test_a_file_that_changes_while_it_is_sent_is_reported_and_kept(self):
        calls = []
        def sabotage(path, offset):
            if path.endswith("Ch01.wav") and not calls:
                calls.append(1); open(path, "r+b").write(b"X")
        r = self._send(delete_after=True, _before_piece=sabotage)
        self.assertTrue(os.path.exists(os.path.join(self.show, "The Band Audio", "Ch01.wav")))      # never deleted unverified
        self.assertTrue(r.failed or r.verified)

    def test_a_helper_that_is_away_fails_clearly_and_deletes_nothing(self):
        r = sender.send_show(self.show, "http://127.0.0.1:1", "k", secret="s3cret", delete_after=True, piece=1 << 20, retries=0)
        self.assertTrue(r.failed); self.assertEqual([], r.verified)
        self.assertTrue(os.path.exists(os.path.join(self.show, "show.json")))

    # --- 2026-12-12: the name pointed at the Mac's old address; the copy must find the new one by itself --------------------------------
    def test_a_send_whose_address_goes_stale_moves_to_the_next_address_and_finishes(self):
        stale = "http://127.0.0.1:1"                                    # nothing listens: "connection refused" like a dead old address
        now = {"base": stale}; moved = []
        def on_fail():
            moved.append(1); now["base"] = self.base                      # the app's failover found the Mac's other address
        r = sender.send_show(self.show, stale, self.h.key, secret="s3cret", piece=512 * 1024, retries=3, wait=0.01,
                             base_fn=lambda: now["base"], on_fail=on_fail)
        self.assertEqual([], r.failed); self.assertEqual(4, len(r.verified)); self.assertTrue(moved)

    def test_the_address_is_asked_for_again_on_every_call_so_a_switch_in_the_middle_is_followed(self):
        seen = []
        def base_fn():
            seen.append(1); return self.base
        sender.send_show(self.show, self.base, self.h.key, secret="s3cret", piece=512 * 1024, base_fn=base_fn)
        self.assertGreater(len(seen), 8)

    # --- 2026-12-12: make the copy measurable: where does the time go (read / hash / send / the helper's write / its check)? --------------
    def test_every_file_reports_its_speed_and_where_its_time_went(self):
        got = []
        r = self._send(on_file=got.append)
        by = {s["file"]: s for s in got}
        front = by["The_Band_Video__Front.ts"]
        self.assertEqual(len(DATA) * 2, front["size"]); self.assertEqual(4, front["pieces"])
        for k in ("read_s", "hash_s", "send_s", "body_s", "verify_s", "total_s", "mbps"):
            self.assertIn(k, front); self.assertGreaterEqual(front[k], 0.0)
        self.assertGreater(front["mbps"], 0); self.assertGreaterEqual(front["total_s"], front["send_s"])
        self.assertGreater(front["body_s"], 0)                                                   # the helper said how long writing the pieces took
        self.assertEqual(sorted(by), sorted(r.stats))                                              # and the result keeps them too (by file)

    def test_a_held_file_is_left_out_of_this_send_and_goes_in_the_next_with_the_manifest_naming_everything(self):
        """2026-12-12: a camera file still getting its sound is held back; the audio and notes go at once, the camera file in a later send."""
        r1 = self._send(hold={"The Band Video/Front.ts"})
        self.assertEqual([], r1.failed)
        folder = os.path.join(self.dest, "2026-11-21_The_Band")
        self.assertEqual(set(), {n for n in os.listdir(folder) if n.endswith("Front.ts")})                 # not on the helper yet
        self.assertEqual({"The Band Audio/Ch01.wav", "show.json"}, set(json.load(open(os.path.join(folder, "vs-manifest.json")))["files"].values()))
        self.assertNotIn("The Band Video/Front.ts", r1.sent)
        r2 = self._send(skip=r1.sent)
        self.assertEqual([], r2.failed)
        self.assertIn("The Band Video/Front.ts", r2.sent)
        self.assertTrue(os.path.isfile(os.path.join(folder, "The_Band_Video__Front.ts")))                  # it arrived, filed by its own name
        newest = json.load(open(os.path.join(folder, "vs-manifest_2.json")))                                 # the helper keeps the first note and files the new one beside it
        self.assertEqual({"The Band Video/Front.ts", "The Band Audio/Ch01.wav", "show.json"}, set(newest["files"].values()))

    def test_a_held_file_is_never_deleted_from_the_pi_by_a_send_that_did_not_send_it(self):
        self._send(hold={"The Band Video/Front.ts"}, delete_after=True)
        self.assertTrue(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))

    def test_a_file_that_is_skipped_has_no_speed_line(self):
        first = self._send()
        got = []
        self._send(skip=first.sent, on_file=got.append)
        self.assertEqual([], got)                                                                   # nothing was sent again: nothing to report

    def test_the_sending_thread_runs_at_the_lowest_ordinary_priority_so_a_live_show_is_never_slowed(self):
        calls = []
        real_set, real_run = getattr(os, "setpriority", None), sender.subprocess.run
        os.setpriority = lambda which, who, prio: calls.append(("nice", which, who, prio))
        sender.subprocess.run = lambda cmd, **kw: calls.append(("run", cmd))
        self.addCleanup(lambda: (setattr(os, "setpriority", real_set) if real_set else delattr(os, "setpriority"), setattr(sender.subprocess, "run", real_run)))
        sender.lower_priority()
        kinds = [c[0] for c in calls]
        if sys.platform.startswith("linux"):
            self.assertEqual(["nice", "run"], kinds)
            self.assertEqual(19, calls[0][3]); self.assertEqual(["ionice", "-c2", "-n7", "-p"], calls[1][1][:4])
        else:
            self.assertEqual([], calls)                                                   # only the Pi's Linux has per-thread priorities

    def test_a_system_that_refuses_to_lower_the_priority_just_carries_on(self):
        def boom(*a, **k): raise OSError("no")
        real_set, real_run = getattr(os, "setpriority", None), sender.subprocess.run
        os.setpriority = boom; sender.subprocess.run = boom
        self.addCleanup(lambda: (setattr(os, "setpriority", real_set) if real_set else delattr(os, "setpriority"), setattr(sender.subprocess, "run", real_run)))
        sender.lower_priority()                                                             # no exception

    def test_the_speed_test_sends_a_throwaway_body_and_reports_speed_round_trip_and_loss(self):
        r = sender.speed_test(lambda: self.base, self.h.key, mb=4, piece=1 << 20, pings=4)
        self.assertTrue(r["ok"]); self.assertEqual(4 << 20, r["bytes"])
        self.assertGreater(r["mbit_s"], 0); self.assertGreaterEqual(r["rtt_ms"], 0); self.assertEqual(0, r["loss_pct"])
        self.assertEqual(0, self.h.status()["rx_bytes"])                                      # nothing was kept or counted as a copy

    def test_a_speed_test_to_a_helper_that_is_away_says_so_and_does_not_raise(self):
        r = sender.speed_test(lambda: "http://127.0.0.1:1", "k", mb=2, piece=1 << 20, pings=3, stall_s=1.0)
        self.assertFalse(r["ok"]); self.assertEqual(100, r["loss_pct"]); self.assertTrue(r["error"])

    def test_a_file_the_mac_is_still_filing_is_polled_from_a_tenth_of_a_second_not_a_flat_second(self):
        """2026-12-12: every file waited a flat 1 s for the Mac to put it at its final name: 29 files, about 30 s of a 76 s copy."""
        class L:
            def __init__(self): self.n = 0
            def call(self, m, path, *a):
                self.n += 1
                return 200, ({"x-filing": "1"} if self.n <= 4 else {"x-state": "verified"}), b""
        slept = []
        st, hd = sender.wait_filed(L(), "tok", 300.0, lambda: False, sleep=slept.append)
        self.assertEqual(200, st); self.assertNotIn("x-filing", hd)
        self.assertEqual([0.1, 0.1, 0.2], slept[:3]); self.assertLess(sum(slept), 1.0)
        slept.clear(); l = L(); l.n = -100                                            # filed never: the wait still ends at the limit
        sender.wait_filed(l, "tok", 3.0, lambda: False, sleep=slept.append)
        self.assertGreaterEqual(sum(slept), 3.0); self.assertLess(sum(slept), 4.5)

    def test_each_files_stats_say_how_long_the_filing_wait_took(self):
        got = []
        self._send(on_file=got.append)
        self.assertTrue(all("filed_s" in s for s in got))

    def test_the_next_files_hash_is_made_while_the_current_one_is_sent_and_never_twice(self):
        """2026-12-12: about 5 s of silence before each big file was the Pi reading it to hash it."""
        import threading
        calls = []; real = sender._sha
        def spy(path):
            calls.append((os.path.basename(path), threading.current_thread().name)); return real(path)
        sender._sha = spy; self.addCleanup(setattr, sender, "_sha", real)
        r = self._send(small_bytes=1)                                                 # these test files count as big: big files go one at a time
        self.assertEqual([], r.failed)
        names = [c[0] for c in calls]
        self.assertEqual(len(names), len(set(names)))                                 # every file hashed exactly once
        self.assertIn("hash-ahead", {c[1] for c in calls})                            # and the later ones on the helper thread

    def test_a_file_that_changed_after_its_hash_was_made_ahead_is_hashed_again(self):
        p = os.path.join(self.dest, "x.bin"); open(p, "wb").write(b"a" * 1000)
        a = sender.HashAhead(); a.start(p); a.jobs[p][0].join()
        open(p, "wb").write(b"b" * 2000)
        self.assertEqual(sender._sha(p), a.get(p))

    def test_the_mac_vanishing_between_pieces_and_coming_back_carries_on_and_the_file_arrives_whole(self):
        import threading, time as _t
        port = self.srv.server_address[1]; state = {"n": 0}
        def vanish(path, offset):
            state["n"] += 1
            if state["n"] == 3:                                         # in the middle of Front.ts
                self.srv.shutdown(); self.srv.server_close()
                def back():
                    _t.sleep(0.6); self.srv = mh.serve(self.h, port, "127.0.0.1"); self.addCleanup(self.srv.shutdown)
                threading.Thread(target=back, daemon=True).start()
        r = self._send(_before_piece=vanish, retries=6, wait=0.3)
        self.assertEqual([], r.failed); self.assertEqual(4, len(r.verified))
        got = open(os.path.join(self.dest, "2026-11-21_The_Band", "The_Band_Video__Front.ts"), "rb").read()
        self.assertEqual(DATA * 2, got)

    def test_the_network_changing_in_the_middle_of_a_file_moves_the_rest_to_the_new_address(self):
        now = {"base": self.base}; moved = []; state = {"n": 0}
        def before(path, offset):
            state["n"] += 1
            if state["n"] == 3:
                now["base"] = "http://127.0.0.1:1"                       # the address the Mac just left
        def on_fail():
            moved.append(1); now["base"] = self.base                     # the next one the failover finds
        r = sender.send_show(self.show, self.base, self.h.key, secret="s3cret", piece=512 * 1024, retries=3, wait=0.01,
                             base_fn=lambda: now["base"], on_fail=on_fail, _before_piece=before)
        self.assertEqual([], r.failed); self.assertEqual(4, len(r.verified)); self.assertTrue(moved)

    def test_a_socket_that_stops_moving_fails_in_seconds_not_after_the_systems_own_minutes(self):
        import socket, threading, time as _t
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(5); self.addCleanup(srv.close)    # accepts and then says nothing, ever
        held = []; threading.Thread(target=lambda: [held.append(srv.accept()) for _ in range(4)], daemon=True).start()
        t0 = _t.monotonic()
        r = sender.send_show(self.show, "http://127.0.0.1:%d" % srv.getsockname()[1], "k", secret="s3cret", piece=1 << 20,
                             retries=0, wait=0.01, stall_s=0.6)
        self.assertTrue(r.failed); self.assertLess(_t.monotonic() - t0, 8.0)
        self.assertTrue(any("not answering" in why or "stopped" in why for _, why in r.failed))

    def test_part_files_and_mac_junk_are_not_sent(self):
        self._put("The Band Video/Back.ts.part", b"half"); self._put(".DS_Store", b"x"); self._put("._Front.ts", b"x")
        r = self._send()
        self.assertEqual(4, len(r.verified))

    def test_the_token_is_stable_for_the_same_file_and_differs_otherwise(self):
        a = sender.token_for("s", "show", "a.ts", 10, "ab" * 32)
        self.assertEqual(a, sender.token_for("s", "show", "a.ts", 10, "ab" * 32))
        self.assertNotEqual(a, sender.token_for("s", "show", "b.ts", 10, "ab" * 32))
        self.assertRegex(a, r"^[\w\-]{16,64}$")

    def test_a_cancel_stops_between_pieces_and_deletes_nothing(self):
        flag = {"n": 0}
        def stop():
            flag["n"] += 1
            return flag["n"] > 2
        r = self._send(delete_after=True, cancelled=stop)
        self.assertTrue(r.cancelled)
        self.assertTrue(os.path.exists(os.path.join(self.show, "The Band Video", "Front.ts")))


class ParallelSmallFilesTests(unittest.TestCase):
    """2026-12-13: small files go four at a time (a round trip each is what costs), big files stay one at a time in big pieces."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.h = mh.Helper(os.path.join(self.root, "dest"), os.path.join(self.root, "state"), floor_gb=0.0, archive=True)
        self.srv = mh.serve(self.h, 0, "127.0.0.1")
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.show = os.path.join(self.root, "pirecord", "2026-12-13 The Band")
        os.makedirs(os.path.join(self.show, "Audio"))
        with open(os.path.join(self.show, "show.json"), "w") as fh:
            fh.write('{"band": "The Band"}')
        for i in range(12):
            with open(os.path.join(self.show, "Audio", "Ch%02d.wav" % i), "wb") as fh:
                fh.write(os.urandom(50_000 + i))
        for n in ("A.ts", "B.ts"):
            with open(os.path.join(self.show, n), "wb") as fh:
                fh.write(os.urandom(300_000))

    def _watch(self):
        """A before-piece hook that records the most files being sent at the same moment, and which sizes were in flight together."""
        lock = threading.Lock()
        st = {"now": {}, "max": 0, "together": set()}
        def hook(path, got):
            with lock:
                st["now"][path] = os.path.getsize(path)
                st["max"] = max(st["max"], len(st["now"]))
                if len(st["now"]) > 1:
                    st["together"].update(st["now"].values())
            time.sleep(0.02)                                      # long enough for the other workers to be in their files too
            with lock:
                st["now"].pop(path, None)
        return hook, st

    def _send(self, **kw):
        kw.setdefault("piece", 64 * 1024)
        kw.setdefault("small_bytes", 100_000)
        return sender.send_show(self.show, self.base, self.h.key, secret="s", **kw)

    def test_small_files_are_sent_up_to_four_at_a_time_and_every_file_arrives_verified(self):
        hook, st = self._watch()
        r = self._send(_before_piece=hook)
        self.assertEqual([], r.failed)
        self.assertEqual(16, len(r.verified))                                    # 12 wavs + show.json + two big + the manifest
        self.assertGreater(st["max"], 1)                                          # really at the same time
        self.assertLessEqual(st["max"], sender.PARALLEL)
        self.assertEqual(4, sender.PARALLEL)
        folder = os.path.join(self.root, "dest", "2026-12-13_The_Band")
        for n in range(12):
            self.assertTrue(os.path.isfile(os.path.join(folder, "Audio__Ch%02d.wav" % n)))

    def test_files_landing_at_the_same_time_are_each_filed_once_from_their_own_record(self):
        """2026-12-13: with four files arriving together the Mac's filer found a file that had just landed but had no record yet, took it as
        a stranger and filed it, so its real record never got 'filed' and the Pi waited the whole filing time for it."""
        import mac_filer
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        self.h.filer = mac_filer.Filer(root, os.path.join(self.root, "state"))
        real_probe, real_file_all = self.h.probe, self.h.filer.file_all
        self.h.probe = lambda path: (time.sleep(0.15), real_probe(path))[1]            # the check after a file lands takes a moment
        self.h.filer.file_all = lambda recs: (time.sleep(0.05), real_file_all(recs))[1]   # the filer is mid-pass when files land
        self.h.start_filer()
        from vsapp import showfile
        j = showfile.build("2026-12-13 The Band", self.show, "The Band", "The Club", "The Band Shows", "2026-12-13 The Club", {}, {}, None, None)
        for rel in ("A.ts", "B.ts") + tuple("Audio/Ch%02d.wav" % i for i in range(12)):
            j["files"][rel] = {"to": "More/" + os.path.basename(rel), "kind": "extra"}           # a plain move each (no ffmpeg needed here)
        showfile.write(self.show, j)
        t0 = time.monotonic()
        r = self._send(delete_after=True, filing_wait_s=15.0, small_bytes=10 ** 9)
        self.assertEqual([], r.failed)
        self.assertLess(time.monotonic() - t0, 12.0)                                 # nobody waited out the filing time
        self.assertEqual([], os.listdir(os.path.join(self.show, "Audio")))             # every file was cleared in this pass
        for rec in self.h.done.values():
            self.assertTrue(rec.get("filed"), rec)
        self.assertEqual(14, len([n for n in r.deleted]))

    def test_a_big_file_is_never_sent_beside_another_file(self):
        hook, st = self._watch()
        self._send(_before_piece=hook)
        self.assertNotIn(300_000, st["together"])                                 # the two big files were each alone on the wire

    def test_the_result_lists_files_in_the_order_they_were_planned_not_the_order_they_finished(self):
        r = self._send()
        names = [n for n in r.verified if n.startswith("Audio__")]
        self.assertEqual(sorted(names), names)
        self.assertEqual("show.json", r.verified[0])                                # the set's own note still goes first
        self.assertEqual("vs-manifest.json", r.verified[-1])                        # and the manifest last, after everything else

    def test_with_parallel_one_it_is_the_old_one_at_a_time(self):
        hook, st = self._watch()
        self._send(_before_piece=hook, parallel=1)
        self.assertEqual(1, st["max"])

    def test_delete_after_clears_only_verified_files_even_when_sent_in_parallel(self):
        r = self._send(delete_after=True)
        self.assertEqual([], r.failed)
        left = [n for n in os.listdir(os.path.join(self.show, "Audio"))]
        self.assertEqual([], left)
        self.assertTrue(os.path.exists(os.path.join(self.show, "show.json")))      # never cleared

    def test_a_cancel_in_the_middle_stops_every_worker_and_deletes_nothing_unverified(self):
        calls = {"n": 0}
        lock = threading.Lock()
        def stop():
            with lock:
                calls["n"] += 1
                return calls["n"] > 8
        r = self._send(cancelled=stop, delete_after=True)
        self.assertTrue(r.cancelled)
        for rel in ("A.ts", "B.ts"):
            self.assertTrue(os.path.exists(os.path.join(self.show, rel)))           # the big ones never started
        gone = set(r.deleted)
        for i in range(12):
            if not os.path.exists(os.path.join(self.show, "Audio", "Ch%02d.wav" % i)):
                self.assertIn("Audio__Ch%02d.wav" % i, gone)                        # a file is gone only if it was verified and said so

    def test_one_file_failing_does_not_stop_the_others(self):
        os.remove(os.path.join(self.show, "Audio", "Ch03.wav"))
        open(os.path.join(self.show, "Audio", "Ch03.wav"), "wb").close()            # empty: refused
        r = self._send()
        self.assertEqual(["Audio__Ch03.wav"], [n for n, _ in r.failed])
        self.assertEqual(["Audio/Ch03.wav"], r.failed_rels)
        self.assertEqual(15, len(r.verified))

    def test_progress_and_per_file_stats_still_report_every_file(self):
        seen, stats = [], []
        lock = threading.Lock()
        r = self._send(progress=lambda n, i, of: (lock.acquire(), seen.append((n, i, of)), lock.release()), on_file=stats.append)
        self.assertEqual(16, len(seen))
        self.assertEqual({16}, {of for _, _, of in seen})
        self.assertEqual(list(range(1, 17)), sorted(i for _, i, _ in seen))                # each file keeps its own place in the plan
        self.assertEqual(sorted(r.stats), sorted(s["file"] for s in stats))


if __name__ == "__main__":
    unittest.main()
