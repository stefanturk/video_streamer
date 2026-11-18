import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from vsswitch import durable


class DurableTests(unittest.TestCase):
    def test_write_atomic_syncs_the_file_and_then_its_folder_and_leaves_no_temp(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "settings.json"); kinds = []
        real = os.fsync
        def spy(fd):
            kinds.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"); real(fd)
        with mock.patch.object(durable.os, "fsync", spy):
            durable.write_atomic(p, json.dumps({"a": 1}))
        self.assertEqual({"a": 1}, json.load(open(p)))
        self.assertEqual(["file", "dir"], kinds)                      # data first, then the rename's folder entry
        self.assertEqual(["settings.json"], os.listdir(d))

    def test_an_old_file_survives_a_failed_write(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "x.json"); open(p, "w").write("old")
        with mock.patch.object(durable.os, "fsync", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                durable.write_atomic(p, "new")
        self.assertEqual("old", open(p).read())

    def test_fsync_dir_never_raises_on_a_missing_folder(self):
        durable.fsync_dir("/nonexistent/folder/for/test")
