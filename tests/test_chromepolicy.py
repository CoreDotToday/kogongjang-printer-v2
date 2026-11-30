# -*- coding: utf-8 -*-
"""키오스크 크롬 카메라 자동 허용 — 크롬 정책 VideoCaptureAllowedUrls (1.0.3). winreg 는 가짜로, reg.exe 도 가짜로 돌린다."""
import ctypes
import unittest
from types import SimpleNamespace
from unittest import mock

from app import chromepolicy, events, gui


class FakeWinreg:
    """HKLM 의 정책 키 하나만 흉내. values=None 이면 키가 없다. deny=True 면 열기 거부."""
    HKEY_LOCAL_MACHINE = "HKLM"
    KEY_READ = 0x20019
    KEY_WOW64_64KEY = 0x0100

    def __init__(self, values=None, deny=False):
        self.values = values
        self.deny = deny
        self.opened = []
        self.closed = 0

    def OpenKey(self, root, path, reserved, access):
        self.opened.append((root, path, access))
        if self.deny:
            raise PermissionError("거부")
        if self.values is None:
            raise FileNotFoundError(path)
        return "key"

    def EnumValue(self, key, i):
        items = list(self.values.items())
        if i >= len(items):
            raise OSError("no more")
        name, value = items[i]
        return name, value, 1

    def CloseKey(self, key):
        self.closed += 1


class OriginTest(unittest.TestCase):
    def test_origin(self):
        o = chromepolicy.site_origin
        self.assertEqual(o("https://imaum-kiosk.chldo.ai/?printer=1#x"), "https://imaum-kiosk.chldo.ai")
        self.assertEqual(o("  https://Imaum-Kiosk.chldo.ai:443/kiosk "), "https://imaum-kiosk.chldo.ai")
        self.assertEqual(o("http://localhost:3000/a"), "http://localhost:3000")
        self.assertEqual(o("http://192.168.0.5:80/"), "http://192.168.0.5")
        self.assertEqual(o("https://a.example:8443"), "https://a.example:8443")
        for bad in ("", None, "file:///C:/a.html", "imaum-kiosk.chldo.ai", "https://", "http://a:99999"):
            self.assertIsNone(o(bad), bad)

    def test_odd_host_never_reaches_reg_exe(self):
        """urlsplit 은 '"' · 빈칸도 호스트로 준다 — 그대로면 관리자 권한 reg.exe 의 /d "…" 따옴표가 풀린다. 그런 주소는 쓰지 않는다."""
        o = chromepolicy.site_origin
        for bad in ('https://a.example" /v 1 /d "x', "https://a b.example", "https://a%22b.example", "https://a;b.example"):
            self.assertIsNone(o(bad), bad)
        self.assertEqual(o("https://[::1]:8443/x"), "https://[::1]:8443")
        self.assertEqual(o("https://키오스크.example"), "https://키오스크.example")
        self.assertEqual(o("http://my_kiosk.local"), "http://my_kiosk.local")


class SlotTest(unittest.TestCase):
    def test_next_free_number(self):
        self.assertEqual(chromepolicy.next_slot({}), "1")
        self.assertEqual(chromepolicy.next_slot({"1": "a", "2": "b"}), "3")
        self.assertEqual(chromepolicy.next_slot({"1": "a", "3": "c"}), "2")   # 빈 번호부터
        self.assertEqual(chromepolicy.next_slot({"x": "a", "2": "b"}), "1")   # 숫자가 아닌 이름은 세지 않는다

    def test_plan_keeps_existing_values(self):
        url = "https://imaum-kiosk.chldo.ai/kiosk"
        self.assertEqual(chromepolicy.plan(url, {"1": "https://other.example"}), ("https://imaum-kiosk.chldo.ai", "2"))
        self.assertEqual(chromepolicy.plan(url, {"1": "https://other.example", "2": "https://imaum-kiosk.chldo.ai/"}),
                         ("https://imaum-kiosk.chldo.ai", None))   # 이미 있음 (끝 / · 대소문자 무시)
        self.assertEqual(chromepolicy.plan("", {}), (None, None))

    def test_reg_arguments(self):
        self.assertEqual(
            chromepolicy.reg_arguments("2", "https://imaum-kiosk.chldo.ai"),
            'add "HKLM\\SOFTWARE\\Policies\\Google\\Chrome\\VideoCaptureAllowedUrls" /v 2 /t REG_SZ '
            '/d "https://imaum-kiosk.chldo.ai" /f /reg:64')

    def test_shell_execute_info_is_64bit_shaped(self):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(chromepolicy._ShellExecuteInfo), 112)


class ReadTest(unittest.TestCase):
    def test_read_values_and_status(self):
        reg = FakeWinreg({"1": "https://other.example", "2": "https://imaum-kiosk.chldo.ai"})
        self.assertEqual(chromepolicy.read_values(reg), reg.values)
        self.assertEqual(reg.opened[0], ("HKLM", chromepolicy.POLICY_PATH, 0x20019 | 0x0100))   # 읽기만 · 64비트 쪽
        self.assertEqual(reg.closed, 1)
        self.assertTrue(chromepolicy.status("https://imaum-kiosk.chldo.ai/kiosk", reg))
        self.assertFalse(chromepolicy.status("https://jangnangam-kiosk.chldo.ai", reg))

    def test_missing_key_is_not_set_and_unreadable_is_unknown(self):
        self.assertEqual(chromepolicy.read_values(FakeWinreg(None)), {})
        self.assertFalse(chromepolicy.status("https://a.example", FakeWinreg(None)))
        self.assertIsNone(chromepolicy.read_values(FakeWinreg(deny=True)))
        self.assertIsNone(chromepolicy.status("https://a.example", FakeWinreg(deny=True)))
        self.assertIsNone(chromepolicy.status("", FakeWinreg({})))

    def test_not_windows(self):
        with mock.patch.object(chromepolicy.os, "name", "posix"):
            self.assertIsNone(chromepolicy.read_values())
            self.assertEqual(chromepolicy.apply("https://a.example")[0], chromepolicy.UNSUPPORTED)


class ApplyTest(unittest.TestCase):
    URL = "https://imaum-kiosk.chldo.ai/kiosk"

    def runner(self, reg, code=0, why=""):
        calls = []

        def run(exe, args):
            calls.append((exe, args))
            if code == 0 and why != "refused":
                reg.values = dict(reg.values or {}, **{args.split(" /v ")[1].split()[0]: "https://imaum-kiosk.chldo.ai"})
            return (None if why else code), why
        return run, calls

    def test_puts_origin_in_the_free_number(self):
        reg = FakeWinreg({"1": "https://other.example"})
        run, calls = self.runner(reg)
        self.assertEqual(chromepolicy.apply(self.URL, reg, run), (chromepolicy.SET, "https://imaum-kiosk.chldo.ai"))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].lower().endswith("reg.exe"))
        self.assertIn("/v 2 ", calls[0][1])
        self.assertEqual(reg.values["1"], "https://other.example")   # 있던 값은 그대로

    def test_already_set_does_not_ask_for_admin(self):
        reg = FakeWinreg({"1": "https://imaum-kiosk.chldo.ai"})
        run, calls = self.runner(reg)
        self.assertEqual(chromepolicy.apply(self.URL, reg, run)[0], chromepolicy.ALREADY)
        self.assertEqual(calls, [])

    def test_missing_key_starts_at_one(self):
        reg = FakeWinreg(None)
        run, calls = self.runner(reg)
        self.assertEqual(chromepolicy.apply(self.URL, reg, run)[0], chromepolicy.SET)
        self.assertIn("/v 1 ", calls[0][1])

    def test_unreadable_policy_is_not_overwritten(self):
        """지금 값을 못 읽으면 쓰지 않는다 — 빈 것으로 치면 '1' 번(다른 사이트)을 덮어쓴다. 관리자 권한도 묻지 않는다."""
        reg = FakeWinreg(deny=True)
        run, calls = self.runner(reg)
        result, why = chromepolicy.apply(self.URL, reg, run)
        self.assertEqual(result, chromepolicy.FAILED)
        self.assertIn("읽지 못해", why)
        self.assertEqual(calls, [])

    def test_refused_and_failed(self):
        reg = FakeWinreg({})
        run, _ = self.runner(reg, why="refused")
        self.assertEqual(chromepolicy.apply(self.URL, reg, run)[0], chromepolicy.REFUSED)
        run, _ = self.runner(reg, code=1)
        self.assertEqual(chromepolicy.apply(self.URL, reg, run), (chromepolicy.FAILED, "reg.exe 종료 코드 1"))
        self.assertEqual(chromepolicy.apply(self.URL, reg, lambda exe, args: (0, ""))[0], chromepolicy.FAILED)   # 다시 읽으니 없음
        with self.assertLogs("app.chromepolicy", "WARNING"):
            self.assertEqual(chromepolicy.apply(self.URL, reg, mock.Mock(side_effect=OSError("x")))[0], chromepolicy.FAILED)
        self.assertEqual(chromepolicy.apply("", reg, run)[0], chromepolicy.UNSUPPORTED)


class GuiTest(unittest.TestCase):
    """버튼이 끝난 뒤 [기록] 에 남기는 글 · 버튼 옆 상태 (창은 띄우지 않는다)."""

    def window(self, url="https://imaum-kiosk.chldo.ai"):
        w = SimpleNamespace(kiosk_url_var=SimpleNamespace(get=lambda: url), camera_status=mock.Mock(),
                            camera_button=mock.Mock(), _append_log=mock.Mock(), _camera_busy=True,
                            _camera_status_job="job")
        w._refresh_camera_status = lambda: gui.PrinterAPILauncher._refresh_camera_status(w)
        return w

    def test_done_notes_plain_text(self):
        cases = {chromepolicy.SET: "카메라 자동 허용을 설정했습니다 — 키오스크 크롬을 다시 열면 적용됩니다",
                 chromepolicy.REFUSED: "관리자 권한 창에서 [예]", chromepolicy.FAILED: "설정하지 못했습니다",
                 chromepolicy.ALREADY: "이미 설정되어"}
        for result, text in cases.items():
            events.feed.clear()
            w = self.window()
            with mock.patch.object(chromepolicy, "status", return_value=result == chromepolicy.SET):
                gui.PrinterAPILauncher._camera_policy_done(w, result, "https://imaum-kiosk.chldo.ai")
            self.assertIn(text, events.feed.recent(1)[0]["text"])
            self.assertFalse(w._camera_busy)
            w.camera_button.configure.assert_called_with(state='normal')

    def test_status_label(self):
        w = self.window()
        with mock.patch.object(chromepolicy, "status", return_value=True):
            gui.PrinterAPILauncher._refresh_camera_status(w)
        self.assertEqual(w.camera_status.configure.call_args.kwargs["text"], "● 설정됨")
        with mock.patch.object(chromepolicy, "status", return_value=False):
            gui.PrinterAPILauncher._refresh_camera_status(w)
        self.assertEqual(w.camera_status.configure.call_args.kwargs["text"], "● 안 됨")
        with mock.patch.object(chromepolicy, "status", return_value=None), mock.patch.object(gui.os, "name", "nt"):
            gui.PrinterAPILauncher._refresh_camera_status(self.window(""))


if __name__ == "__main__":
    unittest.main()
