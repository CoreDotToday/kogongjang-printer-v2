# -*- coding: utf-8 -*-
import os
import shutil
import sys
import tempfile
import unittest

from unittest import mock

import printer_server


class NormalizeArgv0Test(unittest.TestCase):
    """`python src/printer_server.py`처럼 상대 경로로 실행 후 chdir해도
    경로 계산이 어긋나지 않아야 한다 (src\\src 중복 버그 회귀 방지)."""

    def setUp(self):
        self._old_argv0 = sys.argv[0]
        self._old_cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        self.sub = os.path.join(self.tmp, "sub")
        os.mkdir(self.sub)
        open(os.path.join(self.sub, "prog.py"), "w").close()

    def tearDown(self):
        sys.argv[0] = self._old_argv0
        os.chdir(self._old_cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_argv0_becomes_absolute(self):
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")
        printer_server._normalize_argv0()
        self.assertTrue(os.path.isabs(sys.argv[0]))

    def test_base_dir_stable_across_chdir(self):
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")   # 상대 경로 실행 모사
        printer_server._normalize_argv0()
        base_before = os.path.dirname(os.path.abspath(sys.argv[0]))
        os.chdir(self.sub)                              # 진입점의 os.chdir 모사
        base_after = os.path.dirname(os.path.abspath(sys.argv[0]))
        self.assertEqual(base_before, base_after)
        self.assertEqual(os.path.realpath(base_after), os.path.realpath(self.sub))

    def test_without_normalize_reproduces_double_path_bug(self):
        """정규화 없이는 chdir 후 경로가 중복 해석되는 버그를 문서화하는 재현 테스트."""
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")
        os.chdir(self.sub)
        broken = os.path.dirname(os.path.abspath(sys.argv[0]))
        self.assertEqual(os.path.realpath(broken),
                         os.path.realpath(os.path.join(self.sub, "sub")))


class AlreadyRunningTest(unittest.TestCase):
    def _respond(self, body):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = body.encode("utf-8")
        return resp

    def test_our_server_detected_by_app_id(self):
        with mock.patch("urllib.request.urlopen", return_value=self._respond(
                '{"status":"ok","app":"coredot-printer","version":"2.8.0"}')):
            self.assertTrue(printer_server._already_running(8000))

    def test_other_service_with_status_ok_is_not_ours(self):
        with mock.patch("urllib.request.urlopen", return_value=self._respond('{"status":"ok"}')):
            self.assertFalse(printer_server._already_running(8000))

    def test_connection_error_means_not_running(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("refused")):
            self.assertFalse(printer_server._already_running(8000))


if __name__ == "__main__":
    unittest.main()
