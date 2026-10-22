# -*- coding: utf-8 -*-
"""중앙의 '드라이버 설정 창 열기' (개편 C-7).

- 지시는 그 프린터의 인쇄 줄이 아니라 따로 — 사람이 고를 때까지 떠 있어도 그 프린터의 인쇄를 붙잡지 않는다
- 화면이 없거나 넘기기만 하는 PC 면 실패로 답한다 · 시간 상한은 10초 ~ 10분 안으로
- 줄이 없는 프린터에 고른 설정(중앙에서 정한 설정)은 중앙의 지시로 그 프린터에 뽑을 때 쓴다 (줄을 새로 만들지 않는다)
"""
import os
import tempfile
import threading
import unittest
from unittest import mock

from app import central, ledger
from app.central import CentralLink, LocalPrinters


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


class DriverDialogTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())
        self.link.client = mock.Mock(target="http://c")
        self.link.client.post_json.return_value = {}

    def test_the_dialog_does_not_hold_the_printers_lane(self):
        started, release = threading.Event(), threading.Event()

        def opener(printer, timeout, paper=""):
            started.set()
            release.wait(5)
            return "cancelled"
        self.link.open_driver = opener
        self.link._dispatch({"id": "d1", "type": "driver-dialog", "printer": "IDP", "timeout": 30})
        self.assertTrue(started.wait(2))
        self.assertNotIn("IDP", self.link._lanes)                              # 인쇄 줄이 아니다
        release.set()

    def test_answers_and_limits(self):
        seen = []
        self.link.open_driver = lambda printer, timeout, paper="": seen.append((printer, timeout)) or "saved:row x"
        self.assertEqual(self.link._do_driver_dialog({"printer": "IDP", "timeout": 99999}), "saved:row x")
        self.assertEqual(self.link._do_driver_dialog({"printer": "IDP", "timeout": 1}), "saved:row x")
        self.assertEqual(seen, [("IDP", CentralLink.DRIVER_DIALOG_MAX), ("IDP", 10.0)])
        self.link.open_driver = None
        with self.assertRaises(ValueError):
            self.link._do_driver_dialog({"printer": "IDP"})                    # 화면이 없다
        self.link.open_driver = lambda printer, timeout, paper="": "x"
        with mock.patch.object(type(self.link), "forward_only", new_callable=mock.PropertyMock, return_value=True):
            with self.assertRaises(ValueError):
                self.link._do_driver_dialog({"printer": "IDP"})                # 넘기기만 — 드라이버가 없다

    def test_a_close_command_goes_to_the_screen(self):
        self.link.close_driver = mock.Mock(return_value="closed")
        with mock.patch.object(self.link, "_report") as report:
            self.link.handle({"id": "c1", "type": "driver-dialog-close", "printer": "IDP"})
        self.link.close_driver.assert_called_once_with("IDP")
        self.assertEqual(report.call_args[0][1:3], (True, "closed"))

    def test_a_setting_chosen_for_a_printer_without_a_row_is_used_for_central_prints(self):
        cfg = {central.KEY_DRIVER: {"OTHER": "YmxvYg=="}}                       # base64 'blob'
        printers = LocalPrinters(mock.Mock(), mock.Mock(), lambda k, d=None: cfg.get(k, d))
        with mock.patch("app.aliases.load_rows", return_value=[]):
            self.assertEqual(printers.devmode_for("OTHER", ""), b"blob")
            self.assertIsNone(printers.devmode_for("NONE", ""))


if __name__ == "__main__":
    unittest.main()
