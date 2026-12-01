# -*- coding: utf-8 -*-
import os
import shutil
import sys
import tempfile
import unittest

from unittest import mock

import printer_server


class NormalizeArgv0Test(unittest.TestCase):
    """`python src/printer_server.py`처럼 상대 경로로 실행 후 chdir해도
    경로 계산이 어긋나지 않아야 한다 (src\\src 중복 버그 회귀 방지)."""

    def setUp(self):
        self._old_argv0 = sys.argv[0]
        self._old_cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        self.sub = os.path.join(self.tmp, "sub")
        os.mkdir(self.sub)
        open(os.path.join(self.sub, "prog.py"), "w").close()

    def tearDown(self):
        sys.argv[0] = self._old_argv0
        os.chdir(self._old_cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_argv0_becomes_absolute(self):
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")
        printer_server._normalize_argv0()
        self.assertTrue(os.path.isabs(sys.argv[0]))

    def test_base_dir_stable_across_chdir(self):
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")   # 상대 경로 실행 모사
        printer_server._normalize_argv0()
        base_before = os.path.dirname(os.path.abspath(sys.argv[0]))
        os.chdir(self.sub)                              # 진입점의 os.chdir 모사
        base_after = os.path.dirname(os.path.abspath(sys.argv[0]))
        self.assertEqual(base_before, base_after)
        self.assertEqual(os.path.realpath(base_after), os.path.realpath(self.sub))

    def test_without_normalize_reproduces_double_path_bug(self):
        """정규화 없이는 chdir 후 경로가 중복 해석되는 버그를 문서화하는 재현 테스트."""
        os.chdir(self.tmp)
        sys.argv[0] = os.path.join("sub", "prog.py")
        os.chdir(self.sub)
        broken = os.path.dirname(os.path.abspath(sys.argv[0]))
        self.assertEqual(os.path.realpath(broken),
                         os.path.realpath(os.path.join(self.sub, "sub")))


class AlreadyRunningTest(unittest.TestCase):
    def _respond(self, body):
        resp = mock.MagicMock()
        resp.__enter__.return_value = resp
        resp.read.return_value = body.encode("utf-8")
        return resp

    def test_our_server_detected_by_app_id(self):
        with mock.patch.object(printer_server, "_direct_open", return_value=self._respond(
                '{"status":"ok","app":"kogongjang-printer","version":"1.0.2"}')):
            self.assertTrue(printer_server._already_running(8000, probe=lambda port: "127.0.0.1"))

    def test_the_old_name_is_also_a_printer_app(self):
        """1.0.1 까지 · 원래 코어닷프린터는 "coredot-printer" 로 답한다 — 그 서버가 포트를 쥐고 있어도 '이미 켜짐'."""
        with mock.patch.object(printer_server, "_direct_open", return_value=self._respond(
                '{"status":"ok","app":"coredot-printer","version":"2.8.0"}')):
            self.assertTrue(printer_server._already_running(8000, probe=lambda port: "127.0.0.1"))

    def test_nobody_listening_means_no_health_question(self):
        """1.0.4 — 아무도 안 들으면 /health 를 묻지 않는다 (윈도우에서 거절을 기다리며 켤 때마다 2초)."""
        with mock.patch.object(printer_server, "_direct_open", side_effect=AssertionError("묻지 않는다")):
            self.assertFalse(printer_server._already_running(8000, probe=lambda port: None))

    def test_the_listen_probe_finds_a_real_listener_quickly(self):
        import socket
        import time
        with socket.socket() as srv:
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            self.assertEqual(printer_server._listening_host(port), "127.0.0.1")
        started = time.monotonic()
        self.assertIsNone(printer_server._listening_host(port))
        self.assertLess(time.monotonic() - started, 2 * printer_server.LISTEN_PROBE_SEC + 0.5)

    def test_the_health_body_check_knows_both_names_only(self):
        self.assertTrue(printer_server.is_printer_app_health('{"app":"kogongjang-printer"}'))
        self.assertTrue(printer_server.is_printer_app_health('{"app":"coredot-printer"}'))
        self.assertFalse(printer_server.is_printer_app_health('{"app":"something-else"}'))
        self.assertFalse(printer_server.is_printer_app_health(""))

    def test_the_health_answer_uses_the_new_name(self):
        import asyncio

        from app import APP_ID, api

        body = asyncio.run(api.health_check())
        self.assertEqual(body["app"], APP_ID)
        self.assertTrue(printer_server.is_printer_app_health(__import__("json").dumps(body)))

    def test_the_single_instance_mutex_has_the_new_name(self):
        self.assertEqual(printer_server.INSTANCE_MUTEX_NAME, "Local\\KogongjangPrinter")

    def test_other_service_with_status_ok_is_not_ours(self):
        with mock.patch.object(printer_server, "_direct_open", return_value=self._respond('{"status":"ok"}')):
            self.assertFalse(printer_server._already_running(8000, probe=lambda port: "127.0.0.1"))

    def test_system_proxy_is_not_used_for_localhost(self):
        """2026-12-02 — 시스템 프록시가 localhost 를 빼 두지 않은 PC 에서도 이미 켜진 프린터 앱을 알아본다.
        닫힌 포트를 프록시로 걸어 두고 진짜 로컬 서버에 묻는다 — 프록시로 가면 실패해 False 가 된다."""
        import http.server
        import threading

        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"status":"ok","app":"kogongjang-printer"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Health)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            bogus = {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9", "no_proxy": "", "NO_PROXY": ""}
            with mock.patch.dict("os.environ", bogus), \
                    mock.patch("urllib.request.getproxies", return_value={"http": "http://127.0.0.1:9"}), \
                    mock.patch("urllib.request.proxy_bypass", return_value=False):
                self.assertTrue(printer_server._already_running(port, probe=lambda p: "127.0.0.1"))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_connection_error_means_not_running(self):
        with mock.patch.object(printer_server, "_direct_open", side_effect=OSError("refused")):
            self.assertFalse(printer_server._already_running(8000, probe=lambda port: "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()
