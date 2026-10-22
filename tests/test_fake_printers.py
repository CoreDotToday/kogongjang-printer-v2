# -*- coding: utf-8 -*-
"""가짜 프린터 (부하 시험) — 아무것도 인쇄하지 않고 걸리는 시간만 흉내 낸다. 예전 중앙의 SIMULATE_PRINT 자리 (B5).

이 PC 의 인쇄 큐 · 윈도우 대기열 읽기 · 중앙 신호는 진짜 길 그대로 돌고, 신호의 mode 가 simulate 라 중앙에 빨간 띠가 뜬다.
"""
import os
import random
import tempfile
import unittest
from unittest import mock

from app import central, fake_printers
from app.fake_printers import PAPER_OUT, FakeSpool


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def spool(clock, **kw):
    return FakeSpool(seconds=(20, 20), clock=clock, rng=random.Random(1), decode=False, **kw)


class SpoolTest(unittest.TestCase):
    def test_a_card_waits_its_turn_then_leaves_the_queue(self):
        clock = Clock()
        s = spool(clock)
        s.print_file("a.png", "P", "card-0001")
        s.print_file("b.png", "P", "card-0002")
        self.assertEqual([j["doc"] for j in s.jobs("P")], ["card-0001", "card-0002"])
        self.assertEqual(s.status("P")["state"], "busy")
        clock.now += 21
        self.assertEqual([j["doc"] for j in s.jobs("P")], ["card-0002"])   # 앞 장이 나와야 다음 장
        clock.now += 20
        self.assertEqual(s.jobs("P"), [])
        self.assertEqual(s.status("P")["state"], "ready")

    def test_a_paper_out_stalls_then_still_comes_out(self):
        clock = Clock()
        s = spool(clock, fault_rate=1.0, fault_seconds=45)
        win_job = s.print_file("a.png", "P", "card-0001")
        clock.now += 10
        # 중앙은 '확인 필요' 로 — 윈도우 작업 ID 도 진짜 대기열처럼 (print_file 이 돌려준 것과 같다)
        self.assertEqual(s.jobs("P"), [{"doc": "card-0001", "status": PAPER_OUT, "id": win_job}])
        self.assertEqual(s.status("P")["state"], "error")
        clock.now += 45                                   # 1055 — 걸림은 1051 에 풀렸고, 1065 에 나온다
        self.assertEqual(s.jobs("P")[0]["status"], 0)
        clock.now += 20
        self.assertEqual(s.jobs("P"), [])

    def test_cancel_removes_only_that_document(self):
        s = spool(Clock())
        s.print_file("a.png", "P", "card-0001")
        s.print_file("b.png", "P", "card-0002")
        self.assertEqual(s.cancel("P", "card-0001"), 1)
        self.assertEqual([j["doc"] for j in s.jobs("P")], ["card-0002"])

    def test_a_broken_image_fails_like_a_real_printer(self):
        s = FakeSpool(seconds=(1, 1))
        with self.assertRaises(Exception):
            s.print_file(os.path.join(tempfile.gettempdir(), "없는-그림.png"), "P", "card-0001")


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(fake_printers.disable)

    def test_the_print_queue_goes_to_the_fake_spool_when_on(self):
        from app.jobs import PrintJobQueue

        real = mock.Mock()
        queue = PrintJobQueue(print_func=real)
        s = fake_printers.enable("1-1", 0, decode=False)
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        job_id = queue.submit(path, "P", filename="card-0007")
        queue._process(job_id, path, "P", "card-0007")
        real.assert_not_called()
        self.assertEqual([j["doc"] for j in s.jobs("P")], ["card-0007"])
        self.assertEqual(queue.get_job(job_id)["status"], "done")

    def test_the_report_adds_fake_printers_and_the_heartbeat_says_simulate(self):
        fake_printers.enable("1-1", 0, decode=False)
        printers = central.LocalPrinters(mock.Mock(), mock.Mock(), lambda k, d=None: d)
        with mock.patch("app.printing.get_available_printers", return_value=[]):
            report = printers.report()
        self.assertEqual([p["name"] for p in report], list(fake_printers.NAMES))
        self.assertTrue(all(p["configured"] and p["status"]["state"] == "ready" for p in report))
        self.assertIsNone(printers.devmode_for(fake_printers.NAMES[0], "4x6"))
        with self.assertRaises(ValueError):
            printers.devmode_for(fake_printers.NAMES[0], "CR80")

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock(report=lambda: []))
        link.client = mock.Mock(target="http://c")
        link.client.post_json.return_value = {}
        link._local_ip = lambda: ""
        link.heartbeat_once()
        self.assertEqual(link.client.post_json.call_args_list[0][0][1]["mode"], "simulate")
        fake_printers.disable()
        link.heartbeat_once()
        self.assertEqual(link.client.post_json.call_args_list[-1][0][1]["mode"], "real")

    def test_seconds_setting_reads_a_range_or_a_number(self):
        self.assertEqual(fake_printers.parse_seconds("20-25"), (20.0, 25.0))
        self.assertEqual(fake_printers.parse_seconds("3"), (3.0, 3.0))
        self.assertEqual(fake_printers.parse_seconds("x"), (20.0, 25.0))


if __name__ == "__main__":
    unittest.main()


class FakeNeverTakesRealCardsTest(unittest.TestCase):
    """다시 점검의 리뷰: 가짜 프린터를 '줄에 있는 프린터 · 4x6 용지' 로 알려, 행사 중앙이 용지 크기로 포토카드에 저절로 지정했다 —
    진짜 손님 카드가 가짜 프린터로 갔다 (빨간 띠는 떴지만 아무도 고르지 않았다). 넘기기만 하는 PC 는 가짜를 켜도 띠를 띄우지 않는다."""

    def tearDown(self):
        fake_printers.disable()

    def test_fake_printers_carry_nothing_a_central_could_auto_assign_from(self):
        fake_printers.enable("1-1", 0, decode=False)
        printers = central.LocalPrinters(mock.Mock(), mock.Mock(), lambda k, d=None: d)
        with mock.patch("app.printing.get_available_printers", return_value=[]):
            report = printers.report()
        for p in report:
            self.assertFalse(p.get("paper"))                     # 용지 크기로 저절로 지정되지 않게
            self.assertNotIn(p.get("alias") or "", ("포토카드", "photocard", "sticker", "a4", "card", "plan"))

    def test_a_forward_only_pc_does_not_raise_the_red_banner(self):
        fake_printers.enable("1-1", 0, decode=False)
        link = central.CentralLink(mock.Mock(get=lambda k, d=None: {central.KEY_ROLE: "forward"}.get(k, d)),
                                   mock.Mock(report=lambda: []))
        link.client = mock.Mock(target="http://c")
        link.client.post_json.return_value = {}
        link._local_ip = lambda: ""
        link.heartbeat_once()
        self.assertEqual(link.client.post_json.call_args_list[0][0][1]["mode"], "real")
