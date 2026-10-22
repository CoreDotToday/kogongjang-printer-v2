# -*- coding: utf-8 -*-
"""중앙제어 연결 키 (2.10.5) — 키를 넣으면 번호 없이 붙고, 키의 중앙만 고르고, 겹치는 이름은 중앙이 정해 준다."""
import hashlib
import json
import time
import unittest
import urllib.error
import urllib.parse

from app import central
from app.central import (CentralLink, KEY_CENTRALS, KEY_HOST, KEY_JOIN, KEY_TOKEN, normalize_join_key,
                         parse_beacon_info, pick_central)
from tests.test_central import FakeCentral, FakeConfig, FakePrinters, http_error, wait_until

KEY = "K7Q2-M9XA-3PTR"


class KeyCentral(FakeCentral):
    """연결 키를 아는 중앙 흉내 — ID K7Q2, 같은 이름이면 -2 를 붙여 준다."""

    central_id = "K7Q2"
    assign = "KIOSK1-2"

    secret = KEY          # 서명에 쓰는 연결 키 — 가짜 중앙 시험은 다른 값으로
    signs = True          # False 면 서명을 모르는 옛 중앙처럼 (proof 없음)
    addr = None           # 서명에 넣는 '요청이 닿은 주소' — None 이면 이 흉내의 주소. 서명을 옮겨 주는 가짜 시험은 진짜 중앙의 주소

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.joins = []
        self.host_tokens = {}

    def get_json(self, path, timeout=None):
        if path.startswith("/central/info"):
            info = {"id": self.central_id, "name": "CENTRAL"}
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
            if self.signs and query.get("nonce"):
                parts = urllib.parse.urlsplit(self.target)
                addr = self.addr if self.addr is not None else parts.hostname + (f":{parts.port}" if parts.port else "")
                info["addr"] = addr
                info["proof"] = central.central_proof(central.proof_key(self.secret), query["nonce"], addr)
                token = self.host_tokens.get(query.get("host", ""))
                if token:
                    secret = hashlib.sha256(token.encode()).hexdigest()
                    info["token_proof"] = central.central_proof(secret, query["nonce"], f"{query['host']}|{addr}")
            return info
        if path == "/session":
            return {"print_via": "agents"}
        return super().get_json(path, timeout)

    def post_json(self, path, payload, timeout=None):
        if path == "/agents/join":
            self.joins.append(payload)
            if normalize_join_key(payload["key"]) != KEY:
                raise http_error(403, "연결 키가 맞지 않습니다")
            self.valid_tokens.add("tok-key")
            self.host_tokens[self.assign] = "tok-key"
            return {"token": "tok-key", "host": self.assign}
        return super().post_json(path, payload, timeout)


class PureTest(unittest.TestCase):
    def test_key_and_beacon(self):
        self.assertEqual(normalize_join_key("k7q2 m9xa 3ptr"), KEY)
        self.assertEqual(normalize_join_key("K7Q2M9XA3PTR"), KEY)
        self.assertEqual(normalize_join_key("K7Q0M9XA3PTR"), "")
        self.assertEqual(normalize_join_key("K7Q2M9XA"), "K7Q2-M9XA")          # 옛 모양 — 모양으로는 읽는다

    def test_the_proof_key_is_stretched_and_the_same_as_the_central(self):
        """다시 점검(2026-10-22): 서명 하나로 키를 맞혀 보지 못하게 — PBKDF2-HMAC-SHA256(키, 'coredot-join:'+ID, 300000).
        중앙 agents.proof_key 와 같은 값을 두 저장소가 고정한다."""
        self.assertEqual(central.PROOF_ROUNDS, 300_000)
        self.assertEqual(central.proof_key(KEY), "d420b01392dcb8048c4da7b29185db1f12a6dfc02cf8115f04739e84a887544c")
        info = parse_beacon_info(json.dumps({"app": central.DISCOVERY_APP_ID, "port": 8000, "id": "K7Q2",
                                             "name": "3F"}).encode(), "10.0.0.5")
        self.assertEqual(info, {"url": "http://10.0.0.5:8000", "id": "K7Q2", "name": "3F"})

    def test_which_central_to_join(self):
        a = {"url": "http://10.0.0.5:8000", "id": "K7Q2", "name": "3F"}
        b = {"url": "http://10.0.0.6:8000", "id": "ZZ99", "name": "1F"}
        self.assertEqual(pick_central([a, b], "ZZ99"), b)                 # 키의 중앙만
        self.assertIsNone(pick_central([a], "ZZ99"))                       # 키의 중앙이 없으면 아무 데도
        self.assertEqual(pick_central([a, b], "", {"ZZ99"}), b)            # 예전에 붙었던 중앙
        self.assertIsNone(pick_central([a, b]))                            # 여럿인데 근거가 없으면 붙지 않는다
        self.assertEqual(pick_central([a]), a)                             # 하나뿐이면


class JoinTest(unittest.TestCase):
    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        central.JOIN_WRONG_WAIT = 0.05
        self.fake = None

        def factory(target, token=""):
            self.fake = KeyCentral(target, token)
            return self.fake
        self.factory = factory

    def tearDown(self):
        central.set_link(None)

    def make(self, **extra):
        cfg = FakeConfig(**{central.KEY_ENABLED: True, central.KEY_URL: "http://127.0.0.1:8000", KEY_HOST: "KIOSK1",
                            **extra})
        events = []
        link = CentralLink(cfg, FakePrinters(), on_event=lambda k, v: events.append((k, v)), client_factory=self.factory)
        return cfg, link, events

    def test_a_key_joins_without_a_code_and_takes_the_name_the_central_gives(self):
        cfg, link, events = self.make(**{KEY_JOIN: "k7q2m9xa3ptr"})
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(self.fake.offers, [])                              # 번호를 내지 않았다
        self.assertEqual(self.fake.joins[0]["device_id"], link.device_id)
        # 중앙이 붙여 준 '-2' 는 그 중앙에서만 (B6) — 이 PC 의 이름(KEY_HOST)은 그대로, 다른 중앙에는 원래 이름으로
        self.assertEqual((link.host, cfg.get(KEY_HOST), cfg.get(KEY_TOKEN)), ("KIOSK1-2", "KIOSK1", "tok-key"))
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["token"], "tok-key")
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["host"], "KIOSK1-2")
        self.assertIn(("host", "KIOSK1-2"), events)
        self.assertTrue(wait_until(lambda: self.fake.heartbeats and self.fake.heartbeats[-1].get("device_id") == link.device_id))
        link.stop()

    def test_a_wrong_key_does_not_connect(self):
        cfg, link, _ = self.make(**{KEY_JOIN: "K7Q2-AAAA-BBBB"})   # 이 중앙의 ID, 비밀만 틀림
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "key"))
        time.sleep(0.2)
        self.assertFalse(link.connected)
        self.assertEqual(cfg.get(KEY_TOKEN, ""), "")
        self.assertEqual(self.fake.joins, [])          # 서명이 맞지 않는 중앙에는 키를 보내지 않는다 (B6)
        link.stop()

    def test_a_saved_address_of_another_central_is_not_joined(self):
        KeyCentral.central_id = "ZZ99"
        try:
            cfg, link, _ = self.make(**{KEY_JOIN: KEY})
            with self.assertLogs("app.central", "WARNING") as logs:
                link.start()
                self.assertTrue(wait_until(lambda: any("연결 키" in line and "아닙니다" in line for line in logs.output)))
            self.assertEqual(self.fake.joins, [])
            link.stop()
        finally:
            KeyCentral.central_id = "K7Q2"

    def test_a_device_id_is_made_once_and_kept(self):
        cfg, link, _ = self.make()
        first = link.device_id
        self.assertEqual(CentralLink(cfg, FakePrinters(), client_factory=self.factory).device_id, first)
        self.assertGreaterEqual(len(first), 8)


if __name__ == "__main__":
    unittest.main()
