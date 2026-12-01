# -*- coding: utf-8 -*-
"""백그라운드 uvicorn 서버 래퍼."""
import logging
import os
import socket
import sys
import threading
from logging.handlers import RotatingFileHandler

import uvicorn

from . import DEFAULT_PORT
from .api import api

logger = logging.getLogger(__name__)


class HealthAccessFilter(logging.Filter):
    """/health · /status 요청은 access 로그에서 제외 (폴링 스팸 방지 — 1.0.4: 키오스크가 30초마다 부르는 /status 가 하루 2,880줄로
    server.log(1MB × 3)에서 [USB 진단] 같은 쓸모 있는 줄을 밀어냈다)."""
    def filter(self, record):
        message = record.getMessage()
        return "GET /health " not in message and "GET /status " not in message


_health_filter = HealthAccessFilter()

SERVER_LOG_NAME = "server.log"
SERVER_LOG_MAX_BYTES = 1024 * 1024
SERVER_LOG_BACKUPS = 3

_file_handler = None   # 지연 생성 — 실패하면 False로 표시해 재시도하지 않음


def server_log_path():
    """server.log 경로 — startup.log·error.log 와 같은 폴더 (%LOCALAPPDATA%\\KogongjangPrinter\\logs, 못 쓰면 exe 옆)."""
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
    """`app.*` 로거를 GUI 로그 창·server.log 로 보낸다 — 서버를 켜기 전부터.

    propagate는 유지 — root(stderr → error.log) 경로 보존. 여러 번 불러도 핸들러는 한 벌이다.
    """
    handlers = app_log_handlers(log_callback)
    if not handlers:
        return
    app_logger = logging.getLogger("app")
    app_logger.handlers = list(handlers)
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = True


#: 이 PC 의 IPv6 루프백 — 크롬은 localhost 를 [::1] 부터 잇는다. 127.0.0.1 만 들으면 윈도우는 ::1 연결 거절을 몇 번 되풀이해
#: (약 2초) 크롬이 0.3초 뒤 127.0.0.1 로 넘어가기까지 새 연결마다 늦는다 (파이썬 urllib 은 시간 제한까지 기다린다 — 두 번째 실행 알아보기)
IPV6_LOOPBACK = "::1"


def listen_hosts(host):
    """들을 주소들 — 받기로 한 주소(127.0.0.1 · 0.0.0.0)에 IPv6 루프백(::1)을 더한다. ::1 은 같은 PC 뿐이라 외부 접속과 상관없다."""
    hosts = [host]
    if host in ("127.0.0.1", "0.0.0.0", "localhost"):
        hosts.append(IPV6_LOOPBACK)
    return hosts


def bind_socket(host, port):
    """host:port 에 묶은 소켓. 윈도우에서는 SO_REUSEADDR 를 켜지 않는다 — 켜면 이미 쓰는 포트에도 묶여 '포트 사용 중' 을 모른다
    (asyncio 가 host · port 로 열 때와 같다). 못 묶으면 OSError."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name != "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
        sock.set_inheritable(False)
    except Exception:
        sock.close()
        raise
    return sock


def bind_sockets(host, port):
    """들을 소켓들. 첫 주소(받기로 한 주소)를 못 묶으면 OSError — 서버를 켜지 않는다. ::1 은 못 묶어도(IPv6 꺼짐 · 다른 프로그램)
    로그 한 줄만 남기고 넘어간다 (예전처럼 127.0.0.1 만)."""
    hosts = listen_hosts(host)
    socks = [bind_socket(hosts[0], port)]
    for extra in hosts[1:]:
        try:
            socks.append(bind_socket(extra, port))
        except OSError as e:
            logger.info("[%s]:%d 은 듣지 않습니다 (%s) — %s 만", extra, port, e, hosts[0])
    return socks


class UvicornServer:
    """백그라운드 스레드에서 실행되는 uvicorn 서버."""
    def __init__(self, host="127.0.0.1", port=DEFAULT_PORT, log_callback=None):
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
            # 1.0.4 — 정해 둔다: 키오스크와 이 PC 안에서 주고받는 가벼운 요청뿐이라 웹소켓 · httptools · uvloop 가 필요 없다.
            # 'auto' 면 깔려 있는 것을 골라 쓰므로 exe 에 같이 넣어야 했다 (requirements 의 uvicorn[standard] → uvicorn)
            http="h11",
            ws="none",
            loop="asyncio",
        )
        self.server = uvicorn.Server(config)

        self._setup_log_redirect()
        socks = []
        try:
            socks = bind_sockets(self.host, self.port)   # 127.0.0.1(또는 0.0.0.0) + ::1 — 크롬의 localhost 가 바로 닿게
            where = " · ".join(f"http://[{s.getsockname()[0]}]:{self.port}" if s.family == socket.AF_INET6
                               else f"http://{s.getsockname()[0]}:{self.port}" for s in socks)
            if self.log_callback:
                self.log_callback(f"Uvicorn running on {where}\n")
            logger.info("서버 시작: %s", where)
            self.server.run(sockets=socks)
        except Exception as e:
            logger.warning("서버 오류: %s", e)
            if self.log_callback:
                self.log_callback(f"서버 오류: {e}\n")
        finally:
            for sock in socks:
                try:
                    sock.close()
                except OSError:
                    pass

    def stop(self, timeout=3.0):
        """종료 요청 후 스레드 종료를 기다린다 (최대 timeout초)."""
        if self.server:
            self.server.should_exit = True
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout)
