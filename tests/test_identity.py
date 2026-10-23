# -*- coding: utf-8 -*-
"""키오스크 PC 신원 (B6) — 설정째 옮겨도 다른 PC 가 이 PC 인 척 못 하고, 가짜 중앙에 키 · 토큰을 넘기지 않는다.

- config.json 의 토큰 · 연결 키는 윈도우 DPAPI(이 PC 범위)로 감춘다 — 다른 PC 에서는 빈칸
- 기기 ID 는 이 PC 의 지문(MachineGuid + PC 이름)과 함께 둔다 — 다른 PC 의 설정이면 새로 만들고 토큰을 버린다
- 모르는 중앙에는 다른 중앙의 토큰을 보내지 않는다, 중앙이 붙여 준 '-2' 는 그 중앙에서만
- 서명할 줄 알던 중앙 ID 가 서명 없이 답하면 가짜 — 키 · 토큰을 보내지 않고 그 주소는 다시 고르지 않는다
- 크롬의 사설망 사전 요청에 허용 헤더
"""
import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from app import central, secret
from app.central import KEY_CENTRALS, KEY_DEVICE, KEY_DEVICE_MACHINE, KEY_HOST, KEY_JOIN, CentralLink
from app.config import Config
from tests.test_central import FakeConfig, FakePrinters, wait_until
from tests.test_join_key_link import KEY, KeyCentral


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


from tests.test_central import FakeCentral, http_error  # noqa: E402


class NotACentral(FakeCentral):
    """/central/info 를 모르는 것 (404) — 다른 프로그램, 또는 ID 없이 중앙인 척하는 기기."""

    def get_json(self, path, timeout=None):
        if path.startswith("/central/info"):
            raise http_error(404, "Not Found")
        return super().get_json(path, timeout)


class IdlessAnswer(FakeCentral):
    """/central/info 에 답하고 닿은 주소까지 싣지만 ID 가 없다 — 중앙인 척하는 다른 프로그램. 닿은 주소가 있으니 ID 를 보지
    않으면 '확인됨' 으로 지나가 연결 번호를 낸다 (변이 P2 — 주소도 없는 답은 주소 검사가 따로 막아 ID 검사를 가리지 못했다)."""

    def get_json(self, path, timeout=None):
        info = super().get_json(path, timeout)
        if path.startswith("/central/info") and isinstance(info, dict):
            info = {k: v for k, v in info.items() if k != "id"}
        return info


class SecretTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "config.json")

    @unittest.skipUnless(secret.available(), "윈도우 DPAPI 없음")
    def test_tokens_and_the_key_are_hidden_on_disk_and_read_back(self):
        cfg = Config(self.path)
        cfg.set(KEY_JOIN, KEY)
        cfg.set(KEY_CENTRALS, {"K7Q2": {"token": "tok-abc", "host": "KIOSK1"}})
        raw = read(self.path)
        for plain in ('"' + KEY + '"', "tok-abc"):
            self.assertNotIn(plain, raw)
        again = Config(self.path)
        self.assertEqual(again.get(KEY_JOIN), KEY)
        self.assertEqual(again.get(KEY_CENTRALS), {"K7Q2": {"token": "tok-abc", "host": "KIOSK1"}})

    @unittest.skipUnless(secret.available(), "윈도우 DPAPI 없음")
    def test_a_key_written_by_hand_is_hidden_once_and_a_copied_secret_reads_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({KEY_JOIN: KEY, "central_tokens": {"X": {"token": "dpapi:QUJD"}}}, f)
        cfg = Config(self.path)
        self.assertNotIn('"' + KEY + '"', read(self.path))   # 켤 때 감췄다
        self.assertEqual(cfg.get(KEY_JOIN), KEY)
        with self.assertLogs("app.secret", "WARNING"):
            secret._warned.clear()
            self.assertEqual(cfg.get(KEY_CENTRALS)["X"]["token"], "")              # 다른 PC 에서 감춘 것 — 빈칸


class DeviceTest(unittest.TestCase):
    def test_a_config_from_another_pc_gets_a_new_device_and_drops_its_tokens(self):
        cfg = FakeConfig(**{KEY_DEVICE: "dev-from-other-pc", KEY_DEVICE_MACHINE: "otherpc000000000",
                            KEY_CENTRALS: {"K7Q2": {"token": "tok-other"}}, KEY_HOST: "OTHER-PC"})
        with mock.patch.object(central, "machine_fingerprint", return_value="thispc0000000000"), \
                self.assertLogs("app.central", "WARNING"):
            link = CentralLink(cfg, FakePrinters())
        self.assertNotEqual(link.device_id, "dev-from-other-pc")
        self.assertEqual(cfg.get(KEY_CENTRALS), {})
        self.assertEqual(cfg.get(KEY_HOST), "OTHER-PC")   # 사람이 적어 둔 이름은 그대로 (중앙이 겹치면 '-2' 를 준다)
        self.assertEqual(cfg.get(KEY_DEVICE_MACHINE), "thispc0000000000")

    def test_the_same_pc_keeps_its_device(self):
        cfg = FakeConfig(**{KEY_DEVICE: "dev-mine-1234567", KEY_DEVICE_MACHINE: "thispc0000000000",
                            KEY_CENTRALS: {"K7Q2": {"token": "tok"}}})
        with mock.patch.object(central, "machine_fingerprint", return_value="thispc0000000000"):
            link = CentralLink(cfg, FakePrinters())
        self.assertEqual((link.device_id, link._token_for("K7Q2")), ("dev-mine-1234567", "tok"))

    def test_another_centrals_token_is_never_sent_and_its_name_stays_there(self):
        cfg = FakeConfig(**{KEY_CENTRALS: {"AAAA": {"token": "tok-a", "host": "KIOSK1-2"}}})
        link = CentralLink(cfg, FakePrinters())
        self.assertEqual(link._token_for("AAAA"), "tok-a")
        self.assertEqual(link._token_for("BBBB"), "")          # 모르는 중앙 — 예전엔 마지막 토큰
        self.assertEqual(link._token_for(""), "")              # ID 없는 것 — 중앙이 아니다
        self.assertEqual((link._host_for("AAAA"), link._host_for("BBBB")), ("KIOSK1-2", link.base_host))


class FakeCentralTest(unittest.TestCase):
    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        KeyCentral.central_id = "K7Q2"
        KeyCentral.secret = KEY
        KeyCentral.signs = True
        self.addCleanup(lambda: setattr(KeyCentral, "signs", True))
        self.addCleanup(lambda: setattr(KeyCentral, "secret", KEY))
        self.addCleanup(lambda: setattr(KeyCentral, "addr", None))
        self.fakes = []

    def factory(self, url, token=""):
        fake = KeyCentral(url, token)
        self.fakes.append(fake)
        return fake

    def joins(self):
        return sum(len(f.joins) for f in self.fakes)

    def test_a_central_that_used_to_sign_and_now_does_not_is_a_fake(self):
        """서명할 줄 알던 ID 로 서명 없이 답한다 — 같은 ID 로 방송하는 다른 기기. 키도 토큰도 보내지 않는다."""
        cfg = FakeConfig(**{KEY_JOIN: KEY, central.KEY_URL: "http://fake",
                            KEY_CENTRALS: {"K7Q2": {"token": "tok-key", "host": "KIOSK1", "proof": True}}})
        KeyCentral.signs = False
        link = CentralLink(cfg, FakePrinters(), client_factory=self.factory)
        with mock.patch.object(central, "find_centrals", return_value=[]), self.assertLogs("app.central", "WARNING") as logs:
            link.start()
            self.assertTrue(wait_until(lambda: link.state == "fake" or "http://fake" in link._bad_urls))
            link.stop()
        self.assertEqual(self.joins(), 0)
        self.assertTrue(all(not f.heartbeats for f in self.fakes))   # 토큰을 실은 신호도 보내지 않았다
        self.assertIn("http://fake", link._bad_urls)
        self.assertTrue(any("가짜" in line for line in logs.output))

    def test_a_proof_signed_at_another_address_is_a_relay_and_nothing_is_sent(self):
        """서명을 옮겨 주는 가짜 (B 전체 검증에서 찾음) — 같은 네트워크의 기기가 PC 의 nonce 로 진짜 중앙(열린 길)에 물어 그 서명을
        그대로 건넨다. 서명은 맞지만 진짜 중앙이 적은 '닿은 주소'(10.0.0.5:8000)가 PC 가 찾아간 주소(evil)가 아니다 — 예전엔
        통과해 토큰을 신호마다 가짜에게 보냈다. 이제 키도 토큰도 보내지 않고 그 주소는 다시 고르지 않는다."""
        cfg = FakeConfig(**{KEY_JOIN: KEY, central.KEY_URL: "http://evil:8000",
                            KEY_CENTRALS: {"K7Q2": {"token": "tok-key", "host": "KIOSK1-2", "proof": True}}})
        KeyCentral.addr = "10.0.0.5:8000"

        def factory(url, token=""):
            fake = self.factory(url, token)
            fake.host_tokens["KIOSK1-2"] = "tok-key"     # 진짜 중앙이 그 PC 토큰으로도 서명해 준다
            fake.valid_tokens.add("tok-key")
            return fake

        link = CentralLink(cfg, FakePrinters(), client_factory=factory)
        with mock.patch.object(central, "find_centrals", return_value=[]), self.assertLogs("app.central", "WARNING") as logs:
            link.start()
            self.assertTrue(wait_until(lambda: "http://evil:8000" in link._bad_urls))
            link.stop()
        self.assertEqual(self.joins(), 0)
        self.assertTrue(all(not f.heartbeats and not f.offers for f in self.fakes))
        self.assertTrue(any("10.0.0.5:8000" in line for line in logs.output))

    def test_a_device_that_does_not_sign_gets_nothing_with_a_key_or_without(self):
        """중앙 ID 는 대지만 닿은 주소 · 서명이 없는 기기 — 중앙이 아니다. 키로 붙지도, 연결 번호로 빠지지도 않는다 (번호는 신청에
        실려 가므로 가짜가 스스로 승인하면 손님 카드가 그쪽으로 간다). 예전엔 '옛 판 중앙' 으로 보고 키가 없으면 번호로 붙었다."""
        KeyCentral.signs = False
        for extra in ({KEY_JOIN: KEY}, {}):
            self.fakes = []
            cfg = FakeConfig(**{central.KEY_URL: "http://fake", **extra})
            link = CentralLink(cfg, FakePrinters(), client_factory=self.factory)
            with mock.patch.object(central, "find_centrals", return_value=[]), \
                    self.assertLogs("app.central", "WARNING") as logs:
                link.start()
                self.assertTrue(wait_until(lambda: "http://fake" in link._bad_urls), extra)
                link.stop()
            self.assertEqual(self.joins(), 0)
            self.assertTrue(all(not f.heartbeats and not f.offers for f in self.fakes), extra)
            self.assertTrue(any("중앙이 아닙니다" in line for line in logs.output), extra)

    def test_an_answer_without_an_id_is_not_a_central_either(self):
        """/central/info 가 답은 하는데 ID 가 없다 — 404 와 같다: 키 · 토큰 · 연결 번호 아무것도 보내지 않고 그 주소는 다시 고르지
        않는다 (D2 재검사 커버리지에서 시험이 안 지나가던 줄)."""
        fakes = []

        def factory(url, token=""):
            fakes.append(IdlessAnswer(url, token))
            return fakes[-1]

        for extra in ({KEY_JOIN: KEY}, {}):
            cfg = FakeConfig(**{central.KEY_URL: "http://idless", **extra})
            link = CentralLink(cfg, FakePrinters(), client_factory=factory)
            with mock.patch.object(central, "find_centrals", return_value=[]), self.assertLogs("app.central", "WARNING"):
                link.start()
                self.assertTrue(wait_until(lambda: "http://idless" in link._bad_urls), extra)
                link.stop()
            self.assertTrue(all(not f.offers and not f.heartbeats for f in fakes), extra)

    def test_something_without_central_info_is_not_a_central_with_a_key_or_without(self):
        """/central/info 가 404 — 다른 프로그램(또는 그런 척하는 기기). 키가 있든 없든 아무것도 보내지 않는다. 예전엔 'ID 없는
        옛 중앙' 으로 보고 키가 없으면 연결 번호로 붙었다."""
        for extra in ({KEY_JOIN: KEY}, {}):
            fakes = []

            def factory(url, token=""):
                fakes.append(NotACentral(url, token))
                return fakes[-1]

            cfg = FakeConfig(**{central.KEY_URL: "http://other", **extra})
            link = CentralLink(cfg, FakePrinters(), client_factory=factory)
            with mock.patch.object(central, "find_centrals", return_value=[]), self.assertLogs("app.central", "WARNING"):
                link.start()
                self.assertTrue(wait_until(lambda: "http://other" in link._bad_urls), extra)
                link.stop()
            self.assertTrue(all(not f.offers and not f.heartbeats for f in fakes), extra)

    def test_the_signed_address_must_be_where_this_pc_went(self):
        match = central.addr_matches
        self.assertTrue(match("http://10.0.0.5:8000", "10.0.0.5:8000"))
        self.assertFalse(match("http://10.0.0.66:8000", "10.0.0.5:8000"))       # 다른 기기
        self.assertFalse(match("http://10.0.0.5:8000", "10.0.0.5:8100"))        # 같은 PC 의 다른 프로그램
        self.assertTrue(match("http://10.0.0.5", "10.0.0.5:80"))                # 기본 포트
        self.assertTrue(match("http://localhost:8100", "127.0.0.1:8100"))       # 이 PC 를 중앙으로
        self.assertTrue(match("http://[::1]:8100", "[::1]:8100"))
        # 같은 PC 안의 중계(무선 시험의 고장 넣기 등)는 포트가 달라도 — 이 PC 의 프로그램은 이 PC 의 비밀(DPAPI, PC 범위)을 어차피 읽는다
        self.assertTrue(match("http://127.0.0.1:9101", "127.0.0.1:8020"))
        self.assertTrue(match("http://localhost:9101", "[::1]:8020"))
        self.assertFalse(match("http://10.0.0.5:9101", "127.0.0.1:8020"))       # 다른 기기로 찾아갔는데 루프백 서명
        self.assertFalse(match("http://127.0.0.1:9101", "10.0.0.5:8020"))       # 이 PC 로 찾아갔는데 다른 기기의 서명
        self.assertTrue(match("http://real", "real"))                           # 시험 흉내(이름 그대로)
        self.assertFalse(match("http://10.0.0.5:8000", ""))                     # 주소를 안 적은 서명
        self.assertFalse(match("http://10.0.0.5:8000", "garbage::x"))

    def test_a_joined_central_is_remembered_and_its_token_keeps_working_after_the_key_changes(self):
        """키로 붙은 중앙은 '확인한 중앙' 으로 기억된다. 중앙에서 키를 바꿔도(이미 붙은 PC 는 그대로) 토큰 서명으로 진짜인지
        확인하고 키는 다시 쓰지 않는다."""
        cfg = FakeConfig(**{KEY_JOIN: KEY, central.KEY_URL: "http://real"})
        link = CentralLink(cfg, FakePrinters(), client_factory=self.factory)
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()
        self.assertTrue(cfg.get(KEY_CENTRALS)["K7Q2"].get("proof"))
        KeyCentral.secret = "5555"          # 중앙이 키를 바꿨다

        def factory(url, token=""):
            fake = self.factory(url, token)
            fake.host_tokens["KIOSK1-2"] = "tok-key"
            fake.valid_tokens.add("tok-key")
            return fake

        joined_before = self.joins()
        link2 = CentralLink(cfg, FakePrinters(), client_factory=factory)
        link2.start()
        self.assertTrue(wait_until(lambda: link2.state == "connected"))
        link2.stop()
        self.assertEqual(self.joins(), joined_before)      # 키로 다시 붙지 않았다 — 토큰으로

    def test_a_long_key_from_before_is_not_a_key_and_the_token_still_works(self):
        """숫자 4자리가 아닌 키(12 · 8글자 따위)가 설정에 있는 PC — 키로 읽지 않는다. 토큰이 있으면 그대로 붙고(키를 쓸 일이
        없다), 토큰이 없으면 연결 번호로."""
        cfg = FakeConfig(**{KEY_JOIN: KEY, central.KEY_URL: "http://real"})
        link = CentralLink(cfg, FakePrinters(), client_factory=self.factory)
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()
        cfg.set(KEY_JOIN, "K7Q2-M9XA-3PTR")

        def factory(url, token=""):
            fake = self.factory(url, token)
            fake.host_tokens["KIOSK1-2"] = "tok-key"
            fake.valid_tokens.add("tok-key")
            return fake

        joined_before = self.joins()
        link2 = CentralLink(cfg, FakePrinters(), client_factory=factory)
        self.assertEqual(link2.join_key, "")
        link2.start()
        self.assertTrue(wait_until(lambda: link2.state == "connected"))
        link2.stop()
        self.assertEqual(self.joins(), joined_before)


class PrivateNetworkTest(unittest.TestCase):
    def call(self, method, path, headers):
        from app import api

        scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
                 "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()], "http_version": "1.1",
                 "scheme": "http", "server": ("127.0.0.1", 8000), "client": ("127.0.0.1", 5000), "root_path": ""}
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        asyncio.run(api.api(scope, receive, send))
        start = next(m for m in sent if m["type"] == "http.response.start")
        return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}

    def test_a_chrome_preflight_from_a_public_site_is_allowed(self):
        status, headers = self.call("OPTIONS", "/print-image", {
            "Origin": "https://photo.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Private-Network": "true"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-private-network"), "true")

if __name__ == "__main__":
    unittest.main()


class IdlessFakeTest(unittest.TestCase):
    """다시 점검의 보안 리뷰: 진짜 중앙(K7Q2)의 서명을 기억한 PC 가, /central/info 에 404 로 답하는(ID 없는) 기기를 만나면 예전엔
    '옛 중앙' 으로 보고 전역 토큰을 신호마다 실어 보냈다 (그 토큰으로 진짜 중앙에 이 PC 인 척). 연결 번호로도 빠지면 안 된다 —
    번호는 신청에 실려 가 가짜가 스스로 승인하면 손님 카드가 그쪽으로 간다."""

    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05

    def test_a_pc_that_knows_a_signing_central_sends_nothing_to_an_idless_one(self):
        fakes = []

        def factory(url, token=""):
            fakes.append(NotACentral(url, token))
            fakes[-1].valid_tokens.add("tok-real")
            return fakes[-1]

        cfg = FakeConfig(**{central.KEY_URL: "http://idless",
                            KEY_CENTRALS: {"K7Q2": {"token": "tok-real", "host": "KIOSK1", "proof": True}}})
        link = CentralLink(cfg, FakePrinters(), client_factory=factory)
        with mock.patch.object(central, "find_centrals", return_value=[]), self.assertLogs("app.central", "WARNING"):
            link.start()
            self.assertTrue(wait_until(lambda: "http://idless" in link._bad_urls))
            link.stop()
        self.assertTrue(all(not f.heartbeats and not f.offers for f in fakes))
        self.assertTrue(all(f.token != "tok-real" for f in fakes))


class BadUrlTest(unittest.TestCase):
    """중앙이 아니었던 · 가짜였던 주소는 한동안만 고르지 않는다 — 그 주소를 나중에 진짜 중앙이 쓰게 되면(공유기가 IP 를 다시 줌)
    방송으로만 찾는 PC 가 껐다 켤 때까지 붙지 못했다 (D2 검토). 다시 묻는 것에는 키도 토큰도 싣지 않는다."""

    def test_a_bad_address_is_tried_again_after_a_while_and_on_restart(self):
        link = CentralLink(FakeConfig(), FakePrinters())
        link._bad_urls["http://x:8000"] = time.monotonic()
        self.assertTrue(link._is_bad("http://x:8000"))
        self.assertFalse(link._is_bad("http://y:8000"))
        link._bad_urls["http://x:8000"] = time.monotonic() - central.BAD_URL_SECONDS - 1
        self.assertFalse(link._is_bad("http://x:8000"))
        self.assertNotIn("http://x:8000", link._bad_urls)
        link._bad_urls["http://z:8000"] = time.monotonic()
        with mock.patch.object(central, "find_centrals", return_value=[]):
            link.start()
            link.stop()
        self.assertEqual(link._bad_urls, {})
