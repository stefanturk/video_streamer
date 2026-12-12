import hashlib
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mac_helper as mh

TOKEN = "tok_" + "a" * 20
DATA = bytes(range(256)) * 4096            # 1 MiB of known bytes


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.start()

    def start(self, floor_gb=0.0):
        if getattr(self, "srv", None):
            self.srv.shutdown()
        self.h = mh.Helper(os.path.join(self.root, "dest"), os.path.join(self.root, "state"), floor_gb=floor_gb)
        self.srv = mh.serve(self.h, 0, "127.0.0.1"); self.port = self.srv.server_address[1]
        self.addCleanup(self.srv.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            c.request(method, path, body, headers or {})
            r = c.getresponse(); data = r.read()
            return r.status, data, r
        finally:
            c.close()

    def pi(self, method, path, obj=None):
        return self.req(method, path, None if obj is None else json.dumps(obj).encode(), {"X-Helper-Key": self.h.key, "Content-Type": "application/json"})

    def announce(self, token=TOKEN, pid="pixel-7a", name="VS_1.mp4", data=DATA, fid=7):
        return self.pi("POST", "/announce", {"token": token, "pid": pid, "id": fid, "name": name, "size": len(data)})[0]

    def put(self, data, offset, token=TOKEN, sha=None):
        hdr = {"X-Sha256": sha} if sha else {}
        return self.req("PUT", f"/put/{token}?offset={offset}", data, hdr)

    def test_verified_is_only_sent_after_the_final_file_and_the_records_are_synced_to_disk(self):
        synced = []
        real = mh._fsync_dir
        mh._fsync_dir = lambda d: (synced.append(os.path.realpath(d)), real(d))[1]
        self.addCleanup(setattr, mh, "_fsync_dir", real)
        self.assertEqual(200, self.announce())
        self.assertEqual(200, self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())[0])
        folder = os.path.realpath(os.path.join(self.root, "dest", "pixel-7a"))
        self.assertIn(folder, synced)                                    # the rename into place is on disk
        self.assertIn(os.path.realpath(os.path.join(self.root, "state")), synced)     # and so is the "verified" record

    def test_verified_says_archive_only_on_the_archive_and_only_while_the_file_is_really_there(self):
        """2026-11-24 review: the Pi clears its copy on this answer, so it must be about THIS drive and THIS file, per file."""
        self.h.archive = True
        self.announce(); self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())
        st, _, r = self.req("HEAD", f"/put/{TOKEN}")
        self.assertEqual(("verified", "1"), (r.getheader("X-State"), r.getheader("X-Archive")))
        self.assertTrue(r.getheader("X-Boot"))
        os.remove(os.path.join(self.root, "dest", "pixel-7a", "VS_1.mp4"))          # gone from the drive (another drive mounted there)
        st, _, r = self.req("HEAD", f"/put/{TOKEN}")
        self.assertNotEqual("1", r.getheader("X-Archive"))
        self.h.archive = False
        self.announce(token="t" * 24, name="VS_2.mp4"); self.put(DATA, 0, token="t" * 24, sha=hashlib.sha256(DATA).hexdigest())
        self.assertEqual("0", self.req("HEAD", "/put/" + "t" * 24)[2].getheader("X-Archive"))

    def test_a_file_waiting_only_for_its_partner_does_not_make_the_sender_wait(self):
        """The show mix's left side can be filed only when the right one is here: the Pi must send on, not wait 5 minutes."""
        import mac_filer, time as _t
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        self.h.archive = True; self.h.filer = mac_filer.Filer(root, os.path.join(self.root, "state")); self.h.start_filer()
        show = {"v": 1, "id": "S1", "set": "2026-11-24 Boom Boom Room", "shows_folder": "Other Band Shows", "direct": {},
                "files": {"A Audio/Ch07.wav": {"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "L"},
                          "A Audio/Ch08.wav": {"to": "Full Show Audio Stream.wav", "kind": "mix", "side": "R"}}}
        body = json.dumps(show).encode(); tok2 = "s" * 24
        self.pi("POST", "/announce", {"token": tok2, "pid": "S1", "id": 1, "name": "show.json", "size": len(body)})
        self.req("PUT", f"/put/{tok2}?offset=0", body, {"X-Sha256": hashlib.sha256(body).hexdigest()})
        self.announce(pid="S1", name="A_Audio__Ch07.wav"); self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())
        for _ in range(100):
            r = self.req("HEAD", f"/put/{TOKEN}")[2]
            if r.getheader("X-Filing") is None:
                break
            _t.sleep(0.05)
        self.assertEqual(("0", None), (r.getheader("X-Archive"), r.getheader("X-Filing")))   # not clearable yet, but not "wait"

    def test_with_a_filer_a_file_is_safe_only_once_it_is_at_its_final_place(self):
        """2026-11-25: the Pi and phones clear their copy on X-Archive, so with the filer on it waits until the file is filed."""
        import mac_filer, time as _t
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        self.h.archive = True; self.h.filer = mac_filer.Filer(root, os.path.join(self.root, "state")); self.h.start_filer()
        show = {"v": 1, "id": "S1", "set": "2026-11-24 Boom Boom Room", "shows_folder": "Other Band Shows",
                "files": {"Phones/pixel-7a/VS_1.mp4": {"to": "Video/Front.mp4", "kind": "phone"}}, "direct": {}}
        self.announce(pid="S1", name="Phones__pixel-7a__VS_1.mp4"); self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())
        r = self.req("HEAD", f"/put/{TOKEN}")[2]
        self.assertEqual(("0", "1"), (r.getheader("X-Archive"), r.getheader("X-Filing")))      # no show.json yet: waiting
        body = json.dumps(show).encode(); tok2 = "s" * 24
        self.pi("POST", "/announce", {"token": tok2, "pid": "S1", "id": 1, "name": "show.json", "size": len(body)})
        self.req("PUT", f"/put/{tok2}?offset=0", body, {"X-Sha256": hashlib.sha256(body).hexdigest()})
        for _ in range(100):
            r = self.req("HEAD", f"/put/{TOKEN}")[2]
            if r.getheader("X-Archive") == "1":
                break
            _t.sleep(0.05)
        self.assertEqual(("1", None), (r.getheader("X-Archive"), r.getheader("X-Filing")))
        self.assertTrue(os.path.isfile(os.path.join(root, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video", "Front.mp4")))
        self.assertEqual({"Other Band Shows/2026-11-24 Boom Boom Room"}, {os.path.relpath(v, root) for v in self.h.status()["filer"]["sets"].values()})

    def test_files_received_before_the_filer_existed_are_filed_too(self):
        """2026-11-25: last night's sets were received before the filer: their records knew only where each file is."""
        import mac_filer
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        old = os.path.join(self.h.dest, "S1", "Phones__pixel-7a__VS_1.mp4"); os.makedirs(os.path.dirname(old)); open(old, "wb").write(b"v" * 10)
        sj = os.path.join(self.h.dest, "S1", "show.json")
        open(sj, "w").write(json.dumps({"v": 1, "id": "S1", "set": "2026-11-24 Boom Boom Room", "shows_folder": "Other Band Shows",
                                        "files": {"Phones/pixel-7a/VS_1.mp4": {"to": "Video/Front.mp4", "kind": "phone"}}, "direct": {}}))
        self.h.done = {"o" * 24: {"size": 10, "sha": "x", "t": 1, "dest": old}, "j" * 24: {"size": os.path.getsize(sj), "sha": "y", "t": 2, "dest": sj}}
        self.h.archive = True; self.h.filer = mac_filer.Filer(root, os.path.join(self.root, "state"))
        self.h.file_now()
        self.assertTrue(os.path.isfile(os.path.join(root, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video", "Front.mp4")))
        self.assertTrue(self.h.done["o" * 24]["filed"])

    def test_a_file_in_the_receiving_folder_with_no_record_is_filed_when_a_show_json_names_it(self):
        """2026-11-25: the Moto's Boom Boom Room videos came to the Mac through another receiver run; this one had no record of them."""
        import mac_filer
        root = os.path.join(self.root, "2TB"); os.makedirs(root)
        v = os.path.join(self.h.dest, "moto", "VS_2.mp4"); os.makedirs(os.path.dirname(v)); open(v, "wb").write(b"m" * 10)
        stray = os.path.join(self.h.dest, "moto", "VS_9.mp4"); open(stray, "wb").write(b"s")
        sj = os.path.join(self.h.dest, "S1", "show.json"); os.makedirs(os.path.dirname(sj))
        open(sj, "w").write(json.dumps({"v": 1, "id": "S1", "set": "2026-11-24 Boom Boom Room", "shows_folder": "Other Band Shows", "files": {},
                                        "direct": {"moto/VS_2.mp4": {"to": "Video/Moto.mp4", "kind": "phone"}}}))
        self.h.done = {"j" * 24: {"size": os.path.getsize(sj), "sha": "y", "t": 2, "dest": sj, "pid": "S1", "name": "show.json"}}
        self.h.archive = True; self.h.filer = mac_filer.Filer(root, os.path.join(self.root, "state"))
        self.h.file_now()
        self.assertTrue(os.path.isfile(os.path.join(root, "Other Band Shows", "2026-11-24 Boom Boom Room", "2026-11-24 Boom Boom Room Video", "Moto.mp4")))
        self.assertTrue(os.path.isfile(stray))                                       # named by no show.json: left alone

    def test_a_file_that_arrived_under_one_token_ends_its_stale_twins(self):
        """2026-11-24: the Moto's first try of a file (another token) sat in "active" at 0% after the same file arrived whole."""
        self.announce(token="old" + "x" * 21); self.put(DATA[:1000], 0, token="old" + "x" * 21)
        self.announce(); self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())
        active = json.loads(self.pi("GET", "/status")[1])["active"]
        self.assertEqual([], active)
        self.assertFalse(os.path.exists(self.h.part_path("old" + "x" * 21)))

    def test_only_the_pi_with_the_key_can_ask_or_announce(self):
        self.assertEqual(404, self.req("GET", "/status")[0])
        self.assertEqual(404, self.req("POST", "/announce", b"{}")[0])
        self.assertEqual(200, self.pi("GET", "/status")[0])
        self.assertEqual(404, self.req("GET", "/status", None, {"X-Helper-Key": "nope"})[0])

    def test_an_unannounced_token_gets_nothing(self):
        self.assertEqual(404, self.put(DATA, 0)[0])
        self.assertEqual(404, self.req("HEAD", f"/put/{TOKEN}")[0])

    def test_whole_file_in_pieces_lands_verified_in_the_phones_folder(self):
        self.assertEqual(200, self.announce())
        sha = hashlib.sha256(DATA).hexdigest()
        c, _, r = self.put(DATA[:300000], 0); self.assertEqual((200, "300000"), (c, r.getheader("X-Received")))
        c, _, r = self.put(DATA[300000:], 300000, sha=sha); self.assertEqual(200, c)
        out = os.path.join(self.root, "dest", "pixel-7a", "VS_1.mp4")
        self.assertEqual(DATA, open(out, "rb").read())
        st = json.loads(self.pi("GET", "/status")[1])
        v = st["verified"][0]
        self.assertEqual((7, "VS_1.mp4", len(DATA), sha, TOKEN), (v["id"], v["name"], v["size"], v["sha"], v["token"]))
        self.assertEqual(410, self.put(DATA, 0)[0])                                  # single use
        self.pi("POST", "/ack", {"tokens": [TOKEN]})
        self.assertEqual([], json.loads(self.pi("GET", "/status")[1])["verified"])

    def test_resume_after_the_helper_is_killed_and_restarted(self):
        self.announce()
        self.put(DATA[:500000], 0)
        self.start()                                                                   # a brand new process on the same state folder
        c, _, r = self.req("HEAD", f"/put/{TOKEN}")
        self.assertEqual((200, "500000"), (c, r.getheader("X-Received")))
        c, _, _ = self.put(DATA[500000:], 500000, sha=hashlib.sha256(DATA).hexdigest()); self.assertEqual(200, c)
        self.assertEqual(DATA, open(os.path.join(self.root, "dest", "pixel-7a", "VS_1.mp4"), "rb").read())

    def test_a_retried_piece_restarts_at_its_stated_offset_and_a_gap_is_refused(self):
        self.announce()
        self.put(DATA[:400000], 0)
        c, _, r = self.put(DATA[200000:500000], 200000); self.assertEqual((200, "500000"), (c, r.getheader("X-Received")))   # overlap: rewritten
        c, _, r = self.put(DATA[700000:], 700000); self.assertEqual((409, "500000"), (c, r.getheader("X-Received")))        # gap
        self.assertEqual(200, self.put(DATA[500000:], 500000, sha=hashlib.sha256(DATA).hexdigest())[0])

    def test_wrong_hash_is_thrown_away_and_the_phone_starts_over(self):
        self.announce()
        c, _, _ = self.put(DATA, 0, sha="0" * 64)
        self.assertEqual(422, c)
        self.assertEqual("0", self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-Received"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "dest", "pixel-7a", "VS_1.mp4")))
        self.assertEqual([], json.loads(self.pi("GET", "/status")[1])["verified"])        # never counted as copied

    def test_no_room_means_507_and_nothing_reserved(self):
        self.start(floor_gb=10 ** 9)                                                   # an impossible free-space floor
        self.assertEqual(507, self.announce())
        self.assertEqual(404, self.put(DATA, 0)[0])

    def test_reservations_count_against_the_floor(self):
        free = self.h.free()
        self.h.floor = free - 1500000                                                  # room for about 1.4 pieces of DATA
        self.assertEqual(200, self.announce("tok_" + "b" * 20, data=DATA))
        self.assertEqual(507, self.announce("tok_" + "c" * 20, data=DATA))             # the first one's space is spoken for

    def test_a_taken_name_never_gets_overwritten(self):
        other = b"different" * 1000
        for tok, data in (("tok_" + "d" * 20, DATA), ("tok_" + "e" * 20, other)):
            self.announce(tok, data=data); self.put(data, 0, tok, sha=hashlib.sha256(data).hexdigest())
        folder = os.path.join(self.root, "dest", "pixel-7a")
        self.assertEqual(["VS_1.mp4", "VS_1_2.mp4"], sorted(os.listdir(folder)))
        self.assertEqual(DATA, open(os.path.join(folder, "VS_1.mp4"), "rb").read())

    def test_the_same_file_again_is_not_stored_twice(self):
        for tok in ("tok_" + "f" * 20, "tok_" + "g" * 20):
            self.announce(tok); self.assertEqual(200, self.put(DATA, 0, tok, sha=hashlib.sha256(DATA).hexdigest())[0])
        self.assertEqual(["VS_1.mp4"], os.listdir(os.path.join(self.root, "dest", "pixel-7a")))
        self.assertEqual(2, len(json.loads(self.pi("GET", "/status")[1])["verified"]))      # both still count as copied

    def test_hostile_names_stay_inside_the_destination(self):
        self.announce(name="../../../etc/evil.mp4", pid="../x")
        self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())
        found = [os.path.join(d, f) for d, _, fs in os.walk(self.root) for f in fs if f == "evil.mp4"]
        self.assertEqual(1, len(found)); self.assertTrue(found[0].startswith(os.path.join(self.root, "dest")))

    def test_oversize_and_bad_ranges_are_refused(self):
        self.announce()
        self.assertEqual(400, self.put(DATA + b"x", 0)[0])                             # longer than announced
        self.assertEqual(400, self.req("PUT", f"/put/{TOKEN}?offset=-1", b"x")[0])
        self.assertEqual(400, self.req("PUT", f"/put/{TOKEN}?offset=abc", b"x")[0])
        self.assertEqual(404, self.req("PUT", "/put/../../etc", b"x")[0])

    def test_junk_announcements_are_refused(self):
        for obj in ({"token": "short"}, {"token": TOKEN, "pid": "a", "id": "x", "name": "n", "size": 5}, {"token": TOKEN, "pid": "a", "id": 1, "name": "n", "size": -5},
                    {"token": TOKEN, "pid": "a", "id": 1, "name": "n", "size": "big"}):
            self.assertEqual(400, self.pi("POST", "/announce", obj)[0], obj)

    def test_an_interrupted_piece_leaves_the_part_and_a_resume_continues(self):
        self.announce()
        import socket
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(f"PUT /put/{TOKEN}?offset=0 HTTP/1.1\r\nHost: x\r\nContent-Length: {len(DATA)}\r\n\r\n".encode() + DATA[:1000]); s.close()   # phone drops mid-piece
        import time; time.sleep(0.3)
        got = int(self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-Received"))
        self.assertLessEqual(got, 1000)
        self.assertEqual(200, self.put(DATA[got:], got, sha=hashlib.sha256(DATA).hexdigest())[0])
        self.assertEqual(DATA, open(os.path.join(self.root, "dest", "pixel-7a", "VS_1.mp4"), "rb").read())


class MissingDestinationTests(unittest.TestCase):
    """2026-11-25: the owner trashed the receiving folder; the Mac then reported 0 GB free and the Pi said "no room on the helper's drive"."""

    def test_a_receiving_folder_that_is_gone_is_made_again_and_free_space_is_the_disks(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        dest = os.path.join(root, "gone", ".incoming")
        h = mh.Helper(dest, os.path.join(root, "state"), floor_gb=0)
        st = h.status()
        self.assertTrue(os.path.isdir(dest))
        self.assertGreater(st["free_gb"], 0)

    def test_free_space_of_a_missing_folder_is_read_from_the_disk_it_would_be_on(self):
        root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, root, True)
        h = mh.Helper(os.path.join(root, "nope", "deeper"), os.path.join(root, "state"), floor_gb=0)
        self.assertGreater(h.free(), 0)


class ArchiveFlagTests(unittest.TestCase):
    def test_a_helper_on_the_long_term_drive_says_so_and_others_do_not(self):
        """2026-11-24: the Pi clears its own copy only once a file is verified on the 2TB (the archive), not on a Mac's own disk."""
        d = tempfile.mkdtemp()
        self.assertTrue(mh.Helper(os.path.join(d, "a"), os.path.join(d, "sa"), floor_gb=0, archive=True).status()["archive"])
        self.assertFalse(mh.Helper(os.path.join(d, "b"), os.path.join(d, "sb"), floor_gb=0).status()["archive"])


class HardeningTests(unittest.TestCase):
    """The helper now runs on the Pi next to a USB drive that may be missing: it must never write on the SD card instead, never lose a
    verified file's receipt, and never be fooled by junk."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.mounted = True
        self.t = [1000.0]
        self.start()

    def start(self, floor_gb=0.0):
        if getattr(self, "srv", None):
            self.srv.shutdown()
        self.dest = os.path.join(self.root, "drive", "video_streamer")
        self.h = mh.Helper(self.dest, os.path.join(self.root, "state"), floor_gb=floor_gb, require_mount=True,
                           mount_ok=lambda p: self.mounted, now=lambda: self.t[0], label="Test drive")
        self.srv = mh.serve(self.h, 0, "127.0.0.1"); self.port = self.srv.server_address[1]
        self.addCleanup(self.srv.shutdown)

    req = HelperTests.req
    pi = HelperTests.pi
    announce = HelperTests.announce
    put = HelperTests.put

    def ann(self, token=TOKEN, **extra):
        return self.pi("POST", "/announce", dict({"token": token, "pid": "pixel-7a", "id": 7, "name": "VS_1.mp4", "size": len(DATA)}, **extra))[0]

    def test_parts_live_on_the_destination_drive_so_the_final_move_never_crosses_filesystems(self):
        self.assertEqual(200, self.announce()); self.put(DATA[:1000], 0)
        part = self.h.part_path(TOKEN)
        self.assertTrue(part.startswith(self.dest + os.sep), part)
        self.assertEqual(1000, os.path.getsize(part))
        self.assertFalse(os.path.exists(os.path.join(self.root, "state", "parts")))

    def test_an_unmounted_destination_refuses_everything_and_creates_nothing(self):
        self.mounted = False
        self.assertEqual(503, self.announce())
        st = json.loads(self.pi("GET", "/status")[1])
        self.assertFalse(st["ready"]); self.assertFalse(st["mounted"]); self.assertEqual("Test drive", st["label"])
        self.assertEqual(404, self.req("HEAD", f"/put/{TOKEN}")[0])                  # never announced: nothing to resume
        self.assertEqual(404, self.put(DATA, 0)[0])
        self.assertFalse(os.path.exists(self.dest)); self.assertFalse(os.path.exists(os.path.dirname(self.dest)))

    def test_a_drive_that_appears_later_makes_the_helper_ready(self):
        self.mounted = False
        self.assertEqual(503, self.announce())
        self.mounted = True
        self.assertEqual(200, self.announce())
        self.assertTrue(json.loads(self.pi("GET", "/status")[1])["ready"])

    def test_unmounted_at_the_last_piece_keeps_the_part_and_resumes_after_the_drive_is_back(self):
        sha = hashlib.sha256(DATA).hexdigest()
        self.announce(); self.assertEqual(200, self.put(DATA[:500000], 0)[0])
        self.mounted = False
        self.assertEqual(503, self.put(DATA[500000:], 500000, sha=sha)[0])
        self.assertFalse(os.path.exists(os.path.join(self.root, "state", "dest")))
        self.mounted = True
        c, _, r = self.req("HEAD", f"/put/{TOKEN}"); self.assertEqual((200, "500000"), (c, r.getheader("X-Received")))
        self.assertEqual(200, self.put(DATA[500000:], 500000, sha=sha)[0])
        self.assertEqual(DATA, open(os.path.join(self.dest, "pixel-7a", "VS_1.mp4"), "rb").read())

    def test_a_phone_asking_while_the_drive_is_away_hears_503_not_a_restart_from_zero(self):
        self.announce(); self.put(DATA[:1000], 0)
        self.mounted = False
        self.assertEqual(503, self.req("HEAD", f"/put/{TOKEN}")[0])

    def test_a_complete_part_that_was_never_finished_is_finished_when_the_phone_asks_again(self):
        sha = hashlib.sha256(DATA).hexdigest()
        self.announce(); self.mounted = True
        orig = self.h.finish
        self.h.finish = lambda t, c: (503, "drive not available")           # the last piece landed but the finish failed
        self.assertEqual(503, self.put(DATA, 0, sha=sha)[0])
        self.h.finish = orig
        self.assertEqual(len(DATA), os.path.getsize(self.h.part_path(TOKEN)))
        c, _, r = self.req("HEAD", f"/put/{TOKEN}"); self.assertEqual(200, c)       # asking again finishes it (in the background)
        import time
        for _ in range(50):
            if self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-State") == "verified":
                break
            time.sleep(0.1)
        self.assertEqual("verified", self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-State"))
        self.assertEqual(DATA, open(os.path.join(self.dest, "pixel-7a", "VS_1.mp4"), "rb").read())

    def test_a_part_in_use_is_never_reaped_and_a_restart_keeps_its_last_touch(self):
        self.announce(); self.put(DATA[:1000], 0)
        self.t[0] += 6 * 86400
        self.put(DATA[1000:2000], 1000)                                      # touched on day 6
        self.t[0] += 3 * 86400                                               # day 9 since announce, 3 since the last touch
        self.start()                                                         # restart: the touch time must have been saved
        self.pi("GET", "/status")
        self.assertTrue(os.path.exists(self.h.part_path(TOKEN)))

    def test_after_the_pi_acks_the_phone_can_still_ask_and_hear_verified(self):
        sha = hashlib.sha256(DATA).hexdigest()
        self.announce(); self.put(DATA, 0, sha=sha)
        self.pi("POST", "/ack", {"tokens": [TOKEN]})
        c, _, r = self.req("HEAD", f"/put/{TOKEN}")
        self.assertEqual((200, "verified"), (c, r.getheader("X-State")))
        self.assertEqual(410, self.put(DATA, 0)[0])
        self.assertEqual(200, self.announce())                                        # the Pi asking again after its own restart is harmless
        self.start()                                                                   # and a restarted helper still remembers
        self.assertEqual("verified", self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-State"))

    def test_the_hash_is_built_while_receiving_so_the_last_piece_does_not_reread_the_file(self):
        sha = hashlib.sha256(DATA).hexdigest()
        self.announce(); self.put(DATA[:400000], 0)
        orig = mh.Helper._sha_of
        mh.Helper._sha_of = staticmethod(lambda path: (_ for _ in ()).throw(AssertionError("re-read the whole file")))
        self.addCleanup(setattr, mh.Helper, "_sha_of", staticmethod(orig))
        self.assertEqual(200, self.put(DATA[400000:], 400000, sha=sha)[0])

    def test_the_hash_is_still_right_after_a_restart_mid_file_and_a_wrong_one_is_thrown_away(self):
        self.announce(); self.put(DATA[:400000], 0)
        self.start()
        self.assertEqual(422, self.put(DATA[400000:], 400000, sha="0" * 64)[0])
        self.assertFalse(os.path.exists(self.h.part_path(TOKEN)))
        self.announce(); self.put(DATA[:400000], 0); self.start()
        self.assertEqual(200, self.put(DATA[400000:], 400000, sha=hashlib.sha256(DATA).hexdigest())[0])

    def test_a_reservation_nobody_is_using_expires_and_its_part_is_deleted(self):
        self.announce(); self.put(DATA[:1000], 0)
        part = self.h.part_path(TOKEN)
        self.t[0] += 8 * 86400
        self.assertEqual(200, self.announce(token="tok_" + "b" * 20, name="VS_2.mp4"))      # any call reaps the stale one
        self.assertFalse(os.path.exists(part))
        self.assertEqual(404, self.req("HEAD", f"/put/{TOKEN}")[0])

    def test_an_announced_sha_must_match_the_file_that_arrives(self):
        junk = bytes(reversed(DATA))
        self.assertEqual(200, self.ann(sha=hashlib.sha256(DATA).hexdigest()))
        self.assertEqual(422, self.put(junk, 0, sha=hashlib.sha256(junk).hexdigest())[0])     # honest hash of the WRONG bytes
        self.assertFalse(os.path.exists(self.h.part_path(TOKEN)))                              # the junk is gone, nothing verified
        self.assertEqual("open", self.req("HEAD", f"/put/{TOKEN}")[2].getheader("X-State"))
        self.assertEqual(200, self.ann(sha=hashlib.sha256(DATA).hexdigest()))
        self.assertEqual(200, self.put(DATA, 0, sha=hashlib.sha256(DATA).hexdigest())[0])

    def test_an_announced_address_is_the_only_one_that_may_send(self):
        self.assertEqual(200, self.ann(ip="10.9.9.9"))
        self.assertEqual(403, self.put(DATA, 0)[0])
        self.assertEqual(200, self.ann(token="tok_" + "c" * 20, ip="127.0.0.1"))
        self.assertEqual(200, self.put(DATA[:1000], 0, token="tok_" + "c" * 20)[0])



class CarryMacCameraTests(unittest.TestCase):
    """2026-12-11: after each pass of filing, this Mac's own camera recordings go into their shows (tools/mac_filer.carry_mac_camera)."""
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.h = mh.Helper(os.path.join(self.root, "dest"), os.path.join(self.root, "state"), floor_gb=0, archive=True)
        self.calls = []
        class _F:
            mac_camera_dir = "/x"
            def file_all(s, recs): return 0
        self.f = _F(); self.h.filer = self.f

    def test_filing_also_carries_the_macs_own_camera_recordings(self):
        self.f.carry_mac_camera = lambda dry=False: self.calls.append(dry) or []
        self.h.file_now()
        self.assertEqual([False], self.calls)

    def test_no_camera_folder_means_no_attempt_and_a_failure_never_stops_filing(self):
        self.f.mac_camera_dir = ""
        self.f.carry_mac_camera = lambda dry=False: self.calls.append(dry) or []
        self.h.file_now(); self.assertEqual([], self.calls)
        self.f.mac_camera_dir = "/x"
        def boom(dry=False): raise RuntimeError("drive went")
        self.f.carry_mac_camera = boom
        self.h.file_now()                                   # does not raise

    def test_the_command_line_has_the_camera_folder_and_a_dry_run(self):
        out = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(out):
            rc = mh.main(["--dest", os.path.join(self.root, "d2"), "--state", os.path.join(self.root, "s2"), "--file-into", os.path.join(self.root, "2tb"),
                          "--mac-camera-dir", os.path.join(self.root, "cam"), "--carry-dry-run"])
        self.assertEqual(0, rc); self.assertIn("nothing to file", out.getvalue())


class HideShowFilesWiringTests(unittest.TestCase):
    """2026-12-11: every filing pass also hides the set notes (never stopping the filing), and --hide-dry-run lists them without touching anything."""
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.h = mh.Helper(os.path.join(self.root, "dest"), os.path.join(self.root, "state"), floor_gb=0, archive=True)
        self.calls = []
        class _F:
            mac_camera_dir = ""
            def file_all(s, recs): return 0
        self.f = _F(); self.h.filer = self.f

    def test_filing_also_hides_the_set_notes_and_a_failure_never_stops_it(self):
        self.f.hide_show_files = lambda dry=False: self.calls.append(dry) or []
        self.h.file_now(); self.assertEqual([False], self.calls)
        def boom(dry=False): raise RuntimeError("drive went")
        self.f.hide_show_files = boom
        self.h.file_now()

    def test_the_command_line_dry_run_lists_and_writes_nothing(self):
        import contextlib
        shows = os.path.join(self.root, "2tb", "Band Shows", "2026-11-20 Venue 5"); os.makedirs(shows)
        p = os.path.join(shows, "show.json"); json.dump({"id": "a", "set": "b"}, open(p, "w"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mh.main(["--dest", os.path.join(self.root, "d2"), "--state", os.path.join(self.root, "s2"),
                          "--file-into", os.path.join(self.root, "2tb"), "--hide-dry-run"])
        self.assertEqual(0, rc)
        if sys.platform == "darwin":
            self.assertIn("would hide " + p, out.getvalue())
            self.assertFalse(os.stat(p).st_flags & 0x8000)                      # UF_HIDDEN: untouched


class LookTests(unittest.TestCase):
    """2026-12-11: a file the Mac moved onto the 2TB, whose record is gone, is vouched for when it is plainly there: the show's folder,
    the camera's name, the exact byte size. The helper only ADDS a record; it never moves, renames or deletes a file."""
    SHOW = "20261124-215113"

    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.drive = os.path.join(self.root, "2tb")
        self.folder = os.path.join(self.drive, "Band Shows", "2026-11-24 Venue 5")
        self.vdir = os.path.join(self.folder, "2026-11-24 Venue 5 Video")
        os.makedirs(self.vdir)
        self.h = mh.Helper(os.path.join(self.drive, "video_streamer", "inbox"), os.path.join(self.root, "state"), label="2TB", archive=True)
        class _F:
            state = {"sets": {self.SHOW: self.folder}}
        self.h.filer = _F()
        self.h.filer.status = lambda: {}

    def put(self, name, size, folder=None):
        p = os.path.join(folder or self.vdir, name)
        with open(p, "wb") as fh:
            fh.write(b"x" * size)
        return p

    def ask(self, **kw):
        it = {"pid": "pixel-7a-e071", "name": "VS_20261124_215119.mp4", "size": 100, "show": self.SHOW, "label": "Pixel 7a"}
        it.update(kw)
        return self.h.have([it])[0]

    def test_a_file_in_the_shows_video_folder_under_the_cameras_name_at_the_exact_size_is_vouched_for_and_remembered(self):
        p = self.put("Pixel 7a.mp4", 100)
        self.assertTrue(self.ask()["have"])
        self.assertEqual("2TB", self.ask()["label"])
        rows = [r for r in self.h.done.values() if r.get("adopted")]
        self.assertEqual(1, len(rows)); self.assertEqual(p, rows[0]["dest"])
        self.assertEqual(("pixel-7a-e071", "VS_20261124_215119.mp4", 100), (rows[0]["pid"], rows[0]["name"], rows[0]["size"]))
        self.assertTrue(self.h.have([{"pid": "pixel-7a-e071", "name": "VS_20261124_215119.mp4", "size": 100}])[0]["have"])     # no hint needed next time

    def test_asking_again_adds_no_second_record_and_the_file_is_untouched(self):
        p = self.put("Pixel 7a.mp4", 100); mt = os.path.getmtime(p)
        self.ask(); self.ask()
        self.assertEqual(1, len(self.h.done)); self.assertEqual(mt, os.path.getmtime(p)); self.assertEqual(["Pixel 7a.mp4"], os.listdir(self.vdir))

    def test_a_different_size_another_camera_another_show_or_no_hint_is_not_vouched_for(self):
        self.put("Pixel 7a.mp4", 99)
        self.assertFalse(self.ask()["have"])                               # same name, other bytes
        self.assertFalse(self.ask(label="Pixel 8a", size=99)["have"])      # not that camera's name
        self.assertFalse(self.ask(show="20261125-000000", size=99)["have"])   # a show the filer does not know
        self.assertFalse(self.h.have([{"pid": "pixel-7a-e071", "name": "VS_20261124_215119.mp4", "size": 99}])[0]["have"])   # no hint
        self.assertEqual({}, self.h.done)

    def test_a_cameras_second_take_is_found_by_its_size(self):
        self.put("Pixel 7a.mp4", 50); self.put("Pixel 7a 2.mp4", 100)
        self.assertTrue(self.ask()["have"])

    def test_the_cameras_name_cannot_walk_out_of_the_folder(self):
        self.put("secret.mp4", 100, folder=self.folder)
        for lab in ("../secret", "..", "/etc/passwd", "a/../../secret", ""):
            self.assertFalse(self.ask(label=lab)["have"])

    def test_not_the_archive_or_the_drive_away_means_no(self):
        self.put("Pixel 7a.mp4", 100)
        self.h.archive = False
        self.assertFalse(self.ask()["have"])
        self.h.archive = True
        shutil.rmtree(self.drive)
        self.assertFalse(self.ask()["have"])

    def test_a_dry_run_lists_what_it_would_adopt_and_writes_nothing(self):
        p = self.put("Pixel 7a.mp4", 100)
        out = self.h.have([{"pid": "pixel-7a-e071", "name": "VS_20261124_215119.mp4", "size": 100, "show": self.SHOW, "label": "Pixel 7a"}], dry=True)
        self.assertEqual([{"have": False, "label": "", "would_adopt": p}], out)
        self.assertEqual({}, self.h.done)

    def test_the_http_have_route_takes_the_hints_and_the_dry_flag(self):
        import urllib.request
        self.put("Pixel 7a.mp4", 100)
        httpd = mh.serve(self.h, 0, "127.0.0.1"); self.addCleanup(httpd.shutdown)
        body = json.dumps({"dry": True, "items": [{"pid": "pixel-7a-e071", "name": "VS_20261124_215119.mp4", "size": 100, "show": self.SHOW, "label": "Pixel 7a"}]}).encode()
        req = urllib.request.Request("http://127.0.0.1:%d/have" % httpd.server_address[1], body, {"X-Helper-Key": self.h.key, "Content-Type": "application/json"})
        got = json.load(urllib.request.urlopen(req, timeout=5))
        self.assertTrue(got["items"][0].get("would_adopt")); self.assertEqual({}, self.h.done)


class AdoptTests(unittest.TestCase):
    """2026-11-30: files the Mac received on its own disk and later moved to the 2TB are the 2TB helper's to answer for (the Pi asks)."""
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.old_root, self.new_root = os.path.join(self.root, "macdisk"), os.path.join(self.root, "2tb")
        self.old_state = os.path.join(self.root, "state-mac")
        for d in (self.old_root, self.new_root, self.old_state):
            os.makedirs(d)
        self.h = mh.Helper(os.path.join(self.new_root, "video_streamer", "inbox"), os.path.join(self.root, "state-2tb"), label="2TB", archive=True)

    def old_record(self, rel="Other Band Shows/s1/s1 Video/Pixel 7a.mp4", size=100, filed=90, token="t" * 24, moved=True, pid="20261124-210637", name="Pixel_7a.mp4"):
        old = os.path.join(self.old_root, rel); new = os.path.join(self.new_root, rel)
        if moved:
            os.makedirs(os.path.dirname(new), exist_ok=True); open(new, "wb").write(b"x" * filed)
        done = {}
        try:
            done = json.load(open(os.path.join(self.old_state, "done.json")))
        except (OSError, ValueError):
            pass
        done[token] = {"size": size, "sha": "a" * 64, "t": 1.0, "dest": old, "pid": pid, "name": name, "filed": True, "filed_size": filed}
        json.dump(done, open(os.path.join(self.old_state, "done.json"), "w"))
        return token, new

    def test_a_file_that_moved_to_the_2tb_is_taken_over_at_its_new_place(self):
        t, new = self.old_record()
        self.assertEqual(1, self.h.adopt(self.old_state, self.old_root, self.new_root))
        self.assertEqual(new, self.h.done[t]["dest"])
        self.assertEqual(0, self.h.adopt(self.old_state, self.old_root, self.new_root))        # asking again changes nothing

    def test_a_file_not_moved_yet_or_a_different_size_is_not_taken(self):
        self.old_record(moved=False)
        t2, new2 = self.old_record(rel="Other Band Shows/s1/s1 Video/b.mp4", token="u" * 24, filed=90)
        open(new2, "wb").write(b"y" * 5)                                                       # something else with that name
        self.assertEqual(0, self.h.adopt(self.old_state, self.old_root, self.new_root))
        self.assertEqual({}, self.h.done)

    def test_a_record_from_somewhere_else_or_a_missing_state_is_ignored(self):
        self.assertEqual(0, self.h.adopt(os.path.join(self.root, "nope"), self.old_root, self.new_root))
        t, _ = self.old_record()
        d = json.load(open(os.path.join(self.old_state, "done.json"))); d[t]["dest"] = "/elsewhere/x.mp4"
        json.dump(d, open(os.path.join(self.old_state, "done.json"), "w"))
        self.assertEqual(0, self.h.adopt(self.old_state, self.old_root, self.new_root))

    def test_have_answers_per_file_by_show_name_and_size_and_names_the_drive(self):
        self.old_record(); self.h.adopt(self.old_state, self.old_root, self.new_root)
        out = self.h.have([{"pid": "20261124-210637", "name": "Pixel_7a.mp4", "size": 100},
                           {"pid": "20261124-210637", "name": "Pixel_7a.mp4", "size": 999},        # same name, other file
                           {"pid": "other", "name": "Pixel_7a.mp4", "size": 100}])
        self.assertEqual([True, False, False], [x["have"] for x in out])
        self.assertEqual("2TB", out[0]["label"])

    def test_the_have_route_answers_over_http_with_the_key_only(self):
        self.old_record(); self.h.adopt(self.old_state, self.old_root, self.new_root)
        srv = mh.serve(self.h, 0, "127.0.0.1"); self.addCleanup(srv.shutdown)
        def post(key):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            c.request("POST", "/have", json.dumps({"items": [{"pid": "20261124-210637", "name": "Pixel_7a.mp4", "size": 100}]}).encode(),
                      {"X-Helper-Key": key, "Content-Type": "application/json"})
            r = c.getresponse(); return r.status, r.read()
        st, body = post(self.h.key)
        self.assertEqual((200, [True]), (st, [x["have"] for x in json.loads(body)["items"]]))
        self.assertEqual(404, post("wrong")[0])

    def test_have_says_no_when_the_file_is_gone_from_the_drive_or_this_is_not_the_archive(self):
        t, new = self.old_record(); self.h.adopt(self.old_state, self.old_root, self.new_root)
        q = [{"pid": "20261124-210637", "name": "Pixel_7a.mp4", "size": 100}]
        os.remove(new)
        self.assertEqual([False], [x["have"] for x in self.h.have(q)])
        t, new = self.old_record(token="v" * 24, rel="Other Band Shows/s1/s1 Video/c.mp4", name="c.mp4")
        self.h.adopt(self.old_state, self.old_root, self.new_root)
        self.h.archive = False
        self.assertEqual([False], [x["have"] for x in self.h.have([{"pid": "20261124-210637", "name": "c.mp4", "size": 100}])])

if __name__ == "__main__":
    unittest.main()



AIRPORT_5G = """Wi-Fi:
      Interfaces:
        en0:
          Status: Connected
          Current Network Information:
            Venue Wifi:
              PHY Mode: 802.11ax
              Channel: 44 (5GHz, 160MHz)
              Transmit Rate: 1297
          Other Local Wi-Fi Networks:
            Neighbour:
              Channel: 11 (2GHz, 20MHz)
"""
AIRPORT_24 = AIRPORT_5G.replace("Venue Wifi", "Venue Old").replace("Channel: 44 (5GHz, 160MHz)", "Channel: 6 (2GHz, 20MHz)").replace("1297", "72")


IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether aa:bb:cc:dd:ee:ff
\tinet 192.168.68.51 netmask 0xfffffc00 broadcast 192.168.71.255
en5: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tinet 192.168.8.130 netmask 0xffffff00 broadcast 192.168.8.255
en6: flags=8863<UP> mtu 1500
\tinet 169.254.7.7 netmask 0xffff0000 broadcast 169.254.255.255
utun3: flags=8051<UP,POINTOPOINT> mtu 1380
\tinet 100.64.0.2 --> 100.64.0.2 netmask 0xffffffff
"""
IP_ADDR = """1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 192.168.8.161/24 brd 192.168.8.255 scope global eth0
3: wlan0    inet 192.168.68.53/22 brd 192.168.71.255 scope global wlan0
"""


class BytesLandedTests(HelperTests):
    """2026-12-12: a running total of every byte received, so the Pi can tell "nothing has landed for 20 s" from "slow but moving"."""

    def test_the_status_counts_every_byte_received_as_it_arrives(self):
        self.assertEqual(0, self.h.status()["rx_bytes"])
        self.assertEqual(200, self.announce())
        self.put(DATA[:300000], 0)
        self.assertEqual(300000, self.h.status()["rx_bytes"])
        self.put(DATA[300000:], 300000, sha=hashlib.sha256(DATA).hexdigest())
        self.assertEqual(len(DATA), self.h.status()["rx_bytes"])

    def test_the_status_says_how_long_nothing_has_arrived_while_files_are_announced(self):
        now = [1000.0]; self.h.now = lambda: now[0]
        self.assertIsNone(self.h.status()["rx_idle_s"])                                  # nothing received yet in this run
        self.assertEqual(200, self.announce())
        self.put(DATA[:1000], 0)
        self.h.rx_at = now[0]; now[0] += 25
        self.assertEqual(25.0, self.h.status()["rx_idle_s"])


class TimingHeadersTests(HelperTests):
    """2026-12-12: the helper says how long it took to write each piece and, on the last one, to check and file the whole file."""

    def test_a_piece_answers_with_how_long_the_write_took_and_the_last_one_with_the_check(self):
        self.assertEqual(200, self.announce())
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        c.request("PUT", f"/put/{TOKEN}?offset=0", DATA[:500000]); r = c.getresponse(); r.read()
        self.assertIsNotNone(r.getheader("X-Body-S")); self.assertIsNone(r.getheader("X-Verify-S"))
        c.request("PUT", f"/put/{TOKEN}?offset=500000", DATA[500000:], {"X-Sha256": hashlib.sha256(DATA).hexdigest()}); r = c.getresponse(); r.read()
        self.assertEqual(200, r.status); self.assertGreaterEqual(float(r.getheader("X-Body-S")), 0.0); self.assertGreaterEqual(float(r.getheader("X-Verify-S")), 0.0)


class SpeedTestTests(HelperTests):
    """2026-12-12: /speedtest takes a body and throws it away (nothing is written or counted as a copy), so the Pi can measure the link."""

    def test_it_swallows_the_body_writes_nothing_and_says_how_long_it_took(self):
        before = os.listdir(self.root)
        code, data, _ = self.req("POST", "/speedtest", b"x" * 2_000_000, {"X-Helper-Key": self.h.key, "Content-Type": "application/octet-stream"})
        self.assertEqual(200, code); self.assertEqual(2_000_000, json.loads(data)["bytes"])
        self.assertEqual(before, os.listdir(self.root)); self.assertEqual(0, self.h.status()["rx_bytes"])

    def test_it_needs_the_key_and_refuses_a_huge_body(self):
        self.assertEqual(404, self.req("POST", "/speedtest", b"x" * 10)[0])
        self.assertEqual(400, self.req("POST", "/speedtest", b"x", {"X-Helper-Key": self.h.key, "Content-Length": str(mh.MAX_SPEEDTEST + 1)})[0])


class AddressListTests(unittest.TestCase):
    """2026-12-12: the Pi resolved "showmac.local" to the Mac's OLD Wi-Fi address after the Mac changed network and every send failed. The helper
    now says every address it has on each answer, so the Pi can keep the list and try them all, the wired one first."""

    def test_every_real_address_is_listed_not_loopback_link_local_or_tunnels(self):
        self.assertEqual(["192.168.68.51", "192.168.8.130"], mh.parse_ips(IFCONFIG))
        self.assertEqual(["192.168.8.161", "192.168.68.53"], mh.parse_ips(IP_ADDR))
        self.assertEqual([], mh.parse_ips(""))

    def test_the_status_carries_them_and_a_failing_read_is_just_none(self):
        h = mh.Helper(tempfile.mkdtemp(), tempfile.mkdtemp(), floor_gb=0)
        h.ips = mh.IpWatch(read=lambda: IFCONFIG, now=lambda: 0)
        self.assertEqual(["192.168.68.51", "192.168.8.130"], h.status()["ips"])
        def boom(): raise OSError("no ifconfig")
        h.ips = mh.IpWatch(read=boom, now=lambda: 0)
        self.assertEqual([], h.status()["ips"])

    def test_it_is_read_at_most_every_half_minute(self):
        calls = []; now = [100.0]
        w = mh.IpWatch(read=lambda: calls.append(1) or IFCONFIG, now=lambda: now[0])
        w.get(); w.get(); self.assertEqual(1, len(calls))
        now[0] += 31; w.get(); self.assertEqual(2, len(calls))


class WifiInfoTests(unittest.TestCase):
    """2026-12-11 (E2): the helper reports which Wi-Fi network and band this Mac is on, so the Pi can say when a slow copy is on 2.4 GHz."""

    def test_the_current_network_name_band_and_rate_are_read_not_the_neighbours(self):
        self.assertEqual({"name": "Venue Wifi", "band": "5 GHz", "rate": 1297}, mh.parse_wifi(AIRPORT_5G))
        self.assertEqual({"name": "Venue Old", "band": "2.4 GHz", "rate": 72}, mh.parse_wifi(AIRPORT_24))

    def test_a_mac_that_is_not_on_wifi_reports_nothing(self):
        self.assertIsNone(mh.parse_wifi("Wi-Fi:\n      Interfaces:\n        en0:\n          Status: Off\n"))
        self.assertIsNone(mh.parse_wifi(""))

    def test_it_is_read_at_most_once_a_minute_and_a_failing_read_is_not_an_error(self):
        calls = []; now = [1000.0]
        w = mh.WifiWatch(read=lambda: calls.append(1) or AIRPORT_5G, now=lambda: now[0], background=False)
        self.assertEqual("5 GHz", w.get()["band"]); self.assertEqual("5 GHz", w.get()["band"])
        self.assertEqual(1, len(calls))
        now[0] += 61; w.get(); self.assertEqual(2, len(calls))
        def boom(): raise OSError("no system_profiler")
        self.assertIsNone(mh.WifiWatch(read=boom, now=lambda: 0, background=False).get())

    def test_asking_never_waits_for_the_slow_read(self):
        # system_profiler takes seconds: /status must not wait for it (it once made the Pi's status poll time out)
        gate = threading.Event()
        w = mh.WifiWatch(read=lambda: gate.wait(5) and AIRPORT_5G, now=lambda: 0)
        t0 = time.time(); self.assertIsNone(w.get()); self.assertLess(time.time() - t0, 0.5)
        gate.set()
        for _ in range(50):
            if w.get(): break
            time.sleep(0.05)
        self.assertEqual("5 GHz", w.get()["band"])

    def test_a_helper_started_without_a_watch_reports_no_wifi_and_reads_nothing(self):
        h = mh.Helper(os.path.join(tempfile.mkdtemp(), "dest"), os.path.join(tempfile.mkdtemp(), "state"))
        self.assertIsNone(h.status()["wifi"])

    def test_status_carries_it(self):
        h = mh.Helper(os.path.join(tempfile.mkdtemp(), "dest"), os.path.join(tempfile.mkdtemp(), "state"))
        h.wifi = mh.WifiWatch(read=lambda: AIRPORT_24, now=lambda: 0, background=False)
        self.assertEqual("2.4 GHz", h.status()["wifi"]["band"])
