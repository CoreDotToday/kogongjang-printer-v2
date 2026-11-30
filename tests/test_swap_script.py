# -*- coding: utf-8 -*-
"""자동 업데이트 교체 스크립트 — 2026-11-30 현장(0.0.9 → 1.0.0)에서 `tasklist | find` 가 끝나지 않아 멈춘 것을 고친 뒤의 모양."""
import inspect
import unittest

from app import updater


class SwapScriptTest(unittest.TestCase):
    def setUp(self):
        self.s = updater.swap_script(r"C:\Users\pc\Downloads\CoreDotPrinter-0.0.9.exe",
                                     r"C:\Users\pc\Downloads\CoreDotPrinter-0.0.9.exe.download",
                                     [11120, 2200], r"C:\Temp\CoreDotPrinter-update.log")

    def test_no_pipe_and_no_timeout_command(self):
        self.assertNotIn("| find", self.s)          # 파이프 대신 파일로 받아 findstr
        self.assertNotIn("timeout /t", self.s)      # 콘솔 입력이 필요 없는 ping 으로 쉰다
        self.assertIn('tasklist /FI "PID eq 11120" /NH /FO CSV > "%PIDS%"', self.s)
        self.assertIn('findstr /C:"\\"11120\\"" "%PIDS%"', self.s)

    def test_waits_are_bounded_then_force_kill(self):
        for pid in (11120, 2200):
            self.assertIn(f"taskkill /F /PID {pid}", self.s)
        self.assertIn(f"if %W% GEQ {updater.WAIT_LIMIT} (", self.s)
        self.assertEqual(self.s.count("set /a W+=1"), 2)

    def test_swap_restore_and_restart(self):
        self.assertIn('move /y "%EXE%" "%BAK%"', self.s)
        self.assertIn('move /y "%NEW%" "%EXE%"', self.s)
        self.assertIn(f'start "" "%EXE%" {updater.AFTER_UPDATE_ARG}', self.s)
        self.assertIn(":restore", self.s)

    def test_crlf_only(self):
        self.assertNotIn("\n", self.s.replace("\r\n", ""))

    def test_runs_in_hidden_console_not_detached(self):
        line = next(l for l in inspect.getsource(updater.Updater.apply_if_idle).splitlines() if "flags =" in l)
        self.assertNotIn("DETACHED_PROCESS", line)
        self.assertIn("CREATE_NO_WINDOW", line)


if __name__ == "__main__":
    unittest.main()
