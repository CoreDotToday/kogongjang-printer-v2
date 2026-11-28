# -*- coding: utf-8 -*-
"""지금 인터넷이 Wi-Fi 로 나가는지 유선 LAN 으로 나가는지 (2026-11-27).

윈도우 크롬은 연결 종류를 사이트에 알려 주지 않아, 키오스크 사이트는 이 프로그램의 `GET /status` 로 읽는다.

판단: 기본 경로(0.0.0.0/0) 가운데 윈도우가 실제로 쓰는 것(경로 + 인터페이스 지표가 가장 작은 것)의 어댑터를 보고,
그 어댑터의 물리 매체(PhysicalMediaType)가 802.11 이면 Wi-Fi, 802.3 이면 유선 LAN 이다. 기본 경로가 없으면 끊김.
PowerShell 을 한 번 부르는 데 1초 남짓 걸리므로 결과를 잠시 기억한다 (CACHE_SECONDS).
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

WIFI, LAN, OTHER, OFFLINE, UNKNOWN = "wifi", "lan", "other", "offline", "unknown"
LABELS = {WIFI: "Wi-Fi", LAN: "유선 LAN", OTHER: "기타 연결", OFFLINE: "연결 없음", UNKNOWN: "알 수 없음"}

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
            return subprocess.run(list(args), capture_output=True, timeout=TIMEOUT_SECONDS).stdout.decode("utf-8", "replace")
        except Exception:
            return ""
    route = run("route", "-n", "get", "default")
    m = re.search(r"interface:\s*(\S+)", route)
    ports = run("networksetup", "-listallhardwareports")
    summary = run("ipconfig", "getsummary", m.group(1)) if m else ""
    return parse_mac(route, ports, summary)


def _run_powershell():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_SCRIPT],
                          capture_output=True, timeout=TIMEOUT_SECONDS, creationflags=flags)
    return done.stdout.decode("utf-8", errors="replace")


class Network:
    def __init__(self, run=_run_powershell, clock=time.monotonic, windows=None, read_mac=_read_mac, mac=None):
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

    def read(self):
        """지금 연결 (CACHE_SECONDS 동안은 기억한 값). 윈도우 · 맥이 아니면 unknown."""
        with self._lock:
            if self._last is not None and self._clock() - self._at < CACHE_SECONDS:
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
