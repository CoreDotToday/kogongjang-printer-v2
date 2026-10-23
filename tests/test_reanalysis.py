# -*- coding: utf-8 -*-
"""다시 분석 (2.10.5) — 누락 · 두 장이 숨어 있던 곳.

- 윈도우로 넘기는 데 300초가 넘은 장은 '넘긴 것' 으로 답하되, '끝냈다' 는 이 PC 큐가 정말 넘긴 뒤에 적는다
- 중앙이 받았을 수도 있는 장을 끝내 못 보내면 '실패' 가 아니라 '모름' (실패면 사이트가 다시 인쇄해 두 장)
- 중앙이 초기화 전에 받은 열쇠(409 before-reset)는 다시 받지 않는다 — '모름' 으로 사람에게
- 이 PC 에서 뽑았는데 다시 켜져 큐를 잊었으면 '완료' 가 아니라 '모름'
- 열쇠로 찾기: 첫 요청이 아직 처리 중이면 202, 이 프로그램이 모르면 중앙에 묻는다
- 중앙이 그 번호를 모르면(초기화) 상태는 '모름'
"""
import io
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

from app import api, central, outbox

# 시험은 '켜진 지 오래된' 프로그램으로 — 지난 실행의 장을 켜자마자 직접 뽑지 않는 규칙은 따로 본다
api._STARTED -= 3600
from app.central import CentralLink, StillSpooling


def png():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 6), "white").save(buf, "PNG")
    return buf.getvalue()


def http_error(code, reason=""):
    headers = {"X-Central-Reason": reason} if reason else {}
    return urllib.error.HTTPError("http://c", code, "err", headers, io.BytesIO(b'{"detail": "x"}'))


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


class SlowSpoolTest(unittest.TestCase):
    def test_a_card_still_drawing_after_the_wait_is_not_recorded_as_finished_yet(self):
        state = {"status": "printing"}

        class Printers:
            def report(self):
                return []

            def print_file(self, path, printer, title, paper="", offset=None):
                return StillSpooling(f"gdi -> {printer}|doc={title}|printer={printer}", "local-9")

            def get_job(self, job_id):
                return dict(state)

        tmp = tempfile.mkdtemp()
        link = CentralLink(Cfg(os.path.join(tmp, "config.json")), Printers())
        link.client = mock.Mock(target="http://c")
        link.client.download.return_value = b"png"
        link.client.post_json.return_value = {}
        link._local_ip = lambda: ""
        link.handle({"id": "cmd-slow", "type": "print", "print_no": 1, "printer": "P", "title": "card-0001"})
        time.sleep(0.3)
        self.assertNotIn("cmd-slow", link.finished)          # 아직 이 PC 큐가 그리고 있다 — '나왔다' 로 읽히면 안 된다
        state["status"] = "done"
        deadline = time.monotonic() + 3
        while "cmd-slow" not in link.finished and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn("cmd-slow", link.finished)

    def test_print_file_answers_still_spooling_after_the_wait(self):
        jobs = {"status": "printing"}
        printers = central.LocalPrinters(submit=lambda *a, **k: "local-1", get_job=lambda j: dict(jobs),
                                         config_get=lambda k, d=None: d)
        printers.devmode_for = lambda printer, paper: None
        result = printers.print_file("x.png", "P", "card-0001", queue_wait=0, wait=0.1)
        self.assertIsInstance(result, StillSpooling)
        self.assertEqual(result.job_id, "local-1")


class HeldOutcomeTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.image = os.path.join(self.folder, "x.bin")
        with open(self.image, "wb") as f:
            f.write(png())

    def meta(self, age, **extra):
        return {"key": "k", "filename": "x.png", "created": time.time() - age, "forward": True,
                "tag": {"job_key": "k"}, "kind": "card", **extra}

    def test_a_card_the_central_may_have_is_unknown_not_failed_when_given_up(self):
        link = mock.Mock(enabled=True, connected=False, forward_only=True, host="F")
        with mock.patch.object(central, "get_link", return_value=link):
            gave_up = api._send_held(self.meta(api.OUTBOX_MAX_AGE + 1, maybe=True), self.image)
        self.assertEqual(gave_up["state"], "unknown")

    def test_a_timeout_while_resending_marks_the_card_maybe_received(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=True, host="F")
        link.forward_print.side_effect = central.CentralUnavailable("timed out", maybe_received=True)
        with mock.patch.object(central, "get_link", return_value=link):
            self.assertEqual(api._send_held(self.meta(5), self.image), {"maybe": True})

    def test_a_key_received_before_a_central_reset_is_not_sent_again(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=True, host="F")
        link.forward_print.side_effect = central.CentralRefused(409, "초기화 전", "before-reset")
        box = outbox.Outbox(os.path.join(self.folder, "box"), lambda m, p: None)
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box):
            update = api._send_held(self.meta(5), self.image)
            self.assertEqual(update["state"], "sent")
            box.put("k", png(), {"filename": "x.png"})
            box._items["k"].update(update)
            self.assertEqual(api._held_status("k")["status"], "unknown")

    def test_a_card_printed_here_before_a_restart_is_unknown(self):
        box = outbox.Outbox(os.path.join(self.folder, "box2"), lambda m, p: None)
        box.put("k", png(), {"filename": "x.png"})
        box._items["k"].update({"state": "local", "local_job": "gone"})
        with mock.patch.object(api, "_outbox", box), mock.patch.object(api.jobs, "get_job", return_value=None):
            self.assertEqual(api._held_status("k")["status"], "unknown")   # 예전엔 '완료'


class ByKeyTest(unittest.TestCase):
    def test_a_card_still_being_sent_answers_202_not_404(self):
        once = api.Once()
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(2)
            return {"job_id": "central-3", "status": "queued"}

        with mock.patch.object(api, "_once", once), mock.patch.object(central, "get_link", return_value=None):
            t = threading.Thread(target=lambda: once.run("k", slow))
            t.start()
            started.wait(1)
            answer = api.get_print_job_by_key("k")
            self.assertEqual(answer.status_code, 202)          # 404 면 사이트가 '안 닿음' 으로 닫고 다시 인쇄를 연다
            release.set()
            t.join()
            self.assertEqual(api.get_print_job_by_key("k")["job_id"], "central-3")

    def test_an_unknown_key_is_asked_to_the_central(self):
        link = mock.Mock(connected=True)
        link.client.get_json.return_value = {"print_no": 8, "status": "printing"}
        box = outbox.Outbox(tempfile.mkdtemp(), lambda m, p: None)
        with mock.patch.object(api, "_once", api.Once()), mock.patch.object(api, "_outbox", box), \
                mock.patch.object(central, "get_link", return_value=link):
            self.assertEqual(api.get_print_job_by_key("forgotten")["job_id"], "central-8")


class CentralStatusTest(unittest.TestCase):
    def test_a_number_the_central_no_longer_has_is_unknown(self):
        link = CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state, link.client = "connected", mock.Mock()
        link.client.get_json.side_effect = http_error(404)
        self.assertEqual(link.job_status(5, key="k")["status"], "unknown")
        link.client.get_json.assert_called_with("/jobs/5?key=k", timeout=4)

    def test_a_disconnected_link_answers_at_once(self):
        link = CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.client = mock.Mock()
        link.state = "disconnected"
        self.assertIsNone(link.job_status(5))
        link.client.get_json.assert_not_called()


class SecondPassTest(unittest.TestCase):
    """다시 분석 2차 — 보낼 줄 · 열쇠로 찾기 · 직접 뽑기 전에 묻기."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.image = os.path.join(self.folder, "x.bin")
        with open(self.image, "wb") as f:
            f.write(png())

    def meta(self, age, **extra):
        return {"key": "k", "filename": "x.png", "created": time.time() - age, "forward": False,
                "tag": {"job_key": "k"}, "kind": "card", **extra}

    def test_a_held_card_is_not_printed_here_when_the_central_already_has_it(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=False, host="A", central_id="K7Q2")
        link.forward_print.side_effect = central.CentralUnavailable("refused", maybe_received=False)
        with mock.patch.object(central, "get_link", return_value=link), \
                mock.patch.object(central, "lookup_by_key", return_value=("found", {"print_no": 9, "kind": "photocard"})), \
                mock.patch.object(api, "_print_held_here") as here:
            update = api._send_held(self.meta(api.OUTBOX_LOCAL_AFTER + 1), self.image)
        here.assert_not_called()
        self.assertEqual(update["state"], "sent")
        self.assertEqual(update["print_no"], 9)

    def test_no_local_print_right_after_a_maybe_received_resend(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=False, host="A", central_id="K7Q2")
        link.forward_print.side_effect = central.CentralUnavailable("timed out", maybe_received=True)
        with mock.patch.object(central, "get_link", return_value=link), \
                mock.patch.object(api, "_print_held_here") as here:
            update = api._send_held(self.meta(api.OUTBOX_LOCAL_AFTER + 1), self.image)
        here.assert_not_called()                                    # 방금 보낸 것이 닿았을 수 있다 — 이번 차례엔 뽑지 않는다
        self.assertEqual(update, {"maybe": True})

    def test_a_card_held_for_another_central_is_not_sent_to_this_one(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=True, host="F", central_id="NEW1")
        with mock.patch.object(central, "get_link", return_value=link):
            update = api._send_held(self.meta(5, central_id="OLD1"), self.image)
        link.forward_print.assert_not_called()
        self.assertEqual(update["state"], "unknown")

    def test_a_waiting_card_without_its_picture_ends_as_unknown(self):
        box = outbox.Outbox(os.path.join(self.folder, "box"), lambda m, p: None)
        box.put("k", png(), {"filename": "x.png"})
        os.remove(box._paths("k")[1])                               # 지우는 사이 꺼졌거나 누가 지움
        box.run_once()
        self.assertEqual(box.get("k")["state"], "unknown")          # 예외로 영영 멈추지 않는다

    def test_by_key_does_not_say_never_received_when_it_could_not_ask(self):
        from fastapi import HTTPException

        link = mock.Mock(enabled=True, connected=False)
        box = outbox.Outbox(tempfile.mkdtemp(), lambda m, p: None)
        with mock.patch.object(api, "_once", api.Once()), mock.patch.object(api, "_outbox", box), \
                mock.patch.object(central, "get_link", return_value=link):
            with self.assertRaises(HTTPException) as caught:
                api.get_print_job_by_key("k")
        self.assertEqual(caught.exception.status_code, 503)        # 404 면 사이트가 다시 인쇄를 연다

    def test_a_direct_before_reset_answer_is_unknown_not_an_error(self):
        link = mock.Mock(enabled=True, connected=True, forward_only=False, central_id="K7Q2")
        link.forward_print.side_effect = central.CentralRefused(409, "초기화 전", "before-reset")
        card = os.path.join(self.folder, "c.png")
        with open(card, "wb") as f:
            f.write(png())
        box = outbox.Outbox(os.path.join(self.folder, "box3"), lambda m, p: None)
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box):
            answer = api._forward_to_central(card, "c.png", None, "card", "", "", {"job_key": "k"})
            self.assertEqual(answer["job_id"], "pending-k")
            self.assertEqual(api._held_status("k")["status"], "unknown")

    def test_the_withdraw_list_keeps_more_than_the_finished_list(self):
        j = central.Journal(os.path.join(self.folder, "journal.json"), keep=central.FINISHED_KEEP)
        for i in range(central.FINISHED_KEEP + 30):
            j.note_withdraw(f"k{i}")
        self.assertEqual(len(j.withdraw), central.FINISHED_KEEP + 30)   # 50개에서 소리 없이 잘리지 않는다


class CancelCommandTest(unittest.TestCase):
    """중앙이 강행 재출력한 장의 원래 장 — 이 PC 의 윈도우 대기열에서 지운다 (걸려 멈춘 장이 고친 뒤 또 나오지 않게)."""

    def test_the_cancel_command_deletes_the_document_and_reports_it(self):
        deleted = []

        class Printers:
            def report(self):
                return []

            def cancel_document(self, printer, title):
                deleted.append((printer, title))
                return 1

        tmp = tempfile.mkdtemp()
        link = CentralLink(Cfg(os.path.join(tmp, "config.json")), Printers())
        link.client = mock.Mock(target="http://c")
        link.client.post_json.return_value = {}
        link._local_ip = lambda: ""
        link.handle({"id": "cx", "type": "cancel", "printer": "P", "title": "card-0001"})
        deadline = time.monotonic() + 3
        while not link.client.post_json.called and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(deleted, [("P", "card-0001")])
        payload = link.client.post_json.call_args[0][1]
        self.assertTrue(payload["ok"])
        self.assertIn("지움", payload["result"])


class OtherDirectionTest(unittest.TestCase):
    """다른 방향 점검 — 다시 켜짐 · 옛 세대 · 대기열 못 읽음 · 같은 열쇠 다시."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.image = os.path.join(self.folder, "x.bin")
        with open(self.image, "wb") as f:
            f.write(png())

    def test_a_card_left_from_the_last_run_is_not_printed_here_right_after_start(self):
        link = mock.Mock(enabled=True, connected=False, forward_only=False, host="A", central_id="K7Q2")
        meta = {"key": "old", "filename": "x.png", "created": time.time() - 120, "forward": False,
                "tag": {"job_key": "old"}, "kind": "card"}
        box = outbox.Outbox(os.path.join(self.folder, "box"), lambda m, p: None)
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box),                 mock.patch.object(api, "_STARTED", time.monotonic()), mock.patch.object(api, "_print_held_here") as here:
            self.assertIsNone(api._send_held(meta, self.image))
        here.assert_not_called()                                  # 링크가 붙어 중앙에 물어볼 틈을 준다

    def test_a_card_older_than_the_max_age_is_never_printed_on_start(self):
        link = mock.Mock(enabled=True, connected=False, forward_only=False, host="A", central_id="K7Q2")
        meta = {"key": "day-old", "filename": "x.png", "created": time.time() - 86000, "forward": False,
                "tag": {"job_key": "day-old"}, "kind": "card"}
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_print_held_here") as here:
            self.assertEqual(api._send_held(meta, self.image)["state"], "failed")
        here.assert_not_called()

    def test_a_stale_generation_does_not_overwrite_the_new_connection_state(self):
        link = CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link._gen = 5
        link.state = "connected"
        link._tls.gen = 4                                          # 주소를 바꾸기 전의 옛 스레드
        link._set_state("unreachable")
        link._note(False, "옛 연결")
        self.assertEqual(link.state, "connected")

    def test_an_unreadable_windows_queue_is_reported_as_unknown_not_empty(self):
        import types

        fake = types.SimpleNamespace(OpenPrinter=mock.Mock(side_effect=OSError("spooler")))
        with mock.patch.dict("sys.modules", {"win32print": fake}):
            self.assertIsNone(central.LocalPrinters._jobs("P"))   # [] 면 중앙이 넘긴 장을 모두 '나왔다' 로 읽는다

    def test_the_same_key_after_a_local_print_is_not_printed_again(self):
        box = outbox.Outbox(os.path.join(self.folder, "box2"), lambda m, p: None)
        box.note("k1", {"state": "local", "local_job": "j1", "filename": "a.png"})
        upload = mock.Mock(filename="a.png", file=io.BytesIO(png()))
        with mock.patch.object(api, "_outbox", box), mock.patch.object(central, "get_link", return_value=None):
            answer = api._take_print(upload, None, "card", "", "", {"job_key": "k1"})
        self.assertEqual(answer["job_id"], "pending-k1")           # Once 가 잊은 뒤 · 중앙제어가 꺼져 있어도

    def test_a_corrupt_journal_is_flagged_and_kept(self):
        path = os.path.join(self.folder, "central_journal.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{broken")
        j = central.Journal(path)
        self.assertTrue(j.lost)
        self.assertTrue(os.path.exists(path + ".bad"))


if __name__ == "__main__":
    unittest.main()
