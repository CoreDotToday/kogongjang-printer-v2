# -*- coding: utf-8 -*-
"""Windows 시작 시 자동 실행 (HKCU Run 레지스트리). Windows 전용."""
import logging
import os
import sys
import winreg

logger = logging.getLogger(__name__)

REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
REGISTRY_VALUE_NAME = "코어닷투데이 프린터서버"


def get_exe_path():
    """실행 파일 경로 반환 (.py 실행 시 pythonw.exe 경로 포함)."""
    exe = os.path.abspath(sys.argv[0])
    if exe.lower().endswith(".py"):
        python = sys.executable
        pythonw = python.replace("python.exe", "pythonw.exe")
        if os.path.exists(pythonw):
            return f'{pythonw}" "{exe}'
        return f'{python}" "{exe}'
    return exe


def expected_command():
    """레지스트리에 등록되어야 할 명령줄 (현재 실행 파일 기준)."""
    return f'"{get_exe_path()}"'


def registered_command():
    """레지스트리에 등록된 명령줄. 미등록이면 None."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_READ)
        try:
            value, _type = winreg.QueryValueEx(key, REGISTRY_VALUE_NAME)
        finally:
            winreg.CloseKey(key)
        return value
    except OSError:
        return None


def ensure_current_path():
    """등록된 명령줄이 현재 exe와 다르면 재등록 (exe 이동·이름 변경 대응).

    (갱신 여부, 오류 메시지) 반환. 미등록이면 (False, None) — 사용자가 끈 상태를 존중.
    """
    current = registered_command()
    if current is None or current == expected_command():
        return False, None
    ok, error = set_auto_start(True)
    if ok:
        logger.info("자동 실행 경로 갱신: %s → %s", current, expected_command())
    return ok, error


def set_auto_start(enabled):
    """자동 실행 등록/해제. (성공 여부, 오류 메시지) 반환."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE)
        if enabled:
            winreg.SetValueEx(key, REGISTRY_VALUE_NAME, 0, winreg.REG_SZ, expected_command())
        else:
            try:
                winreg.DeleteValue(key, REGISTRY_VALUE_NAME)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True, None
    except Exception as e:
        logger.warning("자동 실행 레지스트리 변경 실패: %s", e)
        return False, str(e)


def is_auto_start_enabled():
    """레지스트리에 자동 실행이 등록되어 있는지 확인."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_READ)
        winreg.QueryValueEx(key, REGISTRY_VALUE_NAME)
        winreg.CloseKey(key)
        return True
    except OSError:
        return False
