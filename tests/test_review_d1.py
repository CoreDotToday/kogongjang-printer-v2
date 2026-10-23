# -*- coding: utf-8 -*-
"""중앙 개편 D1 끝 검토에서 찾은 것.

- 다른 후보 폴더의 일지 합치기: 합집합, 넘기던 장은 끝낸 것을 뺀다, 못 치운 파일은 다시 합치지 않는다, 깨진 일지는 덮지 않는다
- 다른 중앙으로 옮겨 가면 앞 중앙의 기능 목록을 들고 가 그 기능이 없는 중앙에도 용지 목록을 빼고 보냈다 → 중앙이 바뀌면 지운다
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
    """다른 후보 폴더(실행마다 고른 폴더가 다름)에 남은 일지를 이 폴더의 일지에 합친다 (_gather)."""

    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.here = os.path.join(self.tmp, "outbox")
        self.other = os.path.join(self.tmp, "other", "outbox")
        os.makedirs(self.here)
        os.makedirs(self.other)

    def tearDown(self):
        ledger.forget_folders()

    def mine(self):
        return os.path.join(self.here, "commands.json")

    def theirs(self):
        return os.path.join(self.other, "commands.json")

    def test_a_journal_that_cannot_be_removed_is_not_merged_again(self):
        """그쪽 일지를 지우지 못했다 — 다시 켤 때 또 합치면, 그 사이 보내서 지운 '빼 달라' 가 되살아나 같은 장을 또 빼 달라고
        한다 (변이 C2 가 살아남았다 — 합집합이라 두 번 합쳐도 같아 보였다)."""
        write(self.theirs(), {"finished": ["c-old"], "withdraw": ["k-old"]})
        real_remove = os.remove

        def no_remove(path):
            if os.path.dirname(path) == self.other:
                raise PermissionError("잠김")
            return real_remove(path)

        with mock.patch.object(ledger.os, "remove", side_effect=no_remove):
            ledger._gather(self.here, [self.here, self.other])
            data = read(self.mine())
            self.assertIn("c-old", data["finished"])
            data["withdraw"] = []                                        # 중앙에 보냈다
            write(self.mine(), data)
            ledger._gather(self.here, [self.here, self.other])          # 다시 켬 — 그쪽 파일은 그대로
        self.assertEqual(read(self.mine())["withdraw"], [])

    def test_both_journals_are_merged_and_spooling_drops_what_finished(self):
        write(self.theirs(), {"finished": ["a"], "spooling": ["b"], "failed": ["x"], "failed_stage": {"x": "queue"}})
        write(self.mine(), {"finished": ["b", "c"], "spooling": []})
        ledger._gather(self.here, [self.here, self.other])
        data = read(self.mine())
        self.assertEqual(data["finished"], ["a", "b", "c"])
        self.assertEqual(data["spooling"], [])                   # b 는 그 뒤 끝냈다
        self.assertEqual((data["failed"], data["failed_stage"]), (["x"], {"x": "queue"}))
        self.assertFalse(os.path.exists(self.theirs()))

    def test_a_broken_journal_here_is_left_alone(self):
        """이 폴더의 일지가 깨졌으면 그쪽 것으로 덮지 않는다 — '일지 잃음' 신호가 중앙에 가야 한다."""
        write(self.theirs(), {"finished": ["a"]})
        with open(self.mine(), "w", encoding="utf-8") as f:
            f.write("{깨짐")
        ledger._gather(self.here, [self.here, self.other])
        with open(self.mine(), encoding="utf-8") as f:
            self.assertEqual(f.read(), "{깨짐")

    def test_a_journal_left_in_another_candidate_folder_is_merged(self):
        write(self.theirs(), {"finished": ["from-other"]})
        write(self.mine(), {"finished": ["here"]})
        ledger._gather(self.here, [self.here, self.other])
        self.assertEqual(read(self.mine())["finished"], ["from-other", "here"])
        self.assertFalse(os.path.exists(self.theirs()))


class LinkTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())

    def test_an_answer_without_caps_means_no_optional_features(self):
        """기능 목록이 없는 답 — 앞 중앙의 목록을 남기지 않는다. 아무 기능도 없는 것으로 (부르지 않는다)."""
        self.link.client = mock.Mock(target="http://c")
        self.link.central_caps = {"papers-kept"}
        self.link.client.get_json.return_value = {"version": "2.2.5"}
        self.link._session_at = 0.0
        self.link._check_session()
        self.assertEqual(self.link.central_caps, set())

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
