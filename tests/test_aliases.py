# -*- coding: utf-8 -*-
"""aliases 모듈 — 프린터 줄(별칭·프린터·속성)의 정리·해석·검증 (순수 로직)."""
import unittest

from app import aliases

LABEL, PHOTO, CARD = "EPSON CW-C6540A", "EPSON L8050 Series", "IDP SMART-32 Card Printer"
PAPER_SMALL = {"width_mm": 108.0, "height_mm": 152.4}
PAPER_LARGE = {"width_mm": 202.0, "height_mm": 144.0}

ROWS = [
    {"alias": "", "printer": PHOTO, "devmode": "DEFAULT", "paper": {"width_mm": 101.6, "height_mm": 152.4}},
    {"alias": "라벨-소", "printer": LABEL, "devmode": "SMALL", "paper": PAPER_SMALL},
    {"alias": "라벨-대", "printer": LABEL, "devmode": "LARGE", "paper": PAPER_LARGE},
    {"alias": "Card", "printer": CARD, "devmode": None, "paper": None},
]


def config(**values):
    return lambda key, default=None: values.get(key, default)


class NormalizeRowsTest(unittest.TestCase):
    def test_keeps_valid_rows_and_strips(self):
        rows = aliases.normalize_rows([{"alias": " 라벨용 ", "printer": f" {LABEL} ", "devmode": "X", "paper": PAPER_SMALL}])
        self.assertEqual(rows, [{"alias": "라벨용", "printer": LABEL, "devmode": "X", "paper": PAPER_SMALL}])

    def test_first_row_may_be_empty_but_others_need_a_printer(self):
        rows = aliases.normalize_rows([{}, {"alias": "x"}, {"alias": "y", "printer": LABEL}, "junk", 5])
        self.assertEqual([(r["alias"], r["printer"]) for r in rows], [("", ""), ("y", LABEL)])

    def test_paper_without_devmode_is_dropped(self):
        """속성이 없는 줄에 용지 정보만 남아 있으면 버린다 — 그 줄은 Windows 기본 설정으로 인쇄된다."""
        rows = aliases.normalize_rows([{"printer": LABEL, "devmode": "", "paper": PAPER_SMALL},
                                       {"alias": "a", "printer": LABEL, "devmode": 5, "paper": PAPER_SMALL}])
        self.assertEqual([(r["devmode"], r["paper"]) for r in rows], [(None, None), (None, None)])

    def test_non_list_is_empty(self):
        for raw in (None, {}, "rows", 5):
            self.assertEqual(aliases.normalize_rows(raw), [], repr(raw))


class LoadRowsTest(unittest.TestCase):
    def test_always_has_a_first_row(self):
        self.assertEqual(aliases.load_rows(config()), [{"alias": "", "printer": "", "devmode": None, "paper": None}])
        self.assertEqual(aliases.load_rows(config(printer=PHOTO))[0]["printer"], PHOTO)

    def test_saved_rows_are_restored(self):
        rows = aliases.load_rows(config(printer=PHOTO, printer_rows=ROWS))
        self.assertEqual(rows, ROWS)

    def test_printer_key_wins_and_drops_stale_properties(self):
        """기존 키 printer와 첫 줄이 어긋나면 printer를 따르고, 프린터가 바뀐 것이므로 속성은 버린다."""
        rows = aliases.load_rows(config(printer=LABEL, printer_rows=ROWS))
        self.assertEqual(rows[0], {"alias": "", "printer": LABEL, "devmode": None, "paper": None})
        self.assertEqual(rows[1:], ROWS[1:])


class ResolveTest(unittest.TestCase):
    def test_alias_maps_to_its_row(self):
        printer, row, alias = aliases.resolve("라벨-소", ROWS)
        self.assertEqual((printer, row["devmode"], alias), (LABEL, "SMALL", "라벨-소"))

    def test_same_printer_different_aliases_have_separate_properties(self):
        self.assertEqual(aliases.resolve("라벨-소", ROWS)[1]["devmode"], "SMALL")
        self.assertEqual(aliases.resolve("라벨-대", ROWS)[1]["devmode"], "LARGE")

    def test_alias_is_case_insensitive_and_trimmed(self):
        printer, row, alias = aliases.resolve("  card ", ROWS)
        self.assertEqual((printer, row["devmode"], alias), (CARD, None, "Card"))

    def test_real_printer_name_uses_topmost_row_for_that_printer(self):
        """별칭이 아닌 값은 실제 프린터 이름 — 기존 방식 유지. 속성은 그 프린터를 쓰는 맨 위 줄의 것."""
        printer, row, alias = aliases.resolve(LABEL, ROWS)
        self.assertEqual((printer, row["devmode"], alias), (LABEL, "SMALL", None))

    def test_real_printer_name_prefers_the_row_without_alias(self):
        """별칭을 비운 줄은 프린터 이름이 곧 줄 이름이다 — 같은 프린터의 별칭 붙은 줄이 위에 있어도 그 줄을 쓴다."""
        rows = [
            {"alias": "라벨-소", "printer": LABEL, "devmode": "SMALL", "paper": PAPER_SMALL},
            {"alias": "", "printer": LABEL, "devmode": "PLAIN", "paper": PAPER_LARGE},
        ]
        printer, row, alias = aliases.resolve(LABEL, rows)
        self.assertEqual((printer, row["devmode"], alias), (LABEL, "PLAIN", None))
        self.assertEqual(aliases.resolve("라벨-소", rows)[1]["devmode"], "SMALL")

    def test_unknown_name_passes_through_without_row(self):
        self.assertEqual(aliases.resolve("다른 프린터", ROWS), ("다른 프린터", None, None))

    def test_empty_request_means_default_printer(self):
        for name in (None, "", "   ", 5):
            self.assertEqual(aliases.resolve(name, ROWS), (None, None, None), repr(name))

    def test_first_row_for(self):
        self.assertEqual(aliases.first_row_for(PHOTO, ROWS)["devmode"], "DEFAULT")
        self.assertIsNone(aliases.first_row_for("없는 프린터", ROWS))
        self.assertIsNone(aliases.first_row_for("", [{"alias": "", "printer": "", "devmode": None, "paper": None}]))


class DescribeAllTest(unittest.TestCase):
    def test_rows_are_keyed_by_alias_or_printer_name(self):
        """별칭을 비운 줄은 Windows 프린터 이름으로 불린다 ('… (복사 1)' 등) — 그대로 printer 값으로 쓸 수 있다."""
        self.assertEqual(aliases.describe_all(ROWS), {
            PHOTO: {"printer": PHOTO, "custom_settings": True, "paper": {"width_mm": 101.6, "height_mm": 152.4}},
            "라벨-소": {"printer": LABEL, "custom_settings": True, "paper": PAPER_SMALL},
            "라벨-대": {"printer": LABEL, "custom_settings": True, "paper": PAPER_LARGE},
            "Card": {"printer": CARD, "custom_settings": False, "paper": None},
        })

    def test_custom_settings_follow_devmode_not_paper(self):
        """속성은 지정했는데 용지 조회가 실패해 paper가 비어 있어도 custom_settings는 True다."""
        rows = [{"alias": "x", "printer": LABEL, "devmode": "SET", "paper": None}]
        self.assertEqual(aliases.describe_all(rows)["x"], {"printer": LABEL, "custom_settings": True, "paper": None})

    def test_empty_first_row_is_left_out(self):
        self.assertEqual(aliases.describe_all([{"alias": "", "printer": "", "devmode": None, "paper": None}]), {})

    def test_same_model_printers_without_aliases(self):
        """같은 기종 두 대 — Windows가 나눠 준 이름만으로 구분된다."""
        copy = PHOTO + " (복사 1)"
        rows = aliases.normalize_rows([{"printer": PHOTO}, {"printer": copy}])
        self.assertEqual(list(aliases.describe_all(rows)), [PHOTO, copy])
        self.assertEqual(aliases.resolve(copy, rows)[1], rows[1])


class ValidateTest(unittest.TestCase):
    INSTALLED = [LABEL, PHOTO]

    def test_valid(self):
        self.assertIsNone(aliases.validate([("라벨용", LABEL), ("감사장용", PHOTO)], self.INSTALLED))
        self.assertIsNone(aliases.validate([], self.INSTALLED))

    def test_alias_is_optional(self):
        """별칭을 비우면 프린터 이름이 줄 이름이 된다."""
        self.assertIsNone(aliases.validate([("  ", LABEL), ("", PHOTO)], self.INSTALLED))

    def test_missing_printer(self):
        self.assertIn("프린터를 선택", aliases.validate([("라벨용", "")], self.INSTALLED))
        self.assertIn("프린터를 선택", aliases.validate([("", "")], self.INSTALLED))

    def test_same_printer_twice_needs_an_alias(self):
        """줄 이름이 같아지면 요청이 어느 줄인지 구분할 수 없다 — 한쪽에 별칭을 붙이면 된다."""
        self.assertIn("이미 있습니다", aliases.validate([("", LABEL), ("", LABEL)], self.INSTALLED))
        self.assertIsNone(aliases.validate([("", LABEL), ("라벨-소", LABEL)], self.INSTALLED))

    def test_printers_may_share_an_alias(self):
        """같은 용도의 프린터 여러 대 — 'photo' · 'photo' (2.10.11). 같은 프린터에 같은 별칭 두 줄만 안 된다."""
        self.assertIsNone(aliases.validate([("Card", "a"), ("card", "b")], self.INSTALLED))
        self.assertIn("이미 있습니다", aliases.validate([("photo", "a"), ("Photo", "a")], self.INSTALLED))

    def test_a_shared_alias_names_a_group(self):
        rows = aliases.normalize_rows([{"alias": "photo", "printer": LABEL}, {"alias": "plan", "printer": PHOTO},
                                       {"alias": "Photo", "printer": PHOTO + " (복사 1)"}])
        self.assertEqual([r["printer"] for r in aliases.find_rows("photo", rows)], [LABEL, PHOTO + " (복사 1)"])
        self.assertEqual([r["printer"] for r in aliases.find_rows("plan", rows)], [PHOTO])
        self.assertEqual(aliases.find_rows("없음", rows), [])
        self.assertEqual(list(aliases.describe_all(rows)), ["photo", "plan"])     # 사이트에는 이름마다 하나 (맨 위 줄)
        self.assertEqual(aliases.describe_all(rows)["photo"]["printer"], LABEL)

    def test_alias_must_not_shadow_a_real_printer(self):
        """별칭이 실제 프린터 이름과 같으면 그 프린터를 이름으로 지정할 수 없게 된다."""
        message = aliases.validate([("epson l8050 series", LABEL)], self.INSTALLED)
        self.assertIn("실제 프린터 이름", message)

    def test_too_long(self):
        self.assertIn("이내", aliases.validate([("가" * (aliases.MAX_ALIAS_LENGTH + 1), "p")], self.INSTALLED))


if __name__ == "__main__":
    unittest.main()
