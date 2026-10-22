# -*- coding: utf-8 -*-
"""[방화벽 허용] — 다른 키오스크 PC 가 이 PC 의 중앙 · 이 프로그램에 닿게 윈도우 방화벽을 연다 (B6, 사용자 요청).

윈도우는 처음 듣는 프로그램마다 '액세스 허용' 을 묻는다. 거기서 [취소] 를 누르면 그 프로그램을 **막는** 규칙이 생기고, 막는 규칙은
허용 규칙보다 앞선다 — 다른 키오스크 PC 가 이 중앙에 붙지 못하는데 아무 오류도 안 뜬다. 이 버튼은 관리자 [예] 한 번으로:

1. 전에 이 버튼이 만든 규칙(그룹 CoreDotPrinter)을 지우고
2. 이 프로그램 · central.exe 를 막는 받기 규칙을 지운다 (이름이 같으면 옛 판 경로도 — [취소] 의 흔적)
3. 두 프로그램 + 포트(이 프로그램 · 중앙 TCP, 중앙 찾기 방송 UDP)를 모든 네트워크(공용 포함)에서 받게 허용한다
"""
import json
import logging
import os
import subprocess
import sys

from . import elevate

logger = logging.getLogger(__name__)

GROUP = "CoreDotPrinter"


def programs(folder):
    """허용할 프로그램 경로 — 지금 도는 이 프로그램(onefile 이면 풀린 곳과 받은 exe 둘 다), 옆의 central.exe."""
    out = []
    for path in (sys.executable, sys.argv[0] if sys.argv and sys.argv[0].lower().endswith(".exe") else "",
                 os.path.join(folder, "central.exe")):
        if not path:
            continue
        path = os.path.abspath(path)
        name = os.path.basename(path).lower()
        if name in ("python.exe", "pythonw.exe"):
            continue   # 소스로 돌릴 때 — 파이썬 전체를 열지 않는다 (포트 규칙으로 충분)
        if os.path.exists(path) and path not in out:
            out.append(path)
    return out


def _q(text):
    return elevate.ps_quote(text)


def _like(names):
    """'$_.Program -like '*\\central.exe' -or …' — 경로가 무엇이든 그 이름의 프로그램."""
    return " -or ".join("$_.Program -like " + _q("*\\" + n) for n in names)


def allow_script(progs, tcp_ports, udp_ports):
    """관리자로 돌릴 PowerShell — 위 1 · 2 · 3."""
    names = sorted({os.path.basename(p) for p in progs} | {"central.exe"})
    like = _like(names)
    lines = [
        "$ErrorActionPreference = 'Continue'",
        f"Get-NetFirewallRule -Group {_q(GROUP)} -ErrorAction SilentlyContinue | Remove-NetFirewallRule",
        # [취소] 로 생긴 막는 받기 규칙 — 같은 이름의 프로그램 (옛 판 경로 포함)
        f"Get-NetFirewallApplicationFilter | Where-Object {{ {like} }} | Get-NetFirewallRule | "
        "Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' } | Remove-NetFirewallRule",
    ]
    for p in progs:
        lines.append(f"New-NetFirewallRule -DisplayName {_q('CoreDotPrinter — ' + os.path.basename(p))} -Group {_q(GROUP)} "
                     f"-Direction Inbound -Action Allow -Program {_q(p)} -Profile Any | Out-Null")
    if tcp_ports:
        ports = ",".join(str(int(x)) for x in tcp_ports)
        lines.append(f"New-NetFirewallRule -DisplayName {_q('CoreDotPrinter — TCP ' + ports)} -Group {_q(GROUP)} "
                     f"-Direction Inbound -Action Allow -Protocol TCP -LocalPort {ports} -Profile Any | Out-Null")
    if udp_ports:
        ports = ",".join(str(int(x)) for x in udp_ports)
        lines.append(f"New-NetFirewallRule -DisplayName {_q('CoreDotPrinter — UDP ' + ports)} -Group {_q(GROUP)} "
                     f"-Direction Inbound -Action Allow -Protocol UDP -LocalPort {ports} -Profile Any | Out-Null")
    lines.append("exit 0")
    return "\r\n".join(lines)


def status_script(progs):
    names = sorted({os.path.basename(p) for p in progs} | {"central.exe"})
    like = _like(names)
    return "\r\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$allow = @(Get-NetFirewallRule -Group {_q(GROUP)} | Where-Object {{ $_.Enabled -eq 'True' }}).Count",
        f"$block = @(Get-NetFirewallApplicationFilter | Where-Object {{ {like} }} | Get-NetFirewallRule | "
        "Where-Object { $_.Action -eq 'Block' -and $_.Direction -eq 'Inbound' -and $_.Enabled -eq 'True' }).Count",
        "@{allow=$allow; block=$block} | ConvertTo-Json -Compress",
    ])


def status(folder, run=None):
    """지금 상태 {allow: 우리 허용 규칙 수, block: 막는 규칙 수} — 관리자 권한 없이 읽는다. 못 읽으면 None."""
    script = status_script(programs(folder))
    try:
        if run is None:
            out = subprocess.run([elevate.powershell_exe(), *elevate.powershell_args(script).split(" ")],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        else:
            out = run(script)
        data = json.loads((out or "").strip().splitlines()[-1])
        return {"allow": int(data.get("allow") or 0), "block": int(data.get("block") or 0)}
    except Exception as e:
        logger.debug("방화벽 상태를 읽지 못했습니다: %s", e)
        return None


def allow(folder, tcp_ports, udp_ports, run_elevated=None):
    """관리자 [예] 한 번으로 연다 — (됐는지, 사람에게 보일 말)."""
    progs = programs(folder)
    code = (run_elevated or elevate.run_elevated)(elevate.powershell_exe(),
                                                  elevate.powershell_args(allow_script(progs, tcp_ports, udp_ports)))
    if code is None:
        return False, "관리자 확인에서 [아니요] 를 눌러 방화벽을 열지 못했습니다"
    if code != 0:
        return False, f"방화벽을 열지 못했습니다 (종료 코드 {code})"
    # 스크립트는 늘 exit 0 — 방화벽 서비스가 꺼졌거나 보안 프로그램이 막으면 규칙이 안 바뀌어도 '열었습니다' 였다 (다시 점검의 리뷰)
    after = status(folder)
    if after is not None and after["block"]:
        return False, f"막는 규칙 {after['block']}개가 남았습니다 — 보안 프로그램(V3 등)이 방화벽을 관리하면 그쪽에서 이 프로그램을 허용하세요"
    if after is not None and not after["allow"]:
        return False, "허용 규칙이 만들어지지 않았습니다 — 윈도우 방화벽 서비스가 꺼져 있거나 보안 프로그램이 막았을 수 있습니다"
    return True, "방화벽을 열었습니다 — 다른 키오스크 PC 가 이 PC 에 닿습니다"
