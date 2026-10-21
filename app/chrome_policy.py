# -*- coding: utf-8 -*-
"""키오스크 크롬의 '로컬 네트워크 기기 찾기 · 연결' 허용 창을 미리 막는다 (B6).

크롬 142 부터 배포 주소(HTTPS) 사이트가 이 PC 의 이 프로그램(localhost)을 부르면 크롬이 허용할지 묻는다. 키오스크 화면에서
누가 [차단] 을 누르거나 아무도 안 누르면 그 키오스크의 인쇄가 이 프로그램으로 오지 않는다. 실행 옵션으로는 못 막고 크롬 정책
`LocalNetworkAccessAllowedForUrls` 에 사이트 주소를 넣어야 한다:

- 이 사용자 범위(HKCU) — 관리자 권한 없이 바로 넣는다. 크롬이 이 범위를 읽는지는 PC 마다 `chrome://policy` 로 확인
- 이 PC 전체(HKLM) — 문서에 나온 길. 관리자 권한이 필요해 윈도우가 [예] 를 묻는다 (reg import 를 관리자로 한 번)

이미 들어 있는 주소는 그대로 두고 더한다. 크롬은 정책이 바뀌면 다시 읽지만, 열려 있던 키오스크 화면은 다시 여는 것이 확실하다.
"""
import logging
import os
import tempfile
import time
import urllib.parse

logger = logging.getLogger(__name__)

POLICY_PATH = r"Software\Policies\Google\Chrome\LocalNetworkAccessAllowedForUrls"


def origin_of(url):
    """'https://photo.example.com/kiosk?x=1' → 'https://photo.example.com'. http(s) 가 아니거나 이 PC 자신이면 빈칸."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1"):
        return ""   # 이 PC 자신의 페이지 — 로컬끼리는 묻지 않는다
    netloc = host if parts.port is None else f"{host}:{parts.port}"
    return f"{parts.scheme}://{netloc}"


def origins(urls):
    out = []
    for url in urls:
        o = origin_of(url)
        if o and o not in out:
            out.append(o)
    return out


def _root(machine):
    import winreg

    return winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER


def read(machine=False, path=POLICY_PATH):
    """그 범위에 들어 있는 주소들 (값 이름 순). 없거나 못 읽으면 빈 목록."""
    try:
        import winreg

        with winreg.OpenKey(_root(machine), path, 0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as key:
            values = []
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                values.append((name, str(value)))
                i += 1
    except Exception:
        return []
    return [v for _, v in sorted(values, key=lambda nv: (len(nv[0]), nv[0]))]


def merged(existing, wanted):
    return [*existing, *[o for o in wanted if o not in existing]]


def write_user(wanted, path=POLICY_PATH):
    """이 사용자 범위에 넣는다 (관리자 권한 없이). 들어 있게 된 주소들."""
    import winreg

    values = merged(read(False, path), wanted)
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE) as key:
        for i, value in enumerate(values, start=1):
            winreg.SetValueEx(key, str(i), 0, winreg.REG_SZ, value)
    return values


def reg_file_text(values, path=POLICY_PATH):
    """reg import 로 이 PC 전체(HKLM)에 넣을 .reg 내용 (UTF-16 으로 쓴다)."""
    def esc(text):
        return text.replace("\\", "\\\\").replace('"', '\\"')

    lines = ["Windows Registry Editor Version 5.00", "", f"[HKEY_LOCAL_MACHINE\\{path}]"]
    lines += [f'"{i}"="{esc(v)}"' for i, v in enumerate(values, start=1)]
    return "\r\n".join(lines) + "\r\n"


def write_machine(wanted, path=POLICY_PATH, run_elevated=None):
    """이 PC 전체에 넣는다 — 윈도우가 관리자 [예] 를 묻는다. (됐는지, 사람에게 보일 말)."""
    values = merged(read(True, path), wanted)
    fd, reg_path = tempfile.mkstemp(prefix="coredot-chrome-", suffix=".reg")
    try:
        with os.fdopen(fd, "w", encoding="utf-16") as f:
            f.write(reg_file_text(values, path))
        code = (run_elevated or _run_elevated)(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                                                             "reg.exe"), f'import "{reg_path}"')
    finally:
        try:
            os.remove(reg_path)
        except OSError:
            pass
    if code is None:
        return False, "관리자 확인에서 [아니요] 를 눌러 이 PC 전체에는 넣지 못했습니다"
    if code != 0:
        return False, f"이 PC 전체에 넣지 못했습니다 (reg.exe 종료 코드 {code})"
    return all(v in read(True, path) for v in wanted), "이 PC 전체에 넣었습니다"


def _run_elevated(exe, params, timeout=60.0):
    """관리자로 한 번 실행하고 끝날 때까지 기다린다 — 종료 코드, 사람이 [아니요] 를 누르면 None."""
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


def describe():
    """화면에 보일 지금 상태 — (이 PC 전체 주소들, 이 사용자 주소들)."""
    return read(True), read(False)
