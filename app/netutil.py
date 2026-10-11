# -*- coding: utf-8 -*-
"""네트워크 유틸리티 (순수 stdlib — 비Windows에서도 테스트 가능)."""
import logging
import socket

logger = logging.getLogger(__name__)


def get_local_ip():
    """같은 네트워크의 다른 기기가 접속할 수 있는 내부 IP를 반환.

    1차: UDP 소켓의 라우팅 결정 (실제 패킷은 전송되지 않음). 기본 게이트웨이가 없는
    오프라인 LAN(인터넷 없는 행사장)에서는 실패하므로, 2차로 호스트명에 묶인 비-루프백
    IPv4 주소를 쓴다. 둘 다 없으면 "localhost".
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError as e:
        logger.debug("라우팅 기반 내부 IP 조회 실패: %s", e)
    try:
        _host, _aliases, addrs = socket.gethostbyname_ex(socket.gethostname())
        for addr in addrs:
            if not addr.startswith("127."):
                return addr
    except OSError as e:
        logger.debug("호스트명 기반 내부 IP 조회 실패: %s", e)
    return "localhost"
