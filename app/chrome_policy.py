# -*- coding: utf-8 -*-
"""키오스크 크롬의 '로컬 네트워크 기기 찾기 · 연결' 허용 창을 미리 막는다 (B6).

크롬 142 부터 배포 주소(HTTPS) 사이트가 이 PC 의 이 프로그램(localhost)을 부르면 크롬이 허용할지 묻는다. 키오스크 화면에서
누가 [차단] 을 누르거나 아무도 안 누르면 그 키오스크의 인쇄가 이 프로그램으로 오지 않는다. 실행 옵션으로는 못 막고 크롬 정책
`LocalNetworkAccessAllowedForUrls` 에 사이트 주소를 넣어야 한다:

- 이 사용자 범위(HKCU) — 관리자 권한 없이 바로 넣는다. 크롬이 이 범위를 읽는지는 PC 마다 `chrome://policy` 로 확인
- 이 PC 전체(HKLM) — 문서에 나온 길. 관리자 권한이 필요해 윈도우가 [예] 를 묻는다 (PowerShell 을 관리자로 한 번 — 스크립트는
  명령줄에 싣는다. 예전엔 .reg 파일을 사용자 임시 폴더에 두어, [예] 를 누르기 전까지 이 PC 의 다른 프로그램이 바꿔치기할 수 있었다)

크롬은 같은 정책이 HKLM 에 있으면 HKCU 를 보지 않는다 (effective) — 이 PC 전체에 다른 주소만 있으면 이 사용자 범위는 소용없다.

이미 들어 있는 주소는 그대로 두고 더한다. 크롬은 정책이 바뀌면 다시 읽지만, 열려 있던 키오스크 화면은 다시 여는 것이 확실하다.
"""
import logging
import urllib.parse

from . import elevate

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


def machine_script(values, path=POLICY_PATH):
    """관리자로 돌릴 PowerShell — HKLM 에 값 1..N 을 넣는다. 파일을 거치지 않는다 (명령줄에 실어 바꿔치기할 틈이 없다)."""
    lines = ["$ErrorActionPreference = 'Stop'", f"$p = {elevate.ps_quote('HKLM:' + chr(92) + path)}",
             "New-Item -Path $p -Force | Out-Null"]
    lines += [f"Set-ItemProperty -Path $p -Name {elevate.ps_quote(str(i))} -Value {elevate.ps_quote(v)} -Type String"
              for i, v in enumerate(values, start=1)]
    return "\r\n".join(lines)


def write_machine(wanted, path=POLICY_PATH, run_elevated=None):
    """이 PC 전체에 넣는다 — 윈도우가 관리자 [예] 를 묻는다. (됐는지, 사람에게 보일 말). 넣은 뒤 다시 읽어 확인한다."""
    values = merged(read(True, path), wanted)
    code = (run_elevated or elevate.run_elevated)(elevate.powershell_exe(), elevate.powershell_args(machine_script(values, path)))
    if code is None:
        return False, "관리자 확인에서 [아니요] 를 눌러 이 PC 전체에는 넣지 못했습니다"
    if code != 0:
        return False, f"이 PC 전체에 넣지 못했습니다 (종료 코드 {code})"
    if not all(v in read(True, path) for v in wanted):
        return False, "이 PC 전체에 넣었다는 답은 왔지만 다시 읽어 보니 들어 있지 않습니다 (보안 프로그램이 막았을 수 있습니다)"
    return True, "이 PC 전체에 넣었습니다"


def effective(machine, user, wanted):
    """크롬이 실제로 보는 것으로 — ('ok', 어디) · ('machine-other', '') 이 PC 전체에 다른 주소만 있어 이 사용자 범위는 소용없음 ·
    ('missing', '') 아직 없음. 크롬은 같은 정책이 HKLM 에 있으면 HKCU 를 합치지 않는다."""
    if not wanted:
        return "missing", ""
    if machine:
        return ("ok", "이 PC 전체") if all(o in machine for o in wanted) else ("machine-other", "")
    return ("ok", "이 사용자") if all(o in user for o in wanted) else ("missing", "")


def describe():
    """화면에 보일 지금 상태 — (이 PC 전체 주소들, 이 사용자 주소들)."""
    return read(True), read(False)
