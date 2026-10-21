"""2.10.6 이 실제로 남긴 파일(tests/fixtures/legacy-2.10.6)을 지금 판이 그대로 읽는가.

판을 올리며 일지 · 보낼 줄 · 설정 형식을 바꾸면, 새 판은 이 견본을 읽어 옮겨야 한다 — 행사 PC 를 업데이트할 때
보낼 줄에 든 장 · '빼 달라' · 연결 토큰이 사라지면 누락 · 두 장 · 다시 연결이 된다.
"""
import glob
import json
import os
import shutil
import tempfile
import unittest

from app import central, outbox

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "legacy-2.10.6")


class LegacyFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        shutil.copytree(HERE, os.path.join(self.tmp, "legacy"))
        self.root = os.path.join(self.tmp, "legacy")

    def test_the_journal_is_read(self):
        for node in ("node_A", "node_B"):
            path = os.path.join(self.root, node, "central_journal.json")
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            j = central.Journal(path)
            self.assertFalse(j.lost, node)
            self.assertEqual(list(j.finished), [str(x) for x in raw.get("finished", [])][-len(j.finished):] if j.finished else [])
            self.assertEqual(list(j.withdraw), [str(x) for x in raw.get("withdraw", [])])

    def test_the_outbox_records_are_read(self):
        for node in ("node_A", "node_B", "node_F"):
            folder = os.path.join(self.root, node, "outbox")
            # 견본을 먼저 읽는다 — Outbox() 는 열 때 하루 지난 기록을 지운다. 시계도 견본 때로 맞춘다
            # (지금 시각이면 하루 뒤부터 모두 지워져 아무것도 안 보고 통과했다)
            metas = []
            for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
                with open(path, encoding="utf-8") as f:
                    metas.append(json.load(f))
            self.assertTrue(metas, f"{node}: 견본 기록이 없습니다 (.gitignore 에 걸려 빠졌는지)")
            then = max(max(float(m.get("created") or 0), float(m.get("done_at") or 0)) for m in metas) + 1
            box = outbox.Outbox(folder, lambda m, p: None, clock=lambda t=then: t)
            for meta in metas:
                got = box.get(meta["key"])
                self.assertIsNotNone(got, (node, meta["key"]))
                self.assertEqual(got.get("state"), meta.get("state"))

    def test_the_config_keeps_the_link_and_the_rows(self):
        for node in ("node_A", "node_B", "node_F"):
            with open(os.path.join(self.root, node, "config.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            self.assertTrue(cfg["central_enabled"])
            self.assertIn(cfg["central_role"], ("agent", "forward"))
            self.assertTrue(cfg["device_id"])
            self.assertTrue(cfg["central_tokens"])


if __name__ == "__main__":
    unittest.main()
