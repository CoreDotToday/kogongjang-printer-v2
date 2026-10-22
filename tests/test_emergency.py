# -*- coding: utf-8 -*-
"""비상용 줄 (개편 C, 16-12).

- 넘기기만 하는 PC 가 중앙 PC 프린터 설정 사본을 들고 있다가, 중앙이 3분 넘게 안 닿을 때 같은 드라이버의 프린터가 이 PC 에 있으면 켠다
  (그 드라이버의 종류가 하나면 저절로, 여럿이면 화면에서 고른 것) — 중앙이 돌아오면 끈다
- 켜져 있는 동안 이 PC 는 '넘기기만' 이 아니다 (이 PC 에서 뽑는다), 줄 고르기에 비상용 줄이 들어간다
- 프린터를 가진 PC 는 줄의 드라이버 설정을 그 기능을 아는 중앙에만, 바뀌었을 때만 싣는다
"""
import os
import tempfile
import time
import unittest
from unittest import mock

from app import emergency, ledger
from app.central import CentralLink

BUNDLE = {"rev": "r1",
          "kinds": [{"id": "photocard", "label": "포토카드", "names": ["photocard", "포토카드", "card"], "paper_mm": [101.6, 152.4]},
                    {"id": "a4", "label": "A4", "names": ["a4", "A4", "plan"], "paper_mm": [210.0, 297.0]}],
          "printers": [{"name": "IDP", "driver": "IDP SMART", "kind": "photocard", "paper": "4x6", "offset": [0, 0], "devmode": None},
                       {"name": "EPS", "driver": "EPSON X", "kind": "a4", "paper": "A4", "offset": [0, 0], "devmode": None},
                       {"name": "EPS2", "driver": "EPSON X", "kind": "photocard", "paper": "4x6", "offset": [0, 0], "devmode": None}]}


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


class EmergencyTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.cfg = Cfg(os.path.join(self.tmp, "config.json"))
        self.link = CentralLink(self.cfg, mock.Mock())
        self.cfg.set("central_role", "forward")
        self.cfg.set("central_enabled", True)
        self.link.central_id = "C1"
        emergency.keep(self.cfg, BUNDLE)
        self.drivers = {"IDP SMART-31": "IDP SMART", "Office EPSON": "EPSON X", "PDF": "Microsoft Print To PDF"}
        self.addCleanup(lambda: emergency.check(None, self.cfg))

    def down(self, seconds):
        self.link.state = "disconnected"
        self.link._last_ok = time.monotonic() - seconds

    def check(self):
        emergency.check(self.link, self.cfg, local=list(self.drivers), driver_of=self.drivers.get)

    def test_it_turns_on_only_after_the_central_is_gone_for_a_while(self):
        self.down(30)
        self.check()
        self.assertEqual(emergency.active_rows(), [])
        self.assertTrue(emergency.forward_only(self.link))
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        rows = emergency.active_rows()
        self.assertEqual([(r["printer"], r["kind"]) for r in rows], [("IDP SMART-31", "photocard")])   # 같은 드라이버 · 종류 하나
        self.assertEqual(rows[0]["alias"].split(", ")[:2], ["포토카드", "photocard"])
        self.assertFalse(emergency.forward_only(self.link))                     # 이 PC 에서 뽑는다
        self.assertEqual([p["printer"] for p in emergency.pending()], ["Office EPSON"])   # 같은 드라이버가 두 종류 — 고른다

    def test_a_choice_settles_the_ambiguous_printer(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        emergency.choose("Office EPSON", "a4", self.cfg)
        self.check()
        self.assertEqual(sorted((r["printer"], r["kind"]) for r in emergency.active_rows()),
                         [("IDP SMART-31", "photocard"), ("Office EPSON", "a4")])
        self.assertEqual(emergency.pending(), [])

    def test_it_turns_off_when_the_central_is_back(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        self.assertTrue(emergency.active_rows())
        self.link.state = "connected"
        with self.assertLogs("app.emergency", "WARNING"):
            self.check()
        self.assertEqual(emergency.active_rows(), [])
        self.assertTrue(emergency.forward_only(self.link))

    def test_a_pc_with_printers_never_uses_it(self):
        self.cfg.set("central_role", "agent")
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        self.assertEqual(emergency.active_rows(), [])

    def test_local_routing_sees_the_emergency_row(self):
        from app import api

        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        with mock.patch.object(api.aliases, "load_rows", return_value=[]), \
                mock.patch.object(api.printing, "printer_exists", return_value=True):
            target, _blob, how = api._route_card(None, "card", None, None, (1200, 1800))
        self.assertEqual((target, how), ("IDP SMART-31", "name"))

    def test_a_printer_pc_sends_row_settings_only_to_a_central_that_knows_and_only_when_changed(self):
        self.cfg.set("central_role", "agent")
        self.cfg.set("printer_rows", [{"alias": "포토카드", "printer": "IDP", "devmode": "QUFBQQ==", "paper": None}])
        printers = [{"name": "IDP", "configured": True}]
        self.link.central_caps = None
        self.assertEqual(self.link._attach_devmodes(printers), (printers, {}))  # 옛 중앙 — 싣지 않는다
        self.link.central_caps = {"emergency-rows"}
        out, carried = self.link._attach_devmodes(printers)
        self.assertEqual(out[0]["devmode"], "QUFBQQ==")
        self.link._devmodes_sent.update(carried)
        out, carried = self.link._attach_devmodes(printers)
        self.assertNotIn("devmode", out[0])                                     # 그대로면 다시 싣지 않는다
        self.assertEqual(carried, {})


if __name__ == "__main__":
    unittest.main()
