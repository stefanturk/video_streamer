"""Storage step 9a: anyone on the film link may send a video they already have. Junk is fine as long as it fits; nothing is trusted."""
import hashlib
import io
import os
import tempfile
import unittest

from vsapp.uploads import GuestUploads

DATA = bytes(range(256)) * 1000        # 256 000 bytes


class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(); self.clock = Clock(); self.free = 10 ** 12
        self.video = True
        self.u = self.make()

    def make(self, **kw):
        kw.setdefault("floor_bytes", 10 ** 9); kw.setdefault("max_file", 10 ** 6); kw.setdefault("per_ip_hour", 3 * 10 ** 6)
        kw.setdefault("max_active", 2)
        return GuestUploads(self.root, now=self.clock, free=lambda p: self.free, is_video=lambda p: self.video, mount_ok=lambda p: True, **kw)

    def send(self, token, data, ip="10.0.0.9", offset=0, chunk=100_000):
        out = None
        while offset < len(data):
            piece = data[offset:offset + chunk]
            out = self.u.chunk(token, ip, offset, io.BytesIO(piece), len(piece)); offset += len(piece)
            if out[0] != 200: return out
        return out

    def test_a_whole_video_arrives_in_pieces_and_is_filed_under_a_name_the_server_made(self):
        code, r = self.u.start("10.0.0.9", "../../My Holiday.MOV", len(DATA)); self.assertEqual(201, code)
        code, out = self.send(r["token"], DATA); self.assertEqual((200, "stored"), (code, out["state"]))
        files = os.listdir(os.path.join(self.root, "guest-uploads"))
        stored = [f for f in files if f.endswith(".mov")]
        self.assertEqual(1, len(stored)); self.assertNotIn("Holiday", stored[0]); self.assertTrue(stored[0].startswith("up-"))
        self.assertEqual(DATA, open(os.path.join(self.root, "guest-uploads", stored[0]), "rb").read())

    def test_a_video_is_filed_under_the_current_or_last_show_when_there_is_one(self):
        self.u.show_tag = lambda: "20261118-210000"
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); code, out = self.send(r["token"], DATA); self.assertEqual("stored", out["state"])
        d = os.path.join(self.root, "guest-uploads", "20261118-210000")
        self.assertEqual(DATA, open(os.path.join(d, os.listdir(d)[0]), "rb").read())
        self.u.show_tag = lambda: None
        _, r = self.u.start("10.0.0.9", "b.mp4", len(DATA) + 1); self.send(r["token"], DATA + b"x")    # no show known: filed flat, still kept
        self.assertEqual(1, len([f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.startswith("up-")]))

    def test_a_show_tag_that_is_not_plain_never_becomes_a_path(self):
        for evil in ("../../etc", "a/b", "x\\y", "", "..", "a b"):
            self.u.show_tag = lambda e=evil: e
            _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA) + len(evil)); self.send(r["token"], DATA + b"y" * len(evil))
        self.assertEqual(["guest-uploads"], [x for x in os.listdir(self.root)])
        self.assertEqual([], [x for x in os.listdir(os.path.join(self.root, "guest-uploads")) if os.path.isdir(os.path.join(self.root, "guest-uploads", x))])

    def test_a_non_video_and_a_repeat_from_a_later_show_leave_no_junk_in_the_show_folders(self):
        self.u.show_tag = lambda: "20261118-210000"; self.video = False
        _, r = self.u.start("10.0.0.9", "x.mp4", len(DATA)); self.assertEqual("not a video", self.send(r["token"], DATA)[1]["state"])
        self.assertEqual(0, self.u.count("20261118-210000"))
        self.video = True; _, r = self.u.start("10.0.0.9", "x.mp4", len(DATA)); self.assertEqual("stored", self.send(r["token"], DATA)[1]["state"])
        self.u.show_tag = lambda: "20261119-210000"
        _, r = self.u.start("10.0.0.8", "x.mp4", len(DATA)); self.assertEqual("duplicate", self.send(r["token"], DATA, ip="10.0.0.8")[1]["state"])
        self.assertEqual((1, 0), (self.u.count("20261118-210000"), self.u.count("20261119-210000")))
        self.assertEqual([], [f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.endswith(".part")])

    def test_five_videos_in_a_row_from_one_phone_all_arrive_one_open_upload_at_a_time(self):
        self.u.show_tag = lambda: "20261118-210000"
        for i in range(5):
            _, r = self.u.start("10.0.0.9", f"c{i}.mp4", len(DATA) + i); self.assertEqual("stored", self.send(r["token"], DATA + b"z" * i)[1]["state"])
        self.assertEqual(5, self.u.count("20261118-210000"))

    def test_count_says_how_many_videos_a_show_has_and_ignores_unfinished_ones(self):
        self.u.show_tag = lambda: "20261118-210000"
        self.assertEqual(0, self.u.count("20261118-210000")); self.assertEqual(0, self.u.count(None)); self.assertEqual(0, self.u.count("../x"))
        for i in range(2):
            _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA) + i); self.send(r["token"], DATA + b"x" * i)
        _, r = self.u.start("10.0.0.9", "c.mp4", len(DATA) + 5); self.send(r["token"], DATA[:100_000])      # still arriving: not counted
        self.assertEqual(2, self.u.count("20261118-210000")); self.assertEqual(0, self.u.count("20261118-999999"))

    def test_resume_after_a_dropped_connection(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA))
        self.send(r["token"], DATA[:150_000])
        self.assertEqual(150_000, self.u.status(r["token"], "10.0.0.9")[1]["received"])
        code, out = self.send(r["token"], DATA, offset=150_000); self.assertEqual("stored", out["state"])

    def test_a_gap_or_overlap_is_told_where_the_server_is(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); self.send(r["token"], DATA[:100_000])
        code, out = self.u.chunk(r["token"], "10.0.0.9", 200_000, io.BytesIO(b"x" * 10), 10)
        self.assertEqual((409, 100_000), (code, out["received"]))

    def test_the_same_video_twice_is_answered_already_have_it(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); self.send(r["token"], DATA)
        _, r2 = self.u.start("10.0.0.8", "again.mp4", len(DATA)); code, out = self.send(r2["token"], DATA, ip="10.0.0.8")
        self.assertEqual("duplicate", out["state"])
        self.assertEqual(1, len([f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.startswith("up-")]))

    def test_not_a_video_is_thrown_away(self):
        self.video = False
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); code, out = self.send(r["token"], DATA)
        self.assertEqual("not a video", out["state"])
        self.assertEqual([], [f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.startswith("up-")])

    def test_limits_size_ip_quota_space_and_concurrency(self):
        self.assertEqual(413, self.u.start("10.0.0.9", "big.mp4", 2 * 10 ** 6)[0])               # over the per-file cap
        self.assertEqual(400, self.u.start("10.0.0.9", "a.mp4", 0)[0]); self.assertEqual(400, self.u.start("10.0.0.9", "a.mp4", -5)[0])
        u = self.make(max_active=2, per_ip_hour=10 ** 9)
        self.assertEqual([201, 201, 429], [u.start(f"10.0.0.{i}", f"{i}.mp4", 1000)[0] for i in range(3)])   # two at once, the Pi has one disk
        u = self.make(max_active=10)
        self.assertEqual([201, 201, 201, 429], [u.start("10.0.0.1", f"{i}.mp4", 10 ** 6)[0] for i in range(4)])   # 3 MB per address per hour
        self.clock.t += 3601
        self.assertEqual(201, u.start("10.0.0.1", "later.mp4", 10 ** 6)[0])
        self.free = 5 * 10 ** 8
        self.assertEqual(507, self.make().start("10.0.0.2", "a.mp4", 1000)[0])                  # below the free-space floor

    def test_only_the_starting_address_may_continue_and_tokens_are_unguessable(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA))
        self.assertEqual(404, self.u.chunk(r["token"], "10.0.0.66", 0, io.BytesIO(b"x"), 1)[0])
        self.assertEqual(404, self.u.chunk("nope", "10.0.0.9", 0, io.BytesIO(b"x"), 1)[0])
        self.assertEqual(404, self.u.status("../../etc", "10.0.0.9")[0])
        self.assertGreaterEqual(len(r["token"]), 24)

    def test_an_oversized_chunk_or_one_past_the_end_is_refused(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", 1000)
        self.assertEqual(400, self.u.chunk(r["token"], "10.0.0.9", 0, io.BytesIO(b"x" * 2000), 2000)[0])

    def test_names_get_a_safe_extension_only(self):
        for name, ext in (("a.mp4", ".mp4"), ("b.MOV", ".mov"), ("c.exe", ".bin"), ("d", ".bin"), ("e.html", ".bin"), ("f.webm", ".webm")):
            self.assertEqual(ext, GuestUploads.safe_ext(name), name)

    def test_no_drive_no_uploads_and_the_reason_is_clear(self):
        u = GuestUploads(self.root, now=self.clock, free=lambda p: self.free, mount_ok=lambda p: False)
        code, out = u.start("10.0.0.9", "a.mp4", 100); self.assertEqual(503, code); self.assertIn("drive", out["error"])
        self.assertEqual(503, GuestUploads(None).start("10.0.0.9", "a.mp4", 100)[0])

    def test_an_abandoned_upload_is_cleaned_up_after_a_day(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); self.send(r["token"], DATA[:100_000])
        self.clock.t += 25 * 3600; self.u.sweep()
        self.assertEqual(404, self.u.status(r["token"], "10.0.0.9")[0])
        self.assertEqual([], [f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.endswith(".part")])

    # --- from the Opus review ---------------------------------------------------------------------------------------------------
    def test_a_piece_that_stalls_half_way_cannot_grow_the_file_past_its_size_or_corrupt_a_retry(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", 1000)
        class Stall:
            n = 0
            def read(self, k):
                if self.n >= 600: raise TimeoutError("stalled")
                self.n += 600; return b"x" * 600
        code, out = self.u.chunk(r["token"], "10.0.0.9", 0, Stall(), 1000)
        self.assertNotEqual(200, code)
        got = self.u.status(r["token"], "10.0.0.9")[1]["received"]
        self.assertEqual(600, got)                                                  # what really landed, not the old 0
        part = [f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.endswith(".part")][0]
        # the retry rewrites from the offset it was told, so stray bytes never pile up
        self.u.chunk(r["token"], "10.0.0.9", 0, io.BytesIO(b"y" * 1000), 1000)
        self.assertLessEqual(os.path.getsize(os.path.join(self.root, "guest-uploads", part)) if os.path.exists(os.path.join(self.root, "guest-uploads", part)) else 0, 1000)

    def test_abandoned_slots_free_up_after_minutes_not_a_day(self):
        u = self.make(max_active=2, per_ip_hour=10 ** 9)
        u.start("10.0.0.1", "a.mp4", 1); u.start("10.0.0.2", "b.mp4", 1)
        self.assertEqual(429, u.start("10.0.0.3", "c.mp4", 1)[0])
        self.clock.t += 600
        self.assertEqual(201, u.start("10.0.0.3", "c.mp4", 1)[0])

    def test_one_open_upload_per_address_a_new_start_replaces_the_old(self):
        u = self.make(max_active=2, per_ip_hour=10 ** 9)
        _, a = u.start("10.0.0.1", "a.mp4", 100); _, b = u.start("10.0.0.1", "b.mp4", 100)
        self.assertEqual(404, u.status(a["token"], "10.0.0.1")[0]); self.assertEqual(200, u.status(b["token"], "10.0.0.1")[0])
        self.assertEqual(201, u.start("10.0.0.2", "c.mp4", 100)[0])                 # the first address does not hog both slots

    def test_the_final_answer_is_kept_so_a_retry_after_a_dropped_reply_still_hears_it(self):
        _, r = self.u.start("10.0.0.9", "a.mp4", len(DATA)); self.send(r["token"], DATA)
        code, out = self.u.status(r["token"], "10.0.0.9")
        self.assertEqual((200, "stored"), (code, out["state"]))
        code, out = self.u.chunk(r["token"], "10.0.0.9", 0, io.BytesIO(b"x"), 1); self.assertEqual((200, "stored"), (code, out["state"]))

    def test_the_duplicate_index_survives_two_uploads_finishing_together(self):
        import threading
        datas = [bytes([i]) * 5000 for i in range(6)]
        u = self.make(max_active=10, per_ip_hour=10 ** 9)
        toks = [u.start(f"10.0.1.{i}", f"{i}.mp4", 5000)[1]["token"] for i in range(6)]
        ts = [threading.Thread(target=lambda i=i: u.chunk(toks[i], f"10.0.1.{i}", 0, io.BytesIO(datas[i]), 5000)) for i in range(6)]
        [t.start() for t in ts]; [t.join() for t in ts]
        import json
        self.assertEqual(6, len(json.load(open(os.path.join(self.root, "guest-uploads", "index.json")))))

    def test_two_videos_never_share_a_file_name(self):
        names = set()
        u = self.make(max_active=50, per_ip_hour=10 ** 9)
        for i in range(30):
            d = bytes([i]) * 100; t = u.start(f"10.0.2.{i}", "a.mp4", 100)[1]["token"]; u.chunk(t, f"10.0.2.{i}", 0, io.BytesIO(d), 100)
        self.assertEqual(30, len([f for f in os.listdir(os.path.join(self.root, "guest-uploads")) if f.startswith("up-")]))


if __name__ == "__main__":
    unittest.main()


class RemoteUploadTests(unittest.TestCase):
    setUp, make = UploadTests.setUp, UploadTests.make

    def test_a_smaller_cap_can_be_given_per_call(self):
        self.assertEqual(413, self.u.start("10.0.0.9", "a.mp4", 600_000, max_file=500_000)[0])
        self.assertEqual(201, self.u.start("10.0.0.9", "a.mp4", 400_000, max_file=500_000)[0])

    def test_a_smaller_hourly_quota_can_be_given_per_call(self):
        self.assertEqual(201, self.u.start("10.0.0.9", "a.mp4", 400_000, per_ip=500_000)[0])
        self.assertEqual(429, self.u.start("10.0.0.8", "b.mp4", 600_000, per_ip=500_000)[0])
