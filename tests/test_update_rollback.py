# -*- coding: utf-8 -*-
"""업데이트 뒤 새 판이 켜졌는지 보고 안 되면 되돌리기 · 되돌린 판 건너뛰기 · 나눠 내보내기 (2026-12-02).
교체 스크립트는 글자로만 본다 — 정말 되돌리는지는 윈도우에서 망가진 exe 로 해 봐야 안다."""
import hashlib
import json
import os
import re
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from app import APP_ID, updater

from tests.test_updater import Cfg, FakeResp, opener_for, release


def released(tag, data, published_at=None):
    rel = release(tag, data, name="KogongjangPrinter-9.0.0.exe")
    if published_at is not None:
        rel["published_at"] = published_at
    return rel


def iso(seconds_ago, now):
    return datetime.fromtimestamp(now - seconds_ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def device_in(bucket_test):
    """칸이 조건에 맞는 기기 ID 하나."""
    for i in range(10000):
        did = f"dev{i:06d}"
        if bucket_test(updater.rollout_bucket(did)):
            return did
    raise AssertionError("기기 ID 를 찾지 못했습니다")


class StateFolderTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def test_state_folder_is_the_settings_folder(self):
        self.assertEqual(updater.state_dir(), os.path.join(os.environ["LOCALAPPDATA"], "KogongjangPrinter"))

    def test_marker_name_is_the_same_from_tag_and_version(self):
        self.assertEqual(updater.ok_marker("v1.0.7", self.folder), updater.ok_marker("1.0.7", self.folder))
        self.assertTrue(updater.ok_marker("v1.0.7", self.folder).endswith("update-ok-1.0.7"))

    def test_mark_update_ok_writes_the_marker(self):
        path = updater.mark_update_ok("1.0.7", self.folder)
        self.assertEqual(path, os.path.join(self.folder, "update-ok-1.0.7"))
        self.assertTrue(os.path.isfile(path))


class BadListTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def write_bad(self, text):
        # 교체 스크립트의 `>>"%BADLIST%" echo %TAG%` 와 같은 모양 (CRLF, 끝 공백)
        with open(updater.bad_list_path(self.folder), "ab") as f:
            f.write(text.encode("utf-8"))

    def test_lines_written_by_the_script_are_read(self):
        self.assertEqual(updater.bad_versions(self.folder), set())   # 목록이 없으면 빈 것
        self.write_bad("v1.0.7 \r\nv1.0.9\r\n\r\n")
        self.assertEqual(updater.bad_versions(self.folder), {"1.0.7", "1.0.9"})
        self.assertTrue(updater.is_bad("v1.0.7", self.folder))
        self.assertTrue(updater.is_bad("1.0.9", self.folder))
        self.assertFalse(updater.is_bad("v1.0.8", self.folder))
        self.assertFalse(updater.is_bad("", self.folder))

    def test_a_bad_release_is_held(self):
        self.write_bad("v9.0.0\r\n")
        with mock.patch.object(updater, "state_dir", return_value=self.folder):
            held = updater.hold_reason({"tag": "v9.0.0", "published_at": ""}, Cfg())
            self.assertIn("되돌린 판", held)
            self.assertIsNone(updater.hold_reason({"tag": "v9.0.1", "published_at": ""}, Cfg()))


class SkipBadReleaseTest(unittest.TestCase):
    """되돌린 판은 1시간마다의 확인 · 켤 때 확인 · 받아 둔 판 어디서도 다시 받거나 바꾸지 않는다."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.state = tempfile.mkdtemp()
        self.exe = os.path.join(self.folder, "KogongjangPrinter.exe")
        with open(self.exe, "wb") as f:
            f.write(b"old")
        with open(os.path.join(self.state, updater.BAD_LIST_NAME), "w", encoding="utf-8") as f:
            f.write("v9.0.0\n")
        patcher = mock.patch.object(updater, "state_dir", return_value=self.state)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_hourly_check_does_not_download_a_bad_release(self):
        data = b"broken exe"
        opener = opener_for(released("v9.0.0", data), data)
        u = updater.Updater(Cfg({updater.KEY_REPO: "a/b"}), lambda: True, mock.Mock(), opener=opener,
                            exe=self.exe, enabled=True)
        with self.assertLogs("app.updater", "WARNING") as logs:
            self.assertIsNone(u.check_once())
        self.assertIn("되돌린 판", logs.output[0])
        self.assertIsNone(u.ready)
        self.assertFalse(any("example/dl" in c for c in opener.calls))   # 받지도 않는다
        self.assertIn("되돌린 판", u.snapshot()["status"])

    def test_boot_check_does_not_swap_to_a_bad_release(self):
        data = b"broken exe"
        opener = opener_for(released("v9.0.0", data), data)
        with mock.patch.object(updater.subprocess, "Popen") as popen, self.assertLogs("app.updater", "WARNING"):
            got = updater.apply_on_boot(Cfg(), exe=self.exe, argv=["x.exe"], enabled=True, opener=opener,
                                        sleep=lambda s: None)
        self.assertIsNone(got)
        popen.assert_not_called()

    def test_a_bad_release_left_downloaded_is_thrown_away(self):
        data = b"broken exe"
        with open(self.exe + ".download", "wb") as f:
            f.write(data)
        updater.write_pending(self.exe, {"tag": "v9.0.0", "sha256": hashlib.sha256(data).hexdigest(),
                                         "size": len(data), "name": "KogongjangPrinter.exe"})
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(updater.verified_pending(self.exe))
        self.assertFalse(os.path.exists(self.exe + ".download"))

    def test_a_higher_release_after_a_bad_one_is_taken(self):
        data = b"fixed exe"
        opener = opener_for(released("v9.0.1", data), data)
        u = updater.Updater(Cfg({updater.KEY_REPO: "a/b"}), lambda: True, mock.Mock(), opener=opener,
                            exe=self.exe, enabled=True)
        with self.assertLogs("app.updater", "WARNING"):
            self.assertEqual(u.check_once()["tag"], "v9.0.1")


class StagedRolloutTest(unittest.TestCase):
    NOW = 1_800_000_000.0

    def test_bucket_is_stable_and_in_range(self):
        self.assertEqual(updater.rollout_bucket("a1b2c3d4e5f6"), updater.rollout_bucket("a1b2c3d4e5f6"))
        buckets = [updater.rollout_bucket(f"dev{i}") for i in range(2000)]
        self.assertTrue(all(0 <= b < 100 for b in buckets))
        early = sum(1 for b in buckets if b < updater.STAGED_PERCENT) / len(buckets)
        self.assertTrue(0.05 < early < 0.15, early)   # 대략 10%

    def test_a_fresh_release_goes_only_to_the_first_ten_percent(self):
        first, later = device_in(lambda b: b < 10), device_in(lambda b: b >= 10)
        fresh = iso(3600, self.NOW)                                  # 나온 지 1시간
        self.assertTrue(updater.rollout_allows(fresh, first, self.NOW))
        self.assertFalse(updater.rollout_allows(fresh, later, self.NOW))

    def test_after_a_day_everyone_takes_it(self):
        later = device_in(lambda b: b >= 10)
        self.assertTrue(updater.rollout_allows(iso(24 * 3600, self.NOW), later, self.NOW))
        self.assertFalse(updater.rollout_allows(iso(24 * 3600 - 60, self.NOW), later, self.NOW))

    def test_unknown_publish_time_does_not_hold(self):
        later = device_in(lambda b: b >= 10)
        for text in ("", None, "어제", "2026-13-45T00:00:00Z"):
            self.assertTrue(updater.rollout_allows(text, later, self.NOW), text)

    def test_a_clock_behind_the_release_counts_as_fresh(self):
        later = device_in(lambda b: b >= 10)
        self.assertFalse(updater.rollout_allows(iso(-3600, self.NOW), later, self.NOW))

    def test_hourly_check_waits_then_downloads_a_day_later(self):
        folder = tempfile.mkdtemp()
        exe = os.path.join(folder, "KogongjangPrinter.exe")
        with open(exe, "wb") as f:
            f.write(b"old")
        data = b"new exe"
        later = device_in(lambda b: b >= 10)
        now = [self.NOW]
        opener = opener_for(released("v9.0.0", data, iso(3600, self.NOW)), data)
        u = updater.Updater(Cfg({updater.KEY_REPO: "a/b", "device_id": later}), lambda: True, mock.Mock(),
                            opener=opener, exe=exe, enabled=True, wall=lambda: now[0])
        with self.assertLogs("app.updater", "WARNING") as logs:
            self.assertIsNone(u.check_once())
        self.assertIn("하루", logs.output[0])
        self.assertFalse(os.path.exists(exe + ".download"))
        now[0] += 24 * 3600
        with self.assertLogs("app.updater", "WARNING"):
            self.assertEqual(u.check_once()["tag"], "v9.0.0")

    def test_boot_check_also_waits(self):
        folder = tempfile.mkdtemp()
        exe = os.path.join(folder, "KogongjangPrinter.exe")
        data = b"new exe"
        later = device_in(lambda b: b >= 10)
        opener = opener_for(released("v9.0.0", data, iso(60, time.time())), data)
        with mock.patch.object(updater.subprocess, "Popen") as popen, self.assertLogs("app.updater", "WARNING"):
            got = updater.apply_on_boot(Cfg({"device_id": later}), exe=exe, argv=["x.exe"], enabled=True,
                                        opener=opener, sleep=lambda s: None)
        self.assertIsNone(got)
        popen.assert_not_called()


class ConfirmRunningTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def opener(self, answers):
        calls = []

        def opener(url, timeout=None):
            calls.append(url)
            answer = answers.pop(0) if answers else OSError("거절")
            if isinstance(answer, Exception):
                raise answer
            return FakeResp(json.dumps(answer).encode())
        opener.calls = calls
        return opener

    def test_marks_once_its_own_server_answers(self):
        opener = self.opener([OSError("아직"), {"status": "ok", "app": APP_ID, "version": "1.0.7"}])
        path = updater.confirm_running(8123, version="1.0.7", opener=opener, sleep=lambda s: None, folder=self.folder)
        self.assertEqual(path, os.path.join(self.folder, "update-ok-1.0.7"))
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(opener.calls, ["http://127.0.0.1:8123/health"] * 2)

    def test_another_app_or_version_is_not_enough(self):
        opener = self.opener([{"app": "something-else", "version": "1.0.7"}, {"app": APP_ID, "version": "1.0.6"}])
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(updater.confirm_running(8123, version="1.0.7", opener=opener, tries=2,
                                                      sleep=lambda s: None, folder=self.folder))
        self.assertFalse(os.path.exists(os.path.join(self.folder, "update-ok-1.0.7")))

    def test_no_port_means_nothing(self):
        self.assertIsNone(updater.confirm_after_update(None))


class RollbackScriptTest(unittest.TestCase):
    EXE = r"C:\Users\홍 길동\바탕 화면\KogongjangPrinter-1.0.6.exe"
    STATE = r"C:\Users\홍 길동\AppData\Local\KogongjangPrinter"

    def setUp(self):
        self.s = updater.swap_script(self.EXE, self.EXE + ".download", [11120], r"C:\Temp\up.log",
                                     tag="v1.0.7", state=self.STATE)

    def test_paths_are_quoted_in_set(self):
        self.assertIn(f'set "EXE={self.EXE}"', self.s)
        self.assertIn(f'set "OK={os.path.join(self.STATE, "update-ok-1.0.7")}"', self.s)
        self.assertIn(f'set "BADLIST={os.path.join(self.STATE, updater.BAD_LIST_NAME)}"', self.s)
        self.assertIn('set "IMAGE=KogongjangPrinter-1.0.6.exe"', self.s)
        self.assertIn('set "TAG=v1.0.7"', self.s)

    def test_stale_marker_is_removed_before_the_new_version_starts(self):
        delete = self.s.index('if exist "%OK%" del /f /q "%OK%"')
        start = self.s.index(f'start "" "%EXE%" {updater.AFTER_UPDATE_ARG}')
        self.assertLess(self.s.index('move /y "%NEW%" "%EXE%"'), delete)
        self.assertLess(delete, start)

    def test_waits_for_the_marker_with_a_bound(self):
        self.assertIn(":health", self.s)
        self.assertIn('if exist "%OK%" goto healthy', self.s)
        self.assertIn(f"if %H% LSS {updater.HEALTH_WAIT // updater.HEALTH_STEP} goto healthwait", self.s)
        self.assertIn(f"if %H% GEQ {updater.HEALTH_WAIT_MAX // updater.HEALTH_STEP} goto rollback", self.s)
        self.assertIn("ping -n 3 127.0.0.1 >nul", self.s)
        self.assertNotIn("timeout /t", self.s)

    def test_keeps_waiting_while_the_new_program_is_alive(self):
        """2026-12-02 — 기본 시간이 지나도 새 판이 떠 있으면(느린 PC) 죽이지 않고 더 기다린다. 끝나 버렸으면 되돌린다."""
        self.assertGreater(updater.HEALTH_WAIT_MAX, updater.HEALTH_WAIT)
        after = self.s[self.s.index(f"if %H% LSS {updater.HEALTH_WAIT // updater.HEALTH_STEP} goto healthwait"):self.s.index(":healthwait")]
        self.assertIn('tasklist /FI "IMAGENAME eq %IMAGE%" /NH /FO CSV > "%PIDS%"', after)
        self.assertIn('findstr /I /C:"\\"%IMAGE%\\"" "%PIDS%" >nul 2>&1 && goto healthwait', after)
        self.assertIn(f'findstr /I /C:"\\"{updater.CHILD_IMAGE}\\"" "%PIDS%" >nul 2>&1 && goto healthwait', after)
        self.assertNotIn("| find", after)
        # 살아 있는지 보기 전에 상한부터 — 끝없이 기다리지 않는다
        self.assertLess(after.index("goto rollback"), after.index("tasklist"))
        self.assertTrue(after.rstrip().endswith("goto rollback"))
        # 되돌린 판 목록에 적는 것은 실제로 되돌린 뒤뿐이다
        self.assertNotIn("BADLIST", after)

    def test_success_removes_the_backup(self):
        healthy = self.s[self.s.index(":healthy"):self.s.index(":rollback")]
        self.assertIn('del /f /q "%BAK%"', healthy)
        self.assertIn("goto end", healthy)

    def test_timeout_kills_restores_lists_and_starts_the_old_version(self):
        rollback = self.s[self.s.index(":rollback"):self.s.index(":retry")]
        self.assertIn('taskkill /F /IM "%IMAGE%"', rollback)
        self.assertIn(f'taskkill /F /IM "{updater.CHILD_IMAGE}"', rollback)
        self.assertIn('move /y "%BAK%" "%EXE%" >nul 2>&1 && goto unswapped', rollback)
        unswapped = rollback[rollback.index(":unswapped"):]
        self.assertIn('>>"%BADLIST%" echo %TAG%', unswapped)
        self.assertIn('start "" "%EXE%"', unswapped)
        self.assertNotIn(updater.AFTER_UPDATE_ARG, unswapped)    # 옛 판은 평소처럼 켠다
        self.assertIn(f"if %R% GEQ {updater.UNSWAP_TRIES} goto unswapfail", rollback)   # 되돌리기에도 상한

    def test_the_old_failure_handling_is_kept(self):
        self.assertIn('move /y "%EXE%" "%BAK%" >nul 2>&1 || goto retry', self.s)
        self.assertIn('move /y "%NEW%" "%EXE%" >nul 2>&1 || goto restore', self.s)
        restore = self.s[self.s.index(":restore"):]
        self.assertIn('move /y "%BAK%" "%EXE%"', restore)
        self.assertIn(":fail", restore)

    def test_labels_are_unique_and_every_goto_has_a_label(self):
        lines = self.s.split("\r\n")
        labels = [l[1:] for l in lines if l.startswith(":")]
        self.assertEqual(len(labels), len(set(labels)))
        for target in re.findall(r"goto (\w+)", self.s):
            self.assertIn(target, labels)

    def test_crlf_only(self):
        self.assertNotIn("\n", self.s.replace("\r\n", ""))

    def test_odd_characters_in_the_tag_are_dropped(self):
        s = updater.swap_script(self.EXE, "n", [1], "l", tag='v1.0.7" & del *', state=self.STATE)
        self.assertIn('set "TAG=v1.0.7del"', s)

    def test_without_a_tag_the_script_is_as_before(self):
        s = updater.swap_script(self.EXE, "n", [1], "l")
        self.assertNotIn(":health", s)
        self.assertNotIn("BADLIST", s)
        self.assertIn(f'start "" "%EXE%" {updater.AFTER_UPDATE_ARG}', s)

    def test_launch_swap_passes_the_tag(self):
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            script = updater.launch_swap(os.path.join(tempfile.gettempdir(), "x.exe"), "y", "v9.0.0")
        popen.assert_called_once()
        with open(script, encoding="utf-8") as f:
            body = f.read()
        os.remove(script)
        self.assertIn('set "TAG=v9.0.0"', body)
        self.assertIn(os.path.join(updater.state_dir(), "update-ok-9.0.0"), body)


if __name__ == "__main__":
    unittest.main()
