# -*- coding: utf-8 -*-
"""관리자로 한 번 실행 — 윈도우가 '이 앱이 디바이스를 변경하도록 허용하시겠어요?' 를 묻고, 사람이 [예] 를 누르면 돈다.

이 프로그램은 관리자 권한 없이 돈다. PC 설정(크롬 정책 · 방화벽)은 사람이 직접 만지지 않고 버튼 하나 + [예] 로 (사용자 원칙:
'코어닷프린트가 하라는 대로 하면 끝')."""
import base64
import logging
import os
import time

logger = logging.getLogger(__name__)


def run_elevated(exe, params, timeout=90.0):
    """관리자로 실행하고 끝날 때까지 기다린다 — 종료 코드, 사람이 [아니요] 를 누르면 None, 너무 오래면 -1."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040          # SEE_MASK_NOCLOSEPROCESS — 끝날 때까지 기다리려고
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = params
    info.nShow = 0                   # SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        logger.info("관리자 실행이 취소됐거나 실패했습니다 (오류 %s)", ctypes.GetLastError())
        return None
    try:
        deadline = time.monotonic() + timeout
        while ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 200) == 0x102:   # WAIT_TIMEOUT
            if time.monotonic() > deadline:
                return -1
        code = wintypes.DWORD()
        ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        ctypes.windll.kernel32.CloseHandle(info.hProcess)


def powershell_exe():
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                        "powershell.exe")


def ps_quote(text):
    """PowerShell 작은따옴표 문자열 — ' 와, PowerShell 이 같은 것으로 읽는 ‘ ’ ‚ ‛ 를 모두 두 번 쓴다 (다시 점검의 리뷰: ' 만 두 번
    쓰면 폴더 이름의 ’ 가 문자열을 끝내 관리자로 아무 명령이나 돌릴 수 있었다)."""
    out = str(text)
    for q in ("'", "\u2018", "\u2019", "\u201a", "\u201b"):
        out = out.replace(q, q + q)
    return "'" + out + "'"


def encoded(script):
    """PowerShell -EncodedCommand 값 — 한글 경로 · 따옴표를 그대로 넘기려고 (UTF-16LE base64)."""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def powershell_args(script):
    return f"-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {encoded(script)}"
