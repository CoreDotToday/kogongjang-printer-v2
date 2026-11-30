# -*- coding: utf-8 -*-
"""쉬운 기록 (1.0.2, app/events.py) — 화면 [기록] 탭에 나오는 한 줄들."""
import unittest
from unittest import mock

from app import events, printwatch


class FeedTest(unittest.TestCase):
    def test_lines_have_a_time_and_keep_only_the_last_ones(self):
        feed = events.Feed(max_lines=3, clock=lambda: 0)
        for i in range(5):
            feed.add(f"줄 {i}")
        lines = feed.recent(10)
        self.assertEqual([line["text"] for line in lines], ["줄 2", "줄 3", "줄 4"])
        self.assertRegex(lines[0]["time"], r"^\d\d:\d\d$")
        self.assertEqual(feed.since(lines[1]["seq"])[0]["text"], "줄 4")
        self.assertEqual(feed.recent(0), [])

    def test_blank_lines_and_unknown_levels(self):
        feed = events.Feed()
        self.assertIsNone(feed.add("   "))
        self.assertEqual(feed.add("한\n줄", "무엇")["level"], events.INFO)
        self.assertEqual(feed.recent(1)[0]["text"], "한 줄")

    def test_note_takes_a_text_and_level_pair(self):
        with mock.patch.object(events, "feed", events.Feed()):
            events.note(events.printer_ok("EPSON L8050 Series"))
            line = events.feed.recent(1)[0]
        self.assertEqual(line["text"], "다시 정상입니다 (EPSON L8050 Series)")
        self.assertEqual(line["level"], events.OK)


class PlainWordsTest(unittest.TestCase):
    def test_print_lines(self):
        self.assertEqual(events.print_received("EPSON")[0], "증서 1장을 받았습니다 (EPSON)")
        self.assertEqual(events.print_sent("EPSON")[0], "증서 1장을 프린터로 보냈습니다 (EPSON)")
        self.assertEqual(events.print_failed("EPSON")[1], events.BAD)
        self.assertIn("중복", events.print_duplicate()[0])

    def test_reject_reasons_become_plain_words(self):
        cases = {
            "이 프린터는 양면 인쇄를 할 수 없습니다 (EPSON) — 뒷면 없이 보내면 앞면만 찍습니다": "양면",
            "프린터를 찾을 수 없습니다: card (별칭 'card')": "프린터를 찾지 못했습니다",
            "용지 210×297mm 인 프린터 줄이 없습니다 — 줄의 속성(용지)과 다릅니다.": "용지 크기에 맞는 프린터",
            "이름(kind)이 없고 로도 줄을 하나로 정할 수 없습니다 — 프린터 줄에 속성(용지)을 정하거나": "용지 크기에 맞는 프린터",
            "유효한 이미지 파일이 아닙니다.": "그림 파일이 아닙니다",
            "업로드 파일이 너무 큽니다 (최대 50MB)": "파일이 너무 큽니다",
            "인쇄 대기열이 가득 찼습니다 (대기 20건). 잠시 후 다시 시도하세요.": "너무 많이 밀려",
        }
        for detail, expected in cases.items():
            text, level = events.print_rejected(detail)
            self.assertTrue(text.startswith("증서를 받지 않았습니다 — "), text)
            self.assertIn(expected, text, detail)
            self.assertEqual(level, events.BAD)
        self.assertNotIn("Traceback", events.print_rejected("Traceback (most recent call last)")[0])

    def test_printer_problems_drop_technical_words(self):
        self.assertEqual(events.plain_problem(printwatch.USB_PAPER_TEXT), "용지가 없습니다")
        self.assertIn("USB 선이 빠졌습니다", events.plain_problem("연결 안 됨 (이 PC 에 꽂혀 있지 않습니다)"))
        self.assertIn("막힘", events.plain_problem(printwatch.STUCK_TEXT))
        self.assertEqual(events.plain_problem("프린터를 열 수 없습니다 ((1801, 'OpenPrinter', '...'))"),
                         "프린터를 찾을 수 없습니다 (전원 · 선을 확인하세요)")
        self.assertEqual(events.plain_problem("용지 걸림"), "용지 걸림")   # 이미 쉬운 글은 그대로
        self.assertEqual(events.printer_problem("EPSON", "용지가 없습니다"), ("용지가 없습니다 (EPSON)", events.BAD))
        text, level = events.printer_swapped("EPSON L8050 Series", "EPSON L8050 Series (2 복사)")
        self.assertIn("같은 기종의 다른 프린터로 보냅니다 (EPSON L8050 Series → EPSON L8050 Series (2 복사))", text)
        self.assertEqual(level, events.WARN)

    def test_network_changes(self):
        wifi = {"type": "wifi", "label": "Wi-Fi", "ssid": "imaum-5G"}
        lan = {"type": "lan", "label": "유선 LAN"}
        offline = {"type": "offline", "label": "연결 없음"}
        self.assertEqual(events.network_changed(None, wifi), ("인터넷: Wi-Fi imaum-5G 로 연결되어 있습니다", events.INFO))
        self.assertIsNone(events.network_changed(wifi, dict(wifi)))
        self.assertIsNone(events.network_changed(wifi, {"type": "unknown"}))
        self.assertEqual(events.network_changed(wifi, offline)[1], events.BAD)
        self.assertEqual(events.network_changed(offline, lan), ("인터넷이 다시 연결되었습니다 (유선(랜선))", events.OK))
        self.assertIn("유선", events.network_changed(wifi, lan)[0])

    def test_update_lines(self):
        self.assertEqual(events.update_downloaded("v1.0.3")[0], "새 판 v1.0.3 을 받았습니다 — 다음에 켤 때 바뀝니다")
        self.assertEqual(events.update_swapping("v1.0.3")[1], events.WARN)
        self.assertEqual(events.update_downloaded("v1.0.3", "오늘 밤 22시 이후나 다음에 켤 때 바뀝니다")[0],
                         "새 판 v1.0.3 을 받았습니다 — 오늘 밤 22시 이후나 다음에 켤 때 바뀝니다")
        self.assertEqual(events.update_night("v1.0.3"),
                         ("밤 시간이라 새 판 v1.0.3 으로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다", events.WARN))
        self.assertEqual(events.update_applied("1.0.3")[1], events.OK)


class KioskStateTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(events, "feed", events.Feed())
        patcher.start()
        self.addCleanup(patcher.stop)
        events._kiosk_open = None
        self.addCleanup(setattr, events, "_kiosk_open", None)

    def texts(self):
        return [line["text"] for line in events.feed.recent(10)]

    def test_opened_then_closed_is_written_once_each(self):
        events.kiosk_state(False)                # 켤 때 — 떠 있지 않음은 적지 않는다
        events.kiosk_state(True, opened=True)
        events.kiosk_state(True)                 # 지켜보기가 다시 봐도 그대로
        events.kiosk_state(False)                # /close-kiosk
        events.kiosk_state(False)                # 지켜보기가 또 봐도 한 번만
        self.assertEqual(self.texts(), ["키오스크 화면을 열었습니다", "키오스크 화면이 닫혔습니다"])

    def test_a_window_left_from_before_is_noticed(self):
        events.kiosk_state(True)
        self.assertEqual(self.texts(), ["키오스크 화면이 떠 있습니다"])


class PrintWatchWritesPlainLinesTest(unittest.TestCase):
    def test_problem_and_recovery(self):
        watch = printwatch.PrintWatch(lambda: ["EPSON"], lambda: [])
        with mock.patch.object(events, "feed", events.Feed()):
            watch._log_change({"printer": "EPSON", "problem": printwatch.USB_PAPER_TEXT, "queued": 0})
            watch._log_change({"printer": "EPSON", "problem": printwatch.USB_PAPER_TEXT, "queued": 0})
            watch._log_change({"printer": "EPSON", "problem": "", "queued": 0})
            lines = events.feed.recent(10)
        self.assertEqual([(line["text"], line["level"]) for line in lines],
                         [("용지가 없습니다 (EPSON)", events.BAD), ("다시 정상입니다 (EPSON)", events.OK)])


if __name__ == "__main__":
    unittest.main()
