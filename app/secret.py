# -*- coding: utf-8 -*-
"""설정 파일(config.json)의 비밀 — 중앙마다의 토큰 · 연결 키 — 을 윈도우 DPAPI(이 PC 범위)로 감춘다.

예전엔 평문이라 config.json 이나 프로그램 폴더째(release 폴더 포함) 다른 PC 로 옮기면 그 PC 가 이 PC 의 이름 · 토큰으로
중앙에 붙었다 (중앙은 경고만). 이제 이 PC 에서만 풀 수 있다 — 다른 PC 에서 읽으면 빈칸이 되어, 그 PC 는 연결 키나
연결 번호로 새로 붙는다. 윈도우가 아니거나 DPAPI 를 못 쓰면 예전처럼 평문 (시험 · 다른 운영체제).

평문 값(손으로 적어 넣은 연결 키)은 그대로 읽히고, 다음에 저장할 때 감춰진다.
"""
import base64
import logging
import os

logger = logging.getLogger(__name__)

PREFIX = "dpapi:"
_FLAGS = 0x1 | 0x4   # CRYPTPROTECT_UI_FORBIDDEN | CRYPTPROTECT_LOCAL_MACHINE — 이 PC 의 어느 사용자로 켜도 풀린다
_warned = set()


_WARNED = []


def available():
    if os.name != "nt":
        return False
    try:
        import win32crypt  # noqa: F401
        return True
    except ImportError:
        if not _WARNED:
            # 윈도우인데 DPAPI 모듈이 없다 — 빌드에서 빠졌다. 감추지 못하고 평문으로 남는다는 것을 한 번 알린다
            _WARNED.append(1)
            import logging

            logging.getLogger(__name__).warning("이 PC 범위로 감추기(DPAPI)를 쓰지 못해 중앙 토큰 · 연결 키를 평문으로 둡니다 "
                                                "— 프로그램을 다시 받으세요")
        return False


def protect(text):
    """감춘 값 ('dpapi:…'). 빈칸 · 이미 감춘 값 · DPAPI 를 못 쓰면 그대로."""
    if not isinstance(text, str) or not text or text.startswith(PREFIX) or not available():
        return text
    try:
        import win32crypt

        blob = win32crypt.CryptProtectData(text.encode("utf-8"), "coredot-printer", None, None, None, _FLAGS)
        return PREFIX + base64.b64encode(blob).decode("ascii")
    except Exception as e:
        logger.warning("설정의 비밀을 감추지 못해 평문으로 둡니다 (%s)", e)
        return text


def unprotect(value):
    """원래 값. 감추지 않은 옛 값은 그대로. 이 PC 에서 감춘 것이 아니면(다른 PC 에서 복사해 온 설정) 빈칸."""
    if not isinstance(value, str) or not value.startswith(PREFIX):
        return value
    try:
        import win32crypt

        _, data = win32crypt.CryptUnprotectData(base64.b64decode(value[len(PREFIX):]), None, None, None, _FLAGS)
        return data.decode("utf-8")
    except Exception as e:
        if "unprotect" not in _warned:
            _warned.add("unprotect")
            logger.warning("설정의 토큰 · 연결 키를 이 PC 에서 풀 수 없습니다 — 다른 PC 에서 복사해 온 설정으로 보고 버립니다. "
                           "연결 키나 연결 번호로 다시 붙으세요 (%s)", e)
        return ""
