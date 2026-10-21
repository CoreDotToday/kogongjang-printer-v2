# -*- coding: utf-8 -*-
import json
import os
import tempfile
import unittest

from app import DEFAULT_PORT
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


if __name__ == "__main__":
    unittest.main()
