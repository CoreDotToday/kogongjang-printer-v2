# -*- coding: utf-8 -*-
import os
import tempfile
import time
import unittest

from app.jobs import PrintJobQueue, QUEUED, PRINTING, DONE, ERROR


def make_temp_file():
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    return path


class PrintJobQueueTest(unittest.TestCase):
    def test_submit_returns_id_with_queued_status(self):
        q = PrintJobQueue(print_func=lambda path, printer: None)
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

    def test_unknown_job_returns_none(self):
        q = PrintJobQueue(print_func=lambda path, printer: None)
        self.assertIsNone(q.get_job("nope"))

    def test_process_success_sets_done_and_removes_temp(self):
        calls = []
        q = PrintJobQueue(print_func=lambda path, printer: calls.append((path, printer)))
        path = make_temp_file()
        job_id = q.submit(path, "P1")
        q._process(*q._queue.get_nowait())
        self.assertEqual(q.get_job(job_id)["status"], DONE)
        self.assertEqual(calls, [(path, "P1")])
        self.assertFalse(os.path.exists(path))

    def test_process_error_sets_error_and_removes_temp(self):
        def boom(path, printer):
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
        q = PrintJobQueue(print_func=lambda path, printer: None, max_finished=2)
        ids = []
        for _ in range(3):
            path = make_temp_file()
            ids.append(q.submit(path, "P1"))
            q._process(*q._queue.get_nowait())
        self.assertIsNone(q.get_job(ids[0]))          # 가장 오래된 완료 작업은 제거
        self.assertEqual(q.get_job(ids[1])["status"], DONE)
        self.assertEqual(q.get_job(ids[2])["status"], DONE)

    def test_worker_thread_processes_jobs(self):
        q = PrintJobQueue(print_func=lambda path, printer: None)
        q.start()
        path = make_temp_file()
        job_id = q.submit(path, "P1")
        deadline = time.time() + 5
        while time.time() < deadline:
            if q.get_job(job_id)["status"] == DONE:
                break
            time.sleep(0.05)
        self.assertEqual(q.get_job(job_id)["status"], DONE)


if __name__ == "__main__":
    unittest.main()
