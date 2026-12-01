# -*- coding: utf-8 -*-
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from app import DEFAULT_PORT
from app import config as config_mod
from app.config import Config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(self.path)  # 없는 파일에서 시작

    def tearDown(self):
        if os.path.exists(self.path):
            os.remove(self.path)

    def test_missing_file_returns_defaults(self):
        config = Config(self.path)
        self.assertIsNone(config.get("printer"))
        self.assertEqual(config.get("kiosk_zoom", 100), 100)

    def test_set_persists_to_disk(self):
        config = Config(self.path)
        config.set("printer", "TestPrinter")
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["printer"], "TestPrinter")
        # 새 인스턴스로 다시 읽어도 유지
        self.assertEqual(Config(self.path).get("printer"), "TestPrinter")

    def test_corrupt_file_treated_as_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{invalid json")
        config = Config(self.path)
        self.assertIsNone(config.get("printer"))

    def test_a_file_saved_with_a_bom_is_read_not_thrown_away(self):
        """메모장으로 고쳐 저장하면 BOM 이 붙는다 — 예전엔 '깨진 파일' 로 .bad 로 옮겨 프린터 줄 · 토큰 · 기기 ID 를 잃었다."""
        with open(self.path, "w", encoding="utf-8-sig") as f:
            json.dump({"printer": "TestPrinter", "device_id": "d-1"}, f)
        config = Config(self.path)
        self.assertEqual(config.get("printer"), "TestPrinter")
        self.assertEqual(config.get("device_id"), "d-1")
        self.assertFalse(os.path.exists(self.path + ".bad"))

    def test_non_dict_json_treated_as_empty(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('["list"]')
        self.assertIsNone(Config(self.path).get("printer"))

    def test_port_default(self):
        self.assertEqual(Config(self.path).port, DEFAULT_PORT)

    def test_port_valid(self):
        config = Config(self.path)
        config.set("port", 9000)
        self.assertEqual(config.port, 9000)

    def test_save_is_atomic_leaves_no_tmp(self):
        config = Config(self.path)
        config.set("printer", "P")
        config.set("port", 9000)
        leftovers = [f for f in os.listdir(os.path.dirname(self.path))
                     if f.startswith("config.") and f.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"printer": "P", "port": 9000})

    def test_save_failure_does_not_raise(self):
        config = Config(os.path.join(self.path, "no", "such", "dir.json"))
        config.set("printer", "P")            # 디렉토리 없음 → 경고만
        self.assertEqual(config.get("printer"), "P")

    def test_port_out_of_range_falls_back(self):
        config = Config(self.path)
        config.set("port", 80)
        self.assertEqual(config.port, DEFAULT_PORT)
        config.set("port", "abc")
        self.assertEqual(config.port, DEFAULT_PORT)


class AllowExternalTest(unittest.TestCase):
    """1.0.2 — 외부 접속 기본 끔. 사용자가 켠 값은 그대로."""

    def test_default_is_off_and_binds_only_this_pc(self):
        self.assertFalse(config_mod.ALLOW_EXTERNAL_DEFAULT)
        self.assertFalse(config_mod.allow_external({}))
        self.assertEqual(config_mod.bind_host({}), "127.0.0.1")

    def test_a_value_the_user_set_is_kept(self):
        self.assertTrue(config_mod.allow_external({"allow_external": True}))
        self.assertEqual(config_mod.bind_host({"allow_external": True}), "0.0.0.0")
        self.assertFalse(config_mod.allow_external({"allow_external": False}))
        self.assertFalse(config_mod.allow_external({"allow_external": "yes"}))   # 이상한 값은 기본으로

    def test_works_on_a_real_config(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"allow_external": True}, f)
        try:
            self.assertEqual(config_mod.bind_host(Config(path)), "0.0.0.0")
        finally:
            os.remove(path)

    def test_the_server_defaults_to_this_pc_only(self):
        from app.server import UvicornServer

        self.assertEqual(UvicornServer().host, "127.0.0.1")


def _ipv6_loopback():
    import socket
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


class LoopbackBothTest(unittest.TestCase):
    """크롬은 localhost 를 [::1] 부터 잇는다 — 127.0.0.1 만 들으면 윈도우에서 새 연결마다 늦다. ::1 도 듣는다 (1.0.2)."""

    def test_hosts(self):
        from app import server
        self.assertEqual(server.listen_hosts("127.0.0.1"), ["127.0.0.1", "::1"])
        self.assertEqual(server.listen_hosts("0.0.0.0"), ["0.0.0.0", "::1"])   # ::1 은 같은 PC 뿐 — 외부 접속과 따로
        self.assertEqual(server.listen_hosts("192.168.0.5"), ["192.168.0.5"])

    def test_a_missing_ipv6_loopback_is_not_fatal_but_a_busy_port_is(self):
        import socket
        from app import server
        busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        try:
            with self.assertRaises(OSError):
                server.bind_sockets("127.0.0.1", port)       # 받기로 한 주소를 못 묶으면 켜지 않는다
        finally:
            busy.close()
        real = server.bind_socket

        def no_ipv6(host, port):
            if ":" in host:
                raise OSError("IPv6 꺼짐")
            return real(host, port)
        with mock.patch.object(server, "bind_socket", side_effect=no_ipv6):
            socks = server.bind_sockets("127.0.0.1", 0)
        try:
            self.assertEqual([s.family for s in socks], [socket.AF_INET])
        finally:
            for s in socks:
                s.close()

    @unittest.skipUnless(_ipv6_loopback(), "IPv6 루프백이 없는 PC")
    def test_the_server_answers_on_both_loopbacks(self):
        import socket
        import time
        import urllib.request
        from app import server
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        srv = server.UvicornServer(host="127.0.0.1", port=port)
        srv.start()
        try:
            for _ in range(100):
                if srv.started:
                    break
                time.sleep(0.05)
            self.assertTrue(srv.started)
            for host in ("127.0.0.1", "[::1]"):
                with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=3) as resp:
                    self.assertIn(b"kogongjang-printer", resp.read())
        finally:
            srv.stop()
        self.assertFalse(srv.is_alive())


class SaveResultTest(unittest.TestCase):
    def test_last_save_ok_follows_the_disk(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(path)
        config = Config(path)
        config.set("a", 1)
        self.assertTrue(config.last_save_ok)
        with mock.patch.object(config_mod.safefile, "new_temp", side_effect=OSError("막힘")), \
                self.assertLogs("app.config", "WARNING"):
            config.set("b", 2)
        self.assertFalse(config.last_save_ok)
        os.remove(path)


class FixedPlaceTest(unittest.TestCase):
    """설정은 exe 가 어디 있든 고정 자리(%LOCALAPPDATA%\\KogongjangPrinter, 1.0.1 까지 CoreDotPrinter)에 — 현장 2026-10-27: 다운로드 폴더에서 켠 exe 를 바탕 화면으로
    옮기자 주소 · 자동 실행 · 프린터 줄이 풀렸다 (설정은 다운로드 폴더의 config.json 에 남아 있었다)."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.fixed = os.path.join(self.root, "localappdata", "KogongjangPrinter", "config.json")
        self.blocked = set()
        real = config_mod._writable
        p = mock.patch.object(config_mod, "_writable",
                              lambda folder: os.path.abspath(folder) not in self.blocked and real(folder))
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def exe_dir(self, name, settings=None):
        folder = os.path.join(self.root, name)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "config.json")
        if settings is not None:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(settings, f)
        return path

    def config(self, home, earlier=()):
        return Config(home, fixed=self.fixed, earlier=lambda: list(earlier))

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_settings_go_to_the_fixed_place_and_survive_a_restart(self):
        home = self.exe_dir("downloads")
        config = self.config(home)
        config.set("auto_start", True)
        config.set("kiosk_url", "https://kiosk.example")
        config.set("kiosk_args", ["--disable-pinch"])
        self.assertEqual(config.file, self.fixed)
        self.assertEqual(config.path, home)        # 중앙 데이터 · 방화벽 확인의 기준은 그대로 exe 옆
        self.assertFalse(os.path.exists(home))     # exe 옆에는 쓰지 않는다
        again = self.config(home)
        self.assertEqual((again.get("auto_start"), again.get("kiosk_url"), again.get("kiosk_args")),
                         (True, "https://kiosk.example", ["--disable-pinch"]))

    def test_moving_the_exe_keeps_the_settings(self):
        """현장 그대로 — 다운로드에서 켜 설정한 뒤 exe 만 바탕 화면으로 옮겨 켬."""
        self.config(self.exe_dir("downloads")).set("kiosk_url", "https://uc-jisanhak.chldo.ai")
        moved = self.config(self.exe_dir("desktop"))
        self.assertEqual(moved.get("kiosk_url"), "https://uc-jisanhak.chldo.ai")
        self.assertIsNone(moved.imported)

    def test_the_first_start_takes_the_settings_beside_the_exe(self):
        """예전 판(≤2.10.9)이 exe 옆에 둔 설정 — 프린터 줄 · 기기 ID 를 그대로 (기기 ID 가 바뀌면 중앙이 'PC-2' 로 받는다)."""
        home = self.exe_dir("downloads", {"printer": "P1", "device_id": "dev-12345678"})
        config = self.config(home)
        self.assertEqual((config.get("printer"), config.get("device_id")), ("P1", "dev-12345678"))
        self.assertEqual(config.imported, home)
        self.assertEqual(self.read(self.fixed)["device_id"], "dev-12345678")   # 바로 써 둔다
        self.assertEqual(self.read(home), {"printer": "P1", "device_id": "dev-12345678"})   # 옛 파일은 그대로 (옛 판이 읽는다)
        self.assertIsNone(self.config(home).imported)                           # 다음부터는 고정 자리에서

    def test_once_settled_an_old_file_beside_a_new_exe_does_not_win(self):
        """새 판을 옛 config.json 이 남은 폴더에 넣어도 — 고정 자리에 이미 있으면 그것을 쓴다."""
        self.config(self.exe_dir("desktop")).set("kiosk_url", "new")
        stale = self.exe_dir("downloads", {"kiosk_url": "old"})
        os.utime(stale, None)   # 더 나중 시각이어도
        self.assertEqual(self.config(stale).get("kiosk_url"), "new")

    def test_a_new_exe_somewhere_else_finds_the_earlier_settings(self):
        """고정 자리도 exe 옆도 비었으면 — 자동 실행에 등록된 exe 의 폴더 · 바탕 화면 · 다운로드 가운데 가장 나중 것."""
        older = self.exe_dir("downloads", {"kiosk_url": "older"})
        newer = self.exe_dir("desktop", {"kiosk_url": "newer"})
        os.utime(older, (1, 1))
        config = self.config(self.exe_dir("new-folder"), earlier=[older, newer, os.path.join(self.root, "nowhere.json")])
        self.assertEqual(config.get("kiosk_url"), "newer")
        self.assertEqual(config.imported, newer)

    def test_a_blocked_fixed_place_keeps_the_settings_beside_the_exe(self):
        home = self.exe_dir("exe", {"kiosk_url": "a"})
        self.blocked.add(os.path.dirname(os.path.abspath(self.fixed)))
        config = self.config(home)
        self.assertEqual(config.file, home)
        self.assertTrue(config.beside_exe)
        config.set("kiosk_url", "b")
        self.assertEqual(self.read(home)["kiosk_url"], "b")

    def test_a_blocked_fixed_place_still_reads_the_settings_there(self):
        """1.0.4 — 고정 자리에 쓸 수 없어도 거기 있는 설정은 읽는다 (기기 ID · 프린터 줄 · 주소가 그대로). 쓰기만 exe 옆."""
        os.makedirs(os.path.dirname(self.fixed))
        with open(self.fixed, "w", encoding="utf-8") as f:
            json.dump({"device_id": "abc123abc123", "kiosk_url": "https://kiosk.example", "printer": "P1"}, f)
        home = self.exe_dir("exe")
        self.blocked.add(os.path.dirname(os.path.abspath(self.fixed)))
        config = self.config(home)
        self.assertEqual(config.get("device_id"), "abc123abc123")
        self.assertEqual(config.get("printer"), "P1")
        self.assertEqual(config.file, home)
        saved = self.read(home)                       # 바로 exe 옆에 옮겨 써 둔다 (표시와 함께)
        self.assertEqual(saved["device_id"], "abc123abc123")
        self.assertIs(saved[config_mod.FALLBACK_KEY], True)
        self.assertNotIn(config_mod.FALLBACK_KEY, config._data)

        config.set("kiosk_url", "https://changed.example")   # 막힌 동안 바꾼 것
        os.utime(home, (time.time() + 5, time.time() + 5))
        again = self.config(home)                              # 아직 막힘 — 더 나중인 exe 옆 것을 읽는다
        self.assertEqual(again.get("kiosk_url"), "https://changed.example")
        self.blocked.clear()                                   # 풀림 — exe 옆 것을 고정 자리로 되가져온다
        later = self.config(home)
        self.assertEqual(later.file, self.fixed)
        self.assertEqual(later.get("kiosk_url"), "https://changed.example")
        self.assertEqual(self.read(self.fixed)["kiosk_url"], "https://changed.example")
        self.assertNotIn(config_mod.FALLBACK_KEY, self.read(self.fixed))

    def test_an_old_unmarked_file_beside_the_exe_does_not_win(self):
        """표시 없는 exe 옆 설정(2.10.9 까지)은 고정 자리에 설정이 있으면 읽지 않는다 — 더 나중에 고쳤어도."""
        os.makedirs(os.path.dirname(self.fixed))
        with open(self.fixed, "w", encoding="utf-8") as f:
            json.dump({"kiosk_url": "new"}, f)
        home = self.exe_dir("exe", {"kiosk_url": "ancient"})
        os.utime(home, (time.time() + 5, time.time() + 5))
        self.assertEqual(self.config(home).get("kiosk_url"), "new")
        self.blocked.add(os.path.dirname(os.path.abspath(self.fixed)))
        self.assertEqual(self.config(home).get("kiosk_url"), "new")

    def test_blocked_while_running_moves_to_beside_the_exe(self):
        home = self.exe_dir("exe")
        config = self.config(home)
        config.set("printer", "P1")
        shutil.rmtree(os.path.dirname(self.fixed))
        os.makedirs(self.fixed)   # 같은 이름의 폴더 — 고정 자리에 파일을 바꿔 끼울 수 없다
        config.set("kiosk_url", "https://kiosk.example")
        self.assertEqual(config.file, home)
        self.assertEqual(self.read(home)["kiosk_url"], "https://kiosk.example")
        self.assertEqual(self.read(home)["printer"], "P1")

    def test_a_2_10_9_fallback_file_is_read_without_its_marker(self):
        os.makedirs(os.path.dirname(self.fixed))
        with open(self.fixed, "w", encoding="utf-8") as f:
            json.dump({"kiosk_url": "a", config_mod.HOME_KEY: r"C:\old\config.json"}, f)
        config = self.config(self.exe_dir("exe"))
        self.assertEqual(config.get("kiosk_url"), "a")
        self.assertNotIn(config_mod.HOME_KEY, config._data)

    def test_explicit_paths_keep_the_old_way(self):
        """경로를 정해 준 시험 도구(chaos_node 등)는 예전처럼 그 파일 — 여러 대를 한 PC 에서 돌려도 섞이지 않게."""
        home = self.exe_dir("node")
        config = Config(home)
        config.set("printer", "P1")
        self.assertEqual(config.file, home)
        self.assertFalse(config.beside_exe)
        self.assertFalse(os.path.exists(self.fixed))

    def test_default_fixed_place_is_localappdata(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": self.root}):
            self.assertEqual(config_mod.fixed_config_path(), os.path.join(self.root, "KogongjangPrinter", "config.json"))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}):
            self.assertIsNone(config_mod.fixed_config_path())

    def test_earlier_places_come_from_the_autostart_entry_desktop_and_downloads(self):
        from app import autostart

        exe = r"C:\Users\pc\Desktop\CoreDotPrinter-2.10.9.exe"
        with mock.patch.object(autostart, "registered_command", return_value=f'"{exe}"'), \
                mock.patch.dict(os.environ, {"USERPROFILE": r"C:\Users\pc"}):
            paths = config_mod.REAL_EARLIER()
        self.assertEqual(paths, [r"C:\Users\pc\Desktop\config.json", r"C:\Users\pc\Desktop\config.json",
                                 r"C:\Users\pc\Downloads\config.json"])
        with mock.patch.object(autostart, "registered_command", return_value=None), \
                mock.patch.dict(os.environ, {"USERPROFILE": ""}):
            self.assertEqual(config_mod.REAL_EARLIER(), [])


if __name__ == "__main__":
    unittest.main()
