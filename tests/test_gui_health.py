# -*- coding: utf-8 -*-
"""상태 줄 알약 (1.0.4) — 인터넷 · 인쇄 · 기기 ID 를 따로 칠한다. 프린터가 빠져도 인터넷은 초록 그대로."""
import unittest

from app import gui, network

WIFI = {"type": network.WIFI, "label": "Wi-Fi", "internet": True}
LAN = {"type": network.LAN, "label": "유선 LAN", "internet": None}
OK = {"printer": "EPSON L8050", "ok": True, "problem": ""}
UNPLUGGED = {"printer": "EPSON L8050", "ok": False, "problem": "연결 안 됨"}


class HealthPillsTest(unittest.TestCase):
    def test_printer_problem_does_not_paint_the_internet_red(self):
        net, prn, dev = gui.health_pills(WIFI, [UNPLUGGED])
        self.assertEqual(net, ("Wi-Fi", "ok"))
        self.assertEqual(prn, ("인쇄 문제: EPSON L8050 — 연결 안 됨", "bad"))
        self.assertEqual(dev, ("", "mute"))
        self.assertEqual(gui.health_pills(LAN, [UNPLUGGED])[0], ("유선 LAN", "ok"))

    def test_all_good(self):
        self.assertEqual(gui.health_pills(WIFI, [OK])[:2], [("Wi-Fi", "ok"), ("인쇄 정상", "ok")])

    def test_offline_is_red_even_when_printing_is_fine(self):
        offline = {"type": network.OFFLINE, "label": "연결 없음", "internet": False}
        self.assertEqual(gui.health_pills(offline, [OK])[:2], [("연결 없음", "bad"), ("인쇄 정상", "ok")])
        no_internet = {"type": network.WIFI, "label": "Wi-Fi", "internet": False}
        self.assertEqual(gui.health_pills(no_internet, [OK])[0], ("Wi-Fi · 인터넷 안 됨", "bad"))

    def test_unknown_and_missing_are_grey_or_hidden(self):
        unknown = {"type": network.UNKNOWN, "label": "알 수 없음"}
        self.assertEqual(gui.health_pills(unknown, [])[0], ("알 수 없음", "mute"))
        self.assertEqual(gui.health_pills(None, []), [("", "mute"), ("", "mute"), ("", "mute")])

    def test_more_than_one_bad_printer_and_unsaved_id(self):
        two = [UNPLUGGED, {"printer": "SL-D540", "ok": False, "problem": "용지 없음"}]
        _net, prn, dev = gui.health_pills(WIFI, two, id_unsaved=True)
        self.assertEqual(prn, ("인쇄 문제: EPSON L8050 — 연결 안 됨 외 1대", "bad"))
        self.assertEqual(dev, ("기기 ID 저장 실패", "bad"))


class LogPollTest(unittest.TestCase):
    """기록 확인 주기 (1.0.4) — 조용하면 1초까지 늘리고, 기록이 들어오면 바로 빠르게."""

    def test_backs_off_when_quiet_and_snaps_back(self):
        ms = gui.LOG_POLL_MS
        seen = []
        for _ in range(5):
            ms = gui.next_log_poll(ms, busy=False)
            seen.append(ms)
        self.assertEqual(seen[:3], [500, 1000, 1000])
        self.assertEqual(max(seen), gui.LOG_POLL_IDLE_MS)
        self.assertEqual(gui.next_log_poll(ms, busy=True), gui.LOG_POLL_MS)


if __name__ == "__main__":
    unittest.main()
