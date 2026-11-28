# -*- coding: utf-8 -*-
"""자동 업데이트 (2026-11-27) — 새 판 확인 · 받기 · 지문 확인 · 손님이 없을 때만 바꾸기. 네트워크 · 윈도우는 가짜로."""
import hashlib
import io
import json
import os
import tempfile
import unittest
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

    def test_a_new_version_is_downloaded_and_checked(self):
        data = b"new exe bytes"
        u, opener = self.make(release("v9.0.0", data), data)
        ready = u.check_once()
        self.assertEqual(ready["tag"], "v9.0.0")
        with open(self.exe + ".download", "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertIn("CoreDotToday/elephant-printer-releases", opener.calls[0])
        self.assertIn("손님이 없을 때", u.status)
        u.check_once()                                        # 이미 받아 둔 같은 파일은 다시 받지 않는다
        self.assertEqual(sum(1 for c in opener.calls if "example/dl" in c), 1)

    def test_a_corrupt_download_is_thrown_away(self):
        rel = release("v9.0.0", b"the real one")
        u, _ = self.make(rel, b"something else!")              # 크기는 같아도 지문이 다르다
        rel["assets"][1]["size"] = len(b"something else!")
        with self.assertLogs("app.updater", "WARNING"):
            self.assertIsNone(u.check_once())
        self.assertFalse(os.path.exists(self.exe + ".download"))
        self.assertIsNone(u.ready)

    def test_the_same_or_older_version_does_nothing(self):
        u, opener = self.make(release("v" + updater.VERSION, b"x"), b"x")
        self.assertIsNone(u.check_once())
        self.assertEqual(len(opener.calls), 1)                 # 확인만 하고 받지 않는다

    def test_it_waits_for_idle_then_swaps_and_quits(self):
        data = b"new"
        u, _ = self.make(release("v9.0.0", data), data)
        u.check_once()
        self.idle = False
        with mock.patch.object(updater.subprocess, "Popen") as popen:
            self.assertFalse(u.apply_if_idle())                # 인쇄 중 — 바꾸지 않는다
            popen.assert_not_called()
            self.quit.assert_not_called()
            self.idle = True
            with mock.patch.dict(os.environ, {"NUITKA_ONEFILE_PARENT": "4242"}):
                self.assertTrue(u.apply_if_idle())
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

    def test_off_without_a_repo_or_when_turned_off(self):
        self.assertFalse(updater.Updater(Cfg(), lambda: True, mock.Mock(), exe=self.exe).enabled())
        cfg = Cfg({updater.KEY_REPO: "a/b", updater.KEY_ENABLED: False})
        self.assertFalse(updater.Updater(cfg, lambda: True, mock.Mock(), exe=self.exe).enabled())


class IdleTest(unittest.TestCase):
    def test_idle_needs_an_empty_queue_and_a_quiet_while(self):
        from app import api

        with mock.patch.object(api.jobs, "active", return_value=1):
            self.assertFalse(api.print_idle(600))
        with mock.patch.object(api.jobs, "active", return_value=0), \
                mock.patch.object(api, "_last_print_at", None):
            self.assertTrue(api.print_idle(600))
        with mock.patch.object(api.jobs, "active", return_value=0), \
                mock.patch.object(api, "_last_print_at", api.time.monotonic() - 30):
            self.assertFalse(api.print_idle(600))


if __name__ == "__main__":
    unittest.main()
