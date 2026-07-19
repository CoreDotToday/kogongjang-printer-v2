# -*- coding: utf-8 -*-
import unittest

from app.changelog import CHANGELOG, parse_change


class ParseChangeTest(unittest.TestCase):
    def test_tagged_change(self):
        self.assertEqual(parse_change("[추가] 새 기능"), ("추가", "새 기능"))

    def test_untagged_change(self):
        self.assertEqual(parse_change("그냥 설명"), (None, "그냥 설명"))

    def test_bracket_not_at_start(self):
        self.assertEqual(parse_change("설명 [참고] 포함"), (None, "설명 [참고] 포함"))

    def test_changelog_shape(self):
        # (버전, 날짜, 변경 목록) 튜플 리스트여야 한다
        for version, date, changes in CHANGELOG:
            self.assertIsInstance(version, str)
            self.assertIsInstance(date, str)
            self.assertIsInstance(changes, list)


if __name__ == "__main__":
    unittest.main()
