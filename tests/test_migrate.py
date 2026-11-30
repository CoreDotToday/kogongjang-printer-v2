# -*- coding: utf-8 -*-
"""1.0.2 — 예전 폴더(%LOCALAPPDATA%\\CoreDotPrinter)의 설정 · 인쇄 기록을 새 폴더(KogongjangPrinter)로 처음 한 번 복사 (app/migrate.py).
옛 폴더는 그대로 둔다 — 같은 PC 의 원래 코어닷프린터가 쓴다."""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app import config as config_mod
from app import migrate


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


OLD_CONFIG = {"device_id": "a1b2c3d4e5f60718", "site_name": "동탄 1호점", "kiosk_url": "https://kiosk.example/",
              "printer_rows": [{"alias": "포토카드", "printer": "EPSON", "devmode": None, "paper": None}]}


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.lad = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.lad, True)
        self.new, self.old = migrate.folders(self.lad)
        write(os.path.join(self.old, "config.json"), json.dumps(OLD_CONFIG, ensure_ascii=False))
        write(os.path.join(self.old, "printed", "abc.json"), '{"key": "k1"}')
        write(os.path.join(self.old, "printed", "print-count.json"), '{"2026-11-30": {"sent": 3}}')
        write(os.path.join(self.old, "logs", "startup.log"), "old log")
        os.makedirs(os.path.join(self.old, "1.0.1.0"))
        os.makedirs(os.path.join(self.old, "2.10.15.0"))

    def test_folder_names(self):
        self.assertEqual(os.path.basename(self.new), "KogongjangPrinter")
        self.assertEqual(os.path.basename(self.old), "CoreDotPrinter")

    def test_settings_and_print_records_are_copied_once_and_the_old_folder_stays(self):
        before = sorted(os.listdir(self.old))
        self.assertEqual(migrate.run(self.lad), self.old)
        self.assertEqual(json.loads(read(os.path.join(self.new, "config.json"))), OLD_CONFIG)
        self.assertEqual(read(os.path.join(self.new, "printed", "abc.json")), '{"key": "k1"}')
        self.assertTrue(os.path.isfile(os.path.join(self.new, "printed", "print-count.json")))
        # 로그 · 풀어 둔 판 폴더는 옮기지 않는다
        self.assertEqual(sorted(os.listdir(self.new)), ["config.json", "printed"])
        # 옛 폴더는 그대로 (지우지도 고치지도 않는다)
        self.assertEqual(sorted(os.listdir(self.old)), before)
        self.assertEqual(json.loads(read(os.path.join(self.old, "config.json"))), OLD_CONFIG)
        # 두 번째부터는 하지 않는다 — 새 폴더의 설정이 바뀌어도 옛 것으로 덮지 않는다
        write(os.path.join(self.new, "config.json"), '{"site_name": "바뀜"}')
        self.assertIsNone(migrate.run(self.lad))
        self.assertEqual(read(os.path.join(self.new, "config.json")), '{"site_name": "바뀜"}')

    def test_a_new_pc_does_nothing(self):
        shutil.rmtree(self.old)
        self.assertIsNone(migrate.run(self.lad))
        self.assertFalse(os.path.exists(self.new))

    def test_records_already_in_the_new_folder_are_not_overwritten(self):
        write(os.path.join(self.new, "printed", "abc.json"), '{"key": "new"}')
        migrate.run(self.lad)
        self.assertEqual(read(os.path.join(self.new, "printed", "abc.json")), '{"key": "new"}')

    def test_a_failed_copy_does_not_stop_the_program_and_is_tried_again(self):
        with mock.patch.object(migrate.shutil, "copy2", side_effect=OSError("막힘")), \
                self.assertLogs("app.migrate", "WARNING"):
            self.assertIsNone(migrate.run(self.lad))
        self.assertFalse(os.path.exists(os.path.join(self.new, "config.json")))
        self.assertEqual(migrate.run(self.lad), self.old)   # 다음에 켤 때 다시

    def test_no_localappdata_means_nothing(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": ""}):
            self.assertIsNone(migrate.run())

    def test_the_default_config_reads_the_copied_settings(self):
        """기본 설정(경로를 정하지 않은 Config)은 만들 때 옮겨 오기부터 한다 — 기기 ID · 지점 이름 · 주소 · 프린터 줄이 그대로."""
        exe_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, exe_dir, True)
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": self.lad}), \
                mock.patch.object(config_mod, "default_config_path", return_value=os.path.join(exe_dir, "config.json")):
            cfg = config_mod.Config()
        self.assertEqual(cfg.migrated_from, self.old)
        self.assertEqual(os.path.normcase(cfg.file), os.path.normcase(os.path.join(self.new, "config.json")))
        for key, value in OLD_CONFIG.items():
            self.assertEqual(cfg.get(key), value)
        cfg.set("site_name", "새 이름")   # 이제 새 폴더에만 쓴다
        self.assertEqual(json.loads(read(os.path.join(self.old, "config.json")))["site_name"], "동탄 1호점")

    def test_a_config_with_a_given_path_does_not_migrate(self):
        path = os.path.join(tempfile.mkdtemp(), "config.json")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": self.lad}):
            cfg = config_mod.Config(path)
        self.assertIsNone(cfg.migrated_from)
        self.assertFalse(os.path.exists(self.new))


if __name__ == "__main__":
    unittest.main()
