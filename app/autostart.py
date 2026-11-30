# -*- coding: utf-8 -*-
"""Windows 시작 시 자동 실행 (HKCU Run 레지스트리). Windows 전용."""
import logging
import os
import sys
import winreg

logger = logging.getLogger(__name__)

REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
REGISTRY_VALUE_NAME = "코끼리공장 프린터"          # 1.0.2 부터
#: 1.0.1 까지의 이름 — 원래 코어닷프린터도 같은 이름을 쓴다. 그 경로가 지금 이 exe 일 때만 새 이름으로 옮기고 지운다
LEGACY_VALUE_NAME = "코어닷투데이 프린터서버"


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


def registered_command(name=None):
    """레지스트리에 등록된 명령줄. 미등록이면 None. name: 다른 이름으로 볼 때 (LEGACY_VALUE_NAME)."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_READ)
        try:
            value, _type = winreg.QueryValueEx(key, name or REGISTRY_VALUE_NAME)
        finally:
            winreg.CloseKey(key)
        return value
    except OSError:
        return None


def _exe_of(command):
    """명령줄 → 그 안의 exe 경로 (비교용으로 대소문자 · 구분자를 맞춘다). 없으면 ""."""
    command = (command or "").strip()
    if command.startswith('"'):
        command = command[1:].split('"', 1)[0]
    return os.path.normcase(os.path.normpath(command)) if command else ""


def is_this_exe(command):
    """등록된 명령줄이 지금 이 exe 를 켜는지."""
    return bool(command) and _exe_of(command) == _exe_of(expected_command())


def _delete_legacy_if_ours(key):
    """옛 이름 등록이 지금 이 exe 면 지운다 (원래 코어닷프린터의 등록은 그대로). 지웠으면 True."""
    if not is_this_exe(registered_command(LEGACY_VALUE_NAME)):
        return False
    try:
        winreg.DeleteValue(key, LEGACY_VALUE_NAME)
        return True
    except FileNotFoundError:
        return False


def adopt_legacy():
    """1.0.1 까지의 이름으로 이 exe 가 등록돼 있으면 새 이름으로 옮긴다 — 켤 때 한 번. 옮겼으면 True.
    옛 이름 등록이 다른 exe(원래 코어닷프린터 등)면 건드리지 않는다."""
    if not is_this_exe(registered_command(LEGACY_VALUE_NAME)):
        return False
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE)
        try:
            if registered_command() is None:
                winreg.SetValueEx(key, REGISTRY_VALUE_NAME, 0, winreg.REG_SZ, expected_command())
            return _delete_legacy_if_ours(key)
        finally:
            winreg.CloseKey(key)
    except Exception as e:
        logger.warning("자동 실행 등록을 새 이름으로 옮기지 못했습니다: %s", e)
        return False


def set_auto_start(enabled):
    """자동 실행 등록/해제. (성공 여부, 오류 메시지) 반환. 옛 이름으로 이 exe 가 등록돼 있으면 함께 지운다 (두 번 켜지지 않게)."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE)
        if enabled:
            winreg.SetValueEx(key, REGISTRY_VALUE_NAME, 0, winreg.REG_SZ, expected_command())
        else:
            try:
                winreg.DeleteValue(key, REGISTRY_VALUE_NAME)
            except FileNotFoundError:
                pass
        _delete_legacy_if_ours(key)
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
