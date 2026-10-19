# -*- coding: utf-8 -*-
"""프린터 줄의 [시험] 한 장 (2.10.5) — 같은 기종 여러 대를 종이로 구별한다."""
import unittest

from app import infopage


def row(alias, printer, paper=None):
    if paper:
        return {"alias": alias, "printer": printer, "devmode": "blob",
                "paper": {"name": "", "width_mm": paper[0], "height_mm": paper[1]}}
    return {"alias": alias, "printer": printer, "devmode": None, "paper": None}


class InfoPageTest(unittest.TestCase):
    def info(self, **over):
        base = {"printer": "EPSON L8050 Series (1 복사)", "alias": "", "index": 1,
                "paper": {"name": "A4", "width_mm": 210, "height_mm": 297}, "custom": False,
                "same_size": [], "port": "USB002", "host": "KIOSK1", "central": "꺼짐", "version": "2.10.5",
                "time": "2026-10-19 10:00", "unsaved": False}
        base.update(over)
        return base

    def test_without_an_alias_the_printer_name_is_the_title_and_no_alias_line(self):
        title, lines = infopage.lines(self.info())
        self.assertEqual(title, "EPSON L8050 Series (1 복사)")
        labels = [label for label, _ in lines]
        self.assertNotIn("별칭", labels)
        self.assertIn("윈도우 기본 설정", dict(lines)["용지"])
        self.assertNotIn("크기로 고를 때", labels)   # 속성을 안 정했으면 크기로는 안 골린다

    def test_alias_other_names_and_custom_paper(self):
        title, lines = infopage.lines(self.info(alias="포토카드, card", index=0, custom=True,
                                                paper={"name": "4 x 6", "width_mm": 101.6, "height_mm": 152.4},
                                                same_size=["포토카드2"], unsaved=True))
        got = dict(lines)
        self.assertEqual(title, "포토카드")
        self.assertEqual((got["별칭"], got["다른 이름"]), ("포토카드", "card"))
        self.assertIn("기본 프린터", got["줄"])
        self.assertIn("101.6×152.4mm", got["용지"])
        self.assertIn("포토카드2", got["같은 크기 줄"])
        self.assertIn("주의", got)

    def test_same_size_rows_only_count_rows_with_that_paper_set(self):
        rows = [row("포토카드1", "EPSON", (101.6, 152.4)), row("포토카드2", "EPSON2", (102, 152)),
                row("A4", "HP", (210, 297)), row("", "OLD")]
        self.assertEqual(infopage.same_size_rows(rows, 0), ["포토카드2"])
        self.assertEqual(infopage.same_size_rows(rows, 3), [])

    def test_the_page_has_the_rows_paper_shape(self):
        img = infopage.render(self.info(paper={"name": "4x6", "width_mm": 152.4, "height_mm": 101.6}))
        self.assertEqual(img.size, (1200, 1800))   # 세로로, 300dpi
        img = infopage.render(self.info(paper=None, alias="아주 긴 별칭 " * 5))
        self.assertEqual(img.size, (1240, 1748))   # 모르면 A6
