# -*- coding: utf-8 -*-
"""백그라운드 uvicorn 서버 래퍼."""
import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler

import uvicorn

from . import DEFAULT_PORT
from .api import api

logger = logging.getLogger(__name__)


class HealthAccessFilter(logging.Filter):
    """/health 요청은 access 로그에서 제외 (폴링 스팸 방지)."""
    def filter(self, record):
        return "GET /health " not in record.getMessage()


_health_filter = HealthAccessFilter()

SERVER_LOG_NAME = "server.log"
SERVER_LOG_MAX_BYTES = 1024 * 1024
SERVER_LOG_BACKUPS = 3

_file_handler = None   # 지연 생성 — 실패하면 False로 표시해 재시도하지 않음


def server_log_path():
    """server.log 경로 — startup.log·error.log 와 같은 폴더 (%LOCALAPPDATA%\\CoreDotPrinter\\logs, 못 쓰면 exe 옆)."""
    try:
        from . import diag

        return os.path.join(diag.log_dir(), SERVER_LOG_NAME)
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), SERVER_LOG_NAME)


def get_file_handler():
    """운영 로그 파일 핸들러 (회전 1MB×3). GUI 링 버퍼는 1,000줄뿐이라 현장 문의 대응용으로 남긴다."""
    global _file_handler
    if _file_handler is None:
        try:
            handler = RotatingFileHandler(
                server_log_path(), maxBytes=SERVER_LOG_MAX_BYTES,
                backupCount=SERVER_LOG_BACKUPS, encoding="utf-8")
            handler.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
            handler.setLevel(logging.INFO)
            _file_handler = handler
        except OSError as e:
            logger.warning("server.log 생성 실패: %s", e)
            _file_handler = False
    return _file_handler or None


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


def app_log_handlers(log_callback):
    """GUI 로그 창 핸들러(있으면) + server.log 핸들러."""
    handlers = []
    if log_callback:
        handler = QueueLogHandler(log_callback)
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))
        handlers.append(handler)
    file_handler = get_file_handler()
    if file_handler:
        handlers.append(file_handler)
    return handlers


def attach_app_logging(log_callback):
    """`app.*` 로거를 GUI 로그 창·server.log 로 보낸다 — 서버를 켜기 전부터 (중앙제어는 서버 없이도 돈다).

    propagate는 유지 — root(stderr → error.log) 경로 보존. 여러 번 불러도 핸들러는 한 벌이다.
    """
    handlers = app_log_handlers(log_callback)
    if not handlers:
        return
    app_logger = logging.getLogger("app")
    # 중앙 로그 탭으로 보낼 경고 우체통(central.OUTBOX)은 남긴다 — 화면 핸들러만 바꾼다
    keep = [h for h in app_logger.handlers if getattr(h, "keep_on_reset", False)]
    app_logger.handlers = list(handlers) + keep
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = True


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
        handlers = app_log_handlers(self.log_callback)
        if not handlers:
            return
        for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
            log = logging.getLogger(name)
            log.handlers = list(handlers)
            log.propagate = False
        # app 패키지 로거(jobs/printing의 인쇄 실패 경고 등)도 GUI 로그·server.log로 전달.
        attach_app_logging(self.log_callback)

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
        logger.info("서버 시작: http://%s:%d", self.host, self.port)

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
