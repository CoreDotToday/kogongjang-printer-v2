# -*- coding: utf-8 -*-
"""지금 인터넷이 Wi-Fi 로 나가는지 유선 LAN 으로 나가는지 (2026-11-27).

윈도우 크롬은 연결 종류를 사이트에 알려 주지 않아, 키오스크 사이트는 이 프로그램의 `GET /status` 로 읽는다.

판단: 기본 경로(0.0.0.0/0) 가운데 윈도우가 실제로 쓰는 것(경로 + 인터페이스 지표가 가장 작은 것)의 어댑터를 보고,
그 어댑터의 물리 매체(PhysicalMediaType)가 802.11 이면 Wi-Fi, 802.3 이면 유선 LAN 이다. 기본 경로가 없으면 끊김.
윈도우에서는 이 값을 WMI(root\\StandardCimv2)로 프로그램 안에서 읽는다 — PowerShell 을 띄우지 않는다(_read_wmi, 2026-11-30).
읽는 데 시간이 조금 걸리므로 결과를 잠시 기억한다 (CACHE_SECONDS).
"""
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

logger = logging.getLogger(__name__)

CACHE_SECONDS = 30.0
TIMEOUT_SECONDS = 15.0
#: 뒤 스레드 (api.start_monitors, 1.0.4 — 저사양 PC): PROBE_SECONDS 마다 이 PC 가 밖으로 나갈 때 쓰는 주소만 싸게 보고,
#: 바뀌었거나 FULL_SECONDS 가 지났을 때만 WMI 넷(경로 · 인터페이스 · 어댑터 · 프로필)을 읽는다. 예전엔 30초마다 WMI 넷.
PROBE_SECONDS = 15.0
FULL_SECONDS = 120.0
PROBE_TARGET = ("8.8.8.8", 53)   # UDP connect 만 한다 — 패킷은 나가지 않고, 윈도우가 고른 경로의 내 주소만 알 수 있다


def unknown():
    return {"type": UNKNOWN, "label": LABELS[UNKNOWN]}


def route_probe():
    """밖으로 나갈 때 쓰는 이 PC 의 주소 — 없으면(경로 없음 · 끊김) "". 패킷을 보내지 않고 OS 의 경로 표만 본다 (1ms 안쪽)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(PROBE_TARGET)
            return sock.getsockname()[0]
    except OSError:
        return ""

WIFI, LAN, OTHER, OFFLINE, UNKNOWN = "wifi", "lan", "other", "offline", "unknown"
LABELS = {WIFI: "Wi-Fi", LAN: "유선 LAN", OTHER: "기타 연결", OFFLINE: "연결 없음", UNKNOWN: "알 수 없음"}

# 예전(2026-11-27~30) PowerShell 판 — 지금은 쓰지 않고 같은 값을 _read_wmi 가 읽는다. 무엇을 보는지 적어 두려고 남긴다.
# 출력은 UTF-8 JSON 한 줄. 기본 경로가 없으면 {} 를 낸다
PS_SCRIPT = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$best = $null; $bestMetric = [int]::MaxValue
foreach ($r in @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue)) {
  $if = Get-NetIPInterface -InterfaceIndex $r.InterfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue
  if (-not $if -or $if.ConnectionState -ne 'Connected') { continue }
  $m = [int]$r.RouteMetric + [int]$if.InterfaceMetric
  if ($m -lt $bestMetric) { $best = $r; $bestMetric = $m }
}
if (-not $best) { '{}'; exit }
$a = Get-NetAdapter -InterfaceIndex $best.InterfaceIndex -ErrorAction SilentlyContinue
$p = Get-NetConnectionProfile -InterfaceIndex $best.InterfaceIndex -ErrorAction SilentlyContinue
[pscustomobject]@{
  adapter = "$($a.Name)"; media = "$($a.PhysicalMediaType)"; description = "$($a.InterfaceDescription)";
  profile = "$($p.Name)"; connectivity = "$($p.IPv4Connectivity)"
} | ConvertTo-Json -Compress
"""


def classify(media, description="", adapter=""):
    """어댑터 정보 → wifi / lan / other. 매체 이름을 먼저, 모르면 설명 · 이름으로."""
    media = (media or "").lower()
    if "802.11" in media or "wireless" in media:
        return WIFI
    if "802.3" in media:
        return LAN
    words = f"{description} {adapter}".lower()
    if any(w in words for w in ("wi-fi", "wifi", "wireless", "802.11", "wlan", "무선")):
        return WIFI
    if any(w in words for w in ("ethernet", "이더넷", "gbe", "lan")):
        return LAN
    return OTHER


def parse(output):
    """PowerShell 출력 → {type, label, adapter, ssid, internet}. 못 읽으면 type=unknown."""
    text = (output or "").strip()
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {"type": UNKNOWN, "label": LABELS[UNKNOWN]}
    if not data:
        return {"type": OFFLINE, "label": LABELS[OFFLINE], "internet": False}
    kind = classify(data.get("media"), data.get("description"), data.get("adapter"))
    out = {"type": kind, "label": LABELS[kind], "adapter": data.get("adapter") or "",
           "internet": (data.get("connectivity") or "").lower() == "internet"}
    if kind == WIFI and data.get("profile"):
        out["ssid"] = data["profile"]   # 무선이면 네트워크 프로필 이름이 곧 SSID 다
    return out


def parse_mac(route_out, ports_out, ssid_out=""):
    """맥: `route -n get default` · `networksetup -listallhardwareports` · `ipconfig getsummary <장치>` 출력 → 연결.
    기본 경로의 장치(en0 등)가 어느 하드웨어 포트(Wi-Fi · Ethernet · USB LAN …)인지로 가른다. 기본 경로가 없으면 연결 없음.
    SSID 는 최신 macOS 가 위치 권한 없이는 '<redacted>' 로 가려서 보통 빠진다."""
    m = re.search(r"interface:\s*(\S+)", route_out or "")
    if not m:
        return {"type": OFFLINE, "label": LABELS[OFFLINE], "internet": False}
    device = m.group(1)
    port = ""
    for block in re.split(r"\n\s*\n", ports_out or ""):
        name = re.search(r"Hardware Port:\s*(.+)", block)
        dev = re.search(r"Device:\s*(\S+)", block)
        if name and dev and dev.group(1) == device:
            port = name.group(1).strip()
            break
    low = port.lower()
    if "wi-fi" in low or "airport" in low or "wlan" in low:
        kind = WIFI
    elif "bridge" in low or "iphone" in low or "bluetooth" in low:
        kind = OTHER
    elif "ethernet" in low or "lan" in low:
        kind = LAN
    else:
        kind = OTHER
    out = {"type": kind, "label": LABELS[kind], "adapter": port or device, "internet": None}
    ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", ssid_out or "", re.M)
    if kind == WIFI and ssid and "redacted" not in ssid.group(1).lower():
        out["ssid"] = ssid.group(1).strip()
    return out


def _read_mac():
    def run(*args):
        try:
            return subprocess.run(list(args), capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS).stdout.decode("utf-8", "replace")
        except Exception:
            return ""
    route = run("route", "-n", "get", "default")
    m = re.search(r"interface:\s*(\S+)", route)
    ports = run("networksetup", "-listallhardwareports")
    summary = run("ipconfig", "getsummary", m.group(1)) if m else ""
    return parse_mac(route, ports, summary)


# MSFT_NetAdapter.NdisPhysicalMedium → PowerShell 의 PhysicalMediaType 글자 (classify 가 이 글자를 본다)
NDIS_MEDIUM = {0: "Unspecified", 1: "Wireless LAN", 2: "Cable Modem", 3: "Phone Line", 4: "Power Line", 5: "DSL",
               6: "Fibre Channel", 7: "1394", 8: "Wireless WAN", 9: "Native 802.11", 10: "BPLC", 11: "UWB",
               12: "WiMax", 13: "802.16", 14: "802.3", 15: "802.5", 16: "Irda", 17: "Wired WAN", 18: "Wired Connection Oriented WAN",
               19: "Other"}
# MSFT_NetConnectionProfile.IPv4Connectivity → PowerShell 글자
IPV4_CONNECTIVITY = {0: "Disconnected", 1: "NoTraffic", 2: "Subnet", 3: "LocalNetwork", 4: "Internet"}


def pick(routes, interfaces, adapters, profiles):
    """WMI 에서 읽은 줄들 → PS_SCRIPT 와 같은 모양의 dict. 기본 경로가 없으면 {}.
    routes: [{InterfaceIndex, RouteMetric}] (0.0.0.0/0 만), interfaces: [{InterfaceIndex, InterfaceMetric, ConnectionState}] (IPv4 만),
    adapters: [{InterfaceIndex, Name, InterfaceDescription, NdisPhysicalMedium}], profiles: [{InterfaceIndex, Name, IPv4Connectivity}]."""
    by_if = {int(i.get("InterfaceIndex") or -1): i for i in interfaces}
    best, best_metric = None, None
    for r in routes:
        idx = int(r.get("InterfaceIndex") or -1)
        itf = by_if.get(idx)
        if not itf or int(itf.get("ConnectionState") or 0) != 1:   # 1 = Connected
            continue
        metric = int(r.get("RouteMetric") or 0) + int(itf.get("InterfaceMetric") or 0)
        if best_metric is None or metric < best_metric:
            best, best_metric = idx, metric
    if best is None:
        return {}
    a = next((x for x in adapters if int(x.get("InterfaceIndex") or -1) == best), {})
    p = next((x for x in profiles if int(x.get("InterfaceIndex") or -1) == best), {})
    medium = a.get("NdisPhysicalMedium")
    return {
        "adapter": str(a.get("Name") or ""),
        "media": NDIS_MEDIUM.get(int(medium), "") if medium is not None else "",
        "description": str(a.get("InterfaceDescription") or ""),
        "profile": str(p.get("Name") or ""),
        "connectivity": IPV4_CONNECTIVITY.get(int(p.get("IPv4Connectivity") or 0), "") if p else "",
    }


def _read_wmi():
    """윈도우 관리 정보(WMI, root\\StandardCimv2)를 이 프로그램 안에서 읽는다 — PowerShell 을 띄우지 않는다 (2026-11-30).

    예전엔 PowerShell 을 숨겨 띄웠는데, ① 콘솔 없이 빌드된 앱(--windows-console-mode=attach)을 바탕화면에서 켜면
    표준 입력 핸들이 없어 띄우는 순간 "[WinError 6] 핸들이 잘못되었습니다" 로 늘 실패했고(현장 시험 2026-11-30),
    ② 서명 없는 프로그램이 숨긴 PowerShell 을 몇 분마다 띄우는 것은 디펜더가 의심한다(kiosk.py 크롬 찾기와 같은 까닭).
    읽는 값은 PS_SCRIPT 와 같다(Get-NetRoute · Get-NetIPInterface · Get-NetAdapter · Get-NetConnectionProfile 이 보는 같은 클래스)."""
    import pythoncom
    import win32com.client

    def rows(svc, query, fields):
        out = []
        for o in svc.ExecQuery(query):
            out.append({f: getattr(o, f, None) for f in fields})
        return out

    pythoncom.CoInitialize()   # 이 함수는 /status 를 받은 스레드에서 돈다 — 스레드마다 COM 을 연다
    try:
        svc = win32com.client.GetObject("winmgmts:root\\StandardCimv2")
        try:
            routes = rows(svc, "SELECT InterfaceIndex, RouteMetric FROM MSFT_NetRoute WHERE DestinationPrefix = '0.0.0.0/0'",
                          ("InterfaceIndex", "RouteMetric"))
            interfaces = rows(svc, "SELECT InterfaceIndex, InterfaceMetric, ConnectionState FROM MSFT_NetIPInterface WHERE AddressFamily = 2",
                              ("InterfaceIndex", "InterfaceMetric", "ConnectionState"))
            adapters = rows(svc, "SELECT InterfaceIndex, Name, InterfaceDescription, NdisPhysicalMedium FROM MSFT_NetAdapter",
                            ("InterfaceIndex", "Name", "InterfaceDescription", "NdisPhysicalMedium"))
            profiles = rows(svc, "SELECT InterfaceIndex, Name, IPv4Connectivity FROM MSFT_NetConnectionProfile",
                            ("InterfaceIndex", "Name", "IPv4Connectivity"))
            return json.dumps(pick(routes, interfaces, adapters, profiles), ensure_ascii=False)
        finally:
            del svc   # COM 객체를 CoUninitialize 전에 놓는다 (kiosk.py 와 같이)
    finally:
        pythoncom.CoUninitialize()


class Network:
    def __init__(self, run=_read_wmi, clock=time.monotonic, windows=None, read_mac=_read_mac, mac=None):
        self._run = run
        self._clock = clock
        self._windows = (os.name == "nt") if windows is None else windows
        self._read_mac = read_mac
        self._mac = (sys.platform == "darwin") if mac is None else mac   # 맥 — 개발 · 시험용 (2026-11-28)
        self._lock = threading.Lock()
        self._last = None
        self._at = None

    def cached(self):
        """기억한 값이 있는지 — 화면은 이것만 본다 (PowerShell 을 기다리지 않게)."""
        with self._lock:
            return self._last is not None

    def need_full_read(self, probe, last_probe, last_full_at):
        """뒤 스레드가 이번에 WMI 를 읽어야 하나 — 아직 값이 없거나 · 내 주소가 바뀌었거나(Wi-Fi ↔ 유선 · 끊김 · 다시 연결)
        · FULL_SECONDS 가 지났을 때."""
        if not self.cached() or last_full_at is None:
            return True
        if probe != last_probe:
            return True
        return self._clock() - last_full_at >= FULL_SECONDS

    def peek(self):
        """기억한 값 그대로 (오래됐어도) — 없으면 None. 화면(GUI 스레드)은 이것만 본다: read() 는 기억이 지났으면 그 자리에서
        WMI 를 읽어 1~수 초 걸린다 (새로 읽기는 api.start_monitors 의 뒤 스레드가 CACHE_SECONDS 마다 한다)."""
        with self._lock:
            return dict(self._last) if self._last is not None else None

    def read(self, stale_ok=False, fresh=False):
        """지금 연결 (CACHE_SECONDS 동안은 기억한 값). 윈도우 · 맥이 아니면 unknown. fresh: 기억을 보지 않고 새로 읽는다 (뒤 스레드).
        stale_ok: 기억한 값이 있으면 지났어도 그대로 (GET /status — 새로 읽기는 뒤 스레드가 CACHE_SECONDS 마다 한다.
        예전엔 기억이 막 지난 순간의 /status 가 그 자리에서 WMI 를 읽어 1~수 초 걸려, 3초 안에 답을 바라는 키오스크가 놓쳤다)."""
        with self._lock:
            if not fresh and self._last is not None and (stale_ok or self._clock() - self._at < CACHE_SECONDS):
                return dict(self._last)
        if self._mac and not self._windows:
            try:
                result = self._read_mac()
            except Exception as e:
                logger.warning("네트워크 종류를 읽지 못했습니다: %s", e)
                result = {"type": UNKNOWN, "label": LABELS[UNKNOWN]}
        elif not self._windows:
            result = {"type": UNKNOWN, "label": LABELS[UNKNOWN]}
        else:
            try:
                result = parse(self._run())
            except Exception as e:
                logger.warning("네트워크 종류를 읽지 못했습니다: %s", e)
                result = {"type": UNKNOWN, "label": LABELS[UNKNOWN]}
        with self._lock:
            self._last, self._at = result, self._clock()
        return dict(result)


network = Network()
