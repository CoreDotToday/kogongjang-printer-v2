# -*- coding: utf-8 -*-
"""중앙 장애 때 맡긴 장 되찾기 (개편 C-6).

- 중앙에 보낸 장의 그림은 '나옴' 을 들을 때까지 남긴다 (나온 뒤 10분 더, 상한 넘으면 오래된 것부터 지움)
- 중앙이 3분 넘게 안 닿으면 내놓는다 — 안 넘긴 장은 골라 두고, 넘긴 장은 '나왔을 수 있음', 나온 장은 없다
- 운영자가 고른 장만 뽑는다 · 뽑은 장은 중앙이 돌아오면 '빼 달라' · 사이트의 central-N 은 이 PC 의 작업
"""
import os
import tempfile
import time
import unittest
from unittest import mock

from app import api, entrusted, giveback, ledger, outbox
from app.central import CentralLink


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


ROWS = [{"alias": "포토카드, card", "printer": "IDP", "devmode": "blob",
         "paper": {"name": "", "width_mm": 101.6, "height_mm": 152.4}}]


class EntrustedTest(unittest.TestCase):
    def setUp(self):
        ledger.forget_folders()
        self.tmp = tempfile.mkdtemp()
        self.box = outbox.Outbox(os.path.join(self.tmp, "box"), lambda m, p: None)
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), mock.Mock())
        self.link.central_id = "C1"
        self.printed = []
        for p in (mock.patch.object(entrusted.aliases, "load_rows", return_value=ROWS),
                  mock.patch.object(giveback.printing, "printer_exists", return_value=True),
                  mock.patch.object(giveback, "_submit", side_effect=self._submit)):
            p.start()
            self.addCleanup(p.stop)

    def _submit(self, record, image_path, on_start=None):
        if on_start is not None:
            on_start("started")   # 진짜 큐처럼 넘기기 직전에
        with open(image_path, "rb") as f:
            self.printed.append((record["print_no"], f.read()))
        return f"local-{record['print_no']}"

    def sent(self, key, no, data=b"img", **extra):
        self.box.note(key, {"state": "sent", "print_no": no, "central_id": "C1", "kind": "photocard", "site_kind": "card",
                            "size_mm": "102x152", **extra})
        self.assertTrue(self.box.keep_image(key, data))

    def test_the_picture_of_a_sent_card_is_kept_until_it_came_out(self):
        self.sent("k1", 1)
        self.assertFalse(self.box.keep_image("k1", b"again"))                  # 한 번만
        self.assertTrue(os.path.exists(self.box.image_path("k1")))
        self.link.state = "connected"
        self.link.job_status = mock.Mock(return_value={"status": "queued", "central_status": "processing"})
        entrusted.follow_once(self.box, self.link, now=1000.0)
        self.assertEqual(self.box.get("k1")["last_status"], "processing")
        self.link.job_status.return_value = {"status": "done", "central_status": "completed"}
        entrusted.follow_once(self.box, self.link, now=1010.0)
        self.assertEqual(self.box.get("k1")["final_at"], 1010.0)
        entrusted.follow_once(self.box, self.link, now=1010.0 + entrusted.KEEP_AFTER_DONE - 1)
        self.assertTrue(os.path.exists(self.box.image_path("k1")))             # 걸림 대비로 조금 더
        entrusted.follow_once(self.box, self.link, now=1011.0 + entrusted.KEEP_AFTER_DONE)
        self.assertFalse(os.path.exists(self.box.image_path("k1")))
        self.assertFalse(self.box.get("k1")["kept"])

    def test_kept_pictures_have_a_size_limit_oldest_first(self):
        with mock.patch.object(outbox, "KEPT_MAX_BYTES", 10):
            self.sent("k1", 1, data=b"123456")
            self.sent("k2", 2, data=b"abcdef")
        self.assertEqual([m["key"] for m in self.box.kept()], ["k2"])
        self.assertFalse(os.path.exists(self.box.image_path("k1")))

    def test_a_card_sent_from_the_outbox_keeps_its_picture(self):
        box = outbox.Outbox(os.path.join(self.tmp, "box2"), lambda m, p: {"state": "sent", "print_no": 4})
        box.put("k4", b"pic", {"filename": "x.png"})
        box.run_once()
        meta = box.get("k4")
        self.assertEqual((meta["state"], meta["kept"]), ("sent", True))
        self.assertTrue(os.path.exists(box.image_path("k4")))

    def test_after_three_minutes_without_the_central_the_cards_are_offered(self):
        self.sent("k1", 1)
        self.sent("k2", 2, last_status="printing")
        self.sent("k3", 3, final_at=5.0, last_status="completed")             # 나온 장 — 없다
        self.sent("k5", 5, kind="a4", site_kind="plan", size_mm="210x297")    # 이 PC 에 맞는 줄 없음
        self.box.update("k2", last_status="printing")
        self.box.update("k3", final_at=5.0, last_status="completed")
        self.link.config.set("central_enabled", True)
        self.link.state = "disconnected"
        self.link._last_ok = time.monotonic() - 60
        self.assertEqual(entrusted.offer(self.box, self.link), [])             # 아직 1분
        self.link._last_ok = time.monotonic() - entrusted.OUTAGE - 1
        cards = {c["print_no"]: c for c in entrusted.offer(self.box, self.link)}
        self.assertEqual(sorted(cards), [1, 2, 5])
        self.assertEqual((cards[1]["handed"], cards[1]["fits"]), (False, True))
        self.assertEqual((cards[2]["handed"], cards[2]["status"]), (True, "printing"))
        self.assertFalse(cards[5]["fits"])
        self.link.state = "connected"
        self.assertEqual(entrusted.offer(self.box, self.link), [])             # 닿으면 내놓지 않는다

    def test_printing_here_marks_it_direct_and_asks_the_central_to_withdraw_it_later(self):
        self.sent("k1", 1, data=b"pic-1")
        self.link.config.set("central_enabled", True)
        self.link.state = "connected"
        self.assertEqual(entrusted.print_here(self.box, self.link, ["k1"]), 0)    # 그 사이 중앙에 다시 닿았다 — 뽑지 않는다
        self.link.state = "disconnected"
        self.link._last_ok = time.monotonic() - entrusted.OUTAGE - 1
        self.assertEqual(entrusted.print_here(self.box, self.link, ["k1", "nope"]), 1)
        self.assertEqual(self.printed, [(1, b"pic-1")])
        meta = self.box.get("k1")
        self.assertEqual((meta["state"], meta["direct"], meta["local_job"]), ("local", True, "local-1"))
        self.assertTrue(os.path.exists(self.box.image_path("k1")))            # 큐가 다 뽑을 때까지 남긴다 (닫으면 되돌림)
        giveback.tidy(self.box, lambda job_id: {"status": "done"})
        self.assertFalse(os.path.exists(self.box.image_path("k1")))
        self.assertIn("k1", self.link.withdraw)                                 # 중앙이 돌아오면 '빼 달라'
        self.assertEqual(entrusted.print_here(self.box, self.link, ["k1"]), 0)  # 두 번 뽑지 않는다
        with mock.patch.object(api, "_outbox", self.box), mock.patch.object(api.central, "get_link", return_value=self.link), \
                mock.patch.object(api.jobs, "get_job", return_value={"id": "local-1", "status": "done"}):
            self.assertEqual(api.get_print_job("central-1")["status"], "done")

    def test_processing_counts_as_handed_and_only_a_down_central_offers_its_own_cards(self):
        self.sent("k1", 1, last_status="processing")
        self.sent("k2", 2, central_id="OTHER")                                 # 다른 중앙에 맡긴 장
        self.sent("k3", 3)
        self.box.update("k1", last_status="processing")
        self.link.handled_print_nos.add(("C1", 3))                              # 이 PC 가 그 지시를 받았다
        self.link.config.set("central_enabled", True)
        self.link._last_ok = time.monotonic() - entrusted.OUTAGE - 1
        self.link.state = "key"                                                 # 키 확인 — 중앙은 살아 있을 수 있다
        self.assertEqual(entrusted.offer(self.box, self.link), [])
        self.link.state = "disconnected"
        cards = {c["print_no"]: c for c in entrusted.offer(self.box, self.link)}
        self.assertEqual(sorted(cards), [1, 3])
        self.assertTrue(cards[1]["handed"] and cards[3]["handed"])             # 처리 중 · 이 PC 가 받은 장 — '나왔을 수 있음'

    def test_a_returning_cards_picture_is_left_alone(self):
        self.sent("k1", 1)
        self.box.update("k1", state="taking")                                 # 돌려받는 중 (개편 C-5) — 같은 그림 파일
        entrusted.follow_once(self.box, None, now=0.0)
        self.assertTrue(os.path.exists(self.box.image_path("k1")))


if __name__ == "__main__":
    unittest.main()
