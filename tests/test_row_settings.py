# -*- coding: utf-8 -*-
"""중앙에서 정한 프린터 설정이 이 PC 의 프린터 줄에 적히고, 중앙을 바꾸면 새 중앙에 그대로 알린다 (B4).

사용자 결정 (2026-10-21): 중앙에서 정한 것은 코어닷프린트 줄에 저절로 적히고 새 중앙은 줄에서 가져온다. 줄이 아닌 프린터는
중앙의 [줄로 만들기] 로 줄을 만든다. 그리고 바꾸기 전 점검 — 다른 중앙의 키로 바꿀 때 보낼 줄에 장이 있으면 묻는다.
"""
import unittest
from unittest import mock

from app import aliases, central


class FakeConfig:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


ROW = {"by": "ABCD", "kind": "photocard", "kind_label": "포토카드", "kind_paper_mm": [101.6, 152.4],
       "kind_image_px": [1200, 1800], "paper": "4x6", "offset": [3, -2], "label": "포토-1"}


def link_with(config, printers=None, reply=None):
    link = central.CentralLink(config, mock.Mock(report=lambda: printers or []))
    link.client = mock.Mock(target="http://c")
    link.client.post_json.return_value = reply if reply is not None else {}
    link._local_ip = lambda: ""
    return link


class ApplyRowsTest(unittest.TestCase):
    def test_the_central_writes_its_settings_into_the_rows(self):
        config = FakeConfig()
        events = []
        link = link_with(config, reply={"central": "ABCD", "rows": {"IDP": dict(ROW, extra="버림")}, "make_rows": []})
        link.on_event = lambda kind, value: events.append(kind)
        with self.assertLogs("app.central", "INFO") as logs:
            self.assertTrue(link.heartbeat_once())
        self.assertEqual(config.get(central.KEY_ROW_SETTINGS), {"IDP": ROW})   # 모르는 칸은 버린다
        self.assertIn("rows", events)
        self.assertTrue(any("IDP" in line and "포토카드" in line for line in logs.output))
        # 같은 것을 다시 받으면 다시 적지 않는다 (로그도 없음)
        events.clear()
        link.heartbeat_once()
        self.assertNotIn("rows", events)

    def test_an_old_central_without_a_reply_body_changes_nothing(self):
        config = FakeConfig()
        link = link_with(config, reply={})
        link.heartbeat_once()
        self.assertIsNone(config.get(central.KEY_ROW_SETTINGS))

    def test_bad_shapes_are_not_stored(self):
        self.assertIsNone(central.clean_row_settings("포토카드"))
        clean = central.clean_row_settings({"kind": 3, "offset": ["a", 1], "kind_paper_mm": [1]})
        self.assertEqual((clean["kind"], clean["offset"], clean["kind_paper_mm"]), ("", None, []))

    def test_the_heartbeat_tells_any_central_what_was_written_into_each_row(self):
        """중앙을 다른 PC 로 바꾸면 새 중앙이 이것으로 시작한다 — 줄인 프린터만 싣는다."""
        config = FakeConfig(**{central.KEY_ROW_SETTINGS: {"IDP": ROW, "PDF": ROW}})
        printers = [{"name": "IDP", "configured": True}, {"name": "PDF", "configured": False}]
        link = link_with(config, printers=printers)
        link.heartbeat_once()
        sent = link.client.post_json.call_args_list[0][0][1]["printers"]
        self.assertEqual(sent[0]["row_settings"], ROW)
        self.assertNotIn("row_settings", sent[1])

    def test_this_program_says_it_writes_rows(self):
        self.assertIn("row-settings", central.CAPS)


class MakeRowTest(unittest.TestCase):
    def test_without_a_screen_the_row_goes_straight_into_the_settings(self):
        config = FakeConfig(printer="IDP", printer_rows=[{"alias": "", "printer": "IDP"}])
        link = link_with(config, reply={"rows": {"EPSON": dict(ROW, kind="sticker", kind_label="스티커")},
                                        "make_rows": ["EPSON"]})
        link.heartbeat_once()
        rows = config.get("printer_rows")
        self.assertEqual([(r["alias"], r["printer"]) for r in rows], [("", "IDP"), ("스티커", "EPSON")])
        link.heartbeat_once()   # 중앙이 다시 보내도 (30초 안) 한 번만
        self.assertEqual(len(config.get("printer_rows")), 2)

    def test_with_a_screen_the_screen_adds_the_row(self):
        config = FakeConfig()
        link = link_with(config, reply={"make_rows": ["EPSON"]})
        asked = []
        link.make_row = lambda printer, alias: asked.append((printer, alias))
        link.heartbeat_once()
        self.assertEqual(asked, [("EPSON", "")])
        self.assertIsNone(config.get("printer_rows"))

    def test_add_row_shares_the_kind_name_and_respects_the_limit(self):
        rows = [{"alias": "", "printer": "IDP", "devmode": None, "paper": None},
                {"alias": "포토카드", "printer": "HITI", "devmode": None, "paper": None}]
        self.assertIsNone(aliases.add_row(rows, "IDP", "스티커"))               # 이미 줄이 있다
        added = aliases.add_row(rows, "EPSON", "포토카드")                       # 같은 종류의 다른 프린터 — 같은 별칭으로 (2.10.11)
        self.assertEqual((added[-1]["alias"], added[-1]["printer"]), ("포토카드", "EPSON"))
        shadow = aliases.add_row(rows, "EPSON", "HITI", installed_printers=["HITI", "EPSON"])
        self.assertEqual(shadow[-1]["alias"], "")                               # 실제 프린터 이름과 같은 별칭 → 별칭 없이
        full = [{"alias": f"p{i}", "printer": f"P{i}", "devmode": None, "paper": None} for i in range(aliases.MAX_ROWS)]
        self.assertIsNone(aliases.add_row(full, "NEW", "스티커"))


class KeyChangeTest(unittest.TestCase):
    """바꾸기 전 점검 — 보낼 줄의 장은 지금 중앙이 받았을 수도 있다. 다른 중앙으로 가면 두 장이 될 수 있다.
    숫자 4자리 키에는 중앙 ID 가 없어 같은 중앙의 새 키인지 알 수 없다 — 장이 있으면 묻는다 (같은 중앙이면 그대로 보낸다)."""

    def test_a_new_key_with_cards_waiting_asks(self):
        message = central.key_change_warning("4821", "7350", "ABCD", 3)
        self.assertIn("3장", message)
        self.assertIn("ABCD", message)
        # 하는 대로 말한다 — 다른 중앙이면 그 장들은 새 중앙으로 가지 않고 '모름' 으로 남는다 (_send_held), 같은 중앙이면 그대로
        self.assertIn("보내지 않", message)
        self.assertIn("같은 중앙에서 키만 바꾼 것이면 그대로 보냅니다", message)

    def test_no_question_when_nothing_waits_or_the_key_is_the_same(self):
        self.assertIsNone(central.key_change_warning("4821", "7350", "ABCD", 0))
        self.assertIsNone(central.key_change_warning("4821", "48 21", "ABCD", 3))     # 같은 키
        self.assertIsNone(central.key_change_warning("", "7350", "", 3))              # 붙은 중앙이 없었다
        self.assertIsNone(central.key_change_warning("4821", "", "ABCD", 3))          # 키를 지움 — 지금 중앙에 그대로

    def test_a_pc_that_joined_by_code_uses_the_central_it_is_on(self):
        self.assertIsNotNone(central.key_change_warning("", "7350", "ABCD", 1))


if __name__ == "__main__":
    unittest.main()
