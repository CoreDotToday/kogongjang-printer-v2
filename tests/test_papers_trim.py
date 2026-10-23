# -*- coding: utf-8 -*-
"""신호에 용지 목록을 매번 싣지 않는다 (중앙 개편 D1-9, 중앙 기능 papers-kept).

- 지난 목록을 이어 쓰는 중앙에만 — 바뀌지 않은 목록은 빼고, 바뀌면 · 1분마다 · 중앙이 바뀌면 다시 싣는다
- 보내지 못한 신호의 목록은 '보냈다' 로 치지 않는다 · 중앙이 need_papers 로 답하면 다음 신호에 다 싣는다
- papers-kept 를 모르는(또는 아직 못 물은) 중앙에는 늘 싣는다 — 빠진 목록을 '용지 없음' 으로 읽는다
"""
import os
import tempfile
import unittest
from unittest import mock

from app import central
from app.central import CentralLink

A4 = [{"name": "A4", "width_mm": 210, "height_mm": 297}]
CARD = [{"name": "4x6", "width_mm": 101.6, "height_mm": 152.4}]


class Printers:
    def __init__(self):
        self.papers = {"P1": A4, "P2": CARD}

    def report(self):
        return [{"name": n, "status": {"state": "ready"}, "jobs": [], "papers": list(p)} for n, p in self.papers.items()]


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


class PapersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.printers = Printers()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), self.printers)
        self.link.client = mock.Mock(target="http://c")
        self.link.client.post_json.return_value = {}
        self.link.client.get_json.return_value = {"caps": ["papers-kept", "caps"]}   # /session
        self.link.central_caps = {"papers-kept", "caps"}
        self.link.central_id = "C1"
        self.link._local_ip = lambda: ""

    def sent(self):
        payload = self.link.client.post_json.call_args.args[1]
        return {p["name"]: p.get("papers") for p in payload["printers"]}

    def test_an_unchanged_list_is_left_out_until_it_changes_or_a_minute_passes(self):
        now = [100.0]
        with mock.patch.object(central.time, "monotonic", lambda: now[0]):
            self.link.heartbeat_once()
            self.assertEqual(self.sent(), {"P1": A4, "P2": CARD})
            now[0] += 3
            self.link.heartbeat_once()
            self.assertEqual(self.sent(), {"P1": None, "P2": None})              # 그대로 — 빼고 보낸다
            self.printers.papers["P2"] = CARD + A4
            now[0] += 3
            self.link.heartbeat_once()
            self.assertEqual(self.sent(), {"P1": None, "P2": CARD + A4})        # 바뀐 프린터만
            now[0] += central.PAPERS_EVERY
            self.link.heartbeat_once()
            self.assertEqual(self.sent(), {"P1": A4, "P2": CARD + A4})          # 1분마다 한 번은

    def test_a_failed_beat_or_a_central_without_the_list_sends_it_again(self):
        self.link.client.post_json.side_effect = OSError("끊김")
        self.link.heartbeat_once()
        self.link.client.post_json.side_effect = None
        self.link.heartbeat_once()
        self.assertEqual(self.sent(), {"P1": A4, "P2": CARD})                    # 못 보낸 것은 보낸 것이 아니다
        self.link.client.post_json.return_value = {"need_papers": True}
        self.link.heartbeat_once()
        self.assertEqual(self.sent(), {"P1": None, "P2": None})
        self.link.client.post_json.return_value = {}
        self.link.heartbeat_once()
        self.assertEqual(self.sent(), {"P1": A4, "P2": CARD})                    # 새로 띄운 중앙 — 다 싣는다

    def test_another_central_or_one_without_the_feature_always_gets_the_lists(self):
        self.link.heartbeat_once()
        self.link.central_id = "C2"
        self.link.heartbeat_once()
        self.assertEqual(self.sent(), {"P1": A4, "P2": CARD})
        self.link.central_caps = None
        self.link.client.get_json.return_value = {"caps": ["caps"]}                       # 그 기능(papers-kept)이 없는 중앙
        for _ in range(2):
            self.link.heartbeat_once()
            self.assertEqual(self.sent(), {"P1": A4, "P2": CARD})


if __name__ == "__main__":
    unittest.main()
