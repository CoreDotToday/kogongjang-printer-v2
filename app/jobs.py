# -*- coding: utf-8 -*-
"""인쇄 작업을 순차 처리하는 워커 스레드 큐.

print_func(path, printer, doc_name[, devmode_blob=…])를 주입받으므로 win32 없이도 테스트 가능하다.
"""
import logging
import os
import queue
import threading
import time
import uuid
from collections import OrderedDict

logger = logging.getLogger(__name__)

QUEUED = "queued"
PRINTING = "printing"
DONE = "done"
ERROR = "error"

DEFAULT_MAX_QUEUED = 20
CANCELLED_MESSAGE = "앱 종료로 취소됨"


class QueueFull(Exception):
    """대기 중 작업이 상한에 도달 — API는 503으로 변환"""


class PrintJobQueue:
    def __init__(self, print_func, max_finished=100, max_queued=DEFAULT_MAX_QUEUED):
        self._print_func = print_func
        self._max_finished = max_finished
        self._max_queued = max_queued
        self._queue = queue.Queue()
        self._jobs = OrderedDict()   # job_id -> dict
        self._cancelled = set()      # 시작 전에 취소된 job_id — 완료 목록 정리로 기록이 지워져도 찍지 않게
        self._on_start = {}          # job_id -> 찍기 직전에 부를 것 (돌려받은 장 — 디스크에 '시작함' 을 적는다)
        self._lock = threading.Lock()
        self._thread = None
        self._printing_since = {}    # job_id -> 윈도우로 넘기기 시작한 때 (monotonic) — 막힘 확인(app/printwatch.py)
        self._on_done = {}           # job_id -> 끝났을 때 부를 것 (status) — 인쇄 장수 세기(app/printcount.py)
        self._last_activity = None   # 마지막으로 장을 받거나 끝낸 때 (monotonic) — 밤 업데이트가 '10분 조용한가' 를 본다

    def start(self):
        """워커 스레드 기동 (여러 번 호출해도 안전)."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def submit(self, path, printer, filename="", devmode_blob=None, offset=None, on_start=None, on_done=None):
        """작업을 큐에 넣고 job_id를 반환한다. 대기 상한 초과면 QueueFull (파일은 호출자 소유).

        devmode_blob: 이 작업에만 적용할 프린터 드라이버 설정 (용도별 프린터). 없으면 Windows 기본 설정.
        offset: (x, y) px — 위치 보정. 없으면 보정 없음.
        on_start(job_id): 윈도우에 넘기기 **직전에** (그 작업의 스레드에서, 끝날 때까지 기다린다) — 큐가 메모리에만 있어, 꺼졌다
        켜진 뒤 '윈도우에 갔을 수 있나' 를 알 수 있게 (C 재검증). 예외는 삼킨다.
        on_done(status): 끝났을 때 한 번 — DONE(윈도우에 넘김) 또는 ERROR. 종료로 취소된 장에는 부르지 않는다. 예외는 삼킨다.
        """
        job_id = uuid.uuid4().hex
        with self._lock:
            queued = sum(1 for j in self._jobs.values() if j["status"] == QUEUED)
            if queued >= self._max_queued:
                raise QueueFull(f"인쇄 대기열이 가득 찼습니다 (대기 {queued}건). 잠시 후 다시 시도하세요.")
            self._last_activity = time.monotonic()
            self._jobs[job_id] = {
                "id": job_id,
                "status": QUEUED,
                "file": filename,
                "printer": printer,
                "error": None,
            }
        if on_start is not None:
            self._on_start[job_id] = on_start
        if on_done is not None:
            self._on_done[job_id] = on_done
        self._queue.put((job_id, path, printer, filename, devmode_blob, offset))
        return job_id

    def get_job(self, job_id):
        """작업 상태 사본 반환. 없으면 None."""
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def active(self):
        """아직 끝나지 않은 장(기다림 · 넘기는 중) 수 — 0 이면 지금 프로그램을 다시 켜도 손님 인쇄가 끊기지 않는다."""
        with self._lock:
            return sum(1 for j in self._jobs.values() if j["status"] in (QUEUED, PRINTING))

    def quiet_for(self):
        """마지막으로 장을 받거나 끝낸 뒤 지난 초 — 켠 뒤 한 장도 없었으면 None."""
        with self._lock:
            last = self._last_activity
        return None if last is None else max(0.0, time.monotonic() - last)

    def wait_idle(self, timeout, poll=0.1):
        """끝나지 않은 장이 없을 때까지 기다린다 (최대 timeout 초). 비었으면 True.
        업데이트로 끌 때 — 서버를 멈춘 뒤, 그 사이 받은 장이 윈도우로 넘어가기 전에 drain 으로 버려지지 않게."""
        deadline = time.monotonic() + timeout
        while self.active():
            if time.monotonic() >= deadline:
                return False
            time.sleep(poll)
        return True

    def busy(self):
        """윈도우로 넘기는 중인 장 [(프린터, 넘기기 시작한 뒤 지난 초)] — 이게 오래 걸리면 스풀러가 막힌 것이다."""
        now = time.monotonic()
        with self._lock:
            return [(self._jobs[jid]["printer"], now - since) for jid, since in self._printing_since.items()
                    if jid in self._jobs]

    def drain(self):
        """아직 시작하지 않은 작업을 모두 취소하고 임시 파일을 삭제 (앱 종료 시). 취소 건수 반환."""
        cancelled = 0
        while True:
            try:
                job_id, path, _printer, _filename, _devmode, _offset = self._queue.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                self._on_done.pop(job_id, None)   # 종료로 취소 — 실패로 세지 않는다
            self._set_status(job_id, ERROR, CANCELLED_MESSAGE)
            with self._lock:
                self._on_start.pop(job_id, None)
            self._remove_file(path)
            self._queue.task_done()
            cancelled += 1
        return cancelled

    def _set_status(self, job_id, status, error=None, win_job=None):
        on_done = None
        with self._lock:
            job = self._jobs.get(job_id)
            self._printing_since.pop(job_id, None)
            if job:
                job["status"] = status
                job["error"] = error
                if win_job is not None:
                    job["win_job"] = win_job   # 윈도우 인쇄 작업 ID — 윈도우 대기열에서 그 장을 찾는 데 쓴다
            if status in (DONE, ERROR):
                self._last_activity = time.monotonic()
                self._trim_locked()
                on_done = self._on_done.pop(job_id, None)
        if on_done is not None:
            try:
                on_done(status)
            except Exception:
                logger.exception("작업 끝 알림 실패 (job %s)", job_id)

    def _trim_locked(self):
        finished = [jid for jid, j in self._jobs.items() if j["status"] in (DONE, ERROR)]
        excess = len(finished) - self._max_finished
        for jid in finished[:excess] if excess > 0 else []:
            del self._jobs[jid]

    @staticmethod
    def _remove_file(path):
        try:
            os.remove(path)
        except OSError as e:
            logger.warning("임시 파일 삭제 실패: %s", e)

    def _process(self, job_id, path, printer, filename="", devmode_blob=None, offset=None):
        """단일 작업 처리. 임시 파일은 성공/실패와 무관하게 삭제한다.

        선택 인자(드라이버 설정·위치 보정)는 있을 때만 넘긴다 — print_func 가 모르는 인자를 받지 않게.
        """
        with self._lock:
            job = self._jobs.get(job_id)
            cancelled = job_id in self._cancelled
            self._cancelled.discard(job_id)
            if not cancelled and job is not None:
                job["status"] = PRINTING
                self._printing_since[job_id] = time.monotonic()
            on_start = self._on_start.pop(job_id, None)
        if cancelled:
            self._remove_file(path)   # 기다리는 사이 취소됐다 — 찍지 않는다
            return
        if on_start is not None:
            try:
                on_start(job_id)
            except Exception:
                logger.exception("작업 시작 알림 실패 (job %s)", job_id)
        try:
            extra = {}
            if devmode_blob:
                extra["devmode_blob"] = devmode_blob
            if offset:
                extra["offset"] = offset
            win_job = self._print_func(path, printer, filename or None, **extra)
            self._set_status(job_id, DONE, win_job=win_job if isinstance(win_job, int) else None)
        except Exception as e:
            logger.warning("인쇄 실패 (job %s, printer %s): %s", job_id, printer, e)
            self._set_status(job_id, ERROR, str(e))
        finally:
            self._remove_file(path)

    def _worker(self):
        while True:
            item = self._queue.get()
            try:
                try:
                    self._process(*item)
                except Exception:
                    logger.exception("작업 처리 중 예기치 못한 오류 (job %s)", item[0])
            finally:
                self._queue.task_done()
