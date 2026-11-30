# -*- coding: utf-8 -*-
"""API 의 지킴 (1.0.2) — /shutdown · /close-kiosk 를 같은 PC 의 웹 페이지가 부르지 못하게, 처리 중 예외(500)에도 CORS 헤더.
TestClient(httpx) 없이 ASGI 로 바로 부른다 (CI 는 requirements.txt 만 깐다)."""
import asyncio
import json
import unittest
from unittest import mock

from app import api

SITE = "https://imaum.example"


class Cfg(dict):
    def get(self, k, d=None):
        return dict.get(self, k, d)


def call(method, path, headers=(), client=("127.0.0.1", 50000)):
    """(상태, 헤더 dict, 본문 bytes)."""
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers], "client": client,
             "server": ("127.0.0.1", 8000)}
    messages, asked = [], []

    async def receive():
        if not asked:
            asked.append(1)
            return {"type": "http.request", "body": b"", "more_body": False}
        await asyncio.sleep(5)
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    asyncio.run(api.api(scope, receive, send))
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}, body


class ShutdownGuardTest(unittest.TestCase):
    """원격 제어가 꺼져 있으면(기본) 같은 PC 에서도 웹 페이지(Origin 있음)는 거절 — 프로그램(Origin 없음)이나 X-Kogongjang: 1 만."""

    def setUp(self):
        self.cfg = Cfg()
        patches = [mock.patch.object(api, "get_config", lambda: self.cfg),
                   mock.patch.object(api.subprocess, "CREATE_NO_WINDOW", 0, create=True)]
        self.popen = mock.patch.object(api.subprocess, "Popen").start()
        self.close = mock.patch.object(api.kiosk, "close_kiosk", return_value=("closed", None)).start()
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)

    def test_a_web_page_on_this_pc_cannot_shut_it_down(self):
        status, headers, body = call("POST", "/shutdown", [("Origin", SITE), ("Content-Type", "text/plain")])
        self.assertEqual(status, 403)
        self.assertIn("웹 페이지", json.loads(body)["detail"])
        self.popen.assert_not_called()
        status, _, _ = call("POST", "/shutdown", [("Origin", "null")])       # 출처를 숨긴 페이지도
        self.assertEqual(status, 403)
        self.popen.assert_not_called()

    def test_a_web_page_cannot_close_the_kiosk(self):
        status, _, _ = call("POST", "/close-kiosk", [("Origin", SITE)])
        self.assertEqual(status, 403)
        self.close.assert_not_called()

    def test_a_program_on_this_pc_still_can(self):
        status, _, body = call("POST", "/shutdown")                           # curl 등 — Origin 없음
        self.assertEqual((status, json.loads(body)["status"]), (200, "ok"))
        self.popen.assert_called_once()
        status, _, body = call("POST", "/close-kiosk", [("Origin", SITE), ("X-Kogongjang", "1")])
        self.assertEqual((status, json.loads(body)["status"]), (200, "closed"))

    def test_the_preflight_for_the_custom_header_is_refused(self):
        """브라우저가 X-Kogongjang 을 붙이려면 사전 요청이 필요하다 — 이 두 주소만 거절 (CORS allow_headers * 보다 바깥)."""
        pre = [("Origin", SITE), ("Access-Control-Request-Method", "POST"),
               ("Access-Control-Request-Headers", "x-kogongjang")]
        for path in api.GUARDED_PATHS:
            status, headers, _ = call("OPTIONS", path, pre)
            self.assertEqual(status, 403, path)
            self.assertNotIn("access-control-allow-origin", headers)
        status, headers, _ = call("OPTIONS", "/print-image", pre)              # 인쇄 주소는 그대로
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("access-control-allow-origin"), "*")

    def test_another_machine_is_refused_as_before(self):
        status, _, _ = call("POST", "/shutdown", client=("192.168.0.20", 50000))
        self.assertEqual(status, 403)
        self.popen.assert_not_called()

    def test_remote_control_on_allows_as_before(self):
        self.cfg["allow_remote_control"] = True
        status, _, _ = call("POST", "/close-kiosk", [("Origin", SITE)], client=("192.168.0.20", 50000))
        self.assertEqual(status, 200)
        status, _, _ = call("OPTIONS", "/shutdown", [("Origin", SITE), ("Access-Control-Request-Method", "POST")])
        self.assertEqual(status, 200)


class ErrorCorsTest(unittest.TestCase):
    """처리 중 예외(500)에도 CORS 헤더 — 사이트가 '연결 못 함' 이 아니라 실제 오류를 본다."""

    def test_an_unexpected_error_is_a_500_the_site_can_read(self):
        with mock.patch.object(api.watch, "report", side_effect=RuntimeError("대기열을 읽지 못함")), \
                self.assertLogs("app.api", "ERROR"):
            status, headers, body = call("GET", "/status", [("Origin", SITE)])
        self.assertEqual(status, 500)
        self.assertEqual(headers.get("access-control-allow-origin"), "*")
        self.assertIn("대기열을 읽지 못함", json.loads(body)["detail"])

    def test_http_errors_are_unchanged(self):
        status, headers, _ = call("POST", "/shutdown", [("Origin", SITE)], client=("10.0.0.9", 1))
        self.assertEqual(status, 403)
        self.assertEqual(headers.get("access-control-allow-origin"), "*")


if __name__ == "__main__":
    unittest.main()
