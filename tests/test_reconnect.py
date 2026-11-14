# -*- coding: utf-8 -*-
"""중앙이 끊겼다 살아나면 코어닷프린트를 껐다 켜지 않아도 다시 붙는다 (현장 2026-11-14).

- 같은 주소로 살아남 — 키가 있든 없든
- 중앙 PC 의 주소가 바뀌어 살아남(공유기 · 와이파이가 끊겼다 붙으며 새 주소) — 키가 있든 없든. 예전엔 연결 번호로 붙은 PC(키 없음)가
  옛 주소만 두드리며 '끊김' 그대로였다 — 붙어 있는 동안(_serve)의 다시 찾기가 키가 있을 때만이었다
- 신호를 꾸리다 예외가 나도 신호 스레드가 죽지 않는다 — 죽으면 중앙이 살아나도 '끊김' 그대로였다
"""
import time
import unittest
from unittest import mock

from app import central
from app.central import CentralLink, KEY_CENTRALS, KEY_HOST, KEY_JOIN
from tests.test_central import FakeConfig, FakePrinters, wait_until
from tests.test_join_key_link import KEY, KeyCentral

OLD, NEW = "http://10.0.0.5:8000", "http://10.0.0.9:8000"
UP = set()   # 지금 닿는 중앙 주소들


class OutageCentral(KeyCentral):
    """UP 에 든 주소에서만 답하는 중앙 — 이 PC(KIOSK1)는 이미 tok-key 로 붙어 있었다."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.valid_tokens.add("tok-key")
        self.host_tokens["KIOSK1"] = "tok-key"

    def get_json(self, path, timeout=None):
        if self.target not in UP:
            raise OSError("unreachable")
        return super().get_json(path, timeout)

    def post_json(self, path, payload, timeout=None):
        if self.target not in UP:
            raise OSError("unreachable")
        return super().post_json(path, payload, timeout)


def heard(*_a, **_k):
    """방송 — 지금 살아 있는 중앙만 들린다."""
    return [{"url": url, "id": OutageCentral.central_id, "name": "CENTRAL"} for url in sorted(UP)]


class ReconnectTest(unittest.TestCase):
    def setUp(self):
        UP.clear()
        UP.add(OLD)
        patches = [mock.patch.multiple(central, HEARTBEAT_SECONDS=0.05, RETRY_SECONDS=0.02, POLL_TIMEOUT=0.05,
                                       REDISCOVER_SECONDS=0.3, DISCOVERY_WAIT_SECONDS=0.05),
                   mock.patch.object(central, "find_centrals", side_effect=heard)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(UP.clear)

    def make(self, key):
        extra = {KEY_JOIN: KEY} if key else {}
        cfg = FakeConfig(**{central.KEY_ENABLED: True, central.KEY_URL: OLD, KEY_HOST: "KIOSK1",
                            KEY_CENTRALS: {OutageCentral.central_id: {"token": "tok-key", "host": "KIOSK1", "url": OLD}},
                            **extra})
        link = CentralLink(cfg, FakePrinters(), client_factory=OutageCentral)
        self.addCleanup(link.stop)
        return cfg, link

    def outage(self, link, comes_back_at):
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        UP.clear()                                    # 중앙이 끊김
        self.assertTrue(wait_until(lambda: link.state != "connected"))
        time.sleep(0.8)                               # REDISCOVER_SECONDS 보다 오래
        UP.add(comes_back_at)                         # 중앙이 살아남
        self.assertTrue(wait_until(lambda: link.state == "connected", timeout=5), link.state)
        self.assertEqual(link.target, comes_back_at)

    def test_same_address_without_key(self):
        _, link = self.make(key=False)
        self.outage(link, OLD)

    def test_same_address_with_key(self):
        _, link = self.make(key=True)
        self.outage(link, OLD)

    def test_new_address_without_key(self):
        cfg, link = self.make(key=False)
        self.outage(link, NEW)
        self.assertEqual(cfg.get(central.KEY_URL), NEW)   # 새 주소를 저장 — 다음에 켤 때도 그 주소로

    def test_new_address_with_key(self):
        cfg, link = self.make(key=True)
        self.outage(link, NEW)
        self.assertEqual(cfg.get(central.KEY_URL), NEW)

    def test_a_heartbeat_error_does_not_kill_the_heartbeat(self):
        _, link = self.make(key=False)
        real = link.heartbeat_once
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] in (3, 4):
                raise RuntimeError("신호를 꾸리다 예외")
            return real()

        with mock.patch.object(link, "heartbeat_once", side_effect=flaky):
            link.start()
            self.assertTrue(wait_until(lambda: calls["n"] >= 6))   # 예외 뒤에도 신호가 계속 간다
            self.assertTrue(wait_until(lambda: link.state == "connected"))


if __name__ == "__main__":
    unittest.main()
