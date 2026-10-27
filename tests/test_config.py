# -*- coding: utf-8 -*-
import json
import os
import shutil
import tempfile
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


class FallbackTest(unittest.TestCase):
    """exe 옆에 쓸 수 없는 PC — 설정을 LOCALAPPDATA 로 (현장 2026-10-27: 껐다 켜면 자동 실행 · 키오스크 주소 · 시작 옵션이 풀림).
    시험 폴더는 임시 폴더 안이라 '임시 폴더면 대신 자리' 판정은 따로 켜고 끈다."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.home = os.path.join(self.root, "exe", "config.json")
        self.alt = os.path.join(self.root, "localappdata", "CoreDotPrinter", "config.json")
        os.makedirs(os.path.dirname(self.home))
        self.blocked = set()
        real = config_mod._writable
        patches = [
            mock.patch.object(config_mod, "_volatile", lambda path: False),
            mock.patch.object(config_mod, "_writable",
                              lambda folder: os.path.abspath(folder) not in self.blocked and real(folder)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def block_home(self):
        self.blocked.add(os.path.dirname(os.path.abspath(self.home)))

    def config(self):
        return Config(self.home, fallback=self.alt)

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def test_writable_home_is_used_as_before(self):
        config = self.config()
        config.set("kiosk_url", "https://kiosk.example")
        self.assertEqual(config.file, self.home)
        self.assertEqual(self.read(self.home)["kiosk_url"], "https://kiosk.example")
        self.assertFalse(os.path.exists(self.alt))

    def test_blocked_home_saves_to_fallback_and_survives_a_restart(self):
        """제어된 폴더 액세스 등으로 exe 옆에 못 쓰면 — 껐다 켜도 자동 실행 · 키오스크 주소 · 시작 옵션이 남는다."""
        self.block_home()
        config = self.config()
        self.assertEqual(config.file, self.alt)
        self.assertEqual(config.path, self.home)   # 보낼 줄 · 중앙 데이터 폴더의 기준은 그대로 exe 옆
        config.set("auto_start", True)
        config.set("kiosk_url", "https://kiosk.example")
        config.set("kiosk_args", ["--disable-direct-composition"])
        again = self.config()
        self.assertEqual(again.get("auto_start"), True)
        self.assertEqual(again.get("kiosk_url"), "https://kiosk.example")
        self.assertEqual(again.get("kiosk_args"), ["--disable-direct-composition"])
        self.assertNotIn(config_mod.HOME_KEY, again._data)

    def test_moving_to_fallback_keeps_the_settings_beside_the_exe(self):
        """처음 막혔을 때 — exe 옆에 있던 설정(프린터 줄 · 기기 ID)을 그대로 이어받는다."""
        with open(self.home, "w", encoding="utf-8") as f:
            json.dump({"printer": "P1", "device_id": "d-1"}, f)
        self.block_home()
        config = self.config()
        self.assertEqual(config.get("printer"), "P1")
        self.assertEqual(config.get("device_id"), "d-1")
        self.assertEqual(self.read(self.alt)["device_id"], "d-1")   # 바로 써 둔다

    def test_temp_folder_exe_uses_fallback(self):
        """압축 파일 안의 exe 를 바로 열면 윈도우가 임시 폴더에 풀어 연다 — 거기 쓴 설정은 곧 지워진다."""
        with mock.patch.object(config_mod, "_volatile", lambda path: True):
            config = self.config()
        self.assertEqual(config.file, self.alt)

    def test_unblocked_home_takes_back_the_newer_fallback(self):
        """막혔다가 풀린 PC — 막힌 동안 대신 자리에 쌓인 설정을 exe 옆으로 가져온다."""
        with open(self.home, "w", encoding="utf-8") as f:
            json.dump({"kiosk_url": "old"}, f)
        self.block_home()
        self.config().set("kiosk_url", "new")
        os.utime(self.home, (1, 1))   # exe 옆 것이 더 옛것
        self.blocked.clear()
        config = self.config()
        self.assertEqual(config.file, self.home)
        self.assertEqual(config.get("kiosk_url"), "new")
        saved = self.read(self.home)
        self.assertEqual(saved["kiosk_url"], "new")
        self.assertNotIn(config_mod.HOME_KEY, saved)

    def test_another_exes_fallback_is_not_read(self):
        """대신 자리는 PC 에 하나 — 다른 폴더의 exe(시험용 사본 등)가 남긴 설정을 이 exe 가 읽지 않는다."""
        other = os.path.join(self.root, "other", "config.json")
        os.makedirs(os.path.dirname(self.alt))
        with open(self.alt, "w", encoding="utf-8") as f:
            json.dump({"kiosk_url": "someone else", "auto_start": True, config_mod.HOME_KEY: other}, f)
        config = self.config()
        self.assertEqual(config.file, self.home)
        self.assertIsNone(config.get("kiosk_url"))
        self.assertIsNone(config.get("auto_start"))

    def test_blocked_while_running_moves_to_fallback(self):
        """켜 둔 사이에 exe 옆 쓰기가 막혀도(폴더가 사라짐 등) 저장은 대신 자리로 — 다음에 켜도 남는다."""
        config = self.config()
        config.set("printer", "P1")
        shutil.rmtree(os.path.dirname(self.home))
        config.set("kiosk_url", "https://kiosk.example")
        self.assertEqual(config.file, self.alt)
        self.assertEqual(self.read(self.alt)["kiosk_url"], "https://kiosk.example")
        self.assertEqual(self.read(self.alt)["printer"], "P1")

    def test_default_fallback_is_localappdata(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": self.root}):
            self.assertEqual(config_mod.fallback_config_path(),
                             os.path.join(self.root, "CoreDotPrinter", "config.json"))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}):
            self.assertIsNone(config_mod.fallback_config_path())


if __name__ == "__main__":
    unittest.main()
