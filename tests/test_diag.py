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

    def logs(self):
        return os.path.join(self.fallback, "logs")

    def test_logs_live_with_the_settings_not_next_to_the_exe(self):
        # 2.10.11 을 10-28 다시 낸 판 (사용자 결정 2026-10-28) — exe 가 바탕 화면에 있어도 그 옆에 로그가 쌓이지 않게
        self.assertEqual(diag.log_dir(), self.logs())
        self.assertEqual(os.listdir(self.exe_dir), [])

    def test_next_to_the_exe_when_the_settings_folder_cannot_be_written(self):
        with mock.patch.object(diag, "is_writable_dir", side_effect=lambda p: p != self.logs()):
            self.assertEqual(diag.log_dir(), self.exe_dir)

    def test_result_is_cached(self):
        first = diag.log_dir()
        with mock.patch.object(diag, "is_writable_dir", return_value=False):
            self.assertEqual(diag.log_dir(), first)

    def test_probe_file_removed(self):
        self.assertTrue(diag.is_writable_dir(self.exe_dir))
        self.assertEqual(os.listdir(self.exe_dir), [])

    def put(self, folder, name, text):
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_logs_an_older_version_left_next_to_the_exe_are_moved(self):
        for name in ("startup.log", "error.log", "server.log", "server.log.2"):
            self.put(self.exe_dir, name, "옛 " + name)
        self.put(self.exe_dir, "config.json", "{}")                      # 로그가 아닌 것은 그대로
        self.put(self.logs(), "error.log", "새 error")                  # 이미 있으면 덮지 않는다
        with mock.patch.object(diag, "frozen", return_value=True):
            self.assertEqual(diag.gather_old_logs(), 4)
        self.assertEqual(os.listdir(self.exe_dir), ["config.json"])
        with open(os.path.join(self.logs(), "server.log.2"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "옛 server.log.2")
        with open(os.path.join(self.logs(), "error.log"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "새 error")
        with open(os.path.join(self.logs(), "exe옆-error.log"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "옛 error.log")

    def test_old_logs_are_left_alone_when_running_from_source_or_logging_beside_the_exe(self):
        self.put(self.exe_dir, "error.log", "x")
        self.assertEqual(diag.gather_old_logs(), 0)                     # 소스 실행 — exe 옆은 저장소 · 파이썬 폴더
        diag.reset_log_dir_cache()
        with mock.patch.object(diag, "frozen", return_value=True), \
                mock.patch.object(diag, "is_writable_dir", side_effect=lambda p: p != self.logs()):
            self.assertEqual(diag.gather_old_logs(), 0)                 # 로그가 exe 옆에 남는 PC
        self.assertEqual(os.listdir(self.exe_dir), ["error.log"])

    def test_a_log_still_held_by_an_old_version_is_skipped(self):
        self.put(self.exe_dir, "server.log", "x")
        self.put(self.exe_dir, "startup.log", "y")
        real = os.replace

        def held(src, dst):
            if src.endswith("server.log"):
                raise PermissionError("다른 프로세스가 사용 중")
            return real(src, dst)

        with mock.patch.object(diag, "frozen", return_value=True), mock.patch.object(diag.os, "replace", side_effect=held):
            self.assertEqual(diag.gather_old_logs(), 1)
        self.assertEqual(os.listdir(self.exe_dir), ["server.log"])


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


class LongTclPathTest(unittest.TestCase):
    """짧은 이름(8.3)이 같은 폴더 안에서 겹치는 PC — B 전체 검증의 개발 PC 에서 %LOCALAPPDATA% 의 CoreDotPrinter 와
    CoreDotCentral(중앙이 만드는 폴더)이 둘 다 COREDO~2 였다. Nuitka 가 넣는 TCL_LIBRARY 는 짧은 이름 경로이고, Tcl 은 그것을
    긴 이름으로 풀 때 먼저 찾은 CoreDotCentral 로 풀어 init.tcl 을 못 찾았다 — 빌드한 exe 의 창이 뜨지 않았다."""

    def setUp(self):
        here = os.path.dirname(os.path.abspath(__file__))     # 경로에 ~ 가 없는 곳 (임시 폴더는 짧은 사용자 이름일 수 있다)
        self.root = tempfile.mkdtemp(dir=here)
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "CoreDotCentral"))
        os.makedirs(os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tcl"))
        os.makedirs(os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tk"))
        shorts = {"CoreDotCentral": "COREDO~2", "CoreDotPrinter": "COREDO~2", "2.10.6.0": "2106~1.0"}
        patcher = mock.patch.object(diag, "_short_name", side_effect=lambda path: shorts.get(os.path.basename(path),
                                                                                          os.path.basename(path)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def short(self, *rest):
        return os.path.join(self.root, "COREDO~2", "2106~1.0", *rest)

    def test_a_shared_short_name_resolves_to_the_folder_that_has_the_rest(self):
        self.assertEqual(diag.long_path(self.short("tcl")), os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tcl"))

    def test_the_tcl_and_tk_variables_are_rewritten_before_tk_starts(self):
        with mock.patch.dict(os.environ, {"TCL_LIBRARY": self.short("tcl"), "TK_LIBRARY": self.short("tk")}):
            diag.fix_tcl_paths()
            self.assertEqual(os.environ["TCL_LIBRARY"], os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tcl"))
            self.assertEqual(os.environ["TK_LIBRARY"], os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tk"))

    def test_nothing_changes_without_a_short_name_or_when_it_cannot_be_found(self):
        long = os.path.join(self.root, "CoreDotPrinter", "2.10.6.0", "tcl")
        self.assertEqual(diag.long_path(long), long)
        missing = os.path.join(self.root, "COREDO~2", "9999~1.0", "tcl")
        self.assertEqual(diag.long_path(missing), missing)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TCL_LIBRARY", None)
            os.environ.pop("TK_LIBRARY", None)
            diag.fix_tcl_paths()                                # 변수가 없으면 그대로 (소스로 돌릴 때)
            self.assertNotIn("TCL_LIBRARY", os.environ)

    def test_the_real_short_name_of_a_folder(self):
        mock.patch.stopall()
        self.assertTrue(diag._short_name(self.root))


if __name__ == "__main__":
    unittest.main()
