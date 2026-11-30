# -*- coding: utf-8 -*-
"""줄에 적힌 프린터 대기열 → 지금 쓸 대기열 (1.0.3, app/livequeue.py). 윈도우 대기열 · USB 꽂힘은 가짜로."""
import unittest
from unittest import mock

from app import events, livequeue
from app.livequeue import AMBIGUOUS, AS_IS, NONE, SWAPPED, base_name, pick

EPSON = "EPSON L8050 Series"
EPSON_2 = "EPSON L8050 Series (2 복사)"
EPSON_1 = "EPSON L8050 Series (1 복사)"
DRIVER = "EPSON L8050 Series"


def q(name, port, driver=DRIVER):
    return {"name": name, "port": port, "driver": driver}


# 현장 PC(MINIPC-X3E9A, 2026-11-30) 그대로 — (2 복사) 만 꽂혀 있다
SITE = [q(EPSON_2, "USB006"), q(EPSON_1, "USB003"), q(EPSON, "USB002"),
        q("Evolis Agilia", "USB001", "Evolis Agilia"), q("IDP SMART-32 Card Printer", "USB004", "IDP SMART-32"),
        q("Microsoft Print to PDF", "PORTPROMPT:", "Microsoft Print To PDF")]
SITE_PRESENCE = {"USB006": True, "USB003": False, "USB002": False, "USB001": False, "USB004": False}


class PickTest(unittest.TestCase):
    def test_a_plugged_row_is_kept(self):
        self.assertEqual(pick(EPSON_2, SITE, SITE_PRESENCE), (EPSON_2, AS_IS))

    def test_an_unplugged_row_goes_to_the_one_plugged_queue_of_the_same_driver(self):
        self.assertEqual(pick(EPSON, SITE, SITE_PRESENCE), (EPSON_2, SWAPPED))
        self.assertEqual(pick(EPSON_1, SITE, SITE_PRESENCE), (EPSON_2, SWAPPED))

    def test_a_deleted_queue_is_found_by_its_base_name(self):
        self.assertEqual(pick("EPSON L8050 Series (3 복사)", SITE, SITE_PRESENCE), (EPSON_2, SWAPPED))
        queues = [q("X (2 복사)", "USB006", "다른 드라이버")]
        self.assertEqual(pick("X (3 복사)", queues, {"USB006": True}), ("X (2 복사)", SWAPPED))

    def test_another_driver_is_not_picked(self):
        queues = [q(EPSON, "USB002"), q("Canon SELPHY", "USB006", "Canon SELPHY")]
        self.assertEqual(pick(EPSON, queues, {"USB002": False, "USB006": True}), (EPSON, NONE))
        self.assertEqual(pick("Evolis Agilia", SITE, SITE_PRESENCE), ("Evolis Agilia", NONE))

    def test_two_plugged_candidates_are_ambiguous(self):
        queues = [q(EPSON, "USB002"), q(EPSON_1, "USB003"), q(EPSON_2, "USB006")]
        presence = {"USB002": False, "USB003": True, "USB006": True}
        self.assertEqual(pick(EPSON, queues, presence), (EPSON, AMBIGUOUS))

    def test_a_queue_another_row_uses_is_left_out(self):
        self.assertEqual(pick(EPSON, SITE, SITE_PRESENCE, taken={EPSON_2}), (EPSON, NONE))

    def test_taken_settles_an_ambiguous_pick(self):
        queues = [q(EPSON, "USB002"), q(EPSON_1, "USB003"), q(EPSON_2, "USB006")]
        presence = {"USB002": False, "USB003": True, "USB006": True}
        self.assertEqual(pick(EPSON, queues, presence, taken={EPSON_1}), (EPSON_2, SWAPPED))

    def test_ports_that_are_not_usb_are_kept(self):
        for port in ("IP_192.168.0.10", "WSD-5f1c2a3b-0000-4b4f-9a7e-0123456789ab", "PORTPROMPT:"):
            queues = [q("P", port), q("P (2 복사)", "USB006")]
            self.assertEqual(pick("P", queues, {"USB006": True}), ("P", AS_IS), port)
        self.assertEqual(pick("Microsoft Print to PDF", SITE, SITE_PRESENCE), ("Microsoft Print to PDF", AS_IS))

    def test_no_presence_is_not_judged(self):
        self.assertEqual(pick(EPSON, SITE, {}), (EPSON, AS_IS))     # 맥 · 조회 실패
        self.assertEqual(pick("", SITE, SITE_PRESENCE), ("", AS_IS))

    def test_a_pooled_port_with_one_plugged_is_kept(self):
        queues = [q(EPSON, "USB001,USB002"), q(EPSON_2, "USB006")]
        self.assertEqual(pick(EPSON, queues, {"USB001": False, "USB002": True, "USB006": True}), (EPSON, AS_IS))

    def test_port_case_does_not_matter(self):
        queues = [q(EPSON, "usb002"), q(EPSON_2, "usb006")]
        self.assertEqual(pick(EPSON, queues, {"USB002": False, "USB006": True}), (EPSON_2, SWAPPED))
        self.assertEqual(pick(EPSON_2, queues, {"USB002": False, "USB006": True}), (EPSON_2, AS_IS))


class BaseNameTest(unittest.TestCase):
    def test_copy_tags_are_dropped(self):
        self.assertEqual(base_name("EPSON L8050 Series (2 복사)"), EPSON)
        self.assertEqual(base_name("EPSON L8050 Series (복사 1)"), EPSON)
        self.assertEqual(base_name("EPSON L8050 Series (Copy 2)"), EPSON)
        self.assertEqual(base_name("EPSON L8050 Series (copy 12)"), EPSON)
        self.assertEqual(base_name(EPSON), EPSON)
        self.assertEqual(base_name("Canon (사진)"), "Canon (사진)")   # 복사본 꼬리표가 아니면 그대로
        self.assertEqual(base_name(None), "")


class LiveQueueTest(unittest.TestCase):
    def setUp(self):
        livequeue._said.clear()
        self.addCleanup(livequeue._said.clear)

    def test_not_windows_keeps_the_name_and_asks_nothing(self):
        with mock.patch.object(livequeue.os, "name", "posix"), \
                mock.patch.object(livequeue, "list_queues") as listed, \
                mock.patch.object(livequeue.usbport, "usb_port_presence") as presence:
            self.assertEqual(livequeue.live_queue(EPSON), EPSON)
        listed.assert_not_called()
        presence.assert_not_called()

    def test_a_swap_is_logged_once_until_it_changes(self):
        with mock.patch.object(livequeue.os, "name", "nt"), mock.patch.object(events, "note") as note:
            with self.assertLogs("app.livequeue", "INFO") as logs:
                for _ in range(2):
                    self.assertEqual(livequeue.live_queue(EPSON, (), SITE_PRESENCE, SITE), EPSON_2)
                plugged = dict(SITE_PRESENCE, USB002=True)
                self.assertEqual(livequeue.live_queue(EPSON, (), plugged, SITE), EPSON)   # 원래 프린터를 다시 꽂음
        lines = [line for line in logs.output if "[프린터 대신]" in line]
        self.assertEqual(len(lines), 2)
        self.assertIn(f"{EPSON} 이(가) 꽂혀 있지 않아 {EPSON_2} (USB006) 로 보냅니다", lines[0])
        self.assertTrue(lines[0].startswith("INFO:"))
        self.assertIn("다시 꽂혀 있어 원래대로", lines[1])
        note.assert_called_once_with(events.printer_swapped(EPSON, EPSON_2))

    def test_ambiguous_is_a_warning_once(self):
        queues = [q(EPSON, "USB002"), q(EPSON_1, "USB003"), q(EPSON_2, "USB006")]
        presence = {"USB002": False, "USB003": True, "USB006": True}
        with mock.patch.object(livequeue.os, "name", "nt"):
            with self.assertLogs("app.livequeue", "WARNING") as logs:
                for _ in range(3):
                    self.assertEqual(livequeue.live_queue(EPSON, (), presence, queues), EPSON)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("여러 대 꽂혀 있어 고르지 않았습니다", logs.output[0])

    def test_lookup_failure_or_no_presence_keeps_the_name(self):
        with mock.patch.object(livequeue.os, "name", "nt"):
            with mock.patch.object(livequeue, "list_queues", side_effect=OSError("스풀러 꺼짐")):
                self.assertEqual(livequeue.live_queue(EPSON, (), SITE_PRESENCE), EPSON)
            with mock.patch.object(livequeue, "list_queues") as listed:
                self.assertEqual(livequeue.live_queue(EPSON, (), {}), EPSON)
            listed.assert_not_called()
        self.assertEqual(livequeue._said, {})

    def test_a_failing_note_does_not_undo_the_swap(self):
        """[프린터 대신] 기록을 못 남겨도(로그 · 기록 탭 오류) 인쇄 경로는 해석한 대기열로 간다."""
        with mock.patch.object(livequeue.os, "name", "nt"), \
                mock.patch.object(livequeue, "_note", side_effect=RuntimeError("기록 실패")):
            self.assertEqual(livequeue.live_queue(EPSON, (), SITE_PRESENCE, SITE), EPSON_2)

    def test_when_the_stand_in_is_unplugged_too_it_goes_back_quietly(self):
        with mock.patch.object(livequeue.os, "name", "nt"), mock.patch.object(events, "note"):
            with self.assertLogs("app.livequeue", "INFO") as logs:
                livequeue.live_queue(EPSON, (), SITE_PRESENCE, SITE)
                none = dict(SITE_PRESENCE, USB006=False)
                self.assertEqual(livequeue.live_queue(EPSON, (), none, SITE), EPSON)
        self.assertIn(f"대신 쓰던 {EPSON_2} 도 꽂혀 있지 않아", logs.output[-1])


if __name__ == "__main__":
    unittest.main()
