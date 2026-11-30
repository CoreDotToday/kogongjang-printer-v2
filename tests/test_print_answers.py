# -*- coding: utf-8 -*-
"""1.0.2 — 받지 않은 장(400)도 실패로 세기 · last_reject · 열쇠로 묻기(by-key)의 지금 상태 · 다시 켠 뒤 같은 열쇠 · /status 의 update 칸."""
import io
import os
import tempfile
import threading
import unittest
from unittest import mock

from fastapi import HTTPException
from PIL import Image
from starlette.datastructures import UploadFile

from app import VERSION, api, events, printcount, printed, printing, routing
from app.jobs import PrintJobQueue
from app.once import Once

ROWS = [{"alias": "포토카드", "printer": "PHOTO-A", "devmode": "UEhPVE8=",
         "paper": {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4}}]


def png(size=(600, 900)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


class FakeConfig:
    path = None

    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class PrintAnswersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.folder = os.path.join(self.tmp, "printed")
        self.config = FakeConfig({"printer_rows": ROWS, "printer": "PHOTO-A", "device_id": "abc123abc123"})
        self.counter = printcount.PrintCount(self.tmp)
        self.patches = [
            mock.patch.object(api, "_once", Once()),
            mock.patch.object(api, "_turns", routing.RoundRobin()),
            mock.patch.object(api, "_printed", printed.Printed(self.folder)),
            mock.patch.object(api, "_counter", self.counter),
            mock.patch.object(api, "_last_reject", None),
            mock.patch.object(api, "get_config", return_value=self.config),
            mock.patch.object(api, "_selected_printer", None),
            mock.patch.object(printing, "printer_exists", side_effect=lambda n: n == "PHOTO-A"),
            mock.patch.object(printing, "get_default_printer", return_value="PHOTO-A"),
            mock.patch.object(events, "feed", events.Feed()),
        ]
        for p in self.patches:
            p.start()
        self.new_queue()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.queue_patch.stop()

    def new_queue(self):
        """이 PC 의 큐 — 다시 켜면 새것 (메모리)."""
        if getattr(self, "queue_patch", None):
            self.queue_patch.stop()
        self.queue = PrintJobQueue(print_func=lambda *a, **k: None)
        self.queue.start()
        self.queue_patch = mock.patch.object(api, "jobs", self.queue)
        self.queue_patch.start()

    def restart(self):
        """프로그램을 다시 켠 것처럼 — Once · 큐는 잊고, 인쇄 기록(디스크)은 남는다."""
        api._once = Once()
        api._printed = printed.Printed(self.folder)
        self.new_queue()

    def send(self, data=None, **form):
        upload = UploadFile(file=io.BytesIO(data or png()), filename="card.png")
        args = {k: form.get(k) for k in ("printer", "kind", "name", "ref", "width_mm", "height_mm", "paper",
                                         "job_key", "code", "kiosk", "replaces")}
        return api.print_image(file=upload, **args)

    # -- 받지 않은 장 --------------------------------------------------------------
    def test_a_paper_size_reject_is_counted_as_failed_and_shown_in_status(self):
        with self.assertRaises(HTTPException) as caught:
            self.send(data=png((800, 800)), width_mm="54", height_mm="86")   # 맞는 용지 줄이 없다 (비율도 안 맞음)
        self.assertEqual(caught.exception.status_code, 400, caught.exception.detail)
        self.assertEqual(self.counter.days(1)[0]["failed"], 1)
        self.assertEqual(api._last_reject["reason"], caught.exception.detail)
        self.assertRegex(api._last_reject["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        with mock.patch.object(api.watch, "report", return_value=[]), \
                mock.patch.object(api.network.network, "read", return_value={"type": "lan"}):
            got = api.status()
        self.assertEqual(got["last_reject"], api._last_reject)
        self.assertEqual(got["prints"][-1]["failed"], 1)

    def test_status_last_reject_is_null_until_a_reject(self):
        with mock.patch.object(api.watch, "report", return_value=[]), \
                mock.patch.object(api.network.network, "read", return_value={"type": "lan"}):
            self.assertIsNone(api.status()["last_reject"])

    # -- 열쇠로 묻기 · 같은 열쇠 ------------------------------------------------------
    def test_by_key_gives_the_progress_not_the_first_answer(self):
        first = self.send(job_key="k1")
        self.assertEqual(first["status"], "queued")
        self.queue._queue.join()
        got = api.get_print_job_by_key("k1")
        self.assertEqual(got, {"job_id": first["job_id"], "status": "done"})
        again = self.send(job_key="k1")                       # 같은 실행 안에서 다시
        self.assertTrue(again["duplicate"])
        self.assertEqual((again["job_id"], again["status"], again["progress"]), (first["job_id"], "queued", "done"))

    def test_by_key_reports_an_error(self):
        self.queue._print_func = mock.Mock(side_effect=RuntimeError("드라이버 오류"))
        first = self.send(job_key="k2")
        self.queue._queue.join()
        got = api.get_print_job_by_key("k2")
        self.assertEqual(got["status"], "error")
        self.assertIn("드라이버 오류", got["error"])
        self.assertEqual(got["job_id"], first["job_id"])

    def test_after_a_restart_the_same_key_is_a_clear_duplicate(self):
        self.send(job_key="k3")
        self.queue._queue.join()
        self.restart()
        again = self.send(job_key="k3")
        self.assertTrue(again["duplicate"])
        self.assertEqual((again["job_id"], again["status"], again["progress"]), ("pending-k3", "queued", "unknown"))
        got = api.get_print_job_by_key("k3")
        self.assertEqual((got["job_id"], got["status"]), ("pending-k3", "unknown"))
        self.assertIn("다시 켜져", got["error"])

    def test_once_forgot_but_same_run_still_knows_it_is_done(self):
        self.send(job_key="k4")
        self.queue._queue.join()
        api._once = Once()                                    # 10분이 지나 Once 만 잊었다 — 큐는 기억한다
        again = self.send(job_key="k4")
        self.assertEqual((again["duplicate"], again["progress"]), (True, "done"))
        self.assertEqual(api.get_print_job_by_key("k4")["status"], "done")
        self.assertEqual(len([d for d in self.counter.days(1) if d["sent"]]), 1)
        self.assertEqual(self.counter.days(1)[0]["sent"], 1)  # 다시 뽑지 않았다


    # -- 화면 [기록] 탭의 쉬운 줄 (app/events.py) -------------------------------------
    def test_the_record_tab_gets_plain_lines(self):
        self.send(job_key="k5")
        self.queue._queue.join()
        self.send(job_key="k5")                                # 같은 장이 다시 왔다
        with self.assertRaises(HTTPException):
            self.send(data=png((800, 800)), width_mm="54", height_mm="86")
        texts = [line["text"] for line in events.feed.recent(10)]
        self.assertEqual(len(texts), 4, texts)
        self.assertCountEqual(texts[:2], ["증서 1장을 받았습니다 (PHOTO-A)", "증서 1장을 프린터로 보냈습니다 (PHOTO-A)"])
        self.assertIn("중복", texts[2])
        self.assertTrue(texts[3].startswith("증서를 받지 않았습니다 — 용지 크기"), texts[3])
        self.assertNotIn("54", texts[3])                       # 기술 글(용지 mm · 줄 이름)은 기술 기록에만

    def test_a_failed_send_is_a_red_line(self):
        self.queue._print_func = mock.Mock(side_effect=RuntimeError("드라이버 오류"))
        self.send(job_key="k6")
        self.queue._queue.join()
        failed = [line for line in events.feed.recent(10) if line["level"] == events.BAD]
        self.assertEqual(len(failed), 1)
        self.assertNotIn("드라이버 오류", failed[0]["text"])


class UpdateStatusTest(unittest.TestCase):
    def test_shape_without_an_updater(self):
        with mock.patch.object(api, "update_status_source", None):
            self.assertEqual(api._update_status(), {"version": VERSION, "latest": None, "ready": None,
                                                    "downloading": False, "status": "", "checked_at": None})

    def test_the_updater_snapshot_is_used(self):
        snap = {"version": VERSION, "latest": "v9.0.0", "ready": "v9.0.0", "downloading": False,
                "status": "새 판 v9.0.0 을 받았습니다", "checked_at": "2026-11-30T10:00:00+09:00"}
        with mock.patch.object(api, "update_status_source", mock.Mock(snapshot=lambda: snap)):
            self.assertEqual(api._update_status(), snap)

    def test_no_update_endpoints_for_the_site(self):
        paths = {getattr(r, "path", "") for r in api.api.routes}
        self.assertNotIn("/update/check", paths)              # CMS 에서 바꾸기는 뺐다 (판은 /status 로만 본다)
        self.assertNotIn("/update/apply", paths)


if __name__ == "__main__":
    unittest.main()
