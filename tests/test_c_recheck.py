# -*- coding: utf-8 -*-
"""C 재검증 (2026-10-23) — 멈춤 · 다시 켬을 단계마다 넣어 본 감사에서 찾은 것.

- 이 PC 의 인쇄 큐는 메모리에만 있다: 돌려받은 장 · 되찾은 장을 큐에 넣은 채 꺼지면, 켤 때 윈도우에 넘기기 전이었으면 다시 뽑고
  넘겼을 수 있으면 '모름' (예전엔 그림을 말없이 지워 아무도 뽑지 않았다). 큐가 실패로 끝낸 장도 드러낸다
- 큐가 가득해 못 넣은 돌려받은 장은 '실패' 가 아니라 곧 다시 (중앙은 이미 '완료')
- '가져감' 의 답을 못 받은 장의 30분은 이번 실행에서 잰다 · 그 사이 중앙이 초기화되면 '모름'
- 맡긴 그림은 임시 파일에 적고 바꿔 끼우고, 다시 쓸 때 지문을 본다
- 창을 닫는 중 X 를 한 번 더 누르면 돌려받기를 다음 장에서 멈춘다
"""
import hashlib
import os
import tempfile
import unittest
from unittest import mock

from app import giveback, jobs, outbox
from tests.test_giveback import FakeCentral, _Base, card


class QueueStartTest(unittest.TestCase):
    def test_on_start_runs_just_before_windows_and_not_for_a_cancelled_job(self):
        order = []
        q = jobs.PrintJobQueue(lambda path, printer, doc: order.append(("print", printer)))
        fd, a = tempfile.mkstemp()
        os.close(fd)
        fd, b = tempfile.mkstemp()
        os.close(fd)
        first = q.submit(a, "P1", on_start=lambda jid: order.append(("start", jid)))
        second = q.submit(b, "P2", on_start=lambda jid: order.append(("start", jid)))
        self.assertTrue(q.cancel(second))
        q.start()
        q._queue.join()
        self.assertEqual(order, [("start", first), ("print", "P1")])


class RecoverTest(_Base):
    def setUp(self):
        super().setUp()
        self.link.client = FakeCentral([])

    def returned(self, key, no, *, state="local", **extra):
        self.box.keep_returned(key, b"img-%d" % no, {"print_no": no, "central_id": "C1", "filename": f"card_{no:04d}.png"})
        self.box.update(key, state=state, local_job="old-job", **extra)

    def direct(self, key, no, *, state="local", **extra):
        self.box.note(key, {"state": "sent", "print_no": no, "central_id": "C1", "kind": "photocard", "site_kind": "card",
                            "size_mm": "102x152"})
        self.assertTrue(self.box.keep_image(key, b"img-%d" % no))
        self.box.update(key, state=state, local_job="old-job", direct=True, route_name="card", **extra)

    def start_again(self):
        again = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        with mock.patch.object(giveback, "resolve_later"):
            giveback.resume(again, lambda: self.link)
        return again

    def test_a_returned_card_that_never_reached_windows_is_printed_again_once(self):
        self.returned("k1", 1, local_run="last-run", local_started=False)
        again = self.start_again()
        self.assertEqual(again.get("k1")["state"], "local")
        self.assertEqual(self.printed, [(1, b"img-1")])
        self.assertEqual(again.get("k1")["local_run"], giveback.RUN_ID)
        self.start_again()                                                      # 또 켜도 — 이번 실행의 장은 그대로
        self.assertEqual(len(self.printed), 1)

    def test_a_returned_card_that_may_have_reached_windows_is_unknown(self):
        self.returned("k1", 1, local_run="last-run", local_started=True)
        again = self.start_again()
        self.assertEqual(again.get("k1")["state"], "unknown")
        self.assertEqual(self.printed, [])

    def test_a_record_from_before_this_mark_is_unknown_and_a_finished_one_is_left(self):
        self.returned("k1", 1)                                                  # local_run 을 모르던 판
        self.returned("k2", 2, local_run="last-run", local_started=True)
        self.box.drop_image("k2")                                               # 다 뽑고 지운 장
        again = self.start_again()
        self.assertEqual(again.get("k1")["state"], "unknown")
        self.assertEqual(again.get("k2")["state"], "local")
        self.assertEqual(self.printed, [])

    def test_a_returned_card_cut_while_being_put_in_the_queue(self):
        self.returned("k1", 1, state="submitting", local_run="last-run", local_started=False)
        self.returned("k2", 2, state="submitting", local_run="last-run", local_started=True)
        again = self.start_again()
        self.assertEqual(again.get("k1")["state"], "local")                    # 큐에도 못 갔다 — 다시
        self.assertEqual(again.get("k2")["state"], "unknown")
        self.assertEqual([n for n, _ in self.printed], [1])

    def test_an_entrusted_card_goes_back_to_the_central_while_the_withdrawal_is_still_here(self):
        self.direct("k1", 1, local_run="last-run", local_started=False)
        self.link.note_direct_print("k1")
        self.direct("k2", 2, state="submitting", local_run="last-run", local_started=False)
        again = self.start_again()
        for key in ("k1", "k2"):
            self.assertEqual(again.get(key)["state"], "sent")                  # 중앙이 아직 그 장을 가지고 있다 — 중앙이 뽑는다
            self.assertTrue(again.get(key)["kept"])
        self.assertNotIn("k1", self.link.withdraw)
        self.assertEqual(self.printed, [])

    def test_an_entrusted_card_whose_withdrawal_went_is_printed_here(self):
        self.direct("k1", 1, local_run="last-run", local_started=False)       # '빼 달라' 가 이미 갔다 — 중앙은 '완료'
        again = self.start_again()
        self.assertEqual(again.get("k1")["state"], "local")
        self.assertEqual(self.printed, [(1, b"img-1")])

    def test_the_queue_failing_a_card_shows_it(self):
        self.returned("k1", 1, local_run=giveback.RUN_ID)
        self.direct("k2", 2, local_run=giveback.RUN_ID)
        self.link.note_direct_print("k2")
        self.direct("k3", 3, local_run=giveback.RUN_ID)
        failed = {"old-job": {"status": "error", "error": "용지 없음"}}
        with self.assertLogs("app.giveback", "ERROR"):
            giveback.tidy(self.box, failed.get, self.link)
        self.assertEqual(self.box.get("k1")["state"], "failed")               # 중앙은 '완료' — 사이트에서 다시
        self.assertFalse(self.box.has_image("k1"))
        self.assertEqual(self.box.get("k2")["state"], "sent")                 # '빼 달라' 가 안 갔다 — 중앙에 맡긴 장으로
        self.assertTrue(self.box.has_image("k2"))
        self.assertEqual(self.box.get("k3")["state"], "failed")

    def test_tidy_leaves_cards_of_the_last_run_to_recover(self):
        self.returned("k1", 1, local_run="last-run")
        giveback.tidy(self.box, lambda job_id: None)
        self.assertTrue(self.box.has_image("k1"))


class QueueFullTest(_Base):
    def test_a_full_queue_is_printed_later_not_reported_as_failed(self):
        self.link.client = FakeCentral([card(1), card(2)])
        calls = []

        def submit(record, image_path, on_start=None):
            calls.append(record["print_no"])
            if record["print_no"] == 2 and calls.count(2) == 1:
                raise jobs.QueueFull("가득")
            return f"local-{record['print_no']}"

        with mock.patch.object(giveback, "_submit", side_effect=submit), \
                mock.patch.object(giveback, "resolve_later") as later:
            summary = giveback.leave(self.link, self.box)
        self.assertEqual((summary["printed"], summary["later"], summary["failed"]), (1, [2], []))
        done = [c for c in self.link.client.calls if c[0] == "return/done"][-1][1]
        self.assertEqual((done["printed"], done["failed"]), (2, []))           # 중앙이 '받지 못한 장' 으로 적지 않는다
        later.assert_called_once()
        self.assertEqual(self.box.get("k2")["state"], "taken")
        self.assertEqual(giveback.pending_local(self.box, lambda job_id: None), 1)   # 창을 닫기 전에 기다린다
        self.assertEqual(giveback.print_taken(self.box, "k2"), "local")

    def test_a_card_that_cannot_be_printed_here_is_reported_apart(self):
        self.link.client = FakeCentral([card(1)])
        with mock.patch.object(giveback, "_submit", side_effect=OSError("깨짐")):
            summary = giveback.leave(self.link, self.box)
        self.assertEqual((summary["unprinted"], summary["failed"]), ([1], []))
        done = [c for c in self.link.client.calls if c[0] == "return/done"][-1][1]
        self.assertEqual((done["unprinted"], done["failed"]), ([1], []))


class TakeAnswerTest(_Base):
    def test_a_reset_in_between_makes_it_unknown(self):
        self.link.client = FakeCentral([card(1)], take=lambda no: "reset")
        summary = giveback.leave(self.link, self.box)
        self.assertEqual(summary["unknown"], [1])
        self.assertEqual(self.box.get("k1")["state"], "unknown")
        self.assertEqual(self.printed, [])

    def test_the_give_up_clock_runs_in_this_run(self):
        self.box.keep_returned("k1", b"x", {"print_no": 1, "central_id": "C1", "job_key": "k1"})
        self.box.update("k1", state="taking", taking_at=0.0)                   # 지난 실행 — 벽시계로는 오래전
        giveback._first_try.clear()
        with mock.patch.object(giveback, "RESOLVE_EVERY", 0), \
                mock.patch.object(giveback.time, "sleep", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                giveback._resolve_loop(self.box, lambda: None)                  # 아직 붙지 않았다
        self.assertEqual(self.box.get("k1")["state"], "taking")               # 예전엔 곧바로 '모름'

    def test_a_damaged_kept_picture_is_fetched_again(self):
        self.box.note("k1", {"state": "sent", "print_no": 1, "central_id": "C1"})
        self.assertTrue(self.box.keep_image("k1", b"good"))
        self.assertEqual(self.box.get("k1")["image_sha"], hashlib.sha256(b"good").hexdigest())
        with open(self.box.image_path("k1"), "wb") as f:
            f.write(b"go")                                                      # 정전에 반쯤
        self.link.client = FakeCentral([card(1)])
        giveback.leave(self.link, self.box)
        self.assertIn(("image", "/jobs/1/image?ret=true"), self.link.client.calls)
        self.assertEqual(self.printed, [(1, b"\x89PNG-card")])


class SecondCloseTest(_Base):
    def test_the_exit_flag_stops_giving_back_at_the_next_card(self):
        central = FakeCentral([card(1), card(2), card(3)])
        self.link.client = central

        def take(no):
            giveback.EXIT_NOW.set()                                             # 첫 장을 가져가는 사이 X 를 한 번 더
            return "taken"
        central.take = take
        try:
            with mock.patch.object(self.link, "stop"):
                giveback.leave_for_exit(self.link, self.box)
        finally:
            giveback.EXIT_NOW.clear()
        self.assertEqual([n for n, _ in self.printed], [1])
        self.assertEqual(sum(1 for c in central.calls if c[0] == "return/take"), 1)


# ---- 돌연변이 시험에서 남은 빈틈 (tools/mutate_c.py G2 · G3 · G7 · G8 · G9 · G13 · E5 · O2) ----------------------
import threading  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402

from tests.test_giveback import PHOTO, row  # noqa: E402


class GapTest(_Base):
    def test_a_card_only_the_first_row_would_take_is_not_given_back(self):
        """G2 — 줄에 용지를 정하지 않아 이름 · 크기로 못 고르면 '첫 줄(기본 프린터)' 로 돌려받지 않는다."""
        bare = [row("포토카드, card", "IDP")]                                  # 용지를 정하지 않은 줄 하나
        # 크기만 보낸 A4 — 줄 고르기는 '첫 줄' 로 답한다. 돌려받기는 그 답을 받지 않는다 (포토카드 줄에 A4 를 찍게 된다)
        self.assertIsNone(giveback.route_name(bare, {**PHOTO, "names": [], "paper_mm": None, "size_mm": "210x297"},
                                              exists=lambda name: True))
        self.assertIsNone(giveback.route_name(bare, {**PHOTO, "names": ["a4", "plan"], "paper_mm": None, "size_mm": ""},
                                              exists=lambda name: True))

    def test_a_card_the_resolver_finished_meanwhile_is_not_printed_again(self):
        """G3 — '가져감' 의 답을 기다리는 사이 되찾기 스레드가 그 장을 이미 뽑았다 — 한 번만."""
        central = FakeCentral([card(1)])
        self.link.client = central

        def take(no):
            self.box.update("k1", state="local", local_job="other-thread")   # 다른 스레드가 끝냈다
            return "taken"
        central.take = take
        summary = giveback.leave(self.link, self.box)
        self.assertEqual(self.printed, [])
        self.assertEqual(summary["gone"], [1])

    def test_leave_waits_for_the_leaving_heartbeat_before_holding(self):
        """G7 — leaving 을 실은 신호가 닿기 전에 hold 하면, 그 전에 만든 신호가 중앙의 '정리 중' 을 풀어 409."""
        central = FakeCentral([card(1)])
        self.link.client = central
        seen = {"leaving": False}
        real_post = central.post_json

        def post(path, payload, timeout=None):
            if path.endswith("/return/hold") and not seen["leaving"]:
                raise urllib.error.HTTPError(path, 409, "not leaving", {}, None)
            return real_post(path, payload, timeout)
        central.post_json = post

        def beat():
            seen["leaving"] = True
            self.link._leaving_sent.set()
        threading.Timer(0.1, beat).start()
        with mock.patch.object(giveback, "CALL_TIMEOUT", 2.0):
            summary = giveback.leave(self.link, self.box)
        self.assertEqual((summary["printed"], summary["error"]), (1, ""))

    def test_drain_stops_waiting_when_switched_back_on(self):
        """G8 — 끄는 사이 다시 켰으면 넘긴 장의 끝 알리기를 기다리지 않는다 (그동안 이 PC 의 프린터가 중앙에서 멈춤)."""
        with mock.patch.object(self.link, "pending_work", return_value=1):
            started = time.monotonic()
            left = giveback.drain(self.link, limit=1.5, stop_when=lambda: True)
        self.assertEqual(left, 1)
        self.assertLess(time.monotonic() - started, 0.5)

    def test_turning_off_twice_at_once_runs_one_after_the_other(self):
        """G9 — 정리 중에 껐다 켰다 껐다 — 둘이 같은 장을 돌려받아 두 번 뽑지 않게 한 번에 하나."""
        running, most = [0], [0]
        gate = threading.Event()

        def slow_leave(link, box, progress=None, stop_when=None):
            running[0] += 1
            most[0] = max(most[0], running[0])
            gate.wait(0.3)
            running[0] -= 1
            return {}

        self.link.config.set("central_enabled", False)
        with mock.patch.object(giveback, "leave", side_effect=slow_leave), \
                mock.patch.object(self.link, "can_leave", return_value=True), \
                mock.patch.object(self.link, "stop"):
            threads = [threading.Thread(target=giveback.turn_off, args=(self.link, self.box)) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
        self.assertEqual(most[0], 1)

    def test_read_only_check_counts_only_this_pcs_take_back(self):
        """G13 — 끈 뒤 보기 전용 확인: 다른 끝으로 '완료' 된 장(다른 PC 가 직접 뽑음 · 나옴)은 이 PC 가 가져간 것이 아니다."""
        self.link.host = "KIOSK1"
        with mock.patch.object(self.link, "job_status",
                               return_value={"central_status": "completed", "printer": "KIOSK2 (돌려받아 직접 인쇄)"}):
            self.assertEqual(giveback._taken_read_only(self.link, 1, {"job_key": "k1"}), "gone")
        with mock.patch.object(self.link, "job_status",
                               return_value={"central_status": "completed", "printer": "KIOSK1 (돌려받아 직접 인쇄)"}):
            self.assertEqual(giveback._taken_read_only(self.link, 1, {"job_key": "k1"}), "taken")

    def test_a_key_this_pc_already_printed_is_not_taken_back_again(self):
        """O2 — 이 PC 가 이미 뽑은(local) 열쇠 · 돌려받는 중인 열쇠는 다시 돌려받지 않는다."""
        self.box.note("k1", {"state": "local", "local_job": "j"})
        self.assertIsNone(self.box.keep_returned("k1", b"x", {"print_no": 1}))
        self.box.note("k2", {"state": "taken"})
        self.assertIsNone(self.box.keep_returned("k2", b"x", {"print_no": 2}))
        self.box.note("k3", {"state": "sent"})
        self.assertIsNotNone(self.box.keep_returned("k3", b"x", {"print_no": 3}))


class KeptOrderTest(unittest.TestCase):
    def test_finished_pictures_go_first_when_the_kept_folder_is_full(self):
        """E5 — 넘치면 '나옴' 을 들은 장의 그림부터 — 아직 기다리는 장을 먼저 지우면 중앙이 죽었을 때 되찾지 못한다."""
        tmp = tempfile.mkdtemp()
        box = outbox.Outbox(os.path.join(tmp, "box"), lambda m, p: None)
        with mock.patch.object(outbox, "KEPT_MAX_BYTES", 25):
            box.note("old-waiting", {"state": "sent", "print_no": 1})
            box.keep_image("old-waiting", b"x" * 10)
            box.note("newer-out", {"state": "sent", "print_no": 2})
            box.keep_image("newer-out", b"x" * 10)
            box.update("newer-out", final_at=time.time())                          # '나옴' 을 들었다
            box.note("new", {"state": "sent", "print_no": 3})
            box.keep_image("new", b"x" * 10)
        self.assertTrue(box.get("old-waiting")["kept"])
        self.assertFalse(box.get("newer-out")["kept"])


class FakePrinterTest(unittest.TestCase):
    def test_fake_printers_count_as_installed_only_while_on(self):
        """가짜 프린터(부하 시험)를 켜면 그 줄로 이 PC 에서 뽑고 돌려받는다 — 끄면 모른다."""
        from app import fake_printers, printing

        with mock.patch.object(printing, "get_available_printers", return_value=[]):
            self.assertFalse(printing.printer_exists("가짜 프린터 1"))
            fake_printers.enable("1-1", 0)
            try:
                self.assertTrue(printing.printer_exists("가짜 프린터 1"))
                self.assertFalse(printing.printer_exists("없는 프린터"))
            finally:
                fake_printers.disable()
            self.assertFalse(printing.printer_exists("가짜 프린터 1"))


class EmergencyCardChoiceTest(unittest.TestCase):
    """N9 — 비상용 줄이 켜져 있어도 그 줄에 맞지 않는 장(다른 용지)은 넘기기만 하는 PC 처럼 들고 있는다. 장마다 보지 않으면 줄에
    드라이버 설정이 없을 때(용지를 모름) 이 PC 의 기본 프린터(PDF 등)로 나갔다."""

    def setUp(self):
        from app import api, emergency

        self.api, self.emergency = api, emergency
        tmp = tempfile.mkdtemp()
        self.box = outbox.Outbox(os.path.join(tmp, "box"), lambda m, p: None)
        self.card = os.path.join(tmp, "card.png")
        with open(self.card, "wb") as f:
            f.write(b"png")
        row = {"alias": "포토카드, photocard, card", "printer": "옮겨 꽂은 IDP", "devmode": None, "emergency": True,
               "paper": {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4}, "kind": "photocard"}
        with emergency._lock:
            emergency._state["active"] = [row]
        self.addCleanup(self._clear)
        self.link = mock.Mock(enabled=True, connected=False, forward_only=True, central_id="C1", host="FWD")

    def _clear(self):
        with self.emergency._lock:
            self.emergency._state["active"] = []

    def forward(self, kind, w, h, key):
        with mock.patch.object(self.api.central, "get_link", return_value=self.link), \
                mock.patch.object(self.api, "_outbox", self.box), \
                mock.patch.object(self.api, "_central_id", return_value="C1"):
            return self.api._forward_to_central(self.card, "card.png", None, kind, "", "",
                                                {"job_key": key, "width_mm": w, "height_mm": h})

    def test_only_cards_the_emergency_row_fits_print_here(self):
        self.assertIsNone(self.forward("card", "102", "152", "k1"))            # 포토카드 — 이 PC 에서 (None = 이 PC 의 줄로)
        held = self.forward("plan", "210", "297", "k2")                        # A4 — 들고 있다가 중앙이 돌아오면 보낸다
        self.assertTrue(held and held.get("pending"), held)
        self.assertEqual(self.box.get("k2")["state"], "waiting")
