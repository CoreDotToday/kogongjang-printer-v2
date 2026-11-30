# -*- coding: utf-8 -*-
r"""키오스크 크롬 카메라 자동 허용 — 크롬 정책 VideoCaptureAllowedUrls (1.0.3).

1.0.1 부터 키오스크 크롬 전용 프로필의 Preferences 에 카메라 허용을 적는다(app/kiosk.py allow_camera). 맥 크롬에서는 먹었지만
윈도우 크롬은 여전히 "카메라 허용?" 을 물었다 (현장 2026-11-30) — 윈도우 크롬은 설정 파일의 일부 칸을 서명(Secure Preferences ·
protection.macs)으로 지켜, 밖에서 고친 값을 버리거나 무시할 수 있다. 그래서 확실한 방법을 더한다: 크롬 정책.

    HKLM\SOFTWARE\Policies\Google\Chrome\VideoCaptureAllowedUrls
        1 = https://다른.사이트          (이미 있는 값은 그대로)
        2 = https://imaum-kiosk.chldo.ai (비어 있는 번호에 키오스크 주소의 origin)

쓰기는 관리자 권한이 필요하다 — [고급 설정] 의 버튼을 누르면 UAC 로 권한을 받아 reg.exe 한 번만 숨긴 창으로 돌린다
(PowerShell 을 띄우지 않는다 — 디펜더가 의심한 적이 있다, 2026-10-24). 읽기는 권한이 필요 없다 — 버튼 옆 '설정됨 / 안 됨'.
크롬은 정책을 켤 때 읽으므로 키오스크 크롬을 다시 열어야 적용된다. 키오스크 주소가 바뀌면 다시 눌러야 한다.

winreg · ctypes 는 함수 안에서 부른다 — 맥 시험에서 가짜 winreg 를 넘겨 쓴다.
"""
import ctypes
import ipaddress
import logging
import os
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

POLICY_PATH = r"SOFTWARE\Policies\Google\Chrome\VideoCaptureAllowedUrls"
REG_EXE_TIMEOUT_MS = 30_000

_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NOASYNC = 0x00000100
_SW_HIDE = 0
_ERROR_CANCELLED = 1223          # UAC 창에서 [아니요]
_COINIT_APARTMENTTHREADED = 0x2
_COINIT_DISABLE_OLE1DDE = 0x4
_WAIT_OBJECT_0 = 0

# 결과 (apply 의 첫 값)
SET, ALREADY, REFUSED, FAILED, UNSUPPORTED = "set", "already", "refused", "failed", "unsupported"


def _plain_host(host):
    """호스트 이름에 글자 · 숫자 · '-' · '.' · '_' 만 있는가 (IPv6 는 주소 모양). urlsplit 은 '"' · 빈칸 같은 글자도 호스트로 돌려준다 —
    그대로 reg.exe 인자(/d "…")에 들어가면 따옴표가 풀려 다른 인자가 끼어든다 (관리자 권한으로 도는 명령)."""
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False
    return all(c.isalnum() or c in "-._" for c in host)


def site_origin(url):
    """키오스크 주소 → 정책에 넣을 origin ('https://imaum-kiosk.chldo.ai'). 기본 포트는 빼고, 다른 포트는 붙인다.
    http(s) 가 아니거나 호스트가 없거나 호스트에 이상한 글자가 있으면 None."""
    try:
        u = urlsplit(str(url or "").strip())
        port = u.port
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname or not _plain_host(u.hostname):
        return None
    host = u.hostname
    if ":" in host:
        host = f"[{host}]"   # IPv6
    default = 443 if u.scheme == "https" else 80
    return f"{u.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _same(a, b):
    return str(a or "").strip().rstrip("/").lower() == str(b or "").strip().rstrip("/").lower()


def has_origin(values, origin):
    """정책 값들({이름: 값}) 가운데 origin 이 있으면 그 이름, 없으면 None."""
    for name, value in (values or {}).items():
        if _same(value, origin):
            return name
    return None


def next_slot(values):
    """비어 있는 가장 작은 번호 (1 부터, 문자열) — 크롬 목록 정책은 값 이름이 1, 2, 3 … 이다."""
    used = set()
    for name in (values or {}):
        try:
            used.add(int(str(name).strip()))
        except ValueError:
            pass
    n = 1
    while n in used:
        n += 1
    return str(n)


def plan(url, values):
    """(origin, 넣을 번호) — 이미 있으면 (origin, None). 쓸 수 없는 주소면 (None, None)."""
    origin = site_origin(url)
    if not origin:
        return None, None
    if has_origin(values, origin):
        return origin, None
    return origin, next_slot(values)


def _winreg():
    import winreg
    return winreg


def read_values(reg=None):
    """정책 키의 {값 이름: 값} — 키가 없으면 {}. 윈도우가 아니거나 못 읽으면 None. (읽기는 관리자 권한이 필요 없다)"""
    if reg is None:
        if os.name != "nt":
            return None
        reg = _winreg()
    access = reg.KEY_READ | getattr(reg, "KEY_WOW64_64KEY", 0)   # 32비트로 돌아도 크롬(64비트)이 읽는 쪽을 본다
    try:
        key = reg.OpenKey(reg.HKEY_LOCAL_MACHINE, POLICY_PATH, 0, access)
    except FileNotFoundError:
        return {}
    except OSError as e:
        logger.debug("크롬 카메라 정책을 읽지 못했습니다: %s", e)
        return None
    values = {}
    try:
        i = 0
        while True:
            try:
                name, value, _kind = reg.EnumValue(key, i)
            except OSError:
                break
            values[str(name)] = value
            i += 1
    finally:
        reg.CloseKey(key)
    return values


def status(url, reg=None):
    """True(지금 키오스크 origin 이 정책에 있음) · False(없음) · None(윈도우 아님 · 못 읽음 · 주소 없음)."""
    origin = site_origin(url)
    if not origin:
        return None
    values = read_values(reg)
    if values is None:
        return None
    return has_origin(values, origin) is not None


def reg_arguments(slot, origin):
    """reg.exe 인자 — 64비트 쪽 레지스트리에(/reg:64) 문자열 값 하나, 묻지 않고(/f)."""
    return f'add "HKLM\\{POLICY_PATH}" /v {slot} /t REG_SZ /d "{origin}" /f /reg:64'


def reg_exe_path():
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "reg.exe")


class _ShellExecuteInfo(ctypes.Structure):
    """shellapi.h SHELLEXECUTEINFOW — 64비트 112바이트."""
    _fields_ = [
        ("cbSize", ctypes.c_uint32), ("fMask", ctypes.c_uint32), ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_uint32), ("hIconOrMonitor", ctypes.c_void_p), ("hProcess", ctypes.c_void_p),
    ]


def run_elevated(exe, arguments, timeout_ms=REG_EXE_TIMEOUT_MS):
    """UAC 로 관리자 권한을 받아 exe 를 숨긴 창으로 돌리고 끝나기를 기다린다. (종료 코드 또는 None, 까닭 글).
    UAC 에서 [아니요] 면 (None, 'refused')."""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = ctypes.c_int
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int

    # ShellExecuteEx 는 셸 확장을 COM 으로 부를 수 있어 COM 을 먼저 켜 두라고 한다 (MS 문서) — 이 함수는 GUI 의 뒤 스레드에서 돈다
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_long
    com = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE) >= 0   # S_OK · S_FALSE
    try:
        return _shell_execute_and_wait(shell32, kernel32, exe, arguments, timeout_ms)
    finally:
        if com:
            ole32.CoUninitialize()


def _shell_execute_and_wait(shell32, kernel32, exe, arguments, timeout_ms):
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = arguments
    info.nShow = _SW_HIDE
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.get_last_error()
        if code == _ERROR_CANCELLED:
            return None, "refused"
        return None, f"실행하지 못함 (오류 {code})"
    if not info.hProcess:
        return None, "실행 결과를 알 수 없음"
    try:
        if kernel32.WaitForSingleObject(info.hProcess, timeout_ms) != _WAIT_OBJECT_0:
            return None, f"{timeout_ms // 1000}초 안에 끝나지 않음"
        code = ctypes.c_uint32(0)
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            return None, "종료 코드를 읽지 못함"
        return int(code.value), ""
    finally:
        kernel32.CloseHandle(info.hProcess)


def apply(url, reg=None, runner=None):
    """키오스크 주소의 origin 을 정책에 넣는다 (관리자 권한 — UAC). (결과, 글).

    결과: SET(넣음) · ALREADY(이미 있음) · REFUSED(UAC 거절) · FAILED · UNSUPPORTED(윈도우 아님 · 주소 없음).
    넣은 뒤 다시 읽어 정말 들어갔는지 본다. runner(exe, 인자) → (종료 코드, 까닭) — 시험은 가짜로."""
    origin = site_origin(url)
    if not origin:
        return UNSUPPORTED, "키오스크 주소가 없거나 http(s) 주소가 아닙니다"
    if reg is None and os.name != "nt":
        return UNSUPPORTED, "윈도우에서만 할 수 있습니다"
    values = read_values(reg)
    if values is None:
        # 못 읽으면 쓰지 않는다 — 빈 것으로 치고 쓰면 '1' 번에 있던 다른 사이트의 값을 덮어쓴다 (있던 값은 그대로가 약속)
        return FAILED, "지금 정책을 읽지 못해 있던 값을 지킬 수 없어 쓰지 않았습니다"
    origin, slot = plan(url, values)
    if slot is None:
        return ALREADY, origin
    runner = runner or run_elevated
    try:
        code, why = runner(reg_exe_path(), reg_arguments(slot, origin))
    except Exception as e:
        logger.warning("크롬 카메라 정책을 넣지 못했습니다: %s", e)
        return FAILED, str(e)
    if why == "refused":
        return REFUSED, origin
    if code != 0:
        return FAILED, why or f"reg.exe 종료 코드 {code}"
    if status(url, reg) is False:
        return FAILED, "넣었는데 다시 읽으니 없습니다"
    logger.info("크롬 카메라 정책: %s\\%s = %s", POLICY_PATH, slot, origin)
    return SET, origin
