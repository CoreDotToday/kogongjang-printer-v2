# -*- coding: utf-8 -*-
"""인쇄 작업을 순차 처리하는 워커 스레드 큐.

print_func(path, printer)를 주입받으므로 win32 없이도 테스트 가능하다.
"""
import logging
import os
import queue
import threading
import uuid
from collections import OrderedDict

logger = logging.getLogger(__name__)

QUEUED = "queued"
PRINTING = "printing"
DONE = "done"
ERROR = "error"


class PrintJobQueue:
    def __init__(self, print_func, max_finished=100):
        self._print_func = print_func
        self._max_finished = max_finished
        self._queue = queue.Queue()
        self._jobs = OrderedDict()   # job_id -> dict
        self._lock = threading.Lock()
        self._thread = None

    def start(self):
        """워커 스레드 기동 (여러 번 호출해도 안전)."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def submit(self, path, printer, filename=""):
        """작업을 큐에 넣고 job_id를 반환한다."""
        job_id = uuid.uuid4().hex
        with self._lock:
            self._jobs[job_id] = {
                "id": job_id,
                "status": QUEUED,
                "file": filename,
                "printer": printer,
                "error": None,
            }
        self._queue.put((job_id, path, printer))
        return job_id

    def get_job(self, job_id):
        """작업 상태 사본 반환. 없으면 None."""
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def _set_status(self, job_id, status, error=None):
        with self._lock:
            job = self._jobs.get(job_id)
            if job:
                job["status"] = status
                job["error"] = error
            if status in (DONE, ERROR):
                self._trim_locked()

    def _trim_locked(self):
        finished = [jid for jid, j in self._jobs.items() if j["status"] in (DONE, ERROR)]
        excess = len(finished) - self._max_finished
        for jid in finished[:excess] if excess > 0 else []:
            del self._jobs[jid]

    def _process(self, job_id, path, printer):
        """단일 작업 처리. 임시 파일은 성공/실패와 무관하게 삭제한다."""
        self._set_status(job_id, PRINTING)
        try:
            self._print_func(path, printer)
            self._set_status(job_id, DONE)
        except Exception as e:
            logger.warning("인쇄 실패 (job %s, printer %s): %s", job_id, printer, e)
            self._set_status(job_id, ERROR, str(e))
        finally:
            try:
                os.remove(path)
            except OSError as e:
                logger.warning("임시 파일 삭제 실패: %s", e)

    def _worker(self):
        while True:
            job_id, path, printer = self._queue.get()
            try:
                try:
                    self._process(job_id, path, printer)
                except Exception:
                    logger.exception("작업 처리 중 예기치 못한 오류 (job %s)", job_id)
            finally:
                self._queue.task_done()
