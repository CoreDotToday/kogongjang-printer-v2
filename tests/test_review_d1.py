# -*- coding: utf-8 -*-
"""중앙 개편 D1 끝 검토에서 찾은 것.

- 지시 일지 옮기기: 옛 파일을 .bak 으로 못 바꾸면 옛 자리를 다시 써(쓰기 막힌 exe 폴더에선 메모리에만), 한 번 막혔다 풀리면
  그 사이 기록을 잃었다 → 새 일지가 생기면 늘 새 일지, 옛 것은 합친다(합집합), 못 치운 옛 파일은 다시 합치지 않는다
- 다른 중앙으로 옮겨 가면 앞 중앙의 기능 목록을 들고 가 옛 중앙에도 용지 목록을 빼고 보냈다 → 중앙이 바뀌면 지운다
- 이 PC 큐가 아직 그리는 장(StillSpooling)을 윈도우 대기열에서 지켜봐 신호를 하나 버렸다 · 늦게 넘긴 장 뒤엔 신호가 늦었다
- 중앙 번호로 기록 찾기: 초기화 뒤 같은 번호가 둘이면 옛 것 · 중앙 ID 없는 옛 기록 · 0번까지 걸렸다
- 기다리는 장이 없으면 오래된 기록을 지우지 않았다 (바로 보낸 장마다 기록이 남아 쌓임)
- 윈도우 작업 ID: pywin32 의 StartDoc 은 ID 를 버린다 → GDI StartDocW (실제 확인은 'Microsoft Print to PDF' 로 파일에)
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from app import central, ledger, outbox
from app.central import CentralLink


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


def write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class JournalMoveTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.cfg_path = os.path.join(self.tmp, "config.json")
        self.old = os.path.join(self.tmp, "central_journal.json")

    def tearDown(self):
        ledger.forget_folders()

    def test_a_failed_rename_still_uses_the_new_journal_and_does_not_merge_twice(self):
        write(self.old, {"finished": ["c-old"], "withdraw": ["k-old"]})
        real_replace = os.replace

        def no_bak(src, dst):
            if dst.endswith(".bak"):
                raise PermissionError("잠김")
            return real_replace(src, dst)

        with mock.patch.object(ledger.os, "replace", side_effect=no_bak):
            path = ledger.journal_path(self.cfg_path)
            self.assertTrue(path.endswith(os.path.join("outbox", "commands.json")))
            link = CentralLink(Cfg(self.cfg_path), mock.Mock())
            link.journal.finish("c-run1", True)
            link.journal.note_withdraw("k-run1")
            ledger.forget_folders()
            again = CentralLink(Cfg(self.cfg_path), mock.Mock())   # 다시 켬 — 옛 파일은 아직 그대로
        self.assertEqual(again.journal.path, path)
        self.assertIn("c-run1", again.finished)
        self.assertIn("c-old", again.finished)
        self.assertEqual(list(again.withdraw).count("k-old"), 1)   # 두 번 합치지 않는다
        self.assertIn("k-run1", again.withdraw)

    def test_an_old_journal_that_cannot_be_moved_is_not_merged_again(self):
        """옛 일지를 .bak 으로 못 바꿨다 — 다시 켤 때 또 합치면, 그 사이 보내서 지운 '빼 달라' 가 되살아나 같은 장을 또 빼 달라고
        한다 (변이 C2 가 살아남았다 — 합집합이라 두 번 합쳐도 같아 보였다)."""
        write(self.old, {"withdraw": ["k-old"]})
        real_replace = os.replace

        def no_bak(src, dst):
            if dst.endswith(".bak"):
                raise PermissionError("잠김")
            return real_replace(src, dst)

        with mock.patch.object(ledger.os, "replace", side_effect=no_bak):
            link = CentralLink(Cfg(self.cfg_path), mock.Mock())
            self.assertIn("k-old", link.withdraw)
            link.journal.drop_withdraw("k-old")                                   # 중앙에 보냈다
            ledger.forget_folders()
            again = CentralLink(Cfg(self.cfg_path), mock.Mock())
        self.assertNotIn("k-old", again.withdraw)

    def test_both_journals_are_merged_and_spooling_drops_what_finished(self):
        write(self.old, {"finished": ["a"], "spooling": ["b"], "failed": ["x"], "failed_stage": {"x": "queue"}})
        folder = ledger.folder_for(self.cfg_path)
        write(os.path.join(folder, "commands.json"), {"finished": ["b", "c"], "spooling": []})
        path = ledger.journal_path(self.cfg_path)
        data = read(path)
        self.assertEqual(data["finished"], ["a", "b", "c"])
        self.assertEqual(data["spooling"], [])                   # b 는 그 뒤 끝냈다
        self.assertEqual((data["failed"], data["failed_stage"]), (["x"], {"x": "queue"}))
        self.assertTrue(os.path.exists(self.old + ".bak"))

    def test_a_broken_new_journal_is_left_alone(self):
        """새 일지가 깨졌으면 옛 것으로 덮지 않는다 — '일지 잃음' 신호가 중앙에 가야 한다."""
        write(self.old, {"finished": ["a"]})
        folder = ledger.folder_for(self.cfg_path)
        with open(os.path.join(folder, "commands.json"), "w", encoding="utf-8") as f:
            f.write("{깨짐")
        ledger.journal_path(self.cfg_path)
        with open(os.path.join(folder, "commands.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "{깨짐")

    def test_a_journal_left_in_another_candidate_folder_is_merged(self):
        other = os.path.join(self.tmp, "other", "outbox")
        os.makedirs(other)
        write(os.path.join(other, "commands.json"), {"finished": ["from-other"]})
        here = os.path.join(self.tmp, "outbox")
        os.makedirs(here)
        write(os.path.join(here, "commands.json"), {"finished": ["here"]})
        ledger._gather(here, [here, other])
        self.assertEqual(read(os.path.join(here, "commands.json"))["finished"], ["from-other", "here"])
        self.assertFalse(os.path.exists(os.path.join(other, "commands.json")))


class LinkTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())

    def test_the_caps_of_a_central_are_forgotten_when_the_answer_has_none(self):
        self.link.client = mock.Mock(target="http://old")
        self.link.central_caps = {"papers-kept"}
        self.link.client.get_json.return_value = {"version": "2.2.5", "print_via": "agents"}   # 옛 중앙 — caps 없음
        self.link._session_at = 0.0
        self.link.central_print_via = ""
        self.link._check_central_mode()
        self.assertIsNone(self.link.central_caps)

    def test_switching_to_another_central_forgets_what_the_last_one_said(self):
        """다른 중앙(주소 · ID)으로 옮기면 기능 목록 · 실어 보낸 용지 목록을 잊는다. 같은 중앙에 다시 붙으면 그대로 (변이 C6 이
        살아남았다 — 옮겨 가는 길을 시험이 안 봤다)."""
        self.link.client = mock.Mock(target="http://c1")
        self.link.central_id = "C1"
        self.link.central_caps = {"papers-kept"}
        self.link._papers_sent = {"P1": ("[]", 1.0)}
        self.link._adopt_central(mock.Mock(target="http://c1"), "C1")
        self.assertEqual(self.link.central_caps, {"papers-kept"})               # 같은 중앙 — 그대로
        self.link._adopt_central(mock.Mock(target="http://c2"), "C2")
        self.assertIsNone(self.link.central_caps)
        self.assertEqual(self.link._papers_sent, {})

    def test_a_card_still_being_drawn_here_is_not_watched_in_the_windows_queue(self):
        watched = []
        self.link._watch_doc = lambda printer, doc: watched.append(doc)
        self.link.client = mock.Mock(target="http://c")
        self.link.client.post_json.return_value = {}
        with mock.patch.object(self.link, "_do_print", return_value=central.StillSpooling("q -> P|doc=card", 7)), \
                mock.patch.object(self.link, "_finish_when_spooled"):
            self.link.handle({"id": "cmd-1", "type": "print", "print_no": 1, "printer": "P", "title": "card-0001-x"})
        self.assertEqual(watched, [])
        with mock.patch.object(self.link, "_do_print", return_value=central.Printed("gdi -> P|doc=card", 9)):
            self.link.handle({"id": "cmd-2", "type": "print", "print_no": 2, "printer": "P", "title": "card-0002-y"})
        self.assertEqual(watched, ["card-0002-y"])


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.now = [1000.0]
        self.box = outbox.Outbox(self.tmp, lambda m, p: None, clock=lambda: self.now[0])

    def test_the_newest_record_of_a_number_wins_and_old_ones_do_not_match(self):
        self.box.note("before-reset", {"state": "sent", "print_no": 5, "central_id": "C1"})
        self.now[0] += 10
        self.box.note("after-reset", {"state": "sent", "print_no": 5, "central_id": "C1"})
        self.box.note("no-id", {"state": "sent", "print_no": 6, "central_id": ""})
        self.box.note("zero", {"state": "sent", "print_no": 0, "central_id": "C1"})
        self.assertEqual(self.box.by_print_no(5, "C1")["key"], "after-reset")
        self.assertIsNone(self.box.by_print_no(6, "C1"))
        self.assertIsNone(self.box.by_print_no(0, "C1"))

    def test_old_records_are_dropped_even_when_nothing_waits(self):
        self.box.note("done", {"state": "sent", "print_no": 1, "central_id": "C1"})
        self.now[0] += outbox.KEEP_DONE_SECONDS + 1
        self.box.interval = 0.01
        with mock.patch.object(self.box._stop, "wait", side_effect=lambda t: self.box._stop.set()):
            self.box._loop()
        self.assertIsNone(self.box.get("done"))


class StartDocTest(unittest.TestCase):
    def test_without_a_gdi_handle_it_falls_back_to_pywin32(self):
        from app import printing

        hdc = mock.Mock(spec=["StartDoc"])
        self.assertIsNone(printing._start_doc(hdc, "card-0001-abc"))
        hdc.StartDoc.assert_called_once_with("card-0001-abc")


if __name__ == "__main__":
    unittest.main()
