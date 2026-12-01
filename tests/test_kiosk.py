# -*- coding: utf-8 -*-
"""kiosk 모듈 — subprocess를 mock해 핸들 관리 로직만 검증 (Chrome 불필요)."""
import os
import tempfile
import unittest
from types import SimpleNamespace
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

    def test_open_inserts_extra_args_before_url(self):
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x", extra_args=["--disable-pinch", "--kiosk-printing  --incognito"])
        args = popen.call_args[0][0]
        self.assertEqual(args[-4:], ["--disable-pinch", "--kiosk-printing", "--incognito", "http://x"])
        self.assertIn("--kiosk", args)

    def test_open_turns_off_the_local_network_prompt(self):
        """이 프로그램이 여는 키오스크 크롬은 '로컬 네트워크' 허용을 묻지 않는다 (현장 2026-10-26 — 묻는 창이 안 떠 인쇄가 끊겼다)."""
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x")
        args = popen.call_args[0][0]
        self.assertIn("--disable-features=LocalNetworkAccessChecks,TranslateUI", args)
        self.assertEqual(args[-1], "http://x")

    def test_kiosk_defaults_are_always_there_and_the_users_value_wins(self):
        """예전엔 설치본 실행 파일(start-kiosk.cmd)에 적던 옵션 — 이 프로그램이 크롬을 열 때 늘 붙인다 (2026-11-27)."""
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x")
        args = popen.call_args[0][0]
        for default in kiosk.KIOSK_DEFAULT_ARGS:
            self.assertIn(default, args)
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x", extra_args="--autoplay-policy=user-gesture-required")
        args = popen.call_args[0][0]
        autoplay = [a for a in args if a.startswith("--autoplay-policy")]
        self.assertEqual(autoplay, ["--autoplay-policy=user-gesture-required"])   # 같은 옵션은 사용자 것 하나만

    def test_users_own_disable_features_are_merged_into_one(self):
        """크롬은 같은 옵션이 여럿이면 마지막 것만 쓴다 — 사용자의 --disable-features 와 우리 것을 하나로."""
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen:
            kiosk.open_kiosk("http://x", extra_args="--disable-features=Translate,LocalNetworkAccessChecks --disable-pinch")
        args = popen.call_args[0][0]
        switches = [a for a in args if a.startswith("--disable-features")]
        self.assertEqual(switches, ["--disable-features=Translate,LocalNetworkAccessChecks,TranslateUI"])
        self.assertEqual(args[-2:], ["--disable-pinch", "http://x"])

    def test_open_drops_unusable_extra_args(self):
        """주소로 열릴 값·앱이 관리하는 옵션은 빼고 실행한다 (config.json을 손으로 고친 경우 대비)."""
        with mock.patch.object(kiosk.subprocess, "Popen", return_value=fake_proc()) as popen, \
             self.assertLogs(kiosk.logger, level="WARNING"):
            kiosk.open_kiosk("http://x", extra_args="--user-data-dir=C:\\other evil.com --disable-pinch")
        args = popen.call_args[0][0]
        self.assertEqual(args[-2:], ["--disable-pinch", "http://x"])
        self.assertEqual(sum(a.startswith("--user-data-dir=") for a in args), 1)
        self.assertNotIn("evil.com", args)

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


class ExtraArgsTest(unittest.TestCase):
    """키오스크 시작 옵션(사용자 입력) 분리·검증."""

    def test_green_screen_option_is_always_in_the_saved_list(self):
        # 처음 설치(저장한 것 없음)에도 목록 맨 앞에 있고, 사용자가 저장한 것과 겹치지 않는다
        self.assertEqual(kiosk.saved_args_menu([]), ["--disable-direct-composition"])
        self.assertEqual(kiosk.saved_args_menu(None), ["--disable-direct-composition"])
        self.assertEqual(
            kiosk.saved_args_menu(["--disable-pinch", "--disable-direct-composition"]),
            ["--disable-direct-composition", "--disable-pinch"])
        self.assertTrue(kiosk.is_builtin_saved_arg("--disable-direct-composition"))
        self.assertFalse(kiosk.is_builtin_saved_arg("--disable-pinch"))
        # 크롬에 그대로 넘어가는 옵션이어야 한다 (거절 목록에 걸리지 않음)
        self.assertEqual(kiosk.rejected_extra_args(kiosk.parse_extra_args("--disable-direct-composition")), [])

    def test_split_on_whitespace(self):
        self.assertEqual(
            kiosk.parse_extra_args("  --disable-pinch\t--kiosk-printing  "),
            ["--disable-pinch", "--kiosk-printing"])

    def test_quotes_keep_spaces_and_are_removed(self):
        self.assertEqual(
            kiosk.parse_extra_args('--user-agent="My Kiosk 1.0" --disable-pinch'),
            ["--user-agent=My Kiosk 1.0", "--disable-pinch"])

    def test_backslashes_are_kept(self):
        self.assertEqual(
            kiosk.parse_extra_args(r"--disk-cache-dir=C:\Temp\cache"),
            [r"--disk-cache-dir=C:\Temp\cache"])

    def test_empty_or_non_string(self):
        for value in ("", "   ", None, 5, [], [None, 5, ""]):
            self.assertEqual(kiosk.parse_extra_args(value), [], repr(value))

    def test_list_of_rows_is_flattened(self):
        """GUI 입력 칸마다 하나씩 — 한 칸에 여러 옵션을 적어도 된다."""
        self.assertEqual(
            kiosk.parse_extra_args(["--disable-pinch", "--kiosk-printing --incognito", ""]),
            ["--disable-pinch", "--kiosk-printing", "--incognito"])

    def test_rejects_non_switches(self):
        self.assertEqual(
            kiosk.rejected_extra_args(["--disable-pinch", "evil.com", "--", "-kiosk"]),
            ["evil.com", "--"])

    def test_rejects_reserved_switches(self):
        self.assertEqual(
            kiosk.rejected_extra_args(
                ["--User-Data-Dir=C:\\x", "--force-device-scale-factor=2", "--user-data-dir", "--ok"]),
            ["--User-Data-Dir=C:\\x", "--force-device-scale-factor=2", "--user-data-dir"])


class LegacyProfileTest(unittest.TestCase):
    """1.0.2 — 키오스크 크롬 프로필 이름이 CoreDotKiosk → KogongjangKiosk. 옛 프로필 창은 업데이트 직후에만 닫는다
    (원래 코어닷프린터도 CoreDotKiosk 를 쓴다 — 늘 닫으면 그 프로그램의 키오스크 창을 닫는다)."""

    COMMANDS = {11: r'chrome.exe --user-data-dir="C:\x\KogongjangKiosk\ChromeData" https://kiosk',
                12: r'chrome.exe --user-data-dir="C:\x\CoreDotKiosk\ChromeData" https://kiosk',
                13: "chrome.exe --profile-directory=Default"}

    def pids(self, marker=None):
        marker = (marker or kiosk.PROFILE_DIR_NAME).lower()
        return [pid for pid, cmd in self.COMMANDS.items() if marker in cmd.lower()]

    def run_on_windows(self, fn):
        with mock.patch.object(kiosk, "_kiosk_chrome_pids", self.pids), \
                mock.patch.object(kiosk, "profile_in_use", return_value=None), \
                mock.patch.object(kiosk.os, "name", "nt"), \
                mock.patch.object(kiosk.os, "kill") as kill:
            got = fn()
        return got, sorted(c.args[0] for c in kill.call_args_list)

    def test_the_names(self):
        self.assertEqual(kiosk.PROFILE_DIR_NAME, "KogongjangKiosk")
        self.assertEqual(kiosk.LEGACY_PROFILE_DIR_NAME, "CoreDotKiosk")
        self.assertIn("KogongjangKiosk", kiosk.profile_dir())

    def test_closing_the_kiosk_leaves_the_old_profiles_window(self):
        self.assertEqual(self.run_on_windows(kiosk._kill_by_profile_dir), (1, [11]))

    def test_after_an_update_only_the_old_profiles_window_is_closed(self):
        self.assertEqual(self.run_on_windows(kiosk.close_legacy_kiosk), (1, [12]))

    def test_running_looks_at_the_new_profile_unless_told(self):
        with mock.patch.object(kiosk, "_kiosk_chrome_pids", self.pids), mock.patch.object(kiosk.os, "name", "nt"), \
                mock.patch.object(kiosk, "profile_in_use", return_value=None):
            self.COMMANDS = {12: self.COMMANDS[12]}
            self.assertFalse(kiosk.kiosk_running())
            self.assertTrue(kiosk.kiosk_running(kiosk.LEGACY_PROFILE_DIR_NAME))

    def test_running_is_unknown_when_wmi_fails(self):
        """WMI 를 못 읽으면 None — 화면 지켜보기가 '키오스크 화면이 닫혔습니다' 로 잘못 적지 않게 (거짓처럼 쓰여 다른 곳은 그대로)."""
        with mock.patch.object(kiosk, "_kiosk_chrome_pids", side_effect=OSError("RPC 서버를 사용할 수 없습니다")), \
                mock.patch.object(kiosk.os, "name", "nt"):
            self.assertIsNone(kiosk.kiosk_running())
        with mock.patch.object(kiosk.os, "name", "posix"):
            self.assertIs(kiosk.kiosk_running(), False)


@unittest.skipUnless(os.name == "nt", "Windows 전용 — WMI")
class KillByProfileDirTest(unittest.TestCase):
    """키오스크 크롬 정리 — 윈도우 관리 정보(WMI)를 이 프로그램 안에서 읽고 끈다. PowerShell 은 띄우지 않는다
    (서명 없는 프로그램의 숨긴 PowerShell 은 디펜더가 의심한다 — 2026-10-24)."""

    def test_only_the_kiosk_profiles_chrome_is_stopped(self):
        rows = [SimpleNamespace(ProcessId=11, CommandLine=r'chrome.exe --user-data-dir="C:\x\kogongjangkiosk\ChromeData"'),
                SimpleNamespace(ProcessId=12, CommandLine="chrome.exe --profile-directory=Default"),   # 사람이 쓰는 크롬
                SimpleNamespace(ProcessId=13, CommandLine=None)]
        wmi = mock.MagicMock()
        wmi.ExecQuery.return_value = rows
        with mock.patch("win32com.client.GetObject", return_value=wmi), \
                mock.patch.object(kiosk, "profile_in_use", return_value=None), \
                mock.patch.object(kiosk.os, "kill") as kill:   # lockfile 로 모를 때 — WMI 로 찾는 길 (1.0.4)
            self.assertEqual(kiosk._kill_by_profile_dir(), 1)
        kill.assert_called_once_with(11, kiosk.signal.SIGTERM)

    def test_the_real_scan_runs_without_starting_another_program(self):
        """진짜 WMI 로 찾는다 — 어떤 크롬도 닫지 않도록 없는 식별자로."""
        with mock.patch.object(kiosk.subprocess, "run", side_effect=AssertionError("PowerShell 을 띄우지 않는다")), \
                mock.patch.object(kiosk.subprocess, "Popen", side_effect=AssertionError("PowerShell 을 띄우지 않는다")), \
                mock.patch.object(kiosk, "PROFILE_DIR_NAME", "CoreDotKioskTest-no-such-profile"), \
                mock.patch.object(kiosk, "profile_in_use", return_value=None):   # lockfile 을 건너뛰고 진짜 WMI 로
            with self.assertNoLogs(kiosk.logger, level="WARNING"):
                self.assertEqual(kiosk._kill_by_profile_dir(), 0)



class ProfileLockTest(unittest.TestCase):
    """크롬 프로필 lockfile 로 WMI 를 건너뛴다 (1.0.4)."""

    def setUp(self):
        self.lad = tempfile.mkdtemp()
        self.env = mock.patch.dict(kiosk.os.environ, {"LOCALAPPDATA": self.lad})
        self.env.start()
        self.nt = mock.patch.object(kiosk.os, "name", "nt")
        self.nt.start()
        self.lock = os.path.join(kiosk.profile_dir(), "lockfile")

    def tearDown(self):
        self.nt.stop()
        self.env.stop()

    def make_lock(self):
        os.makedirs(os.path.dirname(self.lock), exist_ok=True)
        with open(self.lock, "wb") as f:
            f.write(b"")

    def test_no_lockfile_means_not_in_use_and_no_wmi(self):
        self.assertIs(kiosk.profile_in_use(), False)
        with mock.patch.object(kiosk, "_kiosk_chrome_pids", side_effect=AssertionError("WMI 를 부르지 않는다")):
            self.assertEqual(kiosk._kill_by_profile_dir(), 0)

    def test_a_left_over_lockfile_is_not_in_use_and_untouched(self):
        self.make_lock()
        self.assertIs(kiosk.profile_in_use(), False)
        self.assertTrue(os.path.exists(self.lock))

    def test_a_held_lockfile_means_running_without_wmi(self):
        self.make_lock()
        real_open = open

        def held(path, *a, **k):
            if path == self.lock:
                raise PermissionError(32, "다른 프로세스가 쓰는 중")
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", held), \
                mock.patch.object(kiosk, "_kiosk_chrome_pids", side_effect=AssertionError("WMI 를 부르지 않는다")):
            self.assertIs(kiosk.profile_in_use(), True)
            self.assertIs(kiosk.kiosk_running(), True)

    def test_not_held_falls_back_to_wmi_for_running(self):
        with mock.patch.object(kiosk, "_kiosk_chrome_pids", return_value=[7]) as pids:
            self.assertIs(kiosk.kiosk_running(), True)
        pids.assert_called_once()

    def test_the_old_profile_has_its_own_lockfile(self):
        self.assertIn(kiosk.LEGACY_PROFILE_DIR_NAME, kiosk.profile_dir(kiosk.LEGACY_PROFILE_DIR_NAME))


if __name__ == "__main__":
    unittest.main()
