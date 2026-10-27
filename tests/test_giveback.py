# -*- coding: utf-8 -*-
"""정리하고 끄기 · 돌려받기 (개편 C-5).

- 이 PC 의 줄로 뽑을 수 있는 장만 돌려받는다 (용지 · 이름 — 기본 프린터로 보내지 않고, 이름이 맞아도 용지가 다르면 중앙에)
- 그림을 디스크에 적은 **뒤** '가져감'(take), 가져감이 된 **뒤** 뽑는다 — take 답을 못 받으면 뽑지 않고 다시 묻는다
- 켤 때: 가져감 전(back)은 중앙에 맡기고(sent), 가져감 뒤(taken)는 반드시 뽑는다
- 끈 뒤에도 중앙에 남긴 장의 상태는 보기 전용으로 묻는다 (16-10 #1), 사이트가 central-N 으로 물으면 돌려받은 장은 이 PC 의 것
"""
import os
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

from app import api, giveback, ledger, outbox
from app.central import CentralLink


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


def row(alias, printer, paper=None):
    if paper:
        return {"alias": alias, "printer": printer, "devmode": "blob",
                "paper": {"name": "", "width_mm": paper[0], "height_mm": paper[1]}}
    return {"alias": alias, "printer": printer, "devmode": None, "paper": None}


ROWS = [row("포토카드, card", "IDP", (101.6, 152.4))]
PHOTO = {"print_no": 1, "status": "queued", "kind": "photocard", "kind_label": "포토카드",
         "names": ["photocard", "포토카드", "card"], "paper_mm": [101.6, 152.4], "size_mm": "", "paper": "", "job_key": "k1"}


def card(no, **kw):
    return {**PHOTO, "print_no": no, "job_key": f"k{no}", **kw}


class FakeCentral:
    """중앙의 돌려받기 길 — 부른 차례를 적는다."""

    def __init__(self, cards, take=lambda no: "taken"):
        self.cards = cards
        self.take = take
        self.calls = []
        self.token = "t"

    def post_json(self, path, payload, timeout=None):
        self.calls.append((path.rsplit("/", 1)[-1] if "return" not in path else path.split("/agents/")[1].split("/", 1)[1],
                           payload))
        if path.endswith("/leave"):
            return {"cards": self.cards, "hold_seconds": 120}
        if path.endswith("/return/hold"):
            return {"held": list(payload["print_nos"]), "refused": []}
        if path.endswith("/return/take"):
            answer = self.take(payload["print_no"])
            if isinstance(answer, Exception):
                raise answer
            return {"result": answer, "print_no": payload["print_no"]}
        return {}

    def download(self, path, timeout=None):
        self.calls.append(("image", path))
        return b"\x89PNG-card"


class _Base(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.box = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())
        self.link.state = "connected"
        self.link.central_caps = {"leave"}
        self.link.central_id = "C1"
        self.printed = []
        patches = [mock.patch.object(giveback.aliases, "load_rows", return_value=ROWS),
                   mock.patch.object(giveback.printing, "printer_exists", return_value=True),
                   mock.patch.object(giveback, "_submit", side_effect=self._submit),
                   mock.patch.object(giveback.time, "sleep"),
                   mock.patch.object(giveback, "CALL_TIMEOUT", 0.01)]   # 'leaving 신호가 닿기' 를 기다리지 않게 (가짜 중앙)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _submit(self, record, image_path, on_start=None):
        if on_start is not None:
            on_start("started")   # 진짜 큐처럼 넘기기 직전에
        with open(image_path, "rb") as f:
            self.printed.append((record["print_no"], f.read()))
        self.link.client.calls.append(("printed", record["print_no"]))
        return f"local-{record['print_no']}"


class GiveBackTest(_Base):
    def test_only_cards_this_pc_can_print_on_the_right_paper_are_taken(self):
        self.assertEqual(giveback.route_name(ROWS, PHOTO), "photocard")
        a4 = {**PHOTO, "names": ["a4", "A4", "plan"], "paper_mm": [210.0, 297.0]}
        self.assertIsNone(giveback.route_name(ROWS, a4))                       # 맞는 줄이 없다 — 첫 줄로 보내지 않는다
        wrong = {**PHOTO, "size_mm": "210x297"}                               # 이름은 포토카드인데 보낸 용지가 A4
        self.assertIsNone(giveback.route_name(ROWS, wrong))
        self.assertEqual(giveback.route_name(ROWS, {**PHOTO, "names": [], "size_mm": "152x102"}), "")   # 크기만으로 (방향 무관)
        bare = [row("포토카드, card", "IDP")]                                  # 줄에 용지를 안 정해 둠 — 이름으로
        self.assertEqual(giveback.route_name(bare, {**PHOTO, "paper_mm": None}), "포토카드")

    def test_leave_writes_to_disk_takes_then_prints_and_keeps_what_does_not_fit(self):
        a4 = card(2, names=["a4", "A4"], paper_mm=[210.0, 297.0])
        self.link.client = FakeCentral([card(1), a4])
        summary = giveback.leave(self.link, self.box)
        self.assertTrue(self.link.leaving)
        self.assertEqual((summary["printed"], summary["kept"]), (1, [2]))
        order = [c[0] for c in self.link.client.calls]
        self.assertEqual(order, ["leave", "return/hold", "image", "return/take", "printed", "leave", "return/done"])
        self.assertEqual(self.link.client.calls[1][1], {"print_nos": [1]})
        self.assertEqual(self.link.client.calls[-1][1], {"printed": 1, "kept": [2], "failed": [], "unprinted": []})
        record = self.box.get("k1")
        self.assertEqual((record["state"], record["local_job"], record["print_no"]), ("local", "local-1", 1))
        self.assertTrue(os.path.exists(self.box.image_path("k1")))            # 이 PC 의 큐가 다 뽑을 때까지는 남긴다
        giveback.tidy(self.box, lambda job_id: {"status": "done"})
        self.assertFalse(os.path.exists(self.box.image_path("k1")))           # 다 뽑았으면 지운다
        self.assertEqual(self.printed, [(1, b"\x89PNG-card")])

    def test_a_card_the_central_already_handed_over_is_not_printed(self):
        self.link.client = FakeCentral([card(1)], take=lambda no: "gone")
        summary = giveback.leave(self.link, self.box)
        self.assertEqual((summary["printed"], summary["gone"]), (0, [1]))
        self.assertEqual(self.box.get("k1")["state"], "sent")
        self.assertEqual(self.printed, [])

    def test_a_lost_take_answer_never_prints_until_the_central_confirms(self):
        self.link.client = FakeCentral([card(1)], take=lambda no: urllib.error.URLError("끊김"))
        with mock.patch.object(giveback, "resolve_later"):
            summary = giveback.leave(self.link, self.box)
        self.assertEqual(summary["unknown"], [1])
        self.assertEqual(self.box.get("k1")["state"], "taking")
        self.assertEqual(self.printed, [])                                     # 가져갔는지 모른다 — 뽑지 않는다
        self.link.client.take = lambda no: "taken"                             # 다시 붙어 물음 — 같은 답(taken)
        with mock.patch.object(giveback.time, "time", return_value=0), \
                mock.patch.object(giveback, "RESOLVE_EVERY", 0), \
                mock.patch.object(giveback.time, "sleep", side_effect=lambda s: None):
            giveback._resolve_loop(self.box, lambda: self.link)
        self.assertEqual(self.box.get("k1")["state"], "local")
        self.assertEqual([p[0] for p in self.printed], [1])

    def test_on_start_a_card_not_yet_taken_goes_back_to_the_central_and_a_taken_one_is_printed(self):
        self.box.keep_returned("kb", b"x", {"print_no": 7, "central_id": "C1", "filename": "card_0007.png"})
        self.box.keep_returned("kt", b"y", {"print_no": 8, "central_id": "C1", "filename": "card_0008.png"})
        self.box.update("kt", state="taken")
        self.link.client = FakeCentral([])
        again = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)   # 다시 켬
        with mock.patch.object(giveback, "resolve_later"):
            giveback.resume(again, lambda: None)
        self.assertEqual(again.get("kb")["state"], "sent")
        self.assertTrue(again.get("kb")["kept"])                                # 그림은 맡긴 장으로 남는다 (중앙이 죽으면 되찾게)
        self.assertEqual(again.get("kt")["state"], "local")
        self.assertEqual(self.printed, [(8, b"y")])

    def test_a_card_this_pc_already_printed_itself_is_only_withdrawn(self):
        self.box.note("k1", {"state": "local", "local_job": "j0"})            # 중앙에 닿지 않아 이 PC 가 이미 뽑은 장
        self.link.client = FakeCentral([card(1)])
        summary = giveback.leave(self.link, self.box)
        self.assertEqual((summary["here"], summary["printed"]), (1, 0))
        self.assertEqual(self.printed, [])
        self.assertIn("return/take", [c[0] for c in self.link.client.calls])

    def test_an_old_central_or_a_forward_pc_does_not_leave(self):
        self.link.client = FakeCentral([card(1)])
        self.link.central_caps = None                                          # 기능을 알려 오지 않은 중앙 — 예전처럼 바로 끈다
        self.assertIsNone(giveback.leave(self.link, self.box))
        self.link.central_caps = {"leave"}
        self.link.config.set("central_role", "forward")
        with mock.patch.object(type(self.link), "forward_only", new_callable=mock.PropertyMock, return_value=True):
            self.assertIsNone(giveback.leave(self.link, self.box))
        self.assertEqual(self.link.client.calls, [])

    def test_the_heartbeat_says_leaving(self):
        import inspect

        from app import central

        self.assertIn('"leaving": bool(self.leaving)', inspect.getsource(central.CentralLink))


class EndReviewTest(_Base):
    """C 끝 검토에서 찾은 것."""

    def test_take_carries_the_key_and_the_reset_epoch(self):
        sent = []
        fake = FakeCentral([card(1)])
        real = fake.post_json

        def spy(path, payload, timeout=None):
            if path.endswith("/leave"):
                return {"cards": [card(1)], "hold_seconds": 120, "epoch": 7}
            if path.endswith("/return/take"):
                sent.append(payload)
            return real(path, payload, timeout)
        fake.post_json = spy
        self.link.client = fake
        giveback.leave(self.link, self.box)
        self.assertEqual(sent, [{"print_no": 1, "job_key": "k1", "epoch": 7}])

    def test_a_card_finished_by_the_resolver_meanwhile_is_not_printed_again(self):
        self.link.client = FakeCentral([])
        self.box.keep_returned("k1", b"x", {"print_no": 1, "central_id": "C1"})
        self.box.update("k1", state="taking")
        self.assertIsNotNone(self.box.update("k1", expect=("taking",), state="taken"))   # 되찾기가 먼저
        self.assertTrue(giveback.print_taken(self.box, "k1"))
        self.assertFalse(giveback.print_taken(self.box, "k1"))                  # 두 번째는 넘어가지 않는다
        self.assertIsNone(self.box.update("k1", expect=("taking",), state="taken"))
        self.assertEqual(len(self.printed), 1)

    def test_two_turn_offs_do_not_give_back_twice(self):
        self.link.client = FakeCentral([])
        calls = []
        self.link.config.set("central_enabled", False)
        with mock.patch.object(giveback, "leave", side_effect=lambda *a, **k: calls.append(1) or time.sleep(0.2) or {}),                 mock.patch.object(self.link, "stop", side_effect=lambda timeout=1.0: setattr(self.link, "state", "off")):
            threads = [threading.Thread(target=giveback.turn_off, args=(self.link, self.box)) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1)                                         # 둘째는 첫째가 끝난 뒤 — 이미 끊겨 할 일이 없다

    def test_after_turning_off_a_lost_take_is_checked_read_only(self):
        self.box.keep_returned("k1", b"x", {"print_no": 1, "central_id": "C1", "job_key": "k1"})
        self.box.update("k1", state="taking", taking_at=time.time())
        self.link.state = "off"
        self.link.client = mock.Mock(token="t")
        self.link.job_status = mock.Mock(return_value={"status": "done", "central_status": "completed",
                                                       "printer": f"{self.link.host} (돌려받아 직접 인쇄)"})
        with mock.patch.object(giveback, "RESOLVE_EVERY", 0):
            giveback._resolve_loop(self.box, lambda: self.link)
        self.assertEqual(self.box.get("k1")["state"], "local")                  # take 는 닿았다 — 이 PC 가 뽑는다
        self.assertEqual([p[0] for p in self.printed], [1])

    def test_a_waiting_outbox_card_the_central_already_has_is_claimed_not_printed_twice(self):
        self.box.put("k1", b"pic", {"filename": "a.png"})                       # 보낼 줄에서 기다림 (받았을 수도)
        self.link.client = FakeCentral([card(1)])
        giveback.leave(self.link, self.box)
        record = self.box.get("k1")
        self.assertEqual((record["state"], record["print_no"]), ("local", 1))  # 중앙에서 돌려받아 한 번 — 보낼 줄은 다시 안 뽑는다
        self.assertEqual(len(self.printed), 1)
        self.assertEqual(self.box.waiting(), [])


class CloseWindowTest(_Base):
    """창을 닫을 때(X) — 바로 닫는다 (사용자 결정 2026-10-24, 예전 2026-10-22 의 '정리하고 끄기' 대신). 이 PC 의 큐에 남은 돌려받은 장 ·
    되찾은 장은 큐에서 빼 두었다가 다음에 켤 때 뽑는다."""

    def _window(self, pending=0):
        from types import SimpleNamespace

        from app import api, gui

        window = SimpleNamespace(central_host=None, is_running=False, central_link=self.link, LOCAL_WAIT_SECONDS=30.0,
                                 _finish_closing=mock.Mock(), _wait_local_then_close=mock.Mock(), _append_log=mock.Mock(),
                                 _remember_kiosk_inputs=mock.Mock())
        with mock.patch.object(api, "_get_outbox", return_value=self.box), \
                mock.patch.object(giveback, "pending_local", return_value=pending), \
                mock.patch.object(giveback, "leave") as leave, mock.patch.object(giveback, "turn_off") as turn_off:
            gui.PrinterAPILauncher.on_closing(window)
        return window, leave, turn_off

    def test_closing_with_the_link_on_closes_at_once(self):
        self.link.config.set("central_enabled", True)
        self.link.client = FakeCentral([card(1)])                               # 이 PC 가 아직 받지 않은 장이 중앙에 있어도
        window, leave, turn_off = self._window()
        window._finish_closing.assert_called_once_with()                        # 기다리지 않고 닫는다 — 예전엔 돌려받아 다 뽑을 때까지 (최대 6분)
        window._remember_kiosk_inputs.assert_called_once_with()                 # 적어 두고 [저장] 안 누른 키오스크 주소 · 옵션도 남긴다
        leave.assert_not_called()
        turn_off.assert_not_called()
        self.assertTrue(self.link.config.get("central_enabled"))               # 켜짐 그대로 — 다음에 켜면 이어서
        self.assertEqual(self.link.client.calls, [])                            # 중앙에 '돌려받기' 를 묻지 않는다

    def test_cards_this_pc_is_printing_get_a_short_wait(self):
        window, leave, _ = self._window(pending=1)
        window._finish_closing.assert_not_called()
        window._wait_local_then_close.assert_called_once()                      # 상한 LOCAL_WAIT_SECONDS (30초) — 넘으면 다음에 켤 때
        self.assertEqual(window._closing_flow, "leaving")
        leave.assert_not_called()

    def test_a_returned_card_still_queued_here_is_kept_for_the_next_start(self):
        jobs = {"j1": {"status": "queued"}, "j2": {"status": "printing"}, "j3": {"status": "done"}}
        for i in (1, 2, 3):
            self.box.keep_returned(f"k{i}", b"x", {"print_no": i, "central_id": "C1"})
            self.box.update(f"k{i}", state="local", local_job=f"j{i}", local_run=giveback.RUN_ID)   # 이번 실행에 넣은 장
        self.assertEqual(giveback.pending_local(self.box, jobs.get), 2)
        cancelled = []
        giveback.before_exit(self.box, jobs.get, lambda job_id: cancelled.append(job_id) or True)
        self.assertEqual(cancelled, ["j1"])
        self.assertEqual(self.box.get("k1")["state"], "taken")                 # 다음에 켤 때 resume 이 뽑는다
        self.assertTrue(self.box.has_image("k1"))
        self.assertEqual(self.box.get("k2")["state"], "local")                 # 뽑기 시작했다 — 나왔을 수 있다
        giveback.tidy(self.box, jobs.get)
        self.assertFalse(self.box.has_image("k3"))                             # 다 뽑은 장의 그림은 지운다
        self.assertTrue(self.box.has_image("k2"))

    def test_an_entrusted_card_not_yet_out_goes_back_or_shows_as_failed(self):
        jobs = {"j1": {"status": "queued"}, "j2": {"status": "queued"}}
        for i in (1, 2):
            self.box.note(f"k{i}", {"state": "sent", "print_no": i, "central_id": "C1"})
            self.box.keep_image(f"k{i}", b"x")
            self.box.update(f"k{i}", state="local", local_job=f"j{i}", direct=True, local_run=giveback.RUN_ID)
        self.link.note_direct_print("k1")                                       # '빼 달라' 가 아직 안 갔다
        giveback.before_exit(self.box, jobs.get, lambda job_id: True, self.link)
        self.assertEqual(self.box.get("k1")["state"], "sent")                  # 다시 맡긴 장 — 중앙이 뽑는다
        self.assertNotIn("k1", self.link.withdraw)
        self.assertEqual(self.box.get("k2")["state"], "failed")                # 이미 빠졌다 — 실패로 드러낸다


class StatusAfterOffTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())
        self.link.client = mock.Mock(token="t")
        self.link.client.get_json.return_value = {"status": "queued", "print_no": 3, "fields": {}}

    def test_after_turning_off_the_status_is_still_asked_read_only(self):
        self.link.state = "off"
        job = self.link.job_status(3)
        self.assertEqual(job["status"], "queued")
        self.link.client.get_json.side_effect = OSError("닿지 않음")
        self.assertIsNone(self.link.job_status(3))
        self.link.client.get_json.reset_mock()
        self.assertIsNone(self.link.job_status(3))                             # 실패 뒤엔 잠시 묻지 않는다
        self.link.client.get_json.assert_not_called()

    def test_while_on_but_disconnected_it_does_not_hang_the_site(self):
        self.link.config.set("central_enabled", True)
        self.link.state = "disconnected"
        self.assertIsNone(self.link.job_status(3))
        self.link.client.get_json.assert_not_called()

    def test_the_site_asking_central_n_for_a_returned_card_gets_this_pcs_job(self):
        box = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        box.keep_returned("k5", b"x", {"print_no": 5, "central_id": "C1"})
        box.update("k5", state="local", local_job="j5")
        self.link.central_id = "C1"
        with mock.patch.object(api, "_outbox", box), mock.patch.object(api.central, "get_link", return_value=self.link), \
                mock.patch.object(api.jobs, "get_job", return_value={"id": "j5", "status": "printing"}):
            job = api.get_print_job("central-5")
        self.assertEqual((job["status"], job["id"]), ("printing", "central-5"))
        self.link.client.get_json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
