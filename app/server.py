# -*- coding: utf-8 -*-
"""백그라운드 uvicorn 서버 래퍼."""
import logging
import threading

import uvicorn

from . import DEFAULT_PORT
from .api import api

logger = logging.getLogger(__name__)


class HealthAccessFilter(logging.Filter):
    """/health 요청은 access 로그에서 제외 (폴링 스팸 방지)."""
    def filter(self, record):
        return "GET /health " not in record.getMessage()


_health_filter = HealthAccessFilter()


class QueueLogHandler(logging.Handler):
    """logging 핸들러 — 로그를 콜백으로 전달"""
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def emit(self, record):
        try:
            self.callback(self.format(record) + "\n")
        except Exception:
            pass


class UvicornServer:
    """백그라운드 스레드에서 실행되는 uvicorn 서버."""
    def __init__(self, host="0.0.0.0", port=DEFAULT_PORT, log_callback=None):
        self.host = host
        self.port = port
        self.log_callback = log_callback
        self.server = None
        self.thread = None

    @property
    def started(self):
        """uvicorn이 실제로 리스닝을 시작했는지 여부."""
        return bool(self.server and self.server.started)

    def is_alive(self):
        """서버 스레드가 살아있는지 여부 (바인드 실패 시 False)."""
        return bool(self.thread and self.thread.is_alive())

    def start(self):
        if self.is_alive():
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _setup_log_redirect(self):
        access_logger = logging.getLogger("uvicorn.access")
        if _health_filter not in access_logger.filters:
            access_logger.addFilter(_health_filter)
        if not self.log_callback:
            return
        handler = QueueLogHandler(self.log_callback)
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))
        for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
            log = logging.getLogger(name)
            log.handlers = [handler]
            log.propagate = False
        # app 패키지 로거(jobs/printing의 인쇄 실패 경고 등)도 GUI 로그로 전달.
        # propagate는 유지 — root(stderr → error.log) 경로 보존.
        app_logger = logging.getLogger("app")
        app_logger.handlers = [handler]
        app_logger.propagate = True

    def _run(self):
        config = uvicorn.Config(
            api,
            host=self.host,
            port=self.port,
            log_level="info",
            access_log=True,
        )
        self.server = uvicorn.Server(config)

        self._setup_log_redirect()
        if self.log_callback:
            self.log_callback(f"Uvicorn running on http://{self.host}:{self.port}\n")

        try:
            self.server.run()
        except Exception as e:
            logger.warning("서버 오류: %s", e)
            if self.log_callback:
                self.log_callback(f"서버 오류: {e}\n")

    def stop(self, timeout=3.0):
        """종료 요청 후 스레드 종료를 기다린다 (최대 timeout초)."""
        if self.server:
            self.server.should_exit = True
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout)
