# -*- coding: utf-8 -*-
"""옛 판이 풀어 둔 프로그램 폴더 정리 (app/cleanup.py) — 판마다 120~130MB 가 남아 개발 PC 에 12개 1.5GB 가 쌓였다 (2026-10-27)."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app import VERSION, cleanup


def write(path, data=b"x" * 10):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


class CleanTest(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp()
        for name in ("2.9.0.0", "2.10.7.0", "2.10.8.0", "2.10.9.0"):
            write(os.path.join(self.base, name, "프린터서버.exe"))
            write(os.path.join(self.base, name, "tcl", "init.tcl"))
        # 같은 폴더의 설정 · 보낼 줄 · 기록 — 판 번호 이름이 아니다
        write(os.path.join(self.base, "config.json"), b"{}")
        write(os.path.join(self.base, "outbox", "k.json"), b"{}")
        write(os.path.join(self.base, "startup.log"))
        os.makedirs(os.path.join(self.base, "backup-2.10.7"))

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def left(self):
        return sorted(os.listdir(self.base))

    def test_old_version_folders_go_and_everything_else_stays(self):
        removed, freed = cleanup.clean(self.base, keep={"2.10.9.0"})
        self.assertEqual(removed, ["2.10.7.0", "2.10.8.0", "2.9.0.0"])
        self.assertEqual(freed, 60)
        self.assertEqual(self.left(), ["2.10.9.0", "backup-2.10.7", "config.json", "outbox", "startup.log"])

    def test_a_folder_in_use_is_left_alone(self):
        """그 판이 켜져 있으면(파일을 쥐고 있으면) 이름이 바뀌지 않는다 — 반쯤 지우지 않는다."""
        real = os.rename

        def rename(src, dst):
            if os.path.basename(src) == "2.10.8.0":
                raise PermissionError(32, "다른 프로세스가 사용 중")
            return real(src, dst)

        with mock.patch.object(cleanup.os, "rename", rename):
            removed, _ = cleanup.clean(self.base, keep={"2.10.9.0"})
        self.assertNotIn("2.10.8.0", removed)
        self.assertTrue(os.path.isfile(os.path.join(self.base, "2.10.8.0", "tcl", "init.tcl")))   # 통째로 그대로

    def test_a_half_deleted_folder_is_finished_next_time(self):
        trash = os.path.join(self.base, cleanup.TRASH + "2.10.6.0-abc123")
        write(os.path.join(trash, "left.dll"))
        cleanup.clean(self.base, keep={"2.10.9.0"})
        self.assertFalse(os.path.exists(trash))

    def test_the_running_version_is_kept_by_default(self):
        names = cleanup.current_names()
        self.assertIn(".".join((VERSION.split(".") + ["0", "0", "0"])[:4]), names)

    def test_the_folder_this_program_runs_from_is_kept(self):
        """판 번호가 어긋나도(옛 빌드 이름 규칙) 지금 이 파일이 풀려 있는 폴더는 남긴다."""
        running = os.path.join(self.base, "2.10.8.0", "app", "cleanup.py")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.dirname(self.base)}), \
                mock.patch.object(cleanup, "root", return_value=self.base), \
                mock.patch.object(cleanup, "__file__", running):
            self.assertIn("2.10.8.0", cleanup.current_names())

    def test_no_folder_no_error(self):
        self.assertEqual(cleanup.clean(os.path.join(self.base, "nope"), keep=set()), ([], 0))
        with mock.patch.object(cleanup, "root", return_value=None):
            self.assertEqual(cleanup.clean(None, keep=set()), ([], 0))

    def test_a_source_run_does_not_clean(self):
        """개발(소스) 실행에서는 하지 않는다 — 이 PC 에 깔린 진짜 판 폴더를 시험이 지우지 않게."""
        with mock.patch.object(cleanup, "frozen", return_value=False), mock.patch.object(cleanup, "clean") as clean:
            self.assertIsNone(cleanup.start())
        clean.assert_not_called()


if __name__ == "__main__":
    unittest.main()
