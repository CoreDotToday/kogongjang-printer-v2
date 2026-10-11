# -*- coding: utf-8 -*-
"""Chrome 키오스크(풀스크린) 모드 실행/종료.

Chrome은 같은 --user-data-dir로 두 번째 실행되면 기존 인스턴스에 URL을 넘기고 즉시 종료한다.
그래서 Popen 핸들만 믿으면 (1) 재실행 시 첫 인스턴스 핸들이 유실되고 (2) 죽은 핸들을
terminate해도 실제 창은 남는다. 실행 전 기존 인스턴스를 먼저 닫고, 종료 시에는 핸들과
무관하게 전용 프로필 디렉토리를 명령줄에 가진 프로세스를 전부 정리한다.
"""
import logging
import os
import subprocess
import tempfile

logger = logging.getLogger(__name__)

PROFILE_DIR_NAME = "CoreDotKiosk"      # %LOCALAPPDATA%\CoreDotKiosk\ChromeData — 종료 시 식별자로도 쓴다
PROCESS_WAIT_SEC = 3.0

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


def profile_dir():
    return os.path.join(
        os.environ.get("LOCALAPPDATA", tempfile.gettempdir()), PROFILE_DIR_NAME, "ChromeData"
    )


def _no_window_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _terminate_handle():
    """보유한 Popen 핸들이 살아 있으면 종료. (종료 시도 여부) 반환."""
    global _kiosk_process
    proc, _kiosk_process = _kiosk_process, None
    if proc is None or proc.poll() is not None:
        return False
    try:
        proc.terminate()
        try:
            proc.wait(PROCESS_WAIT_SEC)
        except Exception:
            proc.kill()
        return True
    except Exception as e:
        logger.warning("키오스크 핸들 종료 실패: %s", e)
        return False


def _kill_by_profile_dir():
    """전용 프로필 디렉토리를 명령줄에 가진 Chrome 프로세스를 모두 강제 종료 (Windows).

    핸들이 죽었거나(hand-off) 앱 재시작으로 핸들을 잃은 경우에도 창을 닫기 위한 보강 수단.
    (종료된 프로세스 수) 반환. 비Windows나 실패 시 0.
    """
    if os.name != "nt":
        return 0
    marker = PROFILE_DIR_NAME
    script = (
        f"$p = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{marker}*' }}; "
        f"$p | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }}; "
        f"($p | Measure-Object).Count"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=15, creationflags=_no_window_flags(),
        )
        return int((result.stdout or "0").strip().splitlines()[-1] or 0)
    except Exception as e:
        logger.warning("키오스크 프로세스 정리 실패: %s", e)
        return 0


def open_kiosk(url, zoom=100):
    """Chrome을 키오스크 모드로 실행. (성공 여부, 오류 메시지) 반환.

    이미 떠 있는 키오스크 인스턴스는 먼저 닫는다 — 그래야 새 URL·확대율이 적용되고
    Popen 핸들이 실제 창을 가리킨다.
    """
    global _kiosk_process
    chrome = find_chrome()
    if not chrome:
        return False, "Chrome을 찾을 수 없습니다. Chrome이 설치되어 있는지 확인해주세요."
    _terminate_handle()
    _kill_by_profile_dir()
    try:
        _kiosk_process = subprocess.Popen([
            chrome,
            "--kiosk",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir()}",
            f"--force-device-scale-factor={zoom / 100.0}",
            url,
        ])
        return True, None
    except Exception as e:
        logger.warning("Chrome 키오스크 실행 실패: %s", e)
        return False, str(e)


def close_kiosk():
    """키오스크 Chrome 종료. 상태 문자열("closed"/"no_process"/"error")과 오류 메시지 반환."""
    try:
        closed = _terminate_handle()
        killed = _kill_by_profile_dir()
        if closed or killed:
            return "closed", None
        return "no_process", None
    except Exception as e:
        logger.warning("키오스크 종료 실패: %s", e)
        return "error", str(e)
