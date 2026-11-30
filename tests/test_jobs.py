# -*- coding: utf-8 -*-
import os
import tempfile
import time
import unittest

from app.jobs import PrintJobQueue, QueueFull, CANCELLED_MESSAGE, QUEUED, PRINTING, DONE, ERROR


def make_temp_file():
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    return path


class PrintJobQueueTest(unittest.TestCase):
    def test_submit_returns_id_with_queued_status(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None)
        path = make_temp_file()
        try:
            job_id = q.submit(path, "P1", filename="a.png")
            job = q.get_job(job_id)
            self.assertEqual(job["status"], QUEUED)
            self.assertEqual(job["printer"], "P1")
            self.assertEqual(job["file"], "a.png")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_quiet_for_counts_from_the_last_received_or_finished_page(self):
        """밤 업데이트는 마지막 인쇄 뒤 10분을 본다 — 켠 뒤 한 장도 없으면 None, 받을 때 · 끝날 때 새로 센다."""
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None)
        self.assertIsNone(q.quiet_for())
        path = make_temp_file()
        q.submit(path, "P1")
        self.assertLess(q.quiet_for(), 1.0)
        q._last_activity -= 100
        q._process(*q._queue.get_nowait())
        self.assertLess(q.quiet_for(), 1.0)
        q._last_activity -= 700
        self.assertGreaterEqual(q.quiet_for(), 700)

    def test_unknown_job_returns_none(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None)
        self.assertIsNone(q.get_job("nope"))

    def test_process_success_sets_done_and_removes_temp(self):
        calls = []
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: calls.append((path, printer, doc_name)))
        path = make_temp_file()
        job_id = q.submit(path, "P1", filename="photo.png")
        q._process(*q._queue.get_nowait())
        self.assertEqual(q.get_job(job_id)["status"], DONE)
        self.assertEqual(calls, [(path, "P1", "photo.png")])   # 문서명 = 원본 파일명
        self.assertFalse(os.path.exists(path))

    def test_devmode_is_passed_only_when_given(self):
        """용도별 프린터의 드라이버 설정은 그 작업에만 실린다. 설정이 없는 작업은 기존과 똑같이 호출된다."""
        calls = []

        def fake_print(path, printer, doc_name, devmode_blob="(생략)"):
            calls.append((printer, devmode_blob))

        q = PrintJobQueue(print_func=fake_print)
        plain, custom = make_temp_file(), make_temp_file()
        q.submit(plain, "P1")
        q.submit(custom, "P1", devmode_blob=b"settings")
        q._process(*q._queue.get_nowait())
        q._process(*q._queue.get_nowait())
        self.assertEqual(calls, [("P1", "(생략)"), ("P1", b"settings")])

    def test_process_error_sets_error_and_removes_temp(self):
        def boom(path, printer, doc_name):
            raise RuntimeError("printer on fire")

        q = PrintJobQueue(print_func=boom)
        path = make_temp_file()
        job_id = q.submit(path, "P1")
        q._process(*q._queue.get_nowait())
        job = q.get_job(job_id)
        self.assertEqual(job["status"], ERROR)
        self.assertIn("printer on fire", job["error"])
        self.assertFalse(os.path.exists(path))

    def test_finished_jobs_trimmed_to_max(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None, max_finished=2)
        ids = []
        for _ in range(3):
            path = make_temp_file()
            ids.append(q.submit(path, "P1"))
            q._process(*q._queue.get_nowait())
        self.assertIsNone(q.get_job(ids[0]))          # 가장 오래된 완료 작업은 제거
        self.assertEqual(q.get_job(ids[1])["status"], DONE)
        self.assertEqual(q.get_job(ids[2])["status"], DONE)

    def test_worker_thread_processes_jobs(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None)
        q.start()
        path = make_temp_file()
        job_id = q.submit(path, "P1")
        deadline = time.time() + 5
        while time.time() < deadline:
            if q.get_job(job_id)["status"] == DONE:
                break
            time.sleep(0.05)
        self.assertEqual(q.get_job(job_id)["status"], DONE)


    def test_submit_rejects_when_queue_full(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None, max_queued=2)
        paths = [make_temp_file() for _ in range(3)]
        try:
            q.submit(paths[0], "P1")
            q.submit(paths[1], "P1")
            with self.assertRaises(QueueFull):
                q.submit(paths[2], "P1")
            self.assertTrue(os.path.exists(paths[2]))   # 거부된 파일은 호출자 소유 (삭제 안 함)
        finally:
            for p in paths:
                if os.path.exists(p):
                    os.remove(p)

    def test_drain_cancels_queued_and_removes_files(self):
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: None)
        paths = [make_temp_file() for _ in range(2)]
        ids = [q.submit(p, "P1") for p in paths]
        self.assertEqual(q.drain(), 2)
        for job_id, path in zip(ids, paths):
            job = q.get_job(job_id)
            self.assertEqual(job["status"], ERROR)
            self.assertEqual(job["error"], CANCELLED_MESSAGE)
            self.assertFalse(os.path.exists(path))
        self.assertEqual(q.drain(), 0)   # 비어 있으면 0

    def test_wait_idle_waits_for_the_worker_and_gives_up_at_the_limit(self):
        """업데이트로 끌 때 — 서버를 멈춘 뒤 받아 둔 장이 윈도우로 넘어갈 때까지 기다린다 (drain 이 버리지 않게)."""
        import threading
        gate = threading.Event()
        printed = []
        q = PrintJobQueue(print_func=lambda path, printer, doc_name: gate.wait(5) and printed.append(printer))
        self.assertTrue(q.wait_idle(0))                      # 비어 있으면 바로
        q.submit(make_temp_file(), "P1")
        q.start()
        self.assertFalse(q.wait_idle(0.2, poll=0.02))        # 넘기는 중 — 상한까지
        gate.set()
        self.assertTrue(q.wait_idle(5, poll=0.02))
        self.assertEqual(printed, ["P1"])
        self.assertEqual(q.drain(), 0)


if __name__ == "__main__":
    unittest.main()
