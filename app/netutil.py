# -*- coding: utf-8 -*-
"""네트워크 유틸리티 (순수 stdlib — 비Windows에서도 테스트 가능)."""
import logging
import socket

logger = logging.getLogger(__name__)


def get_local_ip():
    """같은 네트워크의 다른 기기가 접속할 수 있는 내부 IP를 반환.

    UDP 소켓의 라우팅 결정만 이용하므로 실제 패킷은 전송되지 않는다.
    네트워크가 없으면 "localhost"를 반환한다.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError as e:
        logger.debug("내부 IP 조회 실패: %s", e)
        return "localhost"
