# -*- coding: utf-8 -*-
"""1.0.6 — 업데이트로 다시 켜진 뒤에도 [재시작]이 키오스크 크롬을 닫고 (바뀐 주소로) 다시 연다. 창은 띄우지 않는다 (가짜 self)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import gui


def fake_app(after_update, url="https://imaum-kiosk.chldo.ai"):
    opened = []
    app = SimpleNamespace(
        _server_generation=1, is_running=True, server=SimpleNamespace(started=True),
        _after_update=after_update, logs=[], opened=opened,
        kiosk_auto_open_var=SimpleNamespace(get=lambda: True),
        kiosk_url_var=SimpleNamespace(get=lambda: url),
        root=SimpleNamespace(after=lambda ms, fn: opened.append(fn)),
        _open_kiosk_chrome="open-kiosk",
    )
    app._append_log = app.logs.append
    return app


class RestartAfterUpdateTest(unittest.TestCase):
    def start(self, app):
        """서버가 떴다 — 시작 폴링 한 번 (키오스크 크롬은 떠 있다)."""
        with mock.patch.object(gui.kiosk, "kiosk_running", return_value=True), \
                mock.patch.object(gui.kiosk, "close_legacy_kiosk", return_value=False), \
                mock.patch.object(gui.events, "note"), mock.patch.object(gui.events, "kiosk_state"):
            gui.PrinterAPILauncher._poll_server_started(app, 0, 1)

    def test_first_start_after_update_keeps_the_kiosk_then_restart_reopens(self):
        app = fake_app(after_update=True)
        self.start(app)
        self.assertEqual(app.opened, [])                       # 업데이트 직후 — 손님 화면을 그대로 둔다
        self.assertTrue(any("그대로 둡니다" in line for line in app.logs))
        self.assertFalse(app._after_update)                     # 한 번 쓰고 지운다
        self.start(app)                                         # [재시작] (주소를 바꿨을 수도)
        self.assertEqual(app.opened, ["open-kiosk"])           # 평소처럼 다시 연다 (open_kiosk 가 옛 창을 닫는다)

    def test_normal_start_always_reopens(self):
        app = fake_app(after_update=False)
        self.start(app)
        self.start(app)
        self.assertEqual(app.opened, ["open-kiosk", "open-kiosk"])

    def test_after_update_start_still_reopens_when_no_kiosk_window(self):
        app = fake_app(after_update=True)
        with mock.patch.object(gui.kiosk, "kiosk_running", return_value=False), \
                mock.patch.object(gui.kiosk, "close_legacy_kiosk", return_value=False), \
                mock.patch.object(gui.events, "note"), mock.patch.object(gui.events, "kiosk_state"):
            gui.PrinterAPILauncher._poll_server_started(app, 0, 1)
        self.assertEqual(app.opened, ["open-kiosk"])           # 창이 없으면 업데이트 직후라도 연다
        self.assertFalse(app._after_update)


if __name__ == "__main__":
    unittest.main()
