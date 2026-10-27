# -*- coding: utf-8 -*-
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app import safefile


class NewTempTest(unittest.TestCase):
    """쓰기가 막힌 폴더에서 멈추지 않는 임시 파일 (tempfile.mkstemp 는 윈도우에서 쓰기 거부를 '같은 이름' 으로 보고 끝없이 다시 했다)."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_makes_a_new_file_like_mkstemp(self):
        fd, path = safefile.new_temp(self.folder, "config.")
        os.close(fd)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.path.dirname(path), self.folder)
        self.assertTrue(os.path.basename(path).startswith("config."))
        self.assertTrue(path.endswith(".tmp"))
        fd2, path2 = safefile.new_temp(self.folder, "config.")
        os.close(fd2)
        self.assertNotEqual(path, path2)

    def test_a_taken_name_is_retried(self):
        names = iter(["aaaaaaaaaaaa", "aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        with mock.patch.object(safefile.secrets, "token_hex", lambda n: next(names)):
            fd, first = safefile.new_temp(self.folder, "x.")
            os.close(fd)
            fd, second = safefile.new_temp(self.folder, "x.")
            os.close(fd)
        self.assertTrue(first.endswith("aaaaaaaaaaaa.tmp"))
        self.assertTrue(second.endswith("bbbbbbbbbbbb.tmp"))

    def test_gives_up_after_a_few_taken_names(self):
        with mock.patch.object(safefile.secrets, "token_hex", lambda n: "same"):
            fd, _ = safefile.new_temp(self.folder, "x.")
            os.close(fd)
            with self.assertRaises(FileExistsError):
                safefile.new_temp(self.folder, "x.")

    def test_a_refused_folder_fails_at_once(self):
        """쓰기 거부는 다시 하지 않고 곧바로 PermissionError — 그 자리에서 멈추지 않는다."""
        calls = []

        def refuse(path, flags, mode=0o777):
            calls.append(path)
            raise PermissionError(13, "Access is denied", path)

        with mock.patch.object(safefile.os, "open", refuse):
            with self.assertRaises(PermissionError):
                safefile.new_temp(self.folder, "config.")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
