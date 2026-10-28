# -*- coding: utf-8 -*-
"""중앙의 '드라이버 설정 창 열기' (개편 C-7) 와 중앙의 드라이버 설정 (2.10.11).

- 지시는 그 프린터의 인쇄 줄이 아니라 따로 — 사람이 고를 때까지 떠 있어도 그 프린터의 인쇄를 붙잡지 않는다
- 화면이 없거나 넘기기만 하는 PC 면 실패로 답한다 · 시간 상한은 10초 ~ 10분 안으로
- 중앙 지시 인쇄는 중앙의 드라이버 설정만 쓴다 — 있으면 그대로(용지 칸보다 먼저), 없으면 윈도우 기본 설정에 용지 칸의 용지.
  이 PC 의 프린터 줄 속성은 보지 않는다 (사용자 결정 2026-10-28)
- 중앙의 '드라이버 설정 지우기' (driver-clear) 로 지운다 · 신호에 그 설정의 용지를 싣는다
"""
import os
import tempfile
import threading
import unittest
from unittest import mock

from app import central, devmode, ledger
from app.central import CentralLink, LocalPrinters

ROW = [{"alias": "포토카드", "printer": "IDP", "devmode": "Uk9XUk9X", "paper": {"name": "A4"}}]   # 'ROWROW'
PAPERS = [{"name": "4x6", "id": 256, "width_mm": 101.6, "height_mm": 152.4},
          {"name": "A4", "id": 9, "width_mm": 210, "height_mm": 297}]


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
        self.link.open_driver = lambda printer, timeout, paper="": seen.append((printer, timeout)) or "saved:central x"
        self.assertEqual(self.link._do_driver_dialog({"printer": "IDP", "timeout": 99999}), "saved:central x")
        self.assertEqual(self.link._do_driver_dialog({"printer": "IDP", "timeout": 1}), "saved:central x")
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

    def test_a_clear_command_forgets_the_setting_off_the_printers_lane(self):
        central.keep_central_driver(self.link.config, "IDP", b"blob", {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4,
                                                                       "landscape": False, "dpi": 300})
        self.assertEqual(central.central_driver(self.link.config.get, "IDP"), b"blob")
        with mock.patch.object(self.link, "_report") as report:
            self.link._dispatch({"id": "x1", "type": "driver-clear", "printer": "IDP"})
            for _ in range(200):
                if report.called:
                    break
                threading.Event().wait(0.01)
        self.assertNotIn("IDP", self.link._lanes)                              # 인쇄 줄을 기다리지 않는다
        self.assertEqual(report.call_args[0][1:3], (True, "cleared"))
        self.assertIsNone(central.central_driver(self.link.config.get, "IDP"))
        self.assertEqual(self.link.config.get(central.KEY_DRIVER_PAPER), {})
        self.assertEqual(self.link._do_driver_clear({"printer": "IDP"}), "none")   # 다시 — 지울 것이 없다
        with self.assertRaises(ValueError):
            self.link._do_driver_clear({"printer": ""})


class CentralDriverFirstTest(unittest.TestCase):
    """중앙 지시 인쇄의 드라이버 설정 — 중앙의 드라이버 설정 > 용지 칸 > 윈도우 기본. 프린터 줄은 보지 않는다."""

    def setUp(self):
        self.cfg = {}
        self.printers = LocalPrinters(mock.Mock(), mock.Mock(), lambda k, d=None: self.cfg.get(k, d))
        self.printers.papers = lambda name: PAPERS
        mock.patch("app.aliases.load_rows", return_value=ROW).start()   # 그 PC 의 프린터 줄에 속성(ROWROW)이 있어도
        mock.patch("app.devmode.default_devmode", return_value=b"default").start()
        self.with_paper = mock.patch("app.devmode.with_paper",
                                     side_effect=lambda blob, pid, name: blob + b"+" + name.encode()).start()
        self.validated = mock.patch("app.devmode.validated", side_effect=lambda printer, blob: b"ok:" + blob).start()
        self.addCleanup(mock.patch.stopall)

    def keep(self, printer, blob):
        self.cfg.setdefault(central.KEY_DRIVER, {})[printer] = devmode.encode(blob)

    def test_the_central_driver_setting_wins_over_the_paper_box_and_the_row(self):
        self.keep("IDP", b"central")
        self.assertEqual(self.printers.devmode_for("IDP", "A4"), b"ok:central")   # 용지 칸(A4)을 덮지 않는다
        self.assertEqual(self.printers.devmode_for("IDP", ""), b"ok:central")
        self.with_paper.assert_not_called()

    def test_without_one_the_paper_box_goes_on_the_windows_default_never_the_row(self):
        self.assertEqual(self.printers.devmode_for("IDP", "4x6"), b"default+4x6")  # 줄의 속성(ROWROW)은 쓰지 않는다
        self.assertIsNone(self.printers.devmode_for("IDP", ""))                     # 윈도우 기본 설정
        with self.assertRaises(ValueError):
            self.printers.devmode_for("IDP", "B5")                                  # 그 드라이버에 없는 용지

    def test_a_setting_the_driver_no_longer_takes_falls_back_to_the_paper_box(self):
        self.keep("IDP", b"old-driver")
        self.validated.side_effect = lambda printer, blob: None
        with self.assertLogs("app.central", "WARNING"):
            self.assertEqual(self.printers.devmode_for("IDP", "4x6"), b"default+4x6")
        with self.assertLogs("app.central", "WARNING"):
            self.assertIsNone(self.printers.devmode_for("IDP", ""))

    def test_the_report_carries_the_settings_paper(self):
        self.keep("IDP", b"central")
        self.cfg[central.KEY_DRIVER_PAPER] = {"IDP": {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4, "landscape": False}}
        self.assertEqual(self.printers.central_driver_paper("IDP"),
                         {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4, "landscape": False})
        self.assertIsNone(self.printers.central_driver_paper("OTHER"))
        self.keep("OLD", b"saved-by-2.10.10")                                       # 용지를 함께 적지 않은 예전 설정
        with mock.patch("app.devmode.paper_info", return_value={"name": "A4", "width_mm": 210, "height_mm": 297,
                                                                "landscape": True, "dpi": 300}) as info:
            self.assertEqual(self.printers.central_driver_paper("OLD")["name"], "A4")
            self.printers.central_driver_paper("OLD")
        info.assert_called_once()                                                   # 드라이버는 한 번만 깨운다


if __name__ == "__main__":
    unittest.main()
