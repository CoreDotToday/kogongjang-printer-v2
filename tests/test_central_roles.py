# -*- coding: utf-8 -*-
"""중앙제어 '프린터 위치' (2.10.5) — 프린터가 이 PC 에(대행) / 중앙 PC 에(넘기기만)."""
import time
import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import central
from app.central import CentralLink, KEY_ROLE, ROLE_FORWARD
from tests.test_central import FakeCentral, FakeConfig, FakePrinters, wait_until


class Central(FakeCentral):
    """중앙 흉내 + /session(구성) + 지시 기다림 횟수."""

    print_via = "agents"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.polls = 0

    def get_json(self, path, timeout=None):
        if path == "/session":
            return {"version": "2.2.4", "print_via": self.print_via}
        if path.endswith("/poll"):
            self.polls += 1
        return super().get_json(path, timeout)


class RoleTest(unittest.TestCase):
    def setUp(self):
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        self.fake = None

        def factory(target, api_key="", token=""):
            self.fake = Central(target, api_key, token)
            return self.fake
        self.factory = factory

    def tearDown(self):
        central.set_link(None)

    def make(self, role):
        cfg = FakeConfig(**{central.KEY_ENABLED: True, central.KEY_URL: "http://127.0.0.1:8000", "central_host": "KIOSK1",
                            central.KEY_TOKEN: "tok-1", KEY_ROLE: role})
        return CentralLink(cfg, FakePrinters(), client_factory=self.factory)

    def test_forward_only_sends_no_printers_and_waits_for_no_commands(self):
        link = self.make(ROLE_FORWARD)
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        time.sleep(0.3)
        beat = self.fake.heartbeats[-1]
        self.assertEqual((beat["printers"], beat["role"]), ([], "forward"))
        self.assertEqual(self.fake.polls, 0)
        link.stop()

    def test_agent_role_reports_printers_and_polls(self):
        link = self.make("agent")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected" and self.fake.polls > 0))
        self.assertEqual(self.fake.heartbeats[-1]["role"], "agent")
        self.assertTrue(self.fake.heartbeats[-1]["printers"])
        link.stop()

    def test_an_agent_on_a_local_central_is_told_its_printers_are_not_used(self):
        Central.print_via = "local"
        try:
            link = self.make("agent")
            with self.assertLogs("app.central", "WARNING") as logs:
                link.start()
                self.assertTrue(wait_until(lambda: link.central_print_via == "local"))
            self.assertTrue(any("프린터가 중앙 PC 에" in line for line in logs.output))
            link.stop()
        finally:
            Central.print_via = "agents"

    def test_forward_only_never_falls_back_to_this_pcs_default_printer(self):
        from app import api

        link = mock.Mock(enabled=True, connected=False, forward_only=True)
        with mock.patch.object(central, "get_link", return_value=link):
            with self.assertRaises(HTTPException) as caught:
                api._forward_to_central("x.png", "x.png", None, "card", "", "", {})
        self.assertEqual(caught.exception.status_code, 503)
        # 연결은 됐는데 중앙이 못 받음(끊김 · 5xx) — 이 PC 에서 뽑지 않고, 버리지도 않는다: 보낼 줄에 들고 있다가
        # 같은 열쇠로 다시 보낸다 (예전엔 503 — 사이트가 다시 누르지 않으면 빠졌다)
        import tempfile

        from app import outbox

        folder = tempfile.mkdtemp()
        card = os.path.join(folder, "x.png")
        with open(card, "wb") as f:
            f.write(b"png")
        link.connected = True
        link.forward_print.side_effect = central.CentralUnavailable("down", maybe_received=True)
        box = outbox.Outbox(os.path.join(folder, "outbox"), lambda m, p: None)
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box):
            answer = api._forward_to_central(card, "x.png", None, "card", "", "", {"job_key": "k"})
            self.assertEqual((answer["job_id"], answer["pending"]), ("pending-k", True))
            self.assertEqual(api._held_status("k")["status"], "queued")
        link.note_direct_print.assert_not_called()   # 직접 뽑지 않았으니 중앙에서 뺄 것도 없다

    def test_agent_role_still_prints_here_when_the_central_is_down(self):
        from app import api

        link = mock.Mock(enabled=True, connected=False, forward_only=False)
        with mock.patch.object(central, "get_link", return_value=link):
            self.assertIsNone(api._forward_to_central("x.png", "x.png", None, "card", "", "", {}))


if __name__ == "__main__":
    unittest.main()
