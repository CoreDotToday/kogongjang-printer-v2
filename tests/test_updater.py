# -*- coding: utf-8 -*-
"""자동 업데이트 (2026-11-27, 1.0.2) — 새 판 확인 · 받기 · 지문 확인 · 켤 때 교체 · 화면 버튼. 네트워크 · 윈도우는 가짜로."""
import hashlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

from app import updater


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def release(tag, data, digest=True, name="CoreDotPrinter-3.0.1.exe"):
    asset = {"name": name, "browser_download_url": "https://example/dl", "size": len(data)}
    if digest:
        asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    return {"tag_name": tag, "body": "바뀐 점", "assets": [{"name": "README.txt"}, asset]}


def opener_for(rel, data):
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        if "api.github.com" in req.full_url:
            return FakeResp(json.dumps(rel).encode())
        return FakeResp(data)
    opener.calls = calls
    return opener


class Cfg(dict):
    def get(self, k, d=None):
        return dict.get(self, k, d)


class VersionTest(unittest.TestCase):
    def test_only_a_higher_version_is_new(self):
        self.assertTrue(updater.is_newer("v3.0.0", "2.10.15"))
        self.assertTrue(updater.is_newer("2.10.16", "2.10.15"))
        self.assertFalse(updater.is_newer("v2.10.15", "2.10.15"))
        self.assertFalse(updater.is_newer("2.9.99", "2.10.15"))
        self.assertFalse(updater.is_newer("latest", "2.10.15"))


class PickAssetTest(unittest.TestCase):
    def test_picks_the_exe_and_refuses_one_without_a_digest(self):
        got = updater.pick_asset(release("v3.0.1", b"exe"))
        self.assertEqual((got["tag"], got["name"], got["size"]), ("v3.0.1", "CoreDotPrinter-3.0.1.exe", 3))
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(updater.pick_asset(release("v3.0.1", b"exe", digest=False)))
        self.assertIsNone(updater.pick_asset(release("v3.0.1", b"exe", name="Other.exe")))

    def test_the_new_name_comes_first_and_the_old_name_is_the_fallback(self):
        """1.0.2 의 릴리스는 같은 exe 를 두 이름으로 붙인다 — 새 판은 KogongjangPrinter 를, 옛 이름만 있는 릴리스면 그것을."""
        both = release("v3.0.1", b"new", name="CoreDotPrinter-3.0.1.exe")
        both["assets"].append({"name": "KogongjangPrinter-3.0.1.exe", "browser_download_url": "https://example/new",
                               "size": 3, "digest": "sha256:" + hashlib.sha256(b"new").hexdigest()})
        self.assertEqual(updater.pick_asset(both)["name"], "KogongjangPrinter-3.0.1.exe")   # 옛 이름이 앞에 있어도
        self.assertEqual(updater.pick_asset(release("v3.0.1", b"x", name="KogongjangPrinter-3.0.1.exe"))["name"],
                         "KogongjangPrinter-3.0.1.exe")
        self.assertEqual(updater.pick_asset(release("v1.0.1", b"x"))["name"], "CoreDotPrinter-3.0.1.exe")

    def test_a_new_name_without_a_digest_is_refused(self):
        rel = release("v3.0.1", b"x", digest=False, name="KogongjangPrinter-3.0.1.exe")
        rel["assets"].append({"name": "CoreDotPrinter-3.0.1.exe", "browser_download_url": "https://example/old",
                              "size": 1, "digest": "sha256:" + hashlib.sha256(b"x").hexdigest()})
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(updater.pick_asset(rel))   # 지문 없는 새 이름을 두고 옛 이름으로 돌아가지 않는다

    def test_the_swap_files_have_the_new_name(self):
        with mock.patch.object(updater.subprocess, "Popen") as popen, \
                mock.patch.object(updater, "swap_script", return_value=""):
            script = updater.launch_swap(os.path.join(tempfile.gettempdir(), "x.exe"), "y")
        self.assertIn("KogongjangPrinter-update-", os.path.basename(script))
        popen.assert_called_once()
        os.remove(script)


class CheckAndApplyTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.exe = os.path.join(self.folder, "CoreDotPrinter.exe")
        with open(self.exe, "wb") as f:
            f.write(b"old")
        self.idle = True
        self.quit = mock.Mock()

    def make(self, rel, data, repo="CoreDotToday/elephant-printer-releases"):
        opener = opener_for(rel, data)
        u = updater.Updater(Cfg({updater.KEY_REPO: repo}), lambda: self.idle, self.quit, opener=opener,
                            exe=self.exe, enabled=True)
        return u, opener

    def test_an_already_downloaded_version_is_hashed_once(self):
        """1.0.4 — 받아 둔 같은 판이면 1시간마다의 확인에서 지문을 한 번만 계산한다 (예전 두 번)."""
        data = b"new exe bytes"
        u, _opener = self.make(release("v9.0.0", data), data)
        u.check_once()
        with mock.patch.object(updater, "sha256_of", wraps=updater.sha256_of) as sha:
            self.assertEqual(u.check_once()["tag"], "v9.0.0")
        self.assertEqual(sha.call_count, 1)

    def test_a_failed_download_keeps_the_version_already_ready(self):
        """1.0.4 — 더 새 판을 받다 실패해도, 이미 받아 확인한 판(과 그 기록)은 그대로 — 켤 때 · 밤에 여전히 바꿀 수 있다."""
        data = b"v9 exe"
        u, _opener = self.make(release("v9.0.0", data), data)
        u.check_once()

        def broken(req, timeout=None):
            if "api.github.com" in req.full_url:
                return FakeResp(json.dumps(release("v9.1.0", b"v9.1 exe")).encode())
            raise OSError("끊김")
        u.opener = broken
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(u.check_once())
        self.assertEqual(u.ready["tag"], "v9.0.0")
        self.assertEqual(updater.verified_pending(self.exe)["tag"], "v9.0.0")
        self.assertIn("v9.0.0", u.snapshot()["status"])

    def test_a_new_version_is_downloaded_checked_and_noted(self):
        data = b"new exe bytes"
        u, opener = self.make(release("v9.0.0", data), data)
        ready = u.check_once()
        self.assertEqual(ready["tag"], "v9.0.0")
        with open(self.exe + ".download", "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertIn("CoreDotToday/elephant-printer-releases", opener.calls[0])
        self.assertIn("다음에 켤 때", u.status)
        meta = updater.read_pending(self.exe)                  # 켤 때 바꾸려고 태그 · 지문을 적어 둔다
        self.assertEqual((meta["tag"], meta["sha256"], meta["boot_tries"]),
                         ("v9.0.0", hashlib.sha256(data).hexdigest(), 0))
        u.check_once()                                        # 이미 받아 둔 같은 파일은 다시 받지 않는다
        self.assertEqual(sum(1 for c in opener.calls if "example/dl" in c), 1)
        self.quit.assert_not_called()                         # 받기만 한다 — 저절로 바꾸지 않는다

    def test_a_corrupt_download_is_thrown_away(self):
        rel = release("v9.0.0", b"the real one")
        u, _ = self.make(rel, b"something else!")              # 크기는 같아도 지문이 다르다
        rel["assets"][1]["size"] = len(b"something else!")
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(u.check_once())
        self.assertFalse(os.path.exists(self.exe + ".download"))
        self.assertIsNone(u.ready)
        self.assertFalse(u.downloading)

    def test_the_same_or_older_version_does_nothing(self):
        u, opener = self.make(release("v" + updater.VERSION, b"x"), b"x")
        self.assertIsNone(u.check_once())
        self.assertEqual(len(opener.calls), 1)                 # 확인만 하고 받지 않는다

    def test_apply_now_refuses_while_printing_and_without_a_ready_version(self):
        data = b"new"
        u, _ = self.make(release("v9.0.0", data), data)
        self.assertEqual(u.apply_now(), "no_update")
        u.check_once()
        self.idle = False
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertEqual(u.apply_now(), "busy")            # 인쇄 중 — 바꾸지 않는다
            u.downloading = True
            self.assertEqual(u.apply_now(), "downloading")
        popen.assert_not_called()
        self.quit.assert_not_called()

    def test_apply_now_checks_the_file_again_then_swaps_and_quits(self):
        data = b"new"
        u, _ = self.make(release("v9.0.0", data), data)
        u.check_once()
        with mock.patch.object(updater.subprocess, "Popen") as popen, \
                mock.patch.dict(os.environ, {"NUITKA_ONEFILE_PARENT": "4242"}):
            self.assertIsNone(u.apply_now())
            u._apply_thread.join(5)
            self.assertEqual(u.apply_now(), "applying")        # 두 번 누르지 않게
        self.quit.assert_called_once()
        script = popen.call_args[0][0][2]
        with open(script, encoding="utf-8") as f:
            body = f.read()
        os.remove(script)
        self.assertIn(f'"PID eq {os.getpid()}"', body)          # 이 프로그램과
        self.assertIn('"PID eq 4242"', body)                   # onefile 바깥 exe 가 끝나길 기다린다
        self.assertIn(self.exe, body)
        self.assertIn(updater.AFTER_UPDATE_ARG, body)
        self.assertIn(".bak", body)                             # 못 바꾸면 되돌릴 옛 판

    def test_apply_now_refuses_a_file_that_changed_after_download(self):
        data = b"new"
        u, _ = self.make(release("v9.0.0", data), data)
        u.check_once()
        with open(self.exe + ".download", "wb") as f:
            f.write(b"bad")
        with mock.patch.object(updater.subprocess, "Popen") as popen, self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(u.apply_now())
            u._apply_thread.join(5)
        popen.assert_not_called()
        self.quit.assert_not_called()
        self.assertIsNone(u.ready)
        self.assertFalse(os.path.exists(self.exe + ".download"))

    def test_snapshot_for_status(self):
        data = b"new"
        u, _ = self.make(release("v9.0.0", data), data)
        snap = u.snapshot()
        self.assertEqual(snap, {"version": updater.VERSION, "latest": None, "ready": None, "downloading": False,
                                "status": "", "checked_at": None})
        u.check_once()
        snap = u.snapshot()
        self.assertEqual((snap["latest"], snap["ready"], snap["downloading"]), ("v9.0.0", "v9.0.0", False))
        self.assertRegex(snap["checked_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual(updater.summary(snap), f"v{updater.VERSION} · 새 판 v9.0.0 받아 둠")
        self.assertEqual(updater.summary({**snap, "ready": None, "downloading": True}),
                         f"v{updater.VERSION} · 새 판 v9.0.0 받는 중")
        self.assertEqual(updater.summary({**snap, "ready": None, "latest": "v" + updater.VERSION}),
                         f"v{updater.VERSION} · 최신 판")
        off = updater.Updater(Cfg(), lambda: True, mock.Mock(), exe=self.exe, enabled=False)
        self.assertEqual(off.snapshot()["status"], "자동 업데이트 꺼짐")

    def test_downloading_is_true_only_while_fetching(self):
        data = b"new exe"
        seen = []
        u, opener = self.make(release("v9.0.0", data), data)

        def watching(req, timeout=None):
            if "example/dl" in req.full_url:
                seen.append(u.snapshot()["downloading"])
            return opener(req, timeout)
        u.opener = watching
        u.check_once()
        self.assertEqual(seen, [True])
        self.assertFalse(u.downloading)

    def test_off_without_a_repo_or_when_turned_off(self):
        self.assertFalse(updater.Updater(Cfg(), lambda: True, mock.Mock(), exe=self.exe).enabled())
        cfg = Cfg({updater.KEY_REPO: "a/b", updater.KEY_ENABLED: False})
        self.assertFalse(updater.Updater(cfg, lambda: True, mock.Mock(), exe=self.exe).enabled())


class BootSwapTest(unittest.TestCase):
    """켤 때 교체 — 받아 둔 확인된 판이 있으면 크롬을 열기 전에 바꾼다."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.exe = os.path.join(self.folder, "CoreDotPrinter.exe")
        with open(self.exe, "wb") as f:
            f.write(b"old")

    def stage(self, tag, data=b"new exe", sha=None, tries=0):
        with open(self.exe + ".download", "wb") as f:
            f.write(data)
        updater.write_pending(self.exe, {"tag": tag, "sha256": sha or hashlib.sha256(data).hexdigest(),
                                         "size": len(data), "name": "CoreDotPrinter.exe"}, tries)

    def boot(self, argv=("CoreDotPrinter.exe",), enabled=True, opener=None, clock=time.monotonic, sleep=None):
        # 받아 둔 게 없을 때 켤 때 확인(1.0.4)이 진짜 인터넷에 묻지 않게 — 기본은 '지금 판이 최신'
        opener = opener or opener_for(release("v" + updater.VERSION, b"same"), b"same")
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            got = updater.apply_on_boot(Cfg(), exe=self.exe, argv=list(argv), enabled=enabled,
                                        opener=opener, clock=clock, sleep=sleep or (lambda s: None))
        return got, popen

    def test_a_ready_newer_version_is_swapped_at_boot(self):
        self.stage("v9.0.0")
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot()
        self.assertEqual(got, "v9.0.0")
        popen.assert_called_once()
        script = popen.call_args[0][0][2]
        with open(script, encoding="utf-8") as f:
            self.assertIn(self.exe + ".download", f.read())
        os.remove(script)
        self.assertEqual(updater.read_pending(self.exe)["boot_tries"], 1)

    def test_nothing_ready_means_no_wait_and_no_swap(self):
        got, popen = self.boot()
        self.assertIsNone(got)
        popen.assert_not_called()
        with open(self.exe + ".download", "wb") as f:     # 1.0.1 이 받아 둔 파일(기록 없음) — 확인할 수 없어 바꾸지 않는다
            f.write(b"x")
        self.assertIsNone(self.boot()[0])
        self.assertTrue(os.path.exists(self.exe + ".download"))

    def test_after_update_does_not_swap_again(self):
        self.stage("v9.0.0")
        got, popen = self.boot(argv=("CoreDotPrinter.exe", updater.AFTER_UPDATE_ARG))
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertIsNotNone(updater.read_pending(self.exe))  # 더 높은 판은 그대로 둔다 (화면에서 바꿀 수 있게)

    def test_after_update_clears_the_version_that_went_in(self):
        self.stage("v" + updater.VERSION)
        self.boot(argv=("CoreDotPrinter.exe", updater.AFTER_UPDATE_ARG))
        self.assertIsNone(updater.read_pending(self.exe))

    def test_same_or_older_version_is_cleared_not_swapped(self):
        self.stage("v" + updater.VERSION)
        got, popen = self.boot()
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertFalse(os.path.exists(self.exe + ".download"))
        self.assertIsNone(updater.read_pending(self.exe))

    def test_a_wrong_fingerprint_is_thrown_away(self):
        self.stage("v9.0.0", sha="0" * 64)
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot()
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertFalse(os.path.exists(self.exe + ".download"))

    def test_gives_up_after_boot_tries(self):
        self.stage("v9.0.0", tries=updater.BOOT_TRIES)
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot()
        self.assertIsNone(got)
        popen.assert_not_called()

    def test_no_swap_when_the_try_count_cannot_be_written(self):
        """켤 때 바꾸려 한 횟수를 못 남기면 바꾸지 않는다 — 교체가 계속 실패하는 PC 에서 켤 때마다 끝없이 되풀이하지 않게."""
        self.stage("v9.0.0")
        with mock.patch.object(updater, "write_pending", return_value=False), \
                self.assertLogs("app.updater", "WARNING") as logs:
            got, popen = self.boot()
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertIn("횟수를 남기지 못해", logs.output[-1])

    def test_off_means_nothing(self):
        self.stage("v9.0.0")
        got, popen = self.boot(enabled=False)
        self.assertIsNone(got)
        popen.assert_not_called()

    # ---- 켤 때 바로 확인 · 받기 (1.0.4) ----
    def test_nothing_ready_checks_now_downloads_and_swaps(self):
        """릴리스 전부터 꺼져 있던 PC — 받아 둔 게 없어도 한 번 켜면 새 판으로 바뀐다."""
        data = b"brand new exe"
        opener = opener_for(release("v9.0.0", data), data)
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot(opener=opener)
        self.assertEqual(got, "v9.0.0")
        popen.assert_called_once()
        os.remove(popen.call_args[0][0][2])
        with open(self.exe + ".download", "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(updater.read_pending(self.exe)["boot_tries"], 1)
        self.assertEqual(sum(1 for c in opener.calls if "api.github.com" in c), 1)

    def test_latest_is_this_version_means_no_download(self):
        opener = opener_for(release("v" + updater.VERSION, b"same"), b"same")
        got, popen = self.boot(opener=opener)
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertEqual(len(opener.calls), 1)
        self.assertFalse(os.path.exists(self.exe + ".download"))

    def test_waits_for_the_network_then_gives_up(self):
        """윈도우가 막 켜져 인터넷이 없으면 BOOT_CHECK_FOR 까지만 다시 묻고 지금 판으로 켠다."""
        now = [0.0]
        tries = []

        def offline(req, timeout=None):
            tries.append(timeout)
            raise OSError("네트워크 없음")

        def sleep(sec):
            now[0] += sec
        with self.assertLogs("app.updater", "WARNING") as logs:
            got, popen = self.boot(opener=offline, clock=lambda: now[0], sleep=sleep)
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertLessEqual(now[0], updater.BOOT_CHECK_FOR)
        self.assertEqual(len(tries), int(updater.BOOT_CHECK_FOR // updater.BOOT_CHECK_GAP) + 1)   # 0 · 4 · … · 20초
        self.assertEqual(tries[0], updater.BOOT_HTTP_TIMEOUT)
        self.assertIn("지금 판", logs.output[-1])

    def test_network_comes_up_after_a_few_seconds(self):
        data = b"new"
        ok = opener_for(release("v9.0.0", data), data)
        calls = []

        def late(req, timeout=None):
            calls.append(req.full_url)
            if len(calls) <= 2:
                raise OSError("아직")
            return ok(req, timeout)
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot(opener=late)
        self.assertEqual(got, "v9.0.0")
        os.remove(popen.call_args[0][0][2])

    def test_slow_download_gives_up_and_boots_the_current_version(self):
        data = b"x" * (3 * 1024 * 1024)
        rel = release("v9.0.0", data)
        now = [0.0]

        class Slow(FakeResp):
            def read(self, n=-1):
                now[0] += updater.BOOT_DOWNLOAD_FOR / 2 + 1   # 1MB 마다 1분 넘게
                return super().read(n)

        def opener(req, timeout=None):
            if "api.github.com" in req.full_url:
                return FakeResp(json.dumps(rel).encode())
            return Slow(data)
        with self.assertLogs("app.updater", "WARNING") as logs:
            got, popen = self.boot(opener=opener, clock=lambda: now[0])
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertFalse(os.path.exists(self.exe + ".download"))
        self.assertFalse(os.path.exists(self.exe + ".download.part"))
        self.assertIsNone(updater.read_pending(self.exe))
        self.assertIn("받지 못해", logs.output[-1])

    def test_a_bad_download_is_not_swapped(self):
        rel = release("v9.0.0", b"good")
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot(opener=opener_for(rel, b"evil"))
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertFalse(os.path.exists(self.exe + ".download"))

    def test_boot_check_is_skipped_after_update_and_when_off(self):
        def boom(req, timeout=None):
            raise AssertionError("묻지 않아야 한다")
        self.assertIsNone(self.boot(argv=("CoreDotPrinter.exe", updater.AFTER_UPDATE_ARG), opener=boom)[0])
        self.assertIsNone(self.boot(enabled=False, opener=boom)[0])

    def test_a_ready_version_is_swapped_without_asking_the_network(self):
        self.stage("v9.0.0")

        def boom(req, timeout=None):
            raise AssertionError("받아 둔 판이 있으면 묻지 않는다")
        with self.assertLogs("app.updater", "WARNING"):
            got, popen = self.boot(opener=boom)
        self.assertEqual(got, "v9.0.0")
        os.remove(popen.call_args[0][0][2])

    def test_updater_picks_up_what_was_left_ready(self):
        self.stage("v9.0.0")
        u = updater.Updater(Cfg(), lambda: True, mock.Mock(), exe=self.exe, enabled=True)
        self.assertEqual(u.load_ready()["tag"], "v9.0.0")
        self.assertEqual(u.snapshot()["ready"], "v9.0.0")


class WindowTest(unittest.TestCase):
    """밤 시간대 (update_window) — 자정 넘김 · 빈 값은 끔 · 틀린 글."""

    def at(self, hhmm):
        h, m = (int(v) for v in hhmm.split(":"))
        return datetime(2026, 11, 30, h, m)

    def test_default_is_ten_at_night_to_five_in_the_morning(self):
        self.assertEqual(updater.DEFAULT_WINDOW, "22:00-05:00")
        self.assertEqual(updater.window_of(Cfg()), (22 * 60, 5 * 60))             # 설정에 없으면 기본
        self.assertEqual(updater.window_of(None), (22 * 60, 5 * 60))

    def test_a_window_across_midnight(self):
        w = updater.parse_window("22:00-05:00")
        for inside in ("22:00", "23:59", "00:00", "03:30", "04:59"):
            self.assertTrue(updater.in_window(w, self.at(inside)), inside)
        for outside in ("05:00", "12:00", "21:59"):
            self.assertFalse(updater.in_window(w, self.at(outside)), outside)

    def test_a_window_inside_one_day(self):
        w = updater.parse_window("01:30 ~ 04:00")
        self.assertEqual(updater.format_window(w), "01:30-04:00")
        self.assertTrue(updater.in_window(w, self.at("01:30")))
        self.assertFalse(updater.in_window(w, self.at("04:00")))
        self.assertFalse(updater.in_window(w, self.at("23:00")))

    def test_empty_means_off(self):
        for off in ("", "  ", "off", "끔"):
            self.assertIsNone(updater.parse_window(off), off)
            self.assertIsNone(updater.window_of(Cfg({updater.KEY_WINDOW: off})))
        self.assertFalse(updater.in_window(None, self.at("23:00")))
        self.assertEqual(updater.format_window(None), "")

    def test_wrong_text_is_refused_and_means_off_in_the_config(self):
        for bad in ("22-05", "25:00-05:00", "22:00", "22:00-22:00", "밤"):
            with self.assertRaises(ValueError):
                updater.parse_window(bad)
        updater._warned_windows.clear()
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(updater.window_of(Cfg({updater.KEY_WINDOW: "아무 때나"})))
        with self.assertNoLogs("app.updater", "WARNING"):                         # 같은 글은 한 번만 경고
            self.assertIsNone(updater.window_of(Cfg({updater.KEY_WINDOW: "아무 때나"})))

    def test_when_text(self):
        w = updater.parse_window("22:00-05:00")
        self.assertEqual(updater.when_text(w, self.at("15:00")), "오늘 밤 22시 이후나 다음에 켤 때 바뀝니다")
        self.assertEqual(updater.when_short(w, self.at("15:00")), "오늘 밤 22시 이후 바뀜")
        self.assertIn("인쇄가 10분 없으면", updater.when_text(w, self.at("23:00")))
        self.assertEqual(updater.when_text(None, self.at("15:00")), "다음에 켤 때 바뀝니다")
        self.assertEqual(updater.when_text(updater.parse_window("01:30-04:00"), self.at("05:00")),
                         "내일 새벽 1시 30분 이후나 다음에 켤 때 바뀝니다")


class NightSwapTest(unittest.TestCase):
    """밤에 저절로 바꾸기 — 시간대 안 · 받아 둔 판 · 빈 대기열 · 마지막 인쇄 뒤 10분이 모두 맞을 때만."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.exe = os.path.join(self.folder, "KogongjangPrinter.exe")
        with open(self.exe, "wb") as f:
            f.write(b"old")
        self.idle, self.quiet, self.clock = True, None, datetime(2026, 11, 30, 23, 10)
        self.quit = mock.Mock()
        self.data = b"new exe"

    def make(self, window=None):
        cfg = Cfg({updater.KEY_REPO: "a/b"})
        if window is not None:
            cfg[updater.KEY_WINDOW] = window
        u = updater.Updater(cfg, lambda: self.idle, self.quit, opener=opener_for(release("v9.0.0", self.data), self.data),
                            exe=self.exe, enabled=True, print_quiet_for=lambda: self.quiet, now=lambda: self.clock)
        return u

    def swap(self, u):
        from app import events
        events.feed.clear()
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            got = u.try_night_swap()
        if popen.called:
            os.remove(popen.call_args[0][0][2])
        return got, popen, [line["text"] for line in events.feed.recent(5)]

    def test_swaps_at_night_when_quiet_and_notes_it(self):
        u = self.make()
        u.check_once()
        self.assertIn("밤 시간이라", u.status)                                     # 지금이 밤 — 곧 바뀐다
        self.quiet = updater.QUIET_AFTER_PRINT + 1
        with self.assertLogs("app.updater", "WARNING") as logs:
            got, popen, lines = self.swap(u)
        self.assertEqual(got, "v9.0.0")
        popen.assert_called_once()
        self.quit.assert_called_once()
        self.assertIn("밤 시간이라 새 판 v9.0.0 으로 바꿉니다", lines[-1])           # [기록] 탭에 쉬운 줄
        self.assertTrue(any("밤 시간(22:00-05:00)" in line for line in logs.output))
        self.assertEqual(u.apply_problem(), "applying")

    def test_no_print_since_start_counts_as_quiet(self):
        u = self.make()
        u.check_once()
        with self.assertLogs("app.updater", "WARNING"):
            self.assertEqual(self.swap(u)[0], "v9.0.0")

    def test_not_outside_the_window(self):
        self.clock = datetime(2026, 11, 30, 15, 0)
        u = self.make()
        u.check_once()
        self.assertIn("오늘 밤 22시 이후나 다음에 켤 때 바뀝니다", u.status)
        self.assertEqual(u.night_problem(), "outside")
        got, popen, _ = self.swap(u)
        self.assertIsNone(got)
        popen.assert_not_called()
        self.clock = datetime(2026, 11, 30, 22, 30)                                 # 밤이 되면 화면 문구도 바뀐다
        self.assertIn("밤 시간이라", u.snapshot()["status"])

    def test_not_when_turned_off(self):
        u = self.make(window="")
        u.check_once()
        self.assertIn("다음에 켤 때 바뀝니다", u.status)
        self.assertEqual(u.night_problem(), "off")
        self.assertIsNone(self.swap(u)[0])
        self.quit.assert_not_called()

    def test_not_while_printing_or_soon_after_a_print(self):
        u = self.make()
        u.check_once()
        self.idle = False
        self.assertEqual(u.night_problem(), "busy")
        self.assertIsNone(self.swap(u)[0])
        self.idle, self.quiet = True, updater.QUIET_AFTER_PRINT - 1
        self.assertEqual(u.night_problem(), "recent_print")
        got, popen, _ = self.swap(u)
        self.assertIsNone(got)
        popen.assert_not_called()
        self.quit.assert_not_called()

    def test_gives_up_after_the_same_tries_as_at_boot(self):
        """교체 스크립트가 계속 못 바꾸면(옛 판을 다시 켬) 밤새 몇 분마다 껐다 켜지 않는다 — 켤 때와 같은 횟수(BOOT_TRIES)."""
        u = self.make()
        u.check_once()
        with self.assertLogs("app.updater", "WARNING"):
            self.assertEqual(self.swap(u)[0], "v9.0.0")
        self.assertEqual(updater.read_pending(self.exe)["boot_tries"], 1)
        again = self.make()                                                         # 옛 판이 다시 켜졌다
        again.load_ready()
        updater.write_pending(self.exe, again.ready, updater.BOOT_TRIES)
        self.assertEqual(again.night_problem(), "gave_up")
        self.assertIsNone(self.swap(again)[0])

    def test_not_when_the_try_count_cannot_be_written(self):
        u = self.make()
        u.check_once()
        with mock.patch.object(updater, "write_pending", return_value=False), self.assertLogs("app.updater", "WARNING"):
            got, popen, _ = self.swap(u)
        self.assertIsNone(got)
        popen.assert_not_called()

    def test_not_without_a_ready_version(self):
        u = self.make()
        self.assertEqual(u.night_problem(), "no_update")
        self.assertIsNone(self.swap(u)[0])

    def test_a_changed_file_is_thrown_away_not_swapped(self):
        u = self.make()
        u.check_once()
        with open(self.exe + ".download", "wb") as f:
            f.write(b"bad")
        with self.assertLogs("app.updater", "WARNING"):
            got, popen, _ = self.swap(u)
        self.assertIsNone(got)
        popen.assert_not_called()
        self.assertIsNone(u.ready)
        self.assertFalse(u._applying)

    def test_the_loop_looks_again_every_few_minutes_and_swaps(self):
        u = self.make()
        u.check_once()
        u.first_check, u.check_every, u.night_poll = 60.0, 60.0, 0.05
        u.check_once = mock.Mock()
        self.quiet = 0.0                                                            # 막 인쇄했다
        with mock.patch.object(updater.subprocess, "Popen") as popen, self.assertLogs("app.updater", "WARNING"):
            u.start()
            try:
                time.sleep(0.2)
                popen.assert_not_called()
                self.quiet = updater.QUIET_AFTER_PRINT                              # 10분이 지났다
                deadline = time.monotonic() + 3
                while not self.quit.called and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                u.stop()
        self.quit.assert_called_once()
        os.remove(popen.call_args[0][0][2])
        u.check_once.assert_not_called()                                            # 새 판 확인은 그대로 1시간마다


class ScheduleTest(unittest.TestCase):
    def test_checks_every_hour_and_swaps_only_at_night_by_itself(self):
        self.assertEqual(updater.CHECK_EVERY, 3600.0)
        self.assertFalse(hasattr(updater.Updater, "apply_if_idle"))   # 낮에 저절로 바꾸던 것은 없다 — 밤 시간대만
        self.assertEqual((updater.QUIET_AFTER_PRINT, updater.NIGHT_POLL), (600.0, 300.0))

    def test_loop_first_check_then_every_interval_and_check_now_wakes_it(self):
        quit_app = mock.Mock()
        u = updater.Updater(Cfg(), lambda: True, quit_app, exe=os.path.join(tempfile.mkdtemp(), "a.exe"), enabled=True)
        calls = []
        u.check_once = lambda: calls.append(time.monotonic())
        u.first_check, u.check_every = 0.05, 0.15
        u.start()
        try:
            deadline = time.monotonic() + 3
            while len(calls) < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(len(calls), 3)
            self.assertGreaterEqual(calls[2] - calls[1], 0.12)          # 그 뒤로는 check_every 마다
            u.check_every = 60.0
            time.sleep(0.2)
            before = len(calls)
            self.assertTrue(u.check_now())                             # 기다리지 않고 바로
            deadline = time.monotonic() + 2
            while len(calls) == before and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(calls), before + 1)
        finally:
            u.stop()
        quit_app.assert_not_called()

    def test_check_now_when_off(self):
        u = updater.Updater(Cfg(), lambda: True, mock.Mock(), exe="x.exe", enabled=False)
        self.assertFalse(u.check_now())


class IdleTest(unittest.TestCase):
    def test_idle_means_an_empty_queue(self):
        from app import api

        with mock.patch.object(api.jobs, "active", return_value=1):
            self.assertFalse(api.print_idle())
        with mock.patch.object(api.jobs, "active", return_value=0):
            self.assertTrue(api.print_idle())


if __name__ == "__main__":
    unittest.main()
