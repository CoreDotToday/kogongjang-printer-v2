# -*- coding: utf-8 -*-
"""중앙으로 보낼 줄 (2.10.5) — 받았는지 모를 때 · 넘기기만 하는 PC 가 중앙에 닿지 않을 때 버리지 않고 다시 보낸다."""
import io
import os
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from app import api, central, outbox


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
        self.assertFalse(any(f.endswith(".bin") for f in os.listdir(self.folder)))   # 보낸 그림은 지운다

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


if __name__ == "__main__":
    unittest.main()
