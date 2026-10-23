# -*- coding: utf-8 -*-
"""중앙제어 화면 상태와 거절 이유 (2.10.5) — 키오스크 PC 앞의 사람이 무엇을 해야 하는지 보이게.

- 틀린 키는 같은 키로 다시 묻지 않는다 (되풀이하면 이 PC 가, 여럿이면 모두가 잠긴다) — [저장] 을 기다린다
- 중앙에서 연결 해제된 PC 는 '키 확인' 이 아니라 '연결 해제됨' — [다시 허용] 하면 저절로 붙는다
- 중앙에 닿지 않으면 '꺼짐' · '번호 대기' 가 아니라 '닿지 않음'
- 실패로 끝난 지시는 신호의 failed 에 — 중앙이 결과를 기다리다 '넘긴 것'으로 둔 장을 '나왔다'로 읽지 않게
- 중앙의 5xx 는 받았을 수도 있다 — 직접 뽑고 빼 달라고 알린다
"""
import io
import json
import time
import unittest
import urllib.error
from unittest import mock

from app import central
from app.central import CentralLink, KEY_CENTRALS, KEY_HOST, KEY_JOIN
from tests.test_central import FakeConfig, FakePrinters, wait_until
from tests.test_join_key_link import KEY, KeyCentral


def refused(code, detail="nope", reason=""):
    headers = {"X-Central-Reason": reason} if reason else {}
    return urllib.error.HTTPError("http://c", code, "err", headers, io.BytesIO(json.dumps({"detail": detail}).encode()))


class StateCentral(KeyCentral):
    """join 의 답을 바꿔 가며 — reason 이 있으면 그 이유로 거절."""

    answer = None          # None 이면 KeyCentral 그대로, 아니면 (code, reason)
    info_error = None      # /central/info 의 HTTP 오류 코드
    down = False           # True 면 아무 데도 닿지 않는다

    def get_json(self, path, timeout=None):
        if StateCentral.down:
            raise OSError("unreachable")
        if path.startswith("/central/info") and StateCentral.info_error:
            raise refused(StateCentral.info_error)
        return super().get_json(path, timeout)

    def post_json(self, path, payload, timeout=None):
        if StateCentral.down:
            raise OSError("unreachable")
        if path == "/agents/join/start" and StateCentral.answer:
            self.joins.append(payload)
            code, reason = StateCentral.answer
            raise refused(code, "거절", reason)
        return super().post_json(path, payload, timeout)


class StatesTest(unittest.TestCase):
    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        central.JOIN_WRONG_WAIT = 0.05
        StateCentral.answer = None
        StateCentral.info_error = None
        StateCentral.down = False
        self.fakes = []

        def factory(target, token=""):
            fake = StateCentral(target, token)
            self.fakes.append(fake)
            return fake
        self.factory = factory

    def tearDown(self):
        StateCentral.answer = None
        StateCentral.info_error = None
        StateCentral.down = False
        central.set_link(None)

    def make(self, **extra):
        cfg = FakeConfig(**{central.KEY_ENABLED: True, central.KEY_URL: "http://127.0.0.1:8000", KEY_HOST: "KIOSK1",
                            **extra})
        return cfg, CentralLink(cfg, FakePrinters(), client_factory=self.factory)

    def joins(self):
        return sum(len(f.joins) for f in self.fakes)

    def test_a_wrong_key_is_asked_once_and_then_waits_for_a_new_key(self):
        cfg, link = self.make(**{KEY_JOIN: "1111"})
        with mock.patch.object(central, "find_centrals", return_value=[]),                 mock.patch.object(central, "DISCOVERY_WAIT_SECONDS", 0.05):
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "key"))
            time.sleep(0.4)                       # 30초마다 다시 묻던 것 — 여기서는 0.05초마다였을 것
            self.assertEqual(self.joins(), 1)     # 한 번 붙어 보고(짝 맞추기가 틀림) 새 키를 기다린다 — 되풀이하면 잠긴다
            cfg.set(KEY_JOIN, KEY)                # 새 키를 넣고 [저장] → 연결을 다시 시작
            link.stop()
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "connected"))
            link.stop()

    def test_a_blocked_pc_says_so_and_comes_back_when_allowed(self):
        StateCentral.answer = (403, "blocked")
        cfg, link = self.make(**{KEY_JOIN: KEY})
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "blocked"))
        self.assertTrue(wait_until(lambda: self.joins() >= 3))     # 천천히 계속 묻는다 (잠금에 세지 않는다)
        StateCentral.answer = None                                 # 중앙에서 [다시 허용]
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["token"], "tok-key")
        link.stop()

    def test_a_lockout_is_shown_as_such(self):
        StateCentral.answer = (429, "locked")
        cfg, link = self.make(**{KEY_JOIN: KEY})
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "locked"))
        link.stop()

    def test_an_unreachable_central_is_shown_with_a_key_and_without(self):
        StateCentral.down = True
        for extra in ({KEY_JOIN: KEY}, {}):
            cfg, link = self.make(**extra)
            link.start()
            try:
                self.assertTrue(wait_until(lambda: link.state == "unreachable"), extra)
            finally:
                link.stop()

    def test_a_central_still_starting_is_not_taken_for_an_old_one(self):
        """/central/info 가 5xx — 중앙이 아닌 것(404)으로 보면 다시 고르지 않았을 것이다. 닿지 않은 것으로 보고 기다린다."""
        StateCentral.info_error = 500
        cfg, link = self.make(**{KEY_JOIN: KEY})
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "unreachable"))
        self.assertEqual(sum(len(f.offers) for f in self.fakes), 0)
        StateCentral.info_error = None
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()


class FailedCommandsTest(unittest.TestCase):
    def test_a_failed_command_rides_in_the_same_report_as_after(self):
        link = CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock(report=lambda: []))
        link.client = mock.Mock(target="http://c")
        link._local_ip = lambda: ""
        link.printers = mock.Mock(report=lambda: [])
        link.handle({"id": "good0001", "type": "dance"})          # 모르는 명령 = 실패
        link._report = lambda *a: None
        sent = []
        link.client.post_json.side_effect = lambda path, payload, timeout=None: sent.append(payload) or {}
        link.heartbeat_once()
        beat = sent[0]
        self.assertIn("good0001", beat["after"])
        self.assertEqual(beat["failed"], ["good0001"])

    def test_a_5xx_may_have_been_received_but_no_printer_was_not(self):
        link = CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state, link.client = "connected", mock.Mock()
        link.client.post_multipart.side_effect = refused(500, "boom")
        with self.assertRaises(central.CentralUnavailable) as caught:
            link.forward_print(b"png", "a.png")
        self.assertTrue(caught.exception.maybe_received)
        link.client.post_multipart.side_effect = refused(503, "no printer", "no-printer")
        with self.assertRaises(central.CentralUnavailable) as caught:
            link.forward_print(b"png", "a.png")
        self.assertFalse(caught.exception.maybe_received)


class LanesTest(unittest.TestCase):
    """프린터마다 따로 — 한 프린터의 큰 그림 받기 · 인쇄가 같은 PC 의 다른 프린터 지시를 막지 않는다."""

    def test_a_stuck_printer_does_not_hold_up_the_other_printer(self):
        import threading

        gate = threading.Event()
        done = []

        class Printers:
            def report(self):
                return []

            def print_file(self, path, printer, title, paper="", offset=None):
                if printer == "STICKER":
                    gate.wait(5)        # 20MB 그림을 약한 와이파이로 받는 중이라 치자
                done.append((printer, title))
                return f"gdi -> {printer}|doc={title}|printer={printer}"

        link = CentralLink(mock.Mock(get=lambda k, d=None: d), Printers())
        link.client = mock.Mock(target="http://c")
        link.client.download.return_value = b"png"
        link._report = lambda *a: None
        link._dispatch({"id": "s1", "type": "print", "print_no": 1, "printer": "STICKER", "title": "card-0001"})
        link._dispatch({"id": "p1", "type": "print", "print_no": 2, "printer": "PHOTO", "title": "card-0002"})
        link._dispatch({"id": "p2", "type": "print", "print_no": 3, "printer": "PHOTO", "title": "card-0003"})
        self.assertTrue(wait_until(lambda: len(done) == 2, timeout=2))
        self.assertEqual(done, [("PHOTO", "card-0002"), ("PHOTO", "card-0003")])   # 같은 프린터는 온 순서대로
        gate.set()
        self.assertTrue(wait_until(lambda: len(done) == 3, timeout=2))
        self.assertEqual(done[-1], ("STICKER", "card-0001"))
        self.assertEqual(set(link.finished), {"s1", "p1", "p2"})


if __name__ == "__main__":
    unittest.main()


class KeepsCentralWhileDownTest(unittest.TestCase):
    """C 재검증 (끊긴 채 다시 켬 · 오래 끊김): 닿지 않는 동안에도 붙었던 중앙의 ID 를 안다 — 예전엔 닿지 않는 답의 빈 ID 를
    받아 들여, 45초 넘게 끊기거나 끊긴 채 다시 켠 PC 에서 맡긴 장 되찾기(C-6)와 비상용 줄(16-12)이 켜지지 않았다."""

    setUp, tearDown, make = StatesTest.setUp, StatesTest.tearDown, StatesTest.make

    def test_a_long_outage_keeps_the_central_id(self):
        from app import entrusted

        cfg, link = self.make(**{KEY_JOIN: KEY})
        with mock.patch.object(central, "REDISCOVER_SECONDS", 0.3), \
                mock.patch.object(central, "find_centrals", return_value=[]), \
                mock.patch.object(central, "DISCOVERY_WAIT_SECONDS", 0.05):
            link.start()
            try:
                self.assertTrue(wait_until(lambda: link.state == "connected"))
                host = link.host                  # 그 중앙이 준 이름 ('-2' 일 수 있다)
                StateCentral.down = True
                self.assertTrue(wait_until(lambda: link.state in ("unreachable", "finding")))
                time.sleep(1.0)                   # 다시 찾기(REDISCOVER)를 몇 번 지난다
                self.assertEqual(link.central_id, "K7Q2")
                self.assertGreater(entrusted.outage_seconds(link), 0.5)
                self.assertEqual(link.host, host)  # 예전엔 끊긴 동안 이 PC 이름으로 돌아갔다
            finally:
                link.stop()

    def test_starting_while_the_central_is_down_knows_the_last_central_at_that_address(self):
        from app import entrusted

        StateCentral.down = True
        cfg, link = self.make(**{central.KEY_CENTRALS: {
            "K7Q2": {"token": "tok-key", "host": "KIOSK1", "url": "http://127.0.0.1:8000", "proof": True}}})
        link.start()
        try:
            self.assertTrue(wait_until(lambda: link.state == "unreachable"))
            self.assertEqual(link.central_id, "K7Q2")
            self.assertGreater(entrusted.outage_seconds(link), 0.0)
        finally:
            link.stop()

    def test_an_unknown_address_while_down_stays_without_an_id(self):
        StateCentral.down = True
        cfg, link = self.make(**{central.KEY_CENTRALS: {
            "K7Q2": {"token": "tok-key", "host": "KIOSK1", "url": "http://10.0.0.9:8000"}}})
        link.start()
        try:
            self.assertTrue(wait_until(lambda: link.state == "unreachable"))
            self.assertEqual(link.central_id, "")
        finally:
            link.stop()
