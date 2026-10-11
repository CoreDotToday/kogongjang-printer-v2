# -*- coding: utf-8 -*-
"""kiosk 모듈 — subprocess를 mock해 핸들 관리 로직만 검증 (Chrome 불필요)."""
import unittest
from unittest import mock

from app import kiosk


def fake_proc(alive=True):
    proc = mock.MagicMock()
    proc.poll.return_value = None if alive else 0
    return proc


class KioskHandleTest(unittest.TestCase):
    def setUp(self):
        kiosk._kiosk_process = None
        self.p_chrome = mock.patch.object(kiosk, "find_chrome", return_value="chrome.exe")
        self.p_kill = mock.patch.object(kiosk, "_kill_by_profile_dir", return_value=0)
        self.p_chrome.start(); self.p_kill.start()

    def tearDown(self):
        self.p_chrome.stop(); self.p_kill.stop()
        kiosk._kiosk_process = None

    def test_open_twice_terminates_first_instance(self):
        first, second = fake_proc(), fake_proc()
        with mock.patch.object(kiosk.subprocess, "Popen", side_effect=[first, second]):
            self.assertEqual(kiosk.open_kiosk("http://a"), (True, None))
            self.assertEqual(kiosk.open_kiosk("http://b"), (True, None))
        first.terminate.assert_called_once()
        self.assertIs(kiosk._kiosk_process, second)

    def test_open_passes_url_and_zoom(self):
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x", zoom=150)
        args = popen.call_args[0][0]
        self.assertEqual(args[-1], "http://x")
        self.assertIn("--force-device-scale-factor=1.5", args)
        self.assertIn("--kiosk", args)

    def test_close_terminates_live_handle(self):
        proc = fake_proc()
        kiosk._kiosk_process = proc
        self.assertEqual(kiosk.close_kiosk(), ("closed", None))
        proc.terminate.assert_called_once()
        self.assertIsNone(kiosk._kiosk_process)

    def test_close_dead_handle_still_sweeps_by_profile_dir(self):
        """hand-off로 핸들이 죽었어도 프로필 디렉토리 기준 정리를 수행한다."""
        kiosk._kiosk_process = fake_proc(alive=False)
        with mock.patch.object(kiosk, "_kill_by_profile_dir", return_value=1) as sweep:
            self.assertEqual(kiosk.close_kiosk(), ("closed", None))
        sweep.assert_called_once()

    def test_close_nothing_running(self):
        self.assertEqual(kiosk.close_kiosk(), ("no_process", None))

    def test_open_without_chrome(self):
        with mock.patch.object(kiosk, "find_chrome", return_value=None):
            ok, message = kiosk.open_kiosk("http://x")
        self.assertFalse(ok)
        self.assertIn("Chrome", message)


if __name__ == "__main__":
    unittest.main()
