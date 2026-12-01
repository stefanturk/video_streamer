"""vsapp/trash.py: files the user (or the 50 dB check) throws away wait 24 hours on the same drive before they are gone (2026-11-30)."""
import json
import os
import shutil
import tempfile
import unittest

from vsapp.trash import Trash, TRASH_HOURS


class TrashTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.base = os.path.join(self.d, "video_streamer")
        self.now = [1_000_000.0]
        self.logs = []
        self.tr = Trash(lambda: os.path.join(self.base, ".trash"), now=lambda: self.now[0], log=lambda *a: self.logs.append(a))

    def make(self, rel, data=b"x" * 10):
        p = os.path.join(self.base, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def test_the_default_is_a_day(self):
        self.assertEqual(24.0, TRASH_HOURS)

    def test_put_moves_files_out_of_sight_and_keeps_a_list(self):
        a, b = self.make("guests/s1/s1 Audio/Ch01.wav"), self.make("guests/s1/s1 Audio/Ch02.wav", b"yy")
        tid = self.tr.put([a, b], "dead channel", show="s1")
        self.assertTrue(tid)
        self.assertFalse(os.path.exists(a) or os.path.exists(b))
        [e] = self.tr.entries()
        self.assertEqual((tid, "dead channel", "s1", 2, 12), (e["id"], e["reason"], e["show"], e["count"], e["bytes"]))
        self.assertEqual(self.now[0] + 24 * 3600, e["expires"])

    def test_restore_puts_every_file_back_where_it_was(self):
        a, b = self.make("guests/s1/s1 Audio/Ch01.wav", b"one"), self.make("phones/p1/VS_1.mp4", b"two")
        tid = self.tr.put([a, b], "deleted set")
        self.assertEqual("", self.tr.restore(tid))
        self.assertEqual(b"one", open(a, "rb").read()); self.assertEqual(b"two", open(b, "rb").read())
        self.assertEqual([], self.tr.entries())

    def test_restore_never_overwrites_and_keeps_the_trash_when_it_cannot(self):
        a = self.make("guests/s1/Ch01.wav", b"old")
        tid = self.tr.put([a], "x")
        self.make("guests/s1/Ch01.wav", b"new")                           # something took its place meanwhile
        why = self.tr.restore(tid)
        self.assertIn("already", why)
        self.assertEqual(b"new", open(a, "rb").read())
        self.assertEqual(1, len(self.tr.entries()))                       # still restorable once the clash is cleared

    def test_purge_removes_only_what_is_older_than_the_window(self):
        old = self.tr.put([self.make("g/a.wav")], "x")
        self.now[0] += 23 * 3600
        young = self.tr.put([self.make("g/b.wav")], "x")
        self.now[0] += 2 * 3600                                            # old: 25 h, young: 2 h
        self.assertEqual(1, self.tr.purge())
        self.assertEqual([young], [e["id"] for e in self.tr.entries()])
        self.assertFalse(os.path.isdir(os.path.join(self.base, ".trash", old)))

    def test_purge_after_a_changed_window_uses_the_new_one(self):
        self.tr.put([self.make("g/a.wav")], "x"); self.now[0] += 3600
        self.assertEqual(0, self.tr.purge())
        self.tr.hours = 0.5
        self.assertEqual(1, self.tr.purge())

    def test_missing_files_are_skipped_and_nothing_to_move_makes_no_entry(self):
        self.assertEqual("", self.tr.put([os.path.join(self.base, "nope.wav")], "x"))
        self.assertEqual([], self.tr.entries())

    def test_no_drive_means_no_trash_and_nothing_is_moved(self):
        p = self.make("g/a.wav")
        tr = Trash(lambda: "")
        self.assertEqual("", tr.put([p], "x")); self.assertTrue(os.path.exists(p))
        self.assertEqual([], tr.entries()); self.assertEqual(0, tr.purge())

    def test_two_files_with_one_name_do_not_clash_in_the_trash(self):
        a, b = self.make("guests/s1/Ch01.wav", b"1"), self.make("guests/s2/Ch01.wav", b"2")
        tid = self.tr.put([a, b], "x")
        self.assertEqual("", self.tr.restore(tid))
        self.assertEqual((b"1", b"2"), (open(a, "rb").read(), open(b, "rb").read()))

    def test_a_put_that_fails_part_way_puts_everything_back_and_reports_nothing_moved(self):
        a, b = self.make("g/a.wav", b"1"), self.make("g/b.wav", b"2")
        import shutil as sh
        real = sh.move; n = []
        def flaky(src, dst):
            n.append(1)
            if len(n) == 2:
                raise OSError("disk error")
            return real(src, dst)
        import vsapp.trash as tm
        tm.shutil.move = flaky; self.addCleanup(setattr, tm.shutil, "move", real)
        self.assertEqual("", self.tr.put([a, b], "x"))
        self.assertEqual((b"1", b"2"), (open(a, "rb").read(), open(b, "rb").read()))
        self.assertEqual([], self.tr.entries())

    def test_a_restore_that_fails_part_way_can_be_finished_by_asking_again(self):
        a, b = self.make("g/a.wav", b"1"), self.make("g/b.wav", b"2")
        tid = self.tr.put([a, b], "x")
        import vsapp.trash as tm
        real = tm.shutil.move; n = []
        def flaky(src, dst):
            n.append(1)
            if len(n) == 2:
                raise OSError("disk error")
            return real(src, dst)
        tm.shutil.move = flaky
        self.assertIn("could not", self.tr.restore(tid))
        tm.shutil.move = real
        self.assertEqual("", self.tr.restore(tid))                                         # the one already back is not a clash the second time
        self.assertEqual((b"1", b"2"), (open(a, "rb").read(), open(b, "rb").read()))
        self.assertEqual([], self.tr.entries())

    def _disk(self, total, used_other):
        """A fake drive: free = total - what is in the trash now - used_other."""
        def stat():
            held = sum(e["bytes"] for e in self.tr.entries())
            return total - used_other - held, total
        return stat

    def test_make_room_removes_the_oldest_entries_first_and_stops_once_there_is_room(self):
        old = self.tr.put([self.make("g/a.wav", b"x" * 100)], "x"); self.now[0] += 7200
        mid = self.tr.put([self.make("g/b.wav", b"x" * 100)], "x"); self.now[0] += 7200
        new = self.tr.put([self.make("g/c.wav", b"x" * 100)], "x"); self.now[0] += 7200
        # 1000 byte drive, 600 used by other things, 300 in the trash: free 100. 30% wants 300 free: two entries must go, not three.
        freed = self.tr.make_room(self._disk(1000, 600), 30.0, protect_s=3600)
        self.assertEqual(200, freed)
        self.assertEqual([new], [e["id"] for e in self.tr.entries()])

    def test_make_room_never_touches_what_was_just_thrown_away(self):
        self.tr.put([self.make("g/a.wav", b"x" * 100)], "x"); self.now[0] += 600       # ten minutes old: inside the undo window
        self.assertEqual(0, self.tr.make_room(self._disk(1000, 890), 30.0, protect_s=3600))
        self.assertEqual(1, len(self.tr.entries()))

    def test_make_room_does_nothing_when_there_is_room(self):
        self.tr.put([self.make("g/a.wav", b"x" * 100)], "x"); self.now[0] += 7200
        self.assertEqual(0, self.tr.make_room(self._disk(1000, 0), 30.0, protect_s=3600))
        self.assertEqual(1, len(self.tr.entries()))

    def test_make_room_with_no_drive_or_no_numbers_does_nothing(self):
        self.assertEqual(0, Trash(lambda: "").make_room(lambda: (0, 0), 30.0))
        self.tr.put([self.make("g/a.wav")], "x"); self.now[0] += 7200
        self.assertEqual(0, self.tr.make_room(lambda: (None, None), 30.0, protect_s=3600))

    def test_a_trash_folder_with_no_list_is_cleared_by_its_age_not_trusted(self):
        os.makedirs(os.path.join(self.base, ".trash", "stray"))
        self.assertEqual([], self.tr.entries())
        os.utime(os.path.join(self.base, ".trash", "stray"), (self.now[0] - 3 * 86400,) * 2)
        self.assertEqual(1, self.tr.purge())


if __name__ == "__main__":
    unittest.main()
