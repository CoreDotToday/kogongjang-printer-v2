# -*- coding: utf-8 -*-
import io
import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

from app import diag


class LogDirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.exe_dir = os.path.join(self.tmp, "exe")
        self.fallback = os.path.join(self.tmp, "fallback")
        os.makedirs(self.exe_dir)
        diag.reset_log_dir_cache()
        self.p_base = mock.patch.object(diag, "base_dir", lambda: self.exe_dir)
        self.p_fb = mock.patch.object(diag, "fallback_dir", lambda: self.fallback)
        self.p_base.start(); self.p_fb.start()

    def tearDown(self):
        self.p_base.stop(); self.p_fb.stop()
        diag.reset_log_dir_cache()
        os.chmod(self.exe_dir, stat.S_IRWXU)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_prefers_exe_dir_when_writable(self):
        self.assertEqual(diag.log_dir(), self.exe_dir)
        self.assertFalse(os.path.exists(self.fallback))

    def test_falls_back_when_exe_dir_not_writable(self):
        with mock.patch.object(diag, "is_writable_dir", side_effect=lambda p: p != self.exe_dir):
            self.assertEqual(diag.log_dir(), self.fallback)

    def test_result_is_cached(self):
        first = diag.log_dir()
        with mock.patch.object(diag, "is_writable_dir", return_value=False):
            self.assertEqual(diag.log_dir(), first)

    def test_probe_file_removed(self):
        self.assertTrue(diag.is_writable_dir(self.exe_dir))
        self.assertEqual(os.listdir(self.exe_dir), [])


class StartupLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        diag.reset_log_dir_cache()
        self.p = mock.patch.object(diag, "log_dir", lambda: self.tmp)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        diag.reset_log_dir_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _read(self, name="startup.log"):
        with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
            return f.read()

    def test_mark_appends_stage_lines(self):
        diag.mark("start")
        diag.mark("config ok", "port=8000")
        text = self._read()
        self.assertEqual(text.count("\n"), 2)
        self.assertIn("start", text)
        self.assertIn("config ok — port=8000", text)
        self.assertIn(f"[pid {os.getpid()}]", text)

    def test_mark_rotates_when_large(self):
        path = os.path.join(self.tmp, "startup.log")
        with open(path, "w", encoding="utf-8") as f:
            f.write("x" * (diag.STARTUP_LOG_MAX_BYTES + 1))
        diag.mark("after rotate")
        self.assertTrue(os.path.exists(path + ".1"))
        self.assertIn("after rotate", self._read())
        self.assertNotIn("xxx", self._read())

    def test_mark_never_raises(self):
        with mock.patch.object(diag, "startup_log_path", side_effect=OSError("disk gone")):
            diag.mark("boom")   # 예외 없음

    def test_environment_summary_has_key_fields(self):
        joined = "\n".join(diag.environment_summary())
        for key in ("exe=", "cwd=", "python=", "temp=", "log_dir="):
            self.assertIn(key, joined)


class RotateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "error.log")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rotates_non_empty(self):
        with open(self.path, "w") as f:
            f.write("old")
        self.assertTrue(diag.rotate(self.path))
        self.assertFalse(os.path.exists(self.path))
        with open(self.path + ".1") as f:
            self.assertEqual(f.read(), "old")

    def test_keeps_empty_and_missing(self):
        self.assertFalse(diag.rotate(self.path))
        open(self.path, "w").close()
        self.assertFalse(diag.rotate(self.path))
        self.assertTrue(os.path.exists(self.path))

    def test_threshold(self):
        with open(self.path, "w") as f:
            f.write("small")
        self.assertFalse(diag.rotate(self.path, keep_if_smaller_than=100))
        self.assertTrue(diag.rotate(self.path, keep_if_smaller_than=2))


class TeeTest(unittest.TestCase):
    def test_writes_to_all_and_survives_broken_stream(self):
        a, b = io.StringIO(), io.StringIO()
        broken = mock.MagicMock()
        broken.write.side_effect = OSError("closed")
        tee = diag.Tee(a, broken, b, None)
        tee.write("hello\n")
        tee.flush()
        self.assertEqual(a.getvalue(), "hello\n")
        self.assertEqual(b.getvalue(), "hello\n")


class RedirectOutputTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = mock.patch.object(diag, "log_dir", lambda: self.tmp)
        self.p.start()
        self.saved = (sys.stdout, sys.stderr)

    def tearDown(self):
        sys.stdout, sys.stderr = self.saved
        self.p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_console_sends_stderr_to_file_only(self):
        with mock.patch.object(diag, "has_console", return_value=False):
            self.assertTrue(diag.redirect_output())
            sys.stderr.write("oops\n")
            sys.stderr.flush()
        with open(os.path.join(self.tmp, "error.log"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "oops\n")
        self.assertNotIsInstance(sys.stderr, diag.Tee)

    def test_console_tees_stderr(self):
        console = io.StringIO()
        with mock.patch.object(diag, "has_console", return_value=True), \
             mock.patch.object(sys, "__stderr__", console):
            self.assertTrue(diag.redirect_output())
            sys.stderr.write("both\n")
            sys.stderr.flush()
        self.assertIsInstance(sys.stderr, diag.Tee)
        self.assertEqual(console.getvalue(), "both\n")
        with open(os.path.join(self.tmp, "error.log"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "both\n")

    def test_previous_error_log_preserved(self):
        with open(os.path.join(self.tmp, "error.log"), "w") as f:
            f.write("previous crash\n")
        with mock.patch.object(diag, "has_console", return_value=False):
            diag.redirect_output()
        with open(os.path.join(self.tmp, "error.log.1"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "previous crash\n")


class SplashTest(unittest.TestCase):
    def test_no_parent_env_is_noop(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NUITKA_ONEFILE_PARENT", None)
            self.assertFalse(diag.dismiss_onefile_splash())

    def test_removes_feedback_file(self):
        tmp = tempfile.mkdtemp()
        try:
            feedback = os.path.join(tmp, "onefile_4242_splash_feedback.tmp")
            open(feedback, "w").close()
            with mock.patch.dict(os.environ, {"NUITKA_ONEFILE_PARENT": "4242"}), \
                 mock.patch.object(diag.tempfile, "gettempdir", return_value=tmp):
                self.assertTrue(diag.dismiss_onefile_splash())
            self.assertFalse(os.path.exists(feedback))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
