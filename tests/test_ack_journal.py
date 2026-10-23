# -*- coding: utf-8 -*-
"""받았다는 확인(ack) · 디스크 기록 (2.10.5) — 중앙이 길에서 사라진 지시와 다시 켜진 PC 의 장을 가려 다시 보낼 수 있게.

- 지시에 ack 가 실려 오면 뽑기 전에 '받았다' 를 보낸다. 409(중앙이 이미 다른 프린터로 보냄)면 버린다 — 두 장 방지
- 끝낸 · 실패한 · 윈도우에 넘기는 중인 지시와 '직접 뽑았으니 빼 달라' 를 디스크에 — 다시 켜져도 남는다
- 실패한 단계(그림 받기 · 이 PC 의 큐 · 윈도우)를 알린다 — 윈도우 전이면 중앙이 다른 프린터로 다시 보낸다
"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

from app import central
from app.central import CentralLink, CommandFailed, Journal, NotSpooled


def http_error(code):
    return urllib.error.HTTPError("http://c", code, "err", {}, io.BytesIO(b'{"detail": "x"}'))


class Printers:
    def __init__(self, fail=None):
        self.printed = []
        self.fail = fail

    def report(self):
        return []

    def print_file(self, path, printer, title, paper="", offset=None):
        if self.fail:
            raise self.fail
        self.printed.append(title)
        return f"gdi -> {printer}|doc={title}|printer={printer}"


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


def make(printers, tmp, posts):
    link = CentralLink(Cfg(os.path.join(tmp, "config.json")), printers)
    link.client = mock.Mock(target="http://c")
    link.client.download.return_value = b"png"
    link.client.post_json.side_effect = posts
    link._local_ip = lambda: ""
    return link


class AckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_a_late_command_the_central_gave_away_is_not_printed(self):
        sent = []

        def posts(path, payload, timeout=None):
            sent.append(path)
            if path.endswith("/ack"):
                raise http_error(409)
            return {}

        printers = Printers()
        link = make(printers, self.tmp, posts)
        link.handle({"id": "cmd00001", "type": "print", "print_no": 1, "printer": "P", "title": "card-0001", "ack": True})
        self.assertEqual(printers.printed, [])
        self.assertFalse(any(p.endswith("/result") for p in sent))   # 결과도 없다 — 중앙은 이미 다른 프린터로
        self.assertNotIn("cmd00001", link.finished)

    def test_an_ack_refused_with_another_4xx_does_not_block_the_line(self):
        """422 같은 거절은 다시 보내도 같다 — 예전엔 끝없이 다시 보내 그 프린터 줄이 막혔다. 뽑지 않고 넘어간다."""
        acks = []

        def posts(path, payload, timeout=None):
            if path.endswith("/ack"):
                acks.append(path)
                if len(acks) > 3:
                    link._stop.set()   # 고치기 전 — 끝없이 다시 보내는 것을 시험이 끊는다
                raise http_error(422)
            return {}

        printers = Printers()
        link = make(printers, self.tmp, posts)
        link.ACK_RETRY_SECONDS = 0.01
        link.handle({"id": "cmd00009", "type": "print", "print_no": 9, "printer": "P", "title": "card-0009", "ack": True})
        self.assertEqual(printers.printed, [])
        self.assertEqual(len(acks), 1)

    def test_an_acked_command_is_printed_and_recorded_on_disk(self):
        acks = []

        def posts(path, payload, timeout=None):
            if path.endswith("/ack"):
                acks.append(payload)
            return {}

        printers = Printers()
        link = make(printers, self.tmp, posts)
        link.handle({"id": "cmd00002", "type": "print", "print_no": 2, "printer": "P", "title": "card-0002", "ack": True})
        self.assertEqual(printers.printed, ["card-0002"])
        self.assertEqual(acks[0]["id"], "cmd00002")
        self.assertEqual(acks[0]["boot"], link.boot)
        again = Journal(link.journal.path)   # 다시 켜졌다 치자 (일지는 보낼 줄 폴더의 commands.json — ledger)
        self.assertIn("cmd00002", again.finished)
        self.assertEqual(list(again.spooling), [])

    def test_the_failed_stage_is_reported(self):
        results = []

        def posts(path, payload, timeout=None):
            if path.endswith("/result"):
                results.append(payload)
            return {}

        for fail, stage in ((NotSpooled("큐가 막힘"), "queue"), (RuntimeError("인쇄 실패"), "spool")):
            link = make(Printers(fail), self.tmp, posts)
            link.handle({"id": f"cmd-{stage}-1", "type": "print", "print_no": 3, "printer": "P", "title": "card-0003"})
        link = make(Printers(), self.tmp, posts)
        link.client.download.side_effect = OSError("IncompleteRead")
        link.handle({"id": "cmd-download-1", "type": "print", "print_no": 4, "printer": "P", "title": "card-0004"})
        self.assertEqual([r["stage"] for r in results], ["queue", "spool", "download"])
        self.assertTrue(all(r["ok"] is False for r in results))

    def test_the_failed_stage_rides_on_the_heartbeat_and_survives_a_restart(self):
        """결과 알림을 끝내 못 보내도(무선) 신호에 실패 단계가 실려 중앙이 윈도우 전 실패면 다시 보낸다."""
        beats = []
        link = make(Printers(NotSpooled("큐가 막힘")), self.tmp,
                    lambda path, payload, timeout=None: beats.append(payload) if path == "/agents/heartbeat" else {})
        link.handle({"id": "cmd-q-1", "type": "print", "print_no": 3, "printer": "P", "title": "card-0003"})
        link.heartbeat_once()
        self.assertIn("cmd-q-1", beats[-1]["failed"])
        self.assertEqual(beats[-1]["failed_stage"], {"cmd-q-1": "queue"})
        again = Journal(link.journal.path)   # 다시 켜졌다 치자 (일지는 보낼 줄 폴더의 commands.json — ledger)
        self.assertEqual(again.failed_stage, {"cmd-q-1": "queue"})

    def test_the_heartbeat_tells_the_central_its_boot_and_what_it_spools(self):
        beats = []
        link = make(Printers(), self.tmp, lambda path, payload, timeout=None: beats.append(payload) or {})
        link.journal.spool("cmd-x")
        link.heartbeat_once()
        self.assertNotIn("acks", beats[0])                         # 받았다(ack)는 늘 — 칸이 없다
        self.assertEqual(beats[0]["boot"], link.boot)
        self.assertEqual(beats[0]["spooling"], ["cmd-x"])
        other = make(Printers(), self.tmp, lambda *a, **k: {})
        self.assertNotEqual(other.boot, link.boot)                 # 켤 때마다 바뀐다
        self.assertIn("cmd-x", other.journal.spooling)              # 넘기던 장은 다시 켜져도 남는다


class WithdrawOnDiskTest(unittest.TestCase):
    def test_cards_to_withdraw_survive_a_restart(self):
        tmp = tempfile.mkdtemp()
        link = make(Printers(), tmp, lambda *a, **k: {})
        link.note_direct_print("key-1")
        again = make(Printers(), tmp, lambda path, payload, timeout=None: {"result": "withdrawn", "print_no": 5})
        self.assertEqual(list(again.withdraw), ["key-1"])
        again._send_withdrawals()
        self.assertEqual(list(again.withdraw), [])
        self.assertEqual(list(Journal(again.journal.path).withdraw), [])


if __name__ == "__main__":
    unittest.main()
