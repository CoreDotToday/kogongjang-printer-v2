# -*- coding: utf-8 -*-
"""방화벽 — **바꾸지 않고 읽기만** 한다. 다른 PC 가 이 PC 의 중앙 · 이 프로그램에 닿는지 보이고, 막혔으면 무엇을 누를지 안내한다.

윈도우는 처음 받기를 여는 프로그램마다 '액세스 허용' 을 스스로 묻는다 — 거기서 [허용] (보이면 공용 네트워크도 체크) 하면 된다.
[취소] 를 누르거나 지금 네트워크 종류(행사장 와이파이는 흔히 '공용')를 체크하지 않으면 그 프로그램을 막는 규칙이 생겨, 다른 키오스크
PC 가 아무 오류 없이 못 붙는다 — 그때는 윈도우 보안의 '앱이 방화벽을 통과하도록 허용' 에서 사람이 고친다 (`open_settings`).

예전엔 [방화벽 허용] 버튼이 관리자 PowerShell(-EncodedCommand)로 규칙을 바꾸고, 켤 때마다 숨긴 PowerShell 로 상태를 읽었다 — 다른 PC 의
디펜더가 그것을 '관리자 권한으로 윈도우 설정 변경' 으로 보고 프로그램을 꺼, 다시 켜지지 않았다 (현장 시험 2026-10-24). 사용자 결정:
바꾸는 기능은 빼고, 윈도우 · 크롬이 스스로 묻는 창에서 [허용] 만 누르게 한다. 상태는 윈도우 방화벽의 COM(HNetCfg.FwPolicy2)으로
이 프로그램 안에서 읽는다 — 관리자 권한도, 다른 프로그램(PowerShell)도 띄우지 않는다.

윈도우가 만드는 규칙은 **그 exe 의 경로 그대로**이고 네트워크 종류(개인 · 공용)마다 따로다 — 그래서 지금 도는 프로그램의 경로와 지금
네트워크 종류로 본다.
"""
import logging
import os
import subprocess
import sys

logger = logging.getLogger(__name__)

NET_FW_ACTION_BLOCK, NET_FW_ACTION_ALLOW = 0, 1
NET_FW_RULE_DIR_IN = 1
NETWORK_NAMES = {1: "도메인", 2: "개인", 4: "공용"}


def programs(folder):
    """받기를 여는 프로그램 경로 — 지금 도는 이 프로그램(onefile 이면 풀린 곳의 exe — 윈도우가 묻고 규칙을 만드는 것은 그것),
    옆 '중앙제어' 폴더의 central.exe (10-28 전 판까지는 바로 옆 — 아직 옮기지 못한 것도 본다)."""
    from .central_host import EXE_NAME, FOLDER_NAME

    out = []
    for path in (sys.executable, os.path.join(folder, FOLDER_NAME, EXE_NAME), os.path.join(folder, EXE_NAME)):
        path = os.path.abspath(path)
        name = os.path.basename(path).lower()
        if name in ("python.exe", "pythonw.exe"):
            continue   # 소스로 돌릴 때 — 파이썬 전체는 보지 않는다
        if os.path.exists(path) and path not in out:
            out.append(path)
    return out


def _same(a, b):
    return os.path.normcase(os.path.abspath(a or "")) == os.path.normcase(os.path.abspath(b or ""))


def read(policy, progs):
    """방화벽 정책(COM 또는 시험의 가짜)에서 — {firewall: 지금 네트워크에서 켜졌나, network: 이름, programs: {경로: allowed|blocked|none}}.

    막는 규칙이 허용 규칙보다 앞선다 (윈도우 방화벽 규칙). 지금 네트워크 종류에 걸린 규칙만 본다 — 개인만 허용하고 지금이 공용이면 막힘."""
    current = int(policy.CurrentProfileTypes)
    profiles = [p for p in NETWORK_NAMES if current & p]
    enabled = True
    try:
        enabled = any(bool(policy.FirewallEnabled(p)) for p in profiles) if profiles else True
    except Exception:
        pass
    found = {p: {"allow": False, "block": False} for p in progs}
    for rule in policy.Rules:
        try:
            if not rule.Enabled or int(rule.Direction) != NET_FW_RULE_DIR_IN or not (int(rule.Profiles) & current):
                continue
            app = rule.ApplicationName or ""
            for prog in progs:
                if _same(app, prog):
                    found[prog]["block" if int(rule.Action) == NET_FW_ACTION_BLOCK else "allow"] = True
        except Exception:
            continue
    states = {p: ("blocked" if f["block"] else "allowed" if f["allow"] else "none") for p, f in found.items()}
    return {"firewall": enabled, "network": " · ".join(NETWORK_NAMES[p] for p in profiles) or "알 수 없음",
            "programs": states}


def status(folder, policy=None):
    """지금 상태 (`read`) — 관리자 권한 없이, 이 프로그램 안에서 읽는다. 못 읽으면 None."""
    progs = programs(folder)
    if policy is not None:
        return read(policy, progs)
    if os.name != "nt":
        return None
    try:
        import pythoncom
        import win32com.client
    except ImportError as e:
        logger.warning("방화벽 상태를 읽지 못했습니다 (모듈 없음): %s", e)
        return None
    pythoncom.CoInitialize()
    try:
        fw = win32com.client.Dispatch("HNetCfg.FwPolicy2")
        try:
            return read(fw, progs)
        finally:
            del fw   # 규칙 · 정책 객체를 CoUninitialize 전에 놓는다
    except Exception as e:
        logger.warning("방화벽 상태를 읽지 못했습니다: %s", e)
        return None
    finally:
        pythoncom.CoUninitialize()


RED, GREEN, GRAY, AMBER = "#f44336", "#4CAF50", "gray", "#FFA726"
_FIX = ("[방화벽 설정 열기] → [설정 변경](관리자) → 목록에서 {who} 의 '{net}' 을 체크하세요 (목록에 없으면 [다른 앱 허용] 으로 그 exe 를 더함)")


def words(state, hosting=False):
    """버튼 옆에 보일 (말, 색). hosting = 이 PC 를 중앙으로 쓰는 중 — 그때는 중앙(central.exe)이 막히면 다른 키오스크 PC 가 아무
    오류 없이 못 붙으니 빨강. 키오스크 PC 에서 이 프로그램이 막히면 중앙을 저절로 찾지 못할 뿐(주소를 적으면 된다)이라 주황."""
    if state is None:
        return ("방화벽 상태를 읽지 못했습니다 — 다른 PC 가 이 PC 에 붙지 못하면 [방화벽 설정 열기] 에서 이 프로그램 · central 을 "
                "허용하세요"), GRAY
    if not state["firewall"]:
        return f"윈도우 방화벽이 꺼져 있습니다 ({state['network']} 네트워크) — 막지 않습니다", GRAY
    net = state["network"]
    progs = state["programs"]
    central = {p: s for p, s in progs.items() if os.path.basename(p).lower() == "central.exe"}
    mine = {p: s for p, s in progs.items() if p not in central}
    if hosting:
        if any(s == "blocked" for s in central.values()):
            return (f"윈도우 방화벽이 중앙(central.exe)을 막고 있습니다 ({net} 네트워크) — 다른 키오스크 PC 가 이 PC 에 붙지 못합니다. "
                    + _FIX.format(who="central", net=net)), RED
        if central and all(s == "allowed" for s in central.values()):
            return f"방화벽 허용됨 ({net} 네트워크) — 다른 키오스크 PC 가 이 PC 의 중앙에 닿습니다", GREEN
        return (f"중앙이 처음 켜질 때 윈도우가 '액세스 허용' 을 묻습니다 — [허용] 을 누르고, '{net}' 네트워크가 보이면 체크하세요"
                " ([취소] 하면 다른 키오스크 PC 가 못 붙습니다)"), GRAY
    if any(s == "blocked" for s in mine.values()):
        return (f"윈도우 방화벽이 이 프로그램을 막고 있습니다 ({net} 네트워크) — 같은 네트워크의 중앙을 저절로 찾지 못합니다. 위에 중앙 "
                "주소를 적으면 그대로 붙고, 저절로 찾게 하려면 " + _FIX.format(who="이 프로그램(프린터서버)", net=net)), AMBER
    if mine and all(s == "allowed" for s in mine.values()):
        return f"방화벽 허용됨 ({net} 네트워크) — 같은 네트워크의 중앙을 저절로 찾습니다", GREEN
    return ("윈도우가 처음 '액세스 허용' 을 물으면 [허용] 을 누르세요 (중앙을 저절로 찾는 데 씁니다 — [취소] 해도 중앙 주소를 적으면 "
            "됩니다)"), GRAY


def open_settings():
    """윈도우 보안의 '앱이 방화벽을 통과하도록 허용' 창을 연다 — 바꾸는 것은 사람이 (관리자 [설정 변경]). 열었으면 True."""
    try:
        subprocess.Popen(["control.exe", "/name", "Microsoft.WindowsFirewall", "/page", "pageConfigureApps"],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except OSError as e:
        logger.warning("방화벽 설정 창을 열지 못했습니다: %s", e)
        return False
