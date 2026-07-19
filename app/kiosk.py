# -*- coding: utf-8 -*-
"""Chrome 키오스크(풀스크린) 모드 실행/종료."""
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger(__name__)

_kiosk_process = None


def find_chrome():
    """Windows에서 Chrome 실행 파일 경로 탐색. 없으면 None."""
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def open_kiosk(url, zoom=100):
    """Chrome을 키오스크 모드로 실행. (성공 여부, 오류 메시지) 반환."""
    global _kiosk_process
    chrome = find_chrome()
    if not chrome:
        return False, "Chrome을 찾을 수 없습니다. Chrome이 설치되어 있는지 확인해주세요."
    try:
        # 별도 사용자 데이터 디렉토리로 독립 인스턴스 실행 (기존 크롬과 충돌 방지)
        kiosk_data_dir = os.path.join(
            os.environ.get("LOCALAPPDATA", tempfile.gettempdir()), "CoreDotKiosk", "ChromeData"
        )
        _kiosk_process = subprocess.Popen([
            chrome,
            "--kiosk",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={kiosk_data_dir}",
            f"--force-device-scale-factor={zoom / 100.0}",
            url,
        ])
        return True, None
    except Exception as e:
        logger.warning("Chrome 키오스크 실행 실패: %s", e)
        return False, str(e)


def close_kiosk():
    """키오스크 Chrome 종료. 상태 문자열("closed"/"no_process"/"error")과 오류 메시지 반환."""
    global _kiosk_process
    if _kiosk_process is None:
        return "no_process", None
    try:
        _kiosk_process.terminate()
        return "closed", None
    except Exception as e:
        logger.warning("키오스크 종료 실패: %s", e)
        return "error", str(e)
    finally:
        _kiosk_process = None
