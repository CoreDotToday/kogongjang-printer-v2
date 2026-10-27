# -*- coding: utf-8 -*-
"""중앙으로 보낼 줄 (2.10.5) — 받았는지 모를 때 · 넘기기만 하는 PC 가 중앙에 닿지 않을 때 버리지 않고 다시 보낸다."""
import io
import os
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from app import api, central, ledger, outbox, safefile

# 시험은 '켜진 지 오래된' 프로그램으로 — 지난 실행의 장을 켜자마자 직접 뽑지 않는 규칙은 따로 본다
api._STARTED -= 3600


def png():
    b = io.BytesIO()
    Image.new("RGB", (60, 90), "white").save(b, "PNG")
    return b.getvalue()


class OutboxTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def test_it_survives_a_restart_and_is_sent_once(self):
        box = outbox.Outbox(self.folder, lambda m, p: None)
        box.put("k1", png(), {"filename": "a.png", "tag": {"job_key": "k1"}})
        self.assertEqual(box.put("k1", png(), {})["state"], "waiting")       # 같은 열쇠는 한 장
        sent = []
        again = outbox.Outbox(self.folder, lambda m, p: sent.append((m["key"], os.path.exists(p))) or
                              {"state": "sent", "print_no": 7})
        self.assertEqual([m["key"] for m in again.waiting()], ["k1"])        # 다시 켜져도 남아 있다
        again.run_once()
        again.run_once()
        self.assertEqual(sent, [("k1", True)])
        self.assertEqual(again.get("k1")["print_no"], 7)
        self.assertEqual(outbox.Outbox(self.folder, None).get("k1")["state"], "sent")
        # 보낸 그림은 '나옴' 을 들을 때까지 남긴다 — 중앙 PC 가 죽으면 이 PC 에서 뽑을 수 있게 (맡긴 장, 개편 C-6. 예전엔 바로 지웠다)
        self.assertTrue(again.get("k1")["kept"])
        self.assertEqual([f for f in os.listdir(self.folder) if f.endswith(".bin")], [os.path.basename(again.image_path("k1"))])

    def test_a_full_outbox_refuses(self):
        box = outbox.Outbox(self.folder, lambda m, p: None)
        with mock.patch.object(outbox, "MAX_BYTES", 10):
            with self.assertRaises(OSError):
                box.put("k", png(), {})


class SendHeldTest(unittest.TestCase):
    """_send_held — 보낼 줄의 한 장을 어떻게 할지."""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.image = os.path.join(self.folder, "x.bin")
        with open(self.image, "wb") as f:
            f.write(png())

    def meta(self, age, forward=False):
        return {"key": "k", "filename": "x.png", "created": time.time() - age, "forward": forward,
                "tag": {"job_key": "k", "width_mm": "102", "height_mm": "152"}, "kind": "card"}

    def link(self, connected=True, forward_only=False, error=None):
        link = mock.Mock(enabled=True, connected=connected, forward_only=forward_only, host="KIOSK1")
        if error:
            link.forward_print.side_effect = error
        else:
            link.forward_print.return_value = {"print_no": 12, "kind": "photocard"}
        return link

    def test_sent_when_the_central_answers(self):
        with mock.patch.object(central, "get_link", return_value=self.link()):
            self.assertEqual(api._send_held(self.meta(1), self.image)["state"], "sent")

    def test_a_pc_with_printers_prints_here_after_a_while_and_asks_to_withdraw(self):
        link = self.link(connected=False)
        with mock.patch.object(central, "get_link", return_value=link), \
                mock.patch.object(api, "_route_card", return_value=("P", None, "paper")), \
                mock.patch.object(api.jobs, "submit", return_value="local-1") as submit:
            self.assertIsNone(api._send_held(self.meta(5), self.image))           # 아직 — 중앙을 더 기다린다
            done = api._send_held(self.meta(api.OUTBOX_LOCAL_AFTER + 1), self.image)
        self.assertEqual(done, {"state": "local", "local_job": "local-1"})
        submit.assert_called_once()
        link.note_direct_print.assert_called_once_with("k")                     # 뽑은 뒤에 '빼 달라'

    def test_a_forward_only_pc_keeps_waiting_and_gives_up_after_a_long_time(self):
        link = self.link(connected=False, forward_only=True)
        with mock.patch.object(central, "get_link", return_value=link), \
                mock.patch.object(api.jobs, "submit") as submit:
            self.assertIsNone(api._send_held(self.meta(api.OUTBOX_LOCAL_AFTER + 60, forward=True), self.image))
            gave_up = api._send_held(self.meta(api.OUTBOX_MAX_AGE + 1, forward=True), self.image)
        submit.assert_not_called()                                               # 이 PC 의 기본 프린터로 새지 않는다
        self.assertEqual(gave_up["state"], "failed")

    def test_no_printer_at_the_central_prints_here_at_once(self):
        link = self.link(error=central.CentralUnavailable("no printer", no_printer=True))
        with mock.patch.object(central, "get_link", return_value=link), \
                mock.patch.object(api, "_route_card", return_value=("P", None, "paper")), \
                mock.patch.object(api.jobs, "submit", return_value="local-2"):
            self.assertEqual(api._send_held(self.meta(1), self.image)["state"], "local")

    def test_a_forward_only_pc_holds_a_card_the_central_has_no_printer_for(self):
        """넘기기만 하는 PC — 다시 보냈는데 중앙이 '그 종류 프린터 없음' (운영자가 하나뿐인 프린터를 잠깐 빼 두었다). 이 PC 에서는
        뽑을 수 없다. 예전엔 그 장을 '실패' 로 접고 다시 보내지 않았다 — 사이트는 이미 받았다는 답을 받았으므로, 무선 시험
        (구성 ④, 프린터가 모두 중앙 PC 에)에서 31장이 조용히 사라졌다. 이제 들고 있다가 프린터가 지정되면 보낸다
        (그동안 중앙 대시보드엔 '보낼 줄 N장' 으로 보인다). 다시 점검의 리뷰: 2초마다 그림 전체를 다시 올려 행사장 와이파이를
        채웠다 — NO_PRINTER_RETRY 마다만, 15분 뒤 포기할 때는 '닿지 않았다' 가 아니라 '프린터가 없었다' 로."""
        link = self.link(forward_only=True, error=central.CentralUnavailable("no printer", no_printer=True))
        with mock.patch.object(central, "get_link", return_value=link),                 mock.patch.object(api.jobs, "submit") as submit, self.assertLogs("app.api", "WARNING") as logs:
            first = api._send_held(self.meta(5, forward=True), self.image)
            self.assertNotIn("state", first)                                      # 들고 있다
            self.assertGreaterEqual(first["next_try"], time.time() + api.NO_PRINTER_RETRY - 1)
            again = api._send_held({**self.meta(10, forward=True), **first}, self.image)
            self.assertNotIn("state", again)
            link.forward_print.side_effect = None
            link.forward_print.return_value = {"print_no": 31, "kind": "photocard"}
            self.assertEqual(api._send_held(self.meta(30, forward=True), self.image)["state"], "sent")
            link.forward_print.side_effect = central.CentralUnavailable("no printer", no_printer=True)
            gave_up = api._send_held({**self.meta(api.OUTBOX_MAX_AGE + 1, forward=True), **first}, self.image)
        submit.assert_not_called()                                               # 이 PC 의 기본 프린터로 새지 않는다
        self.assertEqual(gave_up["state"], "failed")                             # 아주 오래면 그만 (사이트에 실패로)
        self.assertIn("프린터", gave_up["error"])
        self.assertEqual(sum("프린터가 없어" in line for line in logs.output), 1)   # 알림은 한 번 (그 장의 기록에 적어 둔다)

    def test_the_outbox_waits_until_the_next_try_time(self):
        box = outbox.Outbox(self.folder, None)
        sent = []
        box.send = lambda m, p: sent.append(m["key"]) or {"next_try": time.time() + 60}
        box.put("k9", png(), {"filename": "a.png", "tag": {"job_key": "k9"}})
        box.run_once()
        box.run_once()
        self.assertEqual(sent, ["k9"])                                           # 다음 시도 시각 전에는 보내지 않는다

    def test_a_refusal_is_final(self):
        link = self.link(error=central.CentralRefused(400, "모르는 종류"))
        with mock.patch.object(central, "get_link", return_value=link):
            self.assertEqual(api._send_held(self.meta(1), self.image)["state"], "failed")


class MaybeReceivedTest(unittest.TestCase):
    def test_a_reset_connection_may_have_reached_the_central_but_a_refused_one_did_not(self):
        import socket
        import urllib.error

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state, link.client = "connected", mock.Mock()
        for reason, maybe in ((ConnectionRefusedError(), False), (socket.gaierror(), False),
                              (ConnectionResetError(), True), (socket.timeout(), True)):
            link.client.post_multipart.side_effect = urllib.error.URLError(reason)
            with self.assertRaises(central.CentralUnavailable) as caught:
                link.forward_print(b"png", "a.png")
            self.assertEqual(caught.exception.maybe_received, maybe, reason)


class ByKeyTest(unittest.TestCase):
    def test_the_site_can_find_a_card_by_its_key(self):
        from fastapi import HTTPException

        folder = tempfile.mkdtemp()
        box = outbox.Outbox(folder, lambda m, p: None)
        box.put("held-1", png(), {"filename": "a.png"})
        with mock.patch.object(api, "_outbox", box), mock.patch.object(api, "_once", api.Once()):
            api._once.run("done-1", lambda: {"job_id": "central-7", "status": "queued"})
            self.assertEqual(api.get_print_job_by_key("done-1")["job_id"], "central-7")
            self.assertEqual(api.get_print_job_by_key("held-1")["job_id"], "pending-held-1")
            with self.assertRaises(HTTPException) as caught:
                api.get_print_job_by_key("never")
            self.assertEqual(caught.exception.status_code, 404)


class MixedVersionsTest(unittest.TestCase):
    """중앙이 받지 않는 답 · 초기화 중일 때."""

    def test_an_ack_the_central_does_not_know_is_not_printed(self):
        """'받았다' 에 404 — 다시 보내도 같은 답이다. 뽑지 않는다 (중앙은 확인이 없으면 분실로 보고 다른 프린터로 보낸다).
        예전엔 확인을 모르는 옛 중앙으로 보고 뽑았다."""
        import urllib.error

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.client = mock.Mock()
        link.client.post_json.side_effect = urllib.error.HTTPError("http://c", 404, "nf", {}, io.BytesIO(b"{}"))
        self.assertFalse(link._ack("cmd00001"))

    def test_a_withdraw_refused_for_good_does_not_block_the_next_ones(self):
        import urllib.error

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.client = mock.Mock()
        answers = iter([urllib.error.HTTPError("http://c", 422, "bad", {}, io.BytesIO(b"{}")), {"result": "withdrawn", "print_no": 2}])

        def post(path, payload, timeout=None):
            a = next(answers)
            if isinstance(a, Exception):
                raise a
            return a
        link.client.post_json.side_effect = post
        link.note_direct_print("bad-key")
        link.note_direct_print("good-key")
        link._send_withdrawals()
        self.assertEqual(list(link.withdraw), [])

    def test_a_central_that_is_resetting_did_not_take_the_card(self):
        import urllib.error

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state, link.client = "connected", mock.Mock()
        link.client.post_multipart.side_effect = urllib.error.HTTPError(
            "http://c", 503, "busy", {"X-Central-Reason": "resetting"}, io.BytesIO('{"detail": "초기화 중"}'.encode()))
        with self.assertRaises(central.CentralUnavailable) as caught:
            link.forward_print(b"png", "a.png")
        self.assertFalse(caught.exception.maybe_received)

    def test_a_card_the_central_may_have_received_is_held_for_resending(self):
        """시간 초과 — 중앙이 받았을 수도 있다. 이 PC 에서 뽑으면 두 장이 될 수 있어 같은 열쇠로 다시 보낸다 (중앙은 열쇠로 한 번만
        받는다). 예전엔 ID 없는 옛 중앙이면 이 PC 에서 뽑았다."""
        link = mock.Mock(enabled=True, connected=True, forward_only=False, central_id="C1")
        link.journal = mock.Mock()
        link.forward_print.side_effect = central.CentralUnavailable("timed out", maybe_received=True)
        folder = tempfile.mkdtemp()
        card = os.path.join(folder, "x.png")
        with open(card, "wb") as f:
            f.write(png())
        box = outbox.Outbox(os.path.join(folder, "outbox"), lambda m, p: None)
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box):
            answer = api._forward_to_central(card, "x.png", None, "card", "", "", {"job_key": "k"})
        self.assertIsNotNone(answer)
        self.assertEqual(box.get("k")["state"], "waiting")


class OutboxAgeTest(unittest.TestCase):
    def test_the_age_does_not_jump_with_the_wall_clock(self):
        now = {"t": 1000.0}
        box = outbox.Outbox(tempfile.mkdtemp(), lambda m, p: None, clock=lambda: now["t"])
        meta = box.put("k", png(), {})
        now["t"] += 3600                                   # 벽시계가 한 시간 앞으로 뛰었다
        self.assertLess(box.age(meta), 5)                  # 서둘러 이 PC 에서 뽑거나 버리지 않는다
        self.assertEqual(box.stats()[0], 1)


class CannotPrintHereTest(unittest.TestCase):
    def test_a_card_this_pc_cannot_print_is_held_not_refused(self):
        """A4 프린터가 없는 PC 가 중앙에 닿지 않을 때 받은 A4 — 예전엔 사이트에 400(빠짐). 들고 있다가 중앙에 보낸다."""
        from fastapi import HTTPException

        folder = tempfile.mkdtemp()
        box = outbox.Outbox(os.path.join(folder, "outbox"), lambda m, p: None)
        link = mock.Mock(enabled=True, connected=False, forward_only=False, central_id="K7Q2")
        upload = mock.Mock(filename="plan.png", file=io.BytesIO(png()))
        with mock.patch.object(central, "get_link", return_value=link), mock.patch.object(api, "_outbox", box),                 mock.patch.object(api, "_route_card", side_effect=HTTPException(400, "그 크기의 줄이 없음")):
            answer = api._take_print(upload, None, "plan", "", "", {"job_key": "plan-1", "width_mm": "210", "height_mm": "297"})
        self.assertEqual(answer["job_id"], "pending-plan-1")
        self.assertEqual(box.get("plan-1")["state"], "waiting")

    def test_it_does_not_retry_printing_here_every_loop(self):
        folder = tempfile.mkdtemp()
        image = os.path.join(folder, "x.bin")
        with open(image, "wb") as f:
            f.write(png())
        link = mock.Mock(enabled=True, connected=False, forward_only=False)
        meta = {"key": "k", "filename": "x.png", "created": time.time() - 60, "tag": {}}
        from fastapi import HTTPException

        with mock.patch.object(central, "get_link", return_value=link),                 mock.patch.object(api, "_route_card", side_effect=HTTPException(400, "없음")):
            self.assertEqual(api._send_held(meta, image), {"no_local": True})
            self.assertIsNone(api._send_held({**meta, "no_local": True}, image))


if __name__ == "__main__":
    unittest.main()


class OutboxFolderFallbackTest(unittest.TestCase):
    def test_an_unwritable_exe_folder_falls_back_instead_of_failing_every_print(self):
        """exe 폴더에 쓸 수 없어도(권한 · OneDrive 잠금) 보낼 줄은 다른 곳에 생긴다 — 예전엔 모든 /print-image 가 500."""
        with tempfile.TemporaryDirectory() as tmp:
            blocked = os.path.join(tmp, "blocked")
            with open(blocked, "w") as f:   # 같은 이름의 파일이 있어 그 아래 폴더를 만들 수 없다
                f.write("x")
            local = os.path.join(tmp, "local")
            cfg = mock.Mock(path=os.path.join(blocked, "config.json"))
            with mock.patch.object(api, "_outbox", None), mock.patch.object(api, "get_config", return_value=cfg), \
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), \
                    mock.patch.object(outbox.Outbox, "start"):
                box = api._get_outbox()
                self.assertEqual(box.folder, os.path.join(local, "CoreDotPrinter", "outbox"))

    def test_orphans_from_a_crash_are_cleared_on_start(self):
        """그림을 쓰고 상태를 쓰기 전에 꺼졌다 — 다시 켜면 짝 없는 그림 · 임시 파일을 지운다 (상태가 있는 장은 그대로)."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = os.path.join(tmp, "outbox")
            box = outbox.Outbox(folder, lambda m, p: None)
            box.put("kept", b"PNG", {"filename": "card.png", "tag": {"job_key": "kept"}})
            for name in ("deadbeefdeadbeefdead.bin", "item.abc.tmp"):
                with open(os.path.join(folder, name), "wb") as f:
                    f.write(b"x")
            again = outbox.Outbox(folder, lambda m, p: None)
            left = sorted(os.listdir(folder))
            self.assertEqual(again.get("kept")["state"], "waiting")
            self.assertTrue(os.path.exists(again._paths("kept")[1]))
            self.assertNotIn("deadbeefdeadbeefdead.bin", left)
            self.assertNotIn("item.abc.tmp", left)

    def test_an_existing_folder_that_refuses_writes_is_passed_over(self):
        """폴더는 있는데 쓰기만 막힘(OneDrive 잠금) — 예전엔 그 폴더를 골라 줄에 넣을 때마다 503."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = os.path.join(tmp, "exe")
            locked = os.path.join(exe_dir, "outbox")
            os.makedirs(locked)
            local = os.path.join(tmp, "local")
            cfg = mock.Mock(path=os.path.join(exe_dir, "config.json"))
            real = safefile.new_temp

            def new_temp(folder, *a, **kw):
                if os.path.abspath(folder) == os.path.abspath(locked):
                    raise PermissionError(13, "잠김")
                return real(folder, *a, **kw)

            with mock.patch.object(api, "_outbox", None), mock.patch.object(api, "get_config", return_value=cfg),                     mock.patch.dict(os.environ, {"LOCALAPPDATA": local}),                     mock.patch.object(safefile, "new_temp", side_effect=new_temp),                     mock.patch.object(outbox.Outbox, "start"):
                box = api._get_outbox()
                self.assertEqual(box.folder, os.path.join(local, "CoreDotPrinter", "outbox"))

    def test_cards_left_beside_an_old_exe_follow_the_settings(self):
        """2.10.10 — 보낼 줄은 설정과 같은 고정 자리. 예전 판이 exe 옆에 남긴 '보낼 차례' 장(그림까지)은 처음 켤 때 옮겨 와 보낸다."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = os.path.join(tmp, "exe")
            local = os.path.join(tmp, "local")
            old = outbox.Outbox(os.path.join(exe_dir, "outbox"), lambda m, p: None)
            old.put("site-key-1", b"PNG", {"filename": "card.png", "tag": {"job_key": "site-key-1"}})
            fixed = os.path.join(local, "CoreDotPrinter", "config.json")
            cfg = mock.Mock(path=os.path.join(exe_dir, "config.json"), file=fixed)
            self.assertEqual(ledger.paths_of(cfg), (fixed, os.path.join(exe_dir, "config.json")))
            with mock.patch.object(api, "_outbox", None), mock.patch.object(api, "get_config", return_value=cfg),                     mock.patch.dict(os.environ, {"LOCALAPPDATA": local}), mock.patch.object(outbox.Outbox, "start"):
                box = api._get_outbox()
                self.assertEqual(box.folder, os.path.join(local, "CoreDotPrinter", "outbox"))
                got = box.get("site-key-1")
                self.assertEqual((got or {}).get("state"), "waiting")
                self.assertTrue(os.path.exists(box._paths("site-key-1")[1]), "그림도 같이 옮겨야 한다")

    def test_a_test_config_without_a_file_keeps_its_own_folder(self):
        """경로만 있는 설정(시험 도구 · 가짜 설정) — 예전처럼 그 옆. 경로가 없으면 디스크에 쓰지 않는다."""
        self.assertEqual(ledger.paths_of(mock.Mock(path="C:/n/config.json", file="C:/n/config.json")), ("C:/n/config.json", None))
        self.assertEqual(ledger.paths_of(mock.Mock(spec=["path"], path="C:/n/config.json")), ("C:/n/config.json", None))
        self.assertEqual(ledger.paths_of(object()), (None, None))

    def test_cards_left_in_another_candidate_folder_are_picked_up(self):
        """지난 실행이 LOCALAPPDATA 에 남긴 '보낼 차례' 장 — 이번 실행이 exe 옆을 골라도 다시 보낸다 (예전엔 조용히 빠짐)."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = os.path.join(tmp, "exe")
            os.makedirs(exe_dir)
            local = os.path.join(tmp, "local")
            old = outbox.Outbox(os.path.join(local, "CoreDotPrinter", "outbox"), lambda m, p: None)
            old.put("site-key-1", b"PNG", {"filename": "card.png", "tag": {"job_key": "site-key-1"}})
            cfg = mock.Mock(path=os.path.join(exe_dir, "config.json"))
            with mock.patch.object(api, "_outbox", None), mock.patch.object(api, "get_config", return_value=cfg),                     mock.patch.dict(os.environ, {"LOCALAPPDATA": local}),                     mock.patch.object(outbox.Outbox, "start"):
                box = api._get_outbox()
                self.assertEqual(box.folder, os.path.join(exe_dir, "outbox"))
                got = box.get("site-key-1")
                self.assertEqual((got or {}).get("state"), "waiting")
                self.assertTrue(os.path.exists(box._paths("site-key-1")[1]), "그림도 같이 옮겨야 한다")
