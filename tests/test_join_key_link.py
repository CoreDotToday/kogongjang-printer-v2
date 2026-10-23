# -*- coding: utf-8 -*-
"""중앙제어 연결 키 — 숫자 4자리를 넣으면 번호 없이 붙는다. 키는 보내지 않고 짝 맞추기(pin_join)로 그 중앙이 키를 아는지
확인한다 — 키에 중앙 ID 가 없어, 여럿이 들리면 차례로 해 보고 맞는 중앙에 붙는다. 겹치는 이름은 중앙이 정해 준다.

사용자 결정(2026-10-22): 'K7Q2-M9XA-3PTR' 같은 긴 키는 PC 마다 치기 힘들고 오래 걸린다 → 숫자 4자리.
"""
import hashlib
import json
import re
import time
import unittest
import urllib.parse
from unittest import mock

from app import central, pin_join
from app.central import (CentralLink, KEY_CENTRALS, KEY_HOST, KEY_JOIN, normalize_join_key,
                         parse_beacon_info, pick_central)
from tests.test_central import FakeCentral, FakeConfig, FakePrinters, http_error, wait_until

KEY = "4821"


class KeyCentral(FakeCentral):
    """연결 키를 아는 중앙 흉내 — ID K7Q2, 짝 맞추기의 중앙 쪽(pin_join.central_reply), 같은 이름이면 -2 를 붙여 준다."""

    central_id = "K7Q2"
    assign = "KIOSK1-2"

    secret = KEY          # 이 중앙의 연결 키 — 다른 중앙 · 가짜 중앙 시험은 다른 값으로
    signs = True          # False 면 중앙이 아닌 기기 (ID 만 흉내 — addr · token_proof 없음, /agents/join/start 404)
    addr = None           # 중앙이 적는 '요청이 닿은 주소' — None 이면 이 흉내의 주소. 옮겨 주는 기기 시험은 진짜 중앙의 주소
    default_token = ""    # 이 중앙이 내준 토큰만 안다 (host_tokens)

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.joins = []          # 첫 걸음들 (보낸 것 그대로)
        self.finishes = []       # 끝 걸음들
        self.sessions = {}

    def _addr(self):
        parts = urllib.parse.urlsplit(self.target)
        return self.addr if self.addr is not None else parts.hostname + (f":{parts.port}" if parts.port else "")

    def get_json(self, path, timeout=None):
        if path.startswith("/central/info"):
            info = {"id": self.central_id, "name": "CENTRAL"}
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
            if self.signs and query.get("nonce"):
                info["addr"] = self._addr()
                token = self.host_tokens.get(query.get("host", ""))
                if token:
                    secret = hashlib.sha256(token.encode()).hexdigest()
                    info["token_proof"] = central.central_proof(secret, query["nonce"], f"{query['host']}|{info['addr']}")
            return info
        return super().get_json(path, timeout)

    def post_json(self, path, payload, timeout=None):
        if path == "/agents/join/start":
            if not self.signs:
                raise http_error(404, "Not Found")
            self.joins.append(payload)
            y_hex, k = pin_join.central_reply(self.secret, self.central_id, self._addr(), payload["host"],
                                              payload["device_id"], payload["x"])
            session = f"s{len(self.joins)}"
            self.sessions[session] = k
            return {"session": session, "y": y_hex, "confirm": pin_join.confirm(k, "central"), "id": self.central_id,
                    "addr": self._addr()}
        if path == "/agents/join/finish":
            self.finishes.append(payload)
            k = self.sessions.pop(payload.get("session"), None)
            if k is None or payload.get("confirm") != pin_join.confirm(k, "pc"):
                raise http_error(403, "연결 키가 맞지 않습니다")
            self.valid_tokens.add("tok-key")
            self.host_tokens[self.assign] = "tok-key"
            return {"token": "tok-key", "host": self.assign}
        return super().post_json(path, payload, timeout)


class PureTest(unittest.TestCase):
    def test_key_and_beacon(self):
        self.assertEqual(normalize_join_key("48 21"), KEY)
        self.assertEqual(normalize_join_key(" 48-21 "), KEY)
        for old in ("K7Q2-M9XA-3PTR", "K7Q2M9XA", "123", "12345", "１２３４"):   # 예전 꼴 · 모양이 아닌 것
            self.assertEqual(normalize_join_key(old), "", old)
        info = parse_beacon_info(json.dumps({"app": central.DISCOVERY_APP_ID, "port": 8000, "id": "K7Q2",
                                             "name": "3F"}).encode(), "10.0.0.5")
        self.assertEqual(info, {"url": "http://10.0.0.5:8000", "id": "K7Q2", "name": "3F"})
        # ID 없는 방송은 중앙이 아니다 — 중앙은 늘 ID 를 싣는다 (D2 — 예전엔 'ID 없는 옛 중앙' 으로 골랐다)
        idless = json.dumps({"app": central.DISCOVERY_APP_ID, "port": 8000, "name": "3F"}).encode()
        self.assertIsNone(parse_beacon_info(idless, "10.0.0.5"))

    def test_the_pin_join_is_the_same_as_the_central(self):
        """짝 맞추기의 값 — 중앙 tests/test_join_key.py 가 같은 값을 고정한다 (app/pin_join.py 는 두 저장소에 같은 파일)."""
        self.assertEqual(hashlib.sha256(pin_join.to_hex(pin_join.M).encode()).hexdigest()[:16], "361d417a59c723fb")
        self.assertEqual(hashlib.sha256(pin_join.to_hex(pin_join.N).encode()).hexdigest()[:16], "5b0dc582b48c2655")
        x = int.from_bytes(hashlib.sha256(b"coredot-test-x").digest() * 8, "big") % pin_join.Q
        y = int.from_bytes(hashlib.sha256(b"coredot-test-y").digest() * 8, "big") % pin_join.Q
        _, x_hex = pin_join.pc_start("4821", "K7Q2", x=x)
        y_hex, k = pin_join.central_reply("4821", "K7Q2", "10.0.0.5:8000", "KIOSK1", "dev-00000001", x_hex, y=y)
        self.assertEqual(hashlib.sha256(x_hex.encode()).hexdigest(),
                         "8c6a51bc608ca62cb51be7aa130523b402adfe4e85eec3dd5d65b92be991ad9e")
        self.assertEqual(hashlib.sha256(y_hex.encode()).hexdigest(),
                         "06faf05495f7de56eb7b71da4234f6530d8367868a276d57a3a6d935ef997dc4")
        self.assertEqual(k.hex(), "43336d2d903a4897b06160ad0a01ba6fb16715d151977f8630d648f269935e0e")
        self.assertEqual(pin_join.pc_finish("4821", "K7Q2", "10.0.0.5:8000", "KIOSK1", "dev-00000001", x, x_hex, y_hex), k)
        self.assertNotEqual(pin_join.pc_finish("4822", "K7Q2", "10.0.0.5:8000", "KIOSK1", "dev-00000001", x, x_hex, y_hex), k)

    def test_which_central_to_join(self):
        a = {"url": "http://10.0.0.5:8000", "id": "K7Q2", "name": "3F"}
        b = {"url": "http://10.0.0.6:8000", "id": "ZZ99", "name": "1F"}
        self.assertEqual(pick_central([a, b], {"ZZ99"}), b)                # 예전에 붙었던 중앙
        self.assertIsNone(pick_central([a, b]))                            # 여럿인데 근거가 없으면 붙지 않는다
        self.assertEqual(pick_central([a]), a)                             # 하나뿐이면
        self.assertEqual(pick_central([b, a], try_any=True), a)            # 키가 있으면 차례로 — 짝 맞추기가 가려 준다
        self.assertIsNone(pick_central([], try_any=True))


class JoinTest(unittest.TestCase):
    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        central.JOIN_WRONG_WAIT = 0.05
        KeyCentral.secret = KEY
        KeyCentral.addr = None
        self.addCleanup(lambda: setattr(KeyCentral, "secret", KEY))
        self.addCleanup(lambda: setattr(KeyCentral, "addr", None))
        self.fakes = []
        self.fake = None

        def factory(target, token=""):
            self.fake = KeyCentral(target, token)
            self.fakes.append(self.fake)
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
        cfg, link, events = self.make(**{KEY_JOIN: "48 21"})
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(self.fake.offers, [])                              # 번호를 내지 않았다
        self.assertEqual(self.fake.joins[0]["device_id"], link.device_id)
        # 키는 오가지 않는다 — 첫 걸음에는 짝 맞추기 값(x)뿐. 16진수 덩어리(x · 기기 ID · 세션)에는 숫자 4자리가 우연히 들어 있을
        # 수 있다 — 글자 그대로 키인 칸이 없고, 16진수가 아닌 칸에 키가 없는지만 본다 (예전 검사는 1% 남짓 거짓으로 틀렸다)
        for sent in (m for f in self.fakes for m in f.joins + f.finishes):
            for name, value in sent.items():
                text = json.dumps(value)
                self.assertNotIn(KEY, {str(value), str(value).replace(" ", "")}, name)
                if not (isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F-]+", value)):
                    self.assertNotIn(KEY, text, name)
        self.assertEqual(len(self.fake.joins[0]["x"]), 512)
        # 중앙이 붙여 준 '-2' 는 그 중앙에서만 (B6) — 이 PC 의 이름(KEY_HOST)은 그대로, 다른 중앙에는 원래 이름으로
        self.assertEqual((link.host, cfg.get(KEY_HOST)), ("KIOSK1-2", "KIOSK1"))
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["token"], "tok-key")
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["host"], "KIOSK1-2")
        self.assertTrue(cfg.get(KEY_CENTRALS)["K7Q2"]["proof"])            # 키를 아는 중앙 — 다음부터 서명 없는 이 ID 는 가짜
        self.assertIn(("host", "KIOSK1-2"), events)
        self.assertTrue(wait_until(lambda: self.fake.heartbeats and self.fake.heartbeats[-1].get("device_id") == link.device_id))
        link.stop()

    def test_a_wrong_key_does_not_connect_and_tells_the_central(self):
        cfg, link, _ = self.make(**{KEY_JOIN: "1111"})
        with mock.patch.object(central, "find_centrals", return_value=[]), \
                mock.patch.object(central, "DISCOVERY_WAIT_SECONDS", 0.05):
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "key"))
            time.sleep(0.2)
            self.assertFalse(link.connected)
            link.stop()
        self.assertEqual(cfg.get(KEY_CENTRALS, {}), {})
        # 중앙의 확인값이 맞지 않았다 — 빈 확인값으로 끝 걸음을 보내 중앙이 '틀림' 을 기록하게 하고, 같은 키로 되풀이하지 않는다
        self.assertEqual([f["confirm"] for f in self.fake.finishes], [""])
        self.assertEqual(sum(len(f.joins) for f in self.fakes), 1)

    def test_with_several_centrals_the_one_that_knows_the_key_is_joined(self):
        """같은 네트워크에 중앙이 여럿 (층마다) — 키에 중앙 ID 가 없어도, 키를 모르는 중앙은 짝 맞추기가 맞지 않아 다음으로."""
        heard = [{"url": "http://10.0.0.5:8000", "id": "AAAA", "name": "3F"},
                 {"url": "http://10.0.0.6:8000", "id": "BBBB", "name": "1F"}]

        def factory(target, token=""):
            fake = self.factory(target, token)
            fake.central_id = "AAAA" if "10.0.0.5" in target else "BBBB"
            fake.secret = "7777" if "10.0.0.5" in target else KEY      # 3F 는 다른 키, 1F 가 이 키의 중앙
            return fake

        cfg = FakeConfig(**{central.KEY_ENABLED: True, KEY_HOST: "KIOSK1", KEY_JOIN: KEY})
        link = CentralLink(cfg, FakePrinters(), client_factory=factory)
        with mock.patch.object(central, "find_centrals", return_value=heard), \
                mock.patch.object(central, "DISCOVERY_WAIT_SECONDS", 0.05):
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "connected"))
            link.stop()
        self.assertEqual(link.central_id, "BBBB")
        self.assertEqual(link.client.target, "http://10.0.0.6:8000")   # 다음에는 붙었던 중앙(BBBB)을 먼저 고른다
        wrong = [f for f in self.fakes if f.central_id == "AAAA" and f.finishes]
        self.assertTrue(wrong and all(x["confirm"] == "" for f in wrong for x in f.finishes))   # 3F 에는 확인값을 주지 않았다

    def test_a_device_passing_the_join_on_from_another_address_gets_nothing(self):
        """사이에서 값을 옮겨 주는 기기 — 중앙이 적은 '닿은 주소' 가 PC 가 찾아간 주소가 아니면 확인값을 맞게 계산하지 않고,
        토큰을 받을 끝 걸음을 보내지 않는다."""
        class Relayed(KeyCentral):
            def get_json(self, path, timeout=None):
                info = super().get_json(path, timeout)
                if path.startswith("/central/info") and "addr" in info:
                    info["addr"] = self._addr_seen_by_pc()
                return info

            def _addr_seen_by_pc(self):
                parts = urllib.parse.urlsplit(self.target)
                return parts.hostname + (f":{parts.port}" if parts.port else "")

        KeyCentral.addr = "10.0.0.5:8000"      # 진짜 중앙이 짝 맞추기에 섞는 주소 (PC 가 찾아간 곳이 아니다)

        def factory(target, token=""):
            self.fake = Relayed(target, token)
            self.fakes.append(self.fake)
            return self.fake

        cfg = FakeConfig(**{central.KEY_ENABLED: True, central.KEY_URL: "http://127.0.0.1:8000", KEY_HOST: "KIOSK1",
                            KEY_JOIN: KEY})
        link = CentralLink(cfg, FakePrinters(), client_factory=factory)
        with mock.patch.object(central, "find_centrals", return_value=[]), \
                mock.patch.object(central, "DISCOVERY_WAIT_SECONDS", 0.05):
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "key"))
            link.stop()
        self.assertEqual(cfg.get(KEY_CENTRALS, {}), {})
        self.assertTrue(all(x["confirm"] == "" for f in self.fakes for x in f.finishes))

    def test_a_new_key_typed_on_screen_is_tried_even_with_a_token(self):
        """화면에서 키를 새로 넣었다 — 토큰이 있어도 그 키로 붙어 본다 (다른 중앙으로 옮기려고 넣은 키일 수 있다). 지금 중앙이
        그 키를 알면 새 토큰으로 그대로."""
        cfg, link, _ = self.make(**{KEY_JOIN: KEY, KEY_CENTRALS: {"K7Q2": {"token": "tok-old", "host": "KIOSK1"}}})
        link.key_changed()
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()
        self.assertEqual(len(self.fake.joins), 1)
        self.assertEqual(cfg.get(KEY_CENTRALS)["K7Q2"]["token"], "tok-key")
        self.assertFalse(link._rejoin)

    def test_a_device_id_is_made_once_and_kept(self):
        cfg, link, _ = self.make()
        first = link.device_id
        self.assertEqual(CentralLink(cfg, FakePrinters(), client_factory=self.factory).device_id, first)
        self.assertGreaterEqual(len(first), 8)


if __name__ == "__main__":
    unittest.main()
