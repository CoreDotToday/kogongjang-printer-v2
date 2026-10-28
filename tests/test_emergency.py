# -*- coding: utf-8 -*-
"""비상용 줄 (개편 C, 16-12).

- 넘기기만 하는 PC 가 중앙 PC 프린터 설정 사본을 들고 있다가, 중앙이 3분 넘게 안 닿을 때 같은 드라이버의 프린터가 이 PC 에 있으면 켠다
  (그 드라이버의 종류가 하나면 저절로, 여럿이면 화면에서 고른 것) — 중앙이 돌아오면 끈다
- 켜져 있는 동안 이 PC 는 '넘기기만' 이 아니다 (이 PC 에서 뽑는다), 줄 고르기에 비상용 줄이 들어간다
- 프린터를 가진 PC 는 중앙의 드라이버 설정(중앙 지시 인쇄가 쓰는 것)을 그 기능을 아는 중앙에만, 바뀌었을 때만 싣는다
"""
import os
import tempfile
import time
import unittest
from unittest import mock

from app import central, emergency, ledger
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
        self.plugged = set(self.drivers)                                        # 꽂혀 있는 프린터 (C 재검증)
        self.papers = {}
        base = mock.patch.object(emergency.devmode, "default_devmode", return_value=b"default")   # 이 PC 드라이버의 기본 설정
        base.start()
        self.addCleanup(base.stop)
        self.addCleanup(lambda: emergency.check(None, self.cfg))

    def down(self, seconds):
        self.link.state = "disconnected"
        self.link._last_ok = time.monotonic() - seconds

    def check(self):
        emergency.check(self.link, self.cfg, local=list(self.drivers), driver_of=self.drivers.get,
                        connected=self.plugged.__contains__, papers_of=lambda name: self.papers.get(name, []))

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

    def test_a_printer_pc_sends_the_central_driver_settings_only_to_a_central_that_knows_and_only_when_changed(self):
        self.cfg.set("central_role", "agent")
        # 프린터 줄의 속성은 싣지 않는다 — 중앙 지시 인쇄가 쓰는 중앙의 드라이버 설정만 (2.10.11)
        self.cfg.set("printer_rows", [{"alias": "포토카드", "printer": "IDP", "devmode": "Uk9XUk9X", "paper": None}])
        self.cfg.set(central.KEY_DRIVER, {"IDP": "QUFBQQ=="})
        printers = [{"name": "IDP", "configured": True}, {"name": "OTHER", "configured": False}]
        self.link.central_caps = None
        self.assertEqual(self.link._attach_devmodes(printers), (printers, {}))  # 그 기능을 모르는 중앙 — 싣지 않는다
        self.link.central_caps = {"emergency-rows"}
        out, carried = self.link._attach_devmodes(printers)
        self.assertEqual(out[0]["devmode"], "QUFBQQ==")
        self.assertNotIn("devmode", out[1])                                     # 설정이 없는 프린터
        self.link._devmodes_sent.update(carried)
        out, carried = self.link._attach_devmodes(printers)
        self.assertNotIn("devmode", out[0])                                     # 그대로면 다시 싣지 않는다
        self.assertEqual(carried, {})
        central.forget_central_driver(self.cfg, "IDP")                          # 대시보드에서 지웠다
        out, carried = self.link._attach_devmodes(printers)
        self.assertEqual(out[0]["devmode"], "")                                 # 한 번 빈 값 — 중앙의 사본도 지우게
        self.link._devmodes_sent.update(carried)
        out, carried = self.link._attach_devmodes(printers)
        self.assertNotIn("devmode", out[0])                                     # 그 뒤로는 싣지 않는다

    def test_the_central_pcs_driver_settings_are_used_as_they_are(self):
        # 중앙 인쇄와 같은 차례 (2.10.11) — 이 PC 드라이버에서 쓸 수 있는 설정이면 용지를 덮지 않는다
        bundle = dict(BUNDLE, printers=[dict(BUNDLE["printers"][0], devmode=emergency.devmode.encode(b"central-pc"))])
        emergency.keep(self.cfg, bundle)
        self.papers = {"IDP SMART-31": [{"name": "4x6", "id": 256, "width_mm": 101.6, "height_mm": 152.4}]}
        self.down(emergency.EMERGENCY_AFTER + 1)
        with mock.patch.object(emergency.devmode, "validated", return_value=b"merged"), \
                mock.patch.object(emergency.devmode, "with_paper") as paper:
            self.check()
        paper.assert_not_called()
        self.assertEqual(emergency.devmode.decode(emergency.active_rows()[0]["devmode"]), b"merged")


class EmergencyRecheckTest(unittest.TestCase):
    """C 재검증 — 유령 큐 · 중앙이 돌아왔는데 그 종류 프린터가 없음 · 맞는 줄이 없는 장 · 용지 · 보정 · 맡긴 장 되찾기."""

    setUp, down, check = EmergencyTest.setUp, EmergencyTest.down, EmergencyTest.check

    def test_a_queue_whose_printer_is_not_plugged_in_is_not_used(self):
        self.plugged.discard("IDP SMART-31")                                    # USB 를 뽑아도 윈도우에 남는 큐
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        self.assertEqual(emergency.active_rows(), [])

    def test_it_stays_on_while_the_central_cannot_print_that_kind_and_forgets_the_choice_after(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        emergency.choose("Office EPSON", "a4", self.cfg)
        self.check()
        self.assertEqual(sorted(emergency.active_kinds()), ["a4", "photocard"])
        self.link.state = "connected"
        self.link._last_ok = time.monotonic()
        self.link.kinds_ready = {"a4"}                                          # 포토카드 프린터는 이 PC 로 옮겨 꽂았다
        self.check()
        self.assertEqual(emergency.active_kinds(), ["photocard"])               # 중앙이 뽑을 수 있는 종류는 다시 넘긴다
        self.plugged.add("New Printer")
        self.drivers["New Printer"] = "EPSON X"
        self.check()
        self.assertEqual(emergency.active_kinds(), ["photocard"])               # 닿는 동안 새로 켜지 않는다
        self.link.kinds_ready = {"a4", "photocard"}
        with self.assertLogs("app.emergency", "WARNING"):
            self.check()
        self.assertEqual(emergency.active_rows(), [])
        self.assertEqual(self.cfg.get(emergency.KEY_CHOICE), {})                # 고른 종류는 이번 일에만

    def test_a_brief_gap_while_kept_on_does_not_turn_it_off(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        self.link.kinds_ready = set()
        self.down(20)                                                           # 잠깐 닿았다가 다시 끊김
        self.check()
        self.assertEqual(emergency.active_kinds(), ["photocard"])

    def test_a_card_the_emergency_row_does_not_fit_stays_forward_only(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        self.assertFalse(emergency.forward_only(self.link, "card", None, None))
        self.assertFalse(emergency.forward_only(self.link, None, "102", "152"))
        self.assertTrue(emergency.forward_only(self.link, None, "210", "297"))  # A4 — 이 PC 의 기본 프린터로 내보내지 않는다
        self.assertTrue(emergency.forward_only(self.link, "plan", None, None))

    def test_the_central_pcs_paper_and_offset_come_along(self):
        bundle = dict(BUNDLE, printers=[dict(BUNDLE["printers"][0], offset=[12, -4])])
        emergency.keep(self.cfg, bundle)
        self.papers = {"IDP SMART-31": [{"name": "A4", "id": 9, "width_mm": 210, "height_mm": 297},
                                        {"name": "4x6", "id": 256, "width_mm": 101.6, "height_mm": 152.4}]}
        self.down(emergency.EMERGENCY_AFTER + 1)
        with mock.patch.object(emergency.devmode, "default_devmode", return_value=b"base") as base, \
                mock.patch.object(emergency.devmode, "with_paper", return_value=b"with-4x6") as paper:
            self.check()
            self.check()                                                        # 다음 확인은 그대로 (드라이버를 다시 깨우지 않는다)
        base.assert_called_once_with("IDP SMART-31")
        paper.assert_called_once_with(b"base", 256, "4x6")
        row = emergency.active_rows()[0]
        self.assertEqual(emergency.devmode.decode(row["devmode"]), b"with-4x6")
        self.assertEqual(emergency.offset_for("IDP SMART-31"), (12, -4))
        self.assertIsNone(emergency.offset_for("PDF"))

    def test_a_driver_without_that_paper_name_is_matched_by_the_kinds_size(self):
        self.papers = {"IDP SMART-31": [{"name": "CR80", "id": 3, "width_mm": 54, "height_mm": 86},
                                        {"name": "4x6 (10x15cm)", "id": 7, "width_mm": 152.4, "height_mm": 101.6}]}
        self.down(emergency.EMERGENCY_AFTER + 1)
        with mock.patch.object(emergency.devmode, "with_paper", return_value=b"p") as paper:
            self.check()
        paper.assert_called_once_with(b"default", 7, "4x6 (10x15cm)")
        self.assertEqual(emergency.active_rows()[0]["paper"]["name"], "4x6 (10x15cm)")

    def test_entrusted_cards_can_use_the_emergency_row(self):
        from app import entrusted, outbox

        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        box = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        box.note("k1", {"state": "sent", "print_no": 1, "central_id": "C1", "kind": "photocard", "site_kind": "card",
                        "size_mm": "102x152", "last_status": "queued"})
        box.keep_image("k1", b"img")
        with mock.patch.object(entrusted.aliases, "load_rows", return_value=[]), \
                mock.patch.object(entrusted, "OUTAGE", 1.0), \
                mock.patch("app.printing.printer_exists", return_value=True):
            offered = entrusted.offer(box, self.link)
        self.assertEqual([(c["print_no"], c["fits"]) for c in offered], [(1, True)])   # 예전엔 '맞는 줄 없음' 으로 잠겼다

    def test_the_heartbeat_says_what_it_prints_and_reads_the_ready_kinds_first(self):
        self.down(emergency.EMERGENCY_AFTER + 1)
        self.check()
        sent = {}

        class Client:
            target = "http://c"

            def post_json(self, path, payload, timeout=None):
                sent.update(payload)
                return {"kinds_ready": ["a4"]}

        self.link.client = Client()
        self.link.host = "FWD"
        noted = []
        real_note = self.link._note
        self.link._note = lambda ok: noted.append(set(self.link.kinds_ready or ())) or real_note(ok)
        with mock.patch.object(self.link, "_check_session"), mock.patch.object(self.link, "_send_withdrawals"):
            self.link.heartbeat_once()
        self.assertEqual(sent["emergency_kinds"], ["photocard"])
        self.assertEqual(noted, [{"a4"}])                                       # '닿음' 을 적을 때 이미 새 답


if __name__ == "__main__":
    unittest.main()
