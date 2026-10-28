# -*- coding: utf-8 -*-
"""이 PC 를 중앙으로 (central_host) — 받기(크기 · 해시 확인) · 띄우기 · 지켜보기 · 다시 띄우기 · 끄기.

진짜 central.exe · GitHub 없이: 받기는 가짜 fetch 와 이 PC 안의 작은 HTTP 서버, 중앙은 /central/info · /admin/shutdown 만
답하는 작은 서버와 가짜 프로세스로 흉내 낸다. 게시(Releases 에 올리기)는 하지 않는다.
"""
import hashlib
import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer, SimpleHTTPRequestHandler
from unittest import mock

from app import central, central_host
from app.central_host import CentralBadFile, CentralHost, CentralMissing

EXE = b"MZ fake central " * 1000


def manifest(data=EXE, version=central_host.CENTRAL_VERSION):
    return json.dumps({"version": version, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).encode()


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def fake_fetch(files):
    """{이름 끝: bytes 또는 예외} — url 이 그 이름으로 끝나면 그것."""
    calls = []

    def fetch(url, timeout=30.0):
        calls.append(url)
        for name, value in files.items():
            if url.endswith(name):
                if isinstance(value, Exception):
                    raise value
                return Resp(value)
        raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b""))
    fetch.calls = calls
    return fetch


def not_found(url="x"):
    return urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b""))


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def host(self, files):
        return CentralHost(self.tmp, fetch=fake_fetch(files), port=1)

    def test_a_verified_download_lands_in_the_central_folder(self):
        host = self.host({"central.json": manifest(), "central.exe": EXE})
        self.assertEqual(host.ensure_exe(), os.path.join(self.tmp, "중앙제어", "central.exe"))
        with open(host.exe_path, "rb") as f:
            self.assertEqual(f.read(), EXE)
        with open(os.path.join(self.tmp, "중앙제어", central_host.MARKER_NAME), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], central_host.CENTRAL_VERSION)
        self.assertEqual(os.listdir(self.tmp), ["중앙제어"])      # 코어닷프린트 옆엔 그 폴더 하나뿐
        # 확인한 그 판이 있으면 다시 받지 않는다
        again = self.host({})
        self.assertEqual(again.ensure_exe(), host.exe_path)
        self.assertEqual(again.fetch.calls, [])

    def test_a_wrong_hash_or_size_is_never_used(self):
        for files in ({"central.json": manifest(), "central.exe": EXE + b"!"},                       # 크기
                      {"central.json": manifest(EXE[:-1] + b"?"), "central.exe": EXE}):                # 해시
            host = self.host(files)
            with self.assertRaises(CentralBadFile):
                host.ensure_exe()
            self.assertFalse(os.path.exists(host.exe_path))
            self.assertFalse(os.path.exists(host.exe_path + ".part"))

    def test_without_central_json_the_github_digest_is_used(self):
        release = {"assets": [{"name": "central.exe", "size": len(EXE),
                               "digest": "sha256:" + hashlib.sha256(EXE).hexdigest()}]}
        host = self.host({"central.json": not_found(), f"tags/{central_host.CENTRAL_VERSION}": json.dumps(release).encode(),
                          "central.exe": EXE})
        host.ensure_exe()
        self.assertTrue(os.path.exists(host.exe_path))

    def test_no_hash_anywhere_means_no_file(self):
        host = self.host({"central.json": not_found(),
                          f"tags/{central_host.CENTRAL_VERSION}": json.dumps({"assets": [{"name": "central.exe"}]}).encode(),
                          "central.exe": EXE})
        with self.assertRaises(CentralBadFile):
            host.ensure_exe()

    def test_offline_without_a_file_says_where_to_put_it(self):
        host = self.host({"central.json": OSError("인터넷 없음")})
        with self.assertRaises(CentralMissing) as caught:
            host.ensure_exe()
        self.assertIn(os.path.join(self.tmp, "중앙제어"), str(caught.exception))
        self.assertIn("central.exe", str(caught.exception))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "중앙제어")))   # 넣으라는 그 폴더가 있다

    def test_offline_with_a_file_put_there_by_hand_uses_it(self):
        for where in (os.path.join(self.tmp, "중앙제어"), self.tmp):      # 그 폴더에, 또는 예전처럼 바로 옆에
            os.makedirs(where, exist_ok=True)
            with open(os.path.join(where, "central.exe"), "wb") as f:
                f.write(EXE)
            host = self.host({"central.json": OSError("인터넷 없음")})
            with self.assertLogs("app.central_host", "WARNING"):
                self.assertEqual(host.ensure_exe(), os.path.join(where, "central.exe"))
            os.remove(os.path.join(where, "central.exe"))

    def test_an_old_version_beside_the_program_is_replaced_in_the_folder(self):
        """10-28 전 판까지 바로 옆에 받아 둔 옛 판 — 새 판은 '중앙제어' 에 받고, 그 뒤로는 그것을 쓴다."""
        with open(os.path.join(self.tmp, "central.exe"), "wb") as f:
            f.write(b"old")
        with open(os.path.join(self.tmp, central_host.MARKER_NAME), "w", encoding="utf-8") as f:
            json.dump({"version": "2.2.7"}, f)
        host = self.host({"central.json": manifest(), "central.exe": EXE})
        self.assertEqual(host.ensure_exe(), os.path.join(self.tmp, "중앙제어", "central.exe"))
        self.assertEqual(host.exe_path, os.path.join(self.tmp, "중앙제어", "central.exe"))
        self.assertEqual(self.host({}).ensure_exe(), host.exe_path)     # 다시 받지 않는다

    def test_a_real_http_download(self):
        """urllib 길 그대로 — 이 PC 안의 HTTP 서버에서 받는다 (게시하지 않고)."""
        served = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, served, True)
        for name, data in (("central.exe", EXE), ("central.json", manifest())):
            with open(os.path.join(served, name), "wb") as f:
                f.write(data)

        class Quiet(SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=served, **kw)

            def log_message(self, *a):
                pass

        server = HTTPServer(("127.0.0.1", 0), Quiet)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}/"
        host = CentralHost(self.tmp, port=1, base_url=lambda name: base + name)
        host.ensure_exe()
        with open(host.exe_path, "rb") as f:
            self.assertEqual(f.read(), EXE)


class FakeCentral:
    """/central/info · /central/join-key · /admin/handover · /admin/shutdown 만 답하는 중앙 흉내."""

    def __init__(self):
        self.up = False
        self.shutdowns = 0
        self.stubborn = False      # True 면 끄기 요청을 받고도 꺼지지 않는다 (멈춘 중앙)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, data, code=200):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not outer.up:
                    return self._json({"detail": "down"}, 503)
                if self.path == "/central/info":
                    return self._json({"id": "ABCD", "name": "here", "version": "2.2.5"})
                if self.path == "/central/join-key":
                    return self._json({"key": "4821", "id": "ABCD"})
                if self.path == "/admin/handover":
                    return self._json({"clear": False, "summary": "대기 1장"})
                return self._json({}, 404)

            def do_POST(self):
                if self.path.startswith("/admin/shutdown"):
                    outer.shutdowns += 1
                    outer.up = outer.stubborn
                    return self._json({"status": "stopping"}, 202)
                return self._json({}, 404)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class FakeProc:
    def __init__(self, central):
        self.central = central
        self.returncode = None
        central.up = True

    def poll(self):
        if self.returncode is None and not self.central.up:
            self.returncode = 0
        return self.returncode

    def die(self):
        self.central.up = False
        self.returncode = 1

    def kill(self):
        # central.exe 는 한 파일 exe — 바깥(풀어 주는 쪽)만 끝내면 안쪽 서버는 살아남아 포트를 쥔다 (B 전체 검증에서 실제 exe 로 확인)
        self.returncode = 1


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        LifecycleTest.put_exe(os.path.join(self.tmp, "중앙제어"))   # RestartRulesTest · OldLayoutTest 도 이 setUp 을 쓴다
        self.central = FakeCentral()
        self.addCleanup(self.central.server.server_close)
        self.addCleanup(self.central.server.shutdown)
        self.procs = []
        for name, value in (("WATCH_EVERY", 0.05), ("START_WAIT", 5.0)):
            patcher = mock.patch.object(central_host, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.states = []

    @staticmethod
    def put_exe(folder):
        """받아서 확인한 central.exe 가 그 폴더에 있다."""
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "central.exe"), "wb") as f:
            f.write(EXE)
        with open(os.path.join(folder, central_host.MARKER_NAME), "w", encoding="utf-8") as f:
            json.dump({"version": central_host.CENTRAL_VERSION}, f)

    def popen(self, args, **kw):
        self.args, self.kw = args, kw
        proc = FakeProc(self.central)
        self.procs.append(proc)
        return proc

    def host(self):
        host = CentralHost(self.tmp, port=self.central.port, popen=self.popen, fetch=fake_fetch({}),
                           on_state=lambda s, m: self.states.append(s))
        self.addCleanup(lambda: host._stop.set())
        return host

    def wait(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_start_runs_central_with_its_own_data_and_port(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
        self.assertEqual(self.args, [os.path.join(self.tmp, "중앙제어", "central.exe"),
                                     "--data", os.path.join(self.tmp, "중앙제어", "데이터"),
                                     "--port", str(self.central.port), "--no-browser", "--behind-coredot"])
        self.assertTrue(os.path.isdir(host.data_dir))
        self.assertEqual(self.kw["cwd"], os.path.join(self.tmp, "중앙제어"))
        self.assertEqual(os.listdir(self.tmp), ["중앙제어"])
        self.assertEqual(host.join_key(), "4821")
        self.assertEqual(host.handover()["summary"], "대기 1장")

    def test_a_central_that_dies_is_started_again(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
            self.procs[0].die()
            self.assertTrue(self.wait(lambda: len(self.procs) == 2 and host.running, timeout=8))
        self.assertIn("restarting", self.states)

    def test_one_already_running_is_watched_not_started_twice(self):
        """코어닷프린트만 다시 켰다 — 중앙은 그대로 돌고 있다 (키오스크 PC 들의 큐)."""
        self.central.up = True
        host = self.host()
        host.start()
        self.assertTrue(self.wait(lambda: host.running))
        self.assertTrue(host.adopted)
        self.assertEqual(self.procs, [])

    def test_stop_asks_the_central_to_save_and_quit(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
        self.assertTrue(host.stop(timeout=3))
        self.assertEqual(self.central.shutdowns, 1)
        self.assertEqual(host.state, "off")
        time.sleep(0.2)
        self.assertEqual(len(self.procs), 1)   # 끈 뒤에 다시 띄우지 않는다

    def test_a_central_that_does_not_quit_is_ended_with_everything_under_it(self):
        """끄기 요청을 받고도 안 꺼진다(멈춤) — 마지막 수단은 프로세스 나무째(taskkill /T). 예전엔 바깥만 끝내 '꺼짐' 이라 하고
        안쪽 서버 · Redis 가 포트를 쥔 채 남았다."""
        self.central.stubborn = True
        trees = []

        def kill_tree(proc):
            trees.append(proc)
            proc.die()
            return True

        host = self.host()
        host.kill_tree = kill_tree
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
        self.assertTrue(host.stop(timeout=0.5))
        self.assertEqual(trees, self.procs)
        self.assertIsNone(host.info())

    def test_if_even_that_fails_stop_says_so(self):
        self.central.stubborn = True
        host = self.host()
        host.kill_tree = lambda proc: proc.kill() or False      # 바깥만 끝남 — 안쪽은 그대로
        with mock.patch.object(central_host, "_port_busy", return_value=False), mock.patch.object(central_host, "GONE_WAIT", 0.3):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
            self.assertFalse(host.stop(timeout=0.3))

    def test_the_tree_kill_is_taskkill_t(self):
        proc = mock.Mock(pid=4321)
        with mock.patch.object(central_host.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            self.assertTrue(central_host._kill_tree(proc))
        self.assertEqual(run.call_args.args[0], ["taskkill", "/PID", "4321", "/T", "/F"])
        proc.kill.assert_not_called()

    def test_a_port_taken_by_something_else_is_reported(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=True), mock.patch.object(central_host, "BUSY_GRACE", 0.3):
            host.start()
            self.assertTrue(self.wait(lambda: host.state == "failed"))   # 한동안 기다린 뒤 (느린 중앙일 수 있다)
        self.assertIn("다른 프로그램", host.message)


class LinkTest(unittest.TestCase):
    """이 PC 를 중앙으로 — 코어닷프린트는 저장된 주소 · 키 대신 이 PC 의 중앙에 그 키로 붙는다."""

    def test_the_link_goes_to_this_pcs_central_with_its_key(self):
        config = mock.Mock(get=lambda k, d=None: {central.KEY_URL: "http://192.168.0.9:8000",
                                                  central.KEY_JOIN: "7350"}.get(k, d))
        link = central.CentralLink(config, mock.Mock())
        local = mock.Mock(url="http://127.0.0.1:8100")
        local.join_key.return_value = "4821"
        self.assertEqual(link.join_key, "7350")
        link.local = local
        self.assertEqual(link._find_url(), "http://127.0.0.1:8100")
        self.assertEqual(link.join_key, "4821")
        link.join_key
        self.assertEqual(local.join_key.call_count, 1)   # 30초 동안은 다시 묻지 않는다
        link.local = None
        self.assertEqual(link.join_key, "7350")


if __name__ == "__main__":
    unittest.main()


class RestartRulesTest(unittest.TestCase):
    """다시 점검의 리뷰에서 찾은 것 — 대시보드에서 끈 중앙 · 켜는 중에 끄기 · 다시 켜기 · 느린 중앙."""

    setUp = LifecycleTest.setUp
    popen = LifecycleTest.popen
    host = LifecycleTest.host
    wait = LifecycleTest.wait

    def shutdown_from_dashboard(self):
        import urllib.request

        req = urllib.request.Request(f"http://127.0.0.1:{self.central.port}/admin/shutdown?force=true", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=3).close()

    def test_a_central_switched_off_from_its_dashboard_is_not_started_again(self):
        """대시보드의 '중앙 끄기' — 예전엔 '죽었다' 로 보고 2초 뒤 다시 켜, 다른 PC 로 옮기는 중인 옛 중앙이 되살아났다."""
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
            self.shutdown_from_dashboard()                  # 사람이 껐다 → 종료 코드 0
            self.assertTrue(self.wait(lambda: host.state == "off"))
            time.sleep(0.3)
        self.assertEqual(len(self.procs), 1)
        self.assertIn("껐", host.message)

    def test_a_stopped_mark_also_counts_for_one_it_only_watched(self):
        """이어받은(코어닷프린트가 띄우지 않은) 중앙 — 종료 코드를 모르니 중앙이 데이터 폴더에 남긴 표시(stopped.json)를 본다."""
        self.central.up = True
        host = self.host()
        host.start()
        self.assertTrue(self.wait(lambda: host.running and host.adopted))
        os.makedirs(host.data_dir, exist_ok=True)
        with open(os.path.join(host.data_dir, central_host.STOPPED_MARK), "w", encoding="utf-8") as f:
            f.write('{"by": "대시보드"}')
        self.central.up = False
        self.assertTrue(self.wait(lambda: host.state == "off"))
        self.assertEqual(self.procs, [])

    def test_switching_off_while_it_is_still_starting_leaves_nothing_behind(self):
        host = self.host()
        real = host.ensure_exe

        def slow():
            time.sleep(0.4)
            return real()

        host.ensure_exe = slow
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            time.sleep(0.1)
            host.stop(timeout=0.5)
            time.sleep(0.8)
        self.assertEqual(self.procs, [])                    # 예전엔 끈 뒤에 띄워 주인 없는 central.exe 가 남았다
        self.assertEqual(host.state, "off")

    def test_it_can_be_switched_on_again_after_being_switched_off(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
            self.assertTrue(host.stop(timeout=3))
            host.start()
            self.assertTrue(self.wait(lambda: host.running))   # 예전엔 옛 줄이 살아 있다고 그냥 돌아갔다
        self.assertEqual(len(self.procs), 2)

    def test_a_slow_central_it_watched_is_waited_for_not_given_up(self):
        """이어받은 중앙이 몇 번 늦게 답했다 — 예전엔 '포트를 다른 프로그램이 씀' 으로 영영 멈췄다."""
        self.central.up = True
        host = self.host()
        with mock.patch.object(central_host, "BUSY_GRACE", 3.0):
            host.start()
            self.assertTrue(self.wait(lambda: host.running and host.adopted))
            self.central.up = False                         # 503 — 포트는 그대로 쥐고 있다
            time.sleep(0.5)
            self.assertNotEqual(host.state, "failed")
            self.central.up = True
            self.assertTrue(self.wait(lambda: host.running))


class OldLayoutTest(unittest.TestCase):
    """10-28 전 판까지 코어닷프린트 옆에 바로 두던 central.exe · central.exe.json · 중앙데이터 — 10-28 에 다시 낸 2.10.11 은 '중앙제어' 폴더 하나에
    모은다 (사용자 결정 2026-10-28: 바탕 화면에 하나씩 흩어져 생겼다). 데이터(큐)가 둘로 갈리면 안 된다."""

    popen = LifecycleTest.popen
    host = LifecycleTest.host
    wait = LifecycleTest.wait

    def setUp(self):
        LifecycleTest.setUp(self)
        shutil.rmtree(os.path.join(self.tmp, "중앙제어"))
        LifecycleTest.put_exe(self.tmp)
        self.folder = os.path.join(self.tmp, "중앙제어")
        self.old_data = os.path.join(self.tmp, "중앙데이터")
        os.makedirs(os.path.join(self.old_data, "data", "redis"))
        with open(os.path.join(self.old_data, "data", "redis", "appendonly.aof"), "w", encoding="utf-8") as f:
            f.write("기다리는 장")

    def test_the_old_files_are_moved_into_the_folder_before_it_starts(self):
        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
        self.assertEqual(os.listdir(self.tmp), ["중앙제어"])
        self.assertEqual(sorted(os.listdir(self.folder)), sorted(["central.exe", central_host.MARKER_NAME, "데이터"]))
        with open(os.path.join(self.folder, "데이터", "data", "redis", "appendonly.aof"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "기다리는 장")
        self.assertEqual(self.args[:3], [os.path.join(self.folder, "central.exe"), "--data", os.path.join(self.folder, "데이터")])
        self.assertEqual(host.fetch.calls, [])                              # 옮긴 exe 를 그대로 — 다시 받지 않는다

    def test_a_central_still_running_from_the_old_place_is_left_there(self):
        """옛 판이 띄운 중앙이 돌고 있다 — 그 Redis 가 데이터를 쥐고 있어 옮기지 않고, 그 자리의 '사람이 껐음' 표시를 본다."""
        self.central.up = True
        host = self.host()
        host.start()
        self.assertTrue(self.wait(lambda: host.running and host.adopted))
        self.assertTrue(os.path.isdir(self.old_data))
        self.assertEqual(host.data_dir, self.old_data)
        with open(os.path.join(self.old_data, central_host.STOPPED_MARK), "w", encoding="utf-8") as f:
            f.write('{"by": "대시보드"}')
        self.central.up = False
        self.assertTrue(self.wait(lambda: host.state == "off"))
        self.assertEqual(self.procs, [])                                  # 껐다고 남겼으니 다시 켜지 않는다

    def test_data_that_cannot_be_moved_is_used_where_it_is(self):
        real = os.replace

        def held(src, dst):
            if src.endswith("중앙데이터"):
                raise PermissionError("다른 프로세스가 사용 중")
            return real(src, dst)

        host = self.host()
        with mock.patch.object(central_host, "_port_busy", return_value=False), \
                mock.patch.object(central_host.os, "replace", side_effect=held), \
                self.assertLogs("app.central_host", "WARNING"):
            host.start()
            self.assertTrue(self.wait(lambda: host.running))
        self.assertEqual(self.args[2], self.old_data)          # 새 빈 데이터로 시작하지 않는다 — 큐가 둘로 갈린다
        self.assertEqual(self.args[0], os.path.join(self.folder, "central.exe"))

    def test_nothing_is_moved_over_a_folder_that_already_has_it(self):
        LifecycleTest.put_exe(self.folder)
        os.makedirs(os.path.join(self.folder, "데이터"))
        host = self.host()
        self.assertEqual(host._gather_old(), [])
        self.assertTrue(os.path.isdir(self.old_data))           # 둘을 합치지 않는다 — 새 자리를 쓴다
        self.assertEqual(host.data_dir, os.path.join(self.folder, "데이터"))
