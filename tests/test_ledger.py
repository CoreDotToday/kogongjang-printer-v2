# -*- coding: utf-8 -*-
"""중앙제어 기록 한 폴더 (app/ledger.py, 중앙 개편 D1-5).

- 지시 일지는 보낼 줄과 같은 폴더의 commands.json — 설정 옆 옛 central_journal.json 은 처음 한 번 옮기고 .bak
- 중앙에 바로 보낸 장도 열쇠마다 디스크에 남는다 — 다시 켠 뒤 링크가 꺼진 채 같은 열쇠가 와도 이 PC 에서 또 뽑지 않는다
- 중앙 번호로 그 열쇠의 기록을 찾는다 (central-N)
"""
import io
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from app import api, central, ledger, outbox


class Cfg:
    def __init__(self, path):
        self.path = path
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


def png():
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), "white").save(buf, "PNG")
    return buf.getvalue()


class LedgerTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.cfg = Cfg(os.path.join(self.tmp, "config.json"))

    def tearDown(self):
        ledger.forget_folders()

    def test_the_old_journal_is_moved_once_and_kept_as_bak(self):
        old = os.path.join(self.tmp, "central_journal.json")
        with open(old, "w", encoding="utf-8") as f:
            json.dump({"finished": ["cmd-1", "cmd-2"], "failed": ["cmd-2"], "failed_stage": {"cmd-2": "queue"},
                       "spooling": ["cmd-3"], "withdraw": ["key-9"]}, f)
        link = central.CentralLink(self.cfg, mock.Mock())
        self.assertEqual(link.journal.path, os.path.join(self.tmp, "outbox", "commands.json"))
        self.assertEqual(list(link.finished), ["cmd-1", "cmd-2"])
        self.assertEqual(link.journal.failed_stage, {"cmd-2": "queue"})
        self.assertEqual(list(link.journal.spooling), ["cmd-3"])
        self.assertEqual(list(link.withdraw), ["key-9"])     # '빼 달라' 가 업데이트로 사라지지 않는다 (두 장)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(old + ".bak"))
        link.journal.finish("cmd-4", True)
        again = central.CentralLink(self.cfg, mock.Mock())  # 다시 켜짐 — 새 자리를 그대로
        self.assertIn("cmd-4", again.finished)

    def test_the_journal_and_the_outbox_share_one_folder(self):
        link = central.CentralLink(self.cfg, mock.Mock())
        with mock.patch.object(api, "_outbox", None), mock.patch.object(api, "get_config", return_value=self.cfg), \
                mock.patch.object(outbox.Outbox, "start"):
            box = api._get_outbox()
        self.assertEqual(os.path.dirname(link.journal.path), box.folder)

    def test_a_card_sent_to_the_central_is_not_printed_here_after_a_restart(self):
        """중앙이 받은 장 — 다시 켠 뒤 사이트가 같은 열쇠로 다시 보내고 링크가 꺼져 있어도 이 PC 에서 또 뽑지 않는다."""
        box = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        link = mock.Mock(enabled=True, connected=True, forward_only=False, host="KIOSK1", central_id="C1")
        link.forward_print.return_value = {"print_no": 42, "kind": "photocard"}
        tmp_img = os.path.join(self.tmp, "card.png")
        with open(tmp_img, "wb") as f:
            f.write(png())
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box), \
                mock.patch.object(api, "get_config", return_value=self.cfg):
            first = api._forward_to_central(tmp_img, "card.png", None, "photocard", "", "", {"job_key": "site-1"})
        self.assertEqual(first["job_id"], "central-42")
        record = box.get("site-1")
        self.assertEqual((record["state"], record["print_no"], record["central_id"]), ("sent", 42, "C1"))
        # 다시 켰다 — 기록은 디스크에서. 링크가 꺼져 있다
        again = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        off = mock.Mock(enabled=False)
        upload = mock.Mock(filename="card.png", file=io.BytesIO(png()))
        with mock.patch.object(central, "get_link", return_value=off), mock.patch.object(api, "_outbox", again), \
                mock.patch.object(api.jobs, "submit") as submit:
            answer = api._take_print(upload, None, None, "", "", {"job_key": "site-1"})
        submit.assert_not_called()
        self.assertEqual(answer["job_id"], "central-42")
        self.assertEqual(again.by_print_no(42, "C1")["key"], "site-1")
        self.assertIsNone(again.by_print_no(42, "C2"))           # 다른 중앙의 42번은 다른 장
        self.assertIsNone(again.by_print_no(43))


if __name__ == "__main__":
    unittest.main()
