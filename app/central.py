# -*- coding: utf-8 -*-
"""중앙제어 — 이 PC 의 프린터를 중앙 프린터앱(card_print 중앙 큐)에 맡긴다.

행사장에는 키오스크 PC 가 여러 대이고 프린터는 그 PC 들에 흩어져 꽂혀 있다. 중앙 PC 는 큐와
대시보드만 가진다. 이 모듈이 켜지면 이 프로그램이 **인쇄 대행**이 된다:

1. 몇 초마다 중앙에 "나는 PC `KIOSK1`, 프린터 A·B 가 있고 상태는 이렇다"를 알린다
   (`POST /agents/heartbeat`). 윈도우 인쇄 대기열의 작업 목록도 같이 — 중앙이 그걸 보고
   "카드가 나왔다"를 판단한다.
2. 중앙의 명령을 기다린다 (`GET /agents/{host}/poll`, 긴 폴링). `print` 가 오면 그 번호의 그림을
   중앙에서 받아(`GET /jobs/{no}/image`) 이 PC 의 인쇄 큐로 뽑고 결과를 돌려준다
   (`POST /agents/{host}/result`). `test-print` 는 프린터 이름이 적힌 식별용 한 장.
3. 키오스크 사이트가 이 PC 의 `/print-image` 로 보낸 카드는 **중앙 큐로 넘긴다** (`api.py` 가
   `forward_print` 를 부른다). 그래서 사이트는 예전처럼 `http://localhost:8000` 만 알면 된다.

**연결은 모두 이쪽 → 중앙**이다. 키오스크 PC 의 방화벽을 열 일이 없고 중앙에 이 PC 의 주소를
적어 둘 일도 없다. 중앙 주소조차 비워 두면 중앙의 UDP 방송(38000)을 듣고 스스로 찾는다.

인증은 **연결 번호**: 토큰이 없으면 4자리 번호를 만들어 화면에 띄우고 중앙에 알린다
(`/agents/pair/offer`). 운영자가 중앙 대시보드의 '키오스크 PC' 에서 이 PC 를 고르고 번호를 치면
이 PC 만의 토큰이 생기고(`/agents/pair/status`), config.json 에 저장돼 그 뒤로는 켜기만 하면 붙는다.
중앙이 연결을 해제하면(401) 토큰을 버리고 다시 번호를 띄운다.

이 모듈은 stdlib 만 쓴다. 윈도우 프린터를 만지는 부분은 `LocalPrinters` 에 모여 있고 그 안에서만
win32 를 늦게 import 하므로, 나머지(연결·페어링·명령 처리·전달)는 가짜 프린터로 어디서든 테스트된다.
"""
import collections
import datetime
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import os
import queue
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import VERSION, aliases, pin_join, safefile
from . import emergency  # noqa: E402  (비상용 줄 — 신호에 판, 답의 묶음)
from .image_cache import ImageCache

logger = logging.getLogger(__name__)

AGENT_VERSION = f"coredot-{VERSION}"
#: 이 프로그램이 하는 것 (판 · 기능 목록, tests/contract.json 의 coredotprinter 가운데 since 가 있는 것과 같아야 한다).
#: 개편 동안 판 번호를 올리지 않아 같은 2.10.6 이라도 기능이 다를 수 있다 — 중앙은 판 번호가 아니라 이것으로 지시를 가린다
CAPS = ("ack", "journal", "outbox", "forward-role", "result-stage", "cancel", "jobs-null", "journal-lost", "row-settings",
        "failed-stage", "clock", "caps", "pin-join", "job-id", "image-cache", "leave", "return-cards", "driver-dialog",
        "emergency-rows", "central-driver")
HEARTBEAT_SECONDS = 3.0
#: 중앙제어를 끈 뒤 보기 전용으로 상태를 묻다 실패하면 이만큼(초) 묻지 않는다 — 사이트의 상태 묻기를 붙잡지 않게 (개편 C-5)
READONLY_RETRY = 15.0
#: 넘긴 문서가 윈도우 대기열에서 빠졌는지 보는 간격(초) — 빠지면 3초를 기다리지 않고 곧바로 신호 (중앙이 '나옴' 을 바로 안다, D1-8)
BEAT_POLL = 0.5
#: 이만큼(초) 지나도 빠지지 않는 문서는 더 지켜보지 않는다 (걸림 · 꺼짐 — 3초 신호가 알린다)
WATCH_DOC_SECONDS = 600.0
#: 용지 목록은 바뀔 때 · 이만큼(초)마다만 신호에 싣는다 — 중앙(기능 papers-kept)이 지난 목록을 이어 쓴다 (중앙 개편 D1-9)
PAPERS_EVERY = 60.0
RETRY_SECONDS = 3.0
POLL_TIMEOUT = 25.0            # 중앙의 긴 폴링 상한과 같다 — 응답 대기는 이보다 조금 길게
PAIR_POLL_SECONDS = 3.0
PAIR_RENEW_SECONDS = 240.0     # 중앙의 번호 수명(300초)보다 먼저 새 번호
DISCOVERY_PORT = 38000
DISCOVERY_APP_ID = "card-print-central"
DISCOVERY_WAIT_SECONDS = 15.0
# 중앙의 지시를 이 PC 의 인쇄 큐에 넣은 뒤, 큐가 그 장을 **잡기**까지 기다리는 상한(초). 앞 작업(사이트가
# 직접 보낸 카드·템플릿 인쇄)에 막혀 못 잡으면 큐에서 빼고 실패로 알린다 — 중앙은 다른 프린터로 보낸다.
# 빼지 않고 실패만 알리면 나중에 큐가 그 장을 찍어 같은 카드가 두 장 나온다.
QUEUE_WAIT_SECONDS = 25.0
# 큐가 잡은 뒤 윈도우에 넘기기까지의 상한(초). 넘으면 실패로 돌리지 않고 넘긴 것으로 답한다 —
# 이미 그리기 시작한 장이라 거둘 수 없고, 실패라고 하면 중앙이 다른 프린터로 다시 보내 두 장이 된다
PRINT_WAIT_SECONDS = 300.0
FINISHED_KEEP = 50             # 신호에 싣는 "끝낸 명령" 수
RESULT_RETRY_SECONDS = 60.0    # 결과를 중앙에 알리는 것을 이만큼 계속 시도
FIELD_MAX = 64                 # 중앙의 source/name/ref 길이 상한
# 카드를 중앙에 넘길 때 기다리는 상한(초, 연결·보내기·답 각각). 사이트는 20초 기다리고 같은 열쇠로 한 번 더
# 보낸다 — 예전 60초는 그보다 길어, 사이트가 다시 보내는 사이 이 PC 도 직접 뽑아 한 장이 여러 장이 될 수 있었다
FORWARD_TIMEOUT = 12.0
WITHDRAW_KEEP = 200            # 중앙에 '내가 직접 뽑았다' 고 알릴 열쇠를 이만큼까지 들고 있는다
LOG_KEEP = 200                 # 중앙 로그 탭으로 보낼 경고를 이만큼까지 (넘치면 오래된 것부터)
LOG_PER_BEAT = 50              # 신호 한 번에 싣는 경고 수 (중앙의 상한)
STATUS_TEXT = {
    "off": "꺼짐",
    "finding": "중앙을 찾는 중",
    "joining": "연결 키로 붙는 중",
    "key": "연결 키 확인 필요",
    "blocked": "중앙에서 연결 해제됨 — 중앙의 [다시 허용] 필요",
    "locked": "잠김 — 틀린 키가 많음 (잠시 뒤 다시)",
    "unreachable": "중앙에 닿지 않음",
    "pairing": "연결 번호 대기",
    "connected": "연결됨",
    "disconnected": "연결 끊김",
    "fake": "중앙 확인 실패 — 가짜일 수 있어 다시 찾는 중",
}

# config.json 키
KEY_ENABLED = "central_enabled"
KEY_URL = "central_url"
KEY_HOST = "central_host"
KEY_ROLE = "central_role"
KEY_JOIN = "central_join_key"      # 중앙 PC 화면의 연결 키 (숫자 4자리, 예: 4821) — 넣으면 번호 없이 붙는다
KEY_DEVICE = "device_id"           # 이 PC 의 기기 ID — 같은 이름의 PC 가 둘이어도 중앙이 가린다
KEY_DEVICE_MACHINE = "device_machine"   # 그 기기 ID 를 만든 PC 의 지문 — 설정째 다른 PC 로 옮기면 다르다 (B6)
KEY_CENTRALS = "central_tokens"    # 붙었던 중앙마다 {id: {token, host, url}} — 행사장을 오가도 다시 붙이지 않게
# 중앙이 프린터 줄마다 적어 준 설정 {프린터 이름: {by, kind, kind_label, kind_paper_mm, kind_image_px, paper, offset, label}}.
# 중앙을 다른 PC 로 바꾸면 새 중앙이 신호의 printers[].row_settings 로 이것을 받아 같은 설정으로 시작한다 (B4)
KEY_ROW_SETTINGS = "central_rows"
#: 중앙의 '드라이버 설정' 으로 고른 설정 {프린터: DEVMODE base64} — 중앙의 지시로 그 프린터에 뽑을 때는 **이것만** 쓴다
#: (2.10.11, 사용자 결정 2026-10-28: 중앙제어를 쓰면 이 PC 의 프린터 줄 속성은 상관없다). 중앙의 용지 칸보다 먼저다.
#: 프린터 줄은 이 PC 가 혼자 뽑을 때(중앙제어 끔 · 중앙이 못 뽑음 · 돌려받은 장)만 쓴다
KEY_DRIVER = "central_driver_settings"
KEY_DRIVER_PAPER = "central_driver_papers"   # {프린터: 그 설정의 용지 {name, width_mm, height_mm, landscape}} — 중앙 화면에 알린다
KEY_HERE = "central_here"          # 이 PC 를 중앙으로 — 켜면 이 PC 에서 중앙(central.exe)을 함께 켜고 그 중앙에 붙는다
LOCAL_KEY_SECONDS = 30.0           # 이 PC 중앙의 연결 키를 이만큼마다 다시 묻는다 (키 바꾸기를 따라가게)
ROW_ASK_AGAIN = 30.0   # 중앙이 [줄로 만들기] 를 되풀이해 보내도 이만큼 안에는 한 번만 만든다 (화면이 줄을 쓰는 사이)

REDISCOVER_SECONDS = 45.0   # 저장된 주소에 이만큼 닿지 않으면 같은 네트워크에서 붙었던 중앙을 다시 찾는다
#: 중앙이 아니었던 · 가짜였던 주소를 방송에서 고르지 않는 시간(초). 끌 때까지 막으면, 그 주소를 나중에 진짜 중앙이 쓰게
#: 됐을 때(공유기가 IP 를 다시 줌 · 포트를 바꿔 켬) 방송으로만 찾는 PC 는 껐다 켤 때까지 붙지 못했다 (D2 검토).
#: 다시 묻는 것(/central/info)에는 키도 토큰도 싣지 않는다 — 가짜면 또 막을 뿐이다
BAD_URL_SECONDS = 600.0
JOIN_WRONG_WAIT = 30.0      # 키가 틀렸을 때 다시 묻기까지

# 프린터가 어디에 있나 — 중앙제어 탭에서 고른다
ROLE_AGENT = "agent"        # 이 PC 에: 이 PC 의 프린터를 중앙이 쓴다 (신호에 프린터를 싣고, 지시를 받아 인쇄)
ROLE_FORWARD = "forward"    # 중앙 PC 에: 사이트의 인쇄를 중앙으로 넘기기만 한다
ROLE_TEXT = {ROLE_AGENT: "프린터가 이 PC 에", ROLE_FORWARD: "프린터가 중앙 PC 에"}
SESSION_CHECK_SECONDS = 60.0   # 중앙의 구성(프린터가 어디 있나)을 이만큼마다 다시 묻는다


class CentralUnavailable(Exception):
    """중앙에 닿지 않았다 — 호출자는 이 PC 에서 바로 인쇄하는 쪽으로 돌아간다.

    maybe_received: 보내는 도중이나 답을 기다리다 끊겼다 — 중앙이 사실은 받아 두었을 수 있다.
    그러면 직접 뽑은 뒤 중앙에 '그 장은 내가 뽑았다' 고 알려 빼게 한다 (두 장이 나가지 않게).
    """

    def __init__(self, message="", maybe_received=False, no_printer=False):
        super().__init__(message)
        self.maybe_received = maybe_received
        self.no_printer = no_printer   # 중앙에 그 종류 프린터가 없다(503 no-printer) — 다시 보내도 같다


class CentralRefused(Exception):
    """중앙이 요청을 거절했다 (4xx) — 설정 문제라 바로 인쇄로 돌아가지 않고 그대로 알린다.
    reason: 중앙이 붙인 X-Central-Reason (before-reset = 초기화 전에 이미 받은 장)."""

    def __init__(self, status, detail, reason=""):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.reason = reason


class Printed(str):
    """윈도우에 넘긴 장 — 장부 문자열에 윈도우 인쇄 작업 ID 를 붙여 둔다 (결과에 job_id 로 싣는다)."""

    def __new__(cls, ledger, win_job):
        obj = super().__new__(cls, ledger)
        obj.win_job = win_job
        return obj


class StillSpooling(str):
    """윈도우에 넘기는 데 너무 오래 걸려 '넘긴 것' 으로 먼저 답한 장 — 장부 문자열에 이 PC 큐의 작업 id 를 붙여 둔다.
    끝났다(finished)는 기록은 이 PC 큐가 정말 넘긴 뒤에 남긴다."""

    def __new__(cls, ledger, job_id):
        obj = super().__new__(cls, ledger)
        obj.job_id = job_id
        return obj


# ── 순수 로직 ──────────────────────────────────

def machine_fingerprint():
    """이 PC 의 지문 — 윈도우 MachineGuid + PC 이름. 모르면 빈칸 (윈도우가 아님 · 읽지 못함 — 그때는 비교하지 않는다).

    config.json 이나 프로그램 폴더째 다른 PC 로 옮기면 기기 ID 가 따라가, 중앙이 두 PC 를 한 기기로 보고 이름 · 프린터
    지정을 넘겨줬다. 디스크 복제(sysprep 없이)는 MachineGuid 가 같지만 보통 PC 이름을 바꾸므로 이름도 섞는다."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
            guid = str(winreg.QueryValueEx(k, "MachineGuid")[0] or "")
    except Exception:
        return ""
    if not guid:
        return ""
    return hashlib.sha256(f"{guid}|{socket.gethostname()}".lower().encode("utf-8")).hexdigest()[:16]


def central_proof(secret, nonce, extra=""):
    """중앙의 서명 — HMAC-SHA256(secret, nonce[|extra]) (중앙 agents._sign 과 같은 규칙).
    키: extra = 닿은 주소, 토큰: extra = 'PC 이름|닿은 주소'."""
    msg = f"{nonce}|{extra}" if extra else nonce
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def _ip(text):
    try:
        ip = ipaddress.ip_address((text or "").split("%")[0])
    except ValueError:
        return None
    return (ip.ipv4_mapped or ip) if ip.version == 6 else ip


def addr_matches(target, addr):
    """중앙이 서명에 넣은 '요청이 닿은 주소'(ip:port, 중앙 쪽 소켓) 가 이 PC 가 찾아간 주소인가.

    서명을 옮겨 주는 가짜 막기 — 같은 네트워크의 기기가 이 PC 의 nonce 로 진짜 중앙에 물어 그 서명을 건네면 서명 자체는 맞다.
    하지만 진짜 중앙은 자기에게 닿은 주소(진짜 중앙의 주소)를 적어 서명하므로, 이 PC 가 찾아간 가짜의 주소와 다르다.
    이름으로 찾아갔으면(localhost · PC 이름) 그 이름을 풀어 본다.

    같은 PC 안(루프백 ↔ 루프백)은 포트가 달라도 된다 — 무선 시험의 고장 넣는 중계처럼 이 PC 안의 중계일 뿐이고, 이 PC 의 프로그램은
    이 PC 의 비밀(DPAPI, PC 범위)을 어차피 읽을 수 있어 막아 얻는 것이 없다."""
    if not addr:
        return False
    try:
        t = urllib.parse.urlsplit(target)
        want_host, want_port = (t.hostname or "").lower(), t.port or (443 if t.scheme == "https" else 80)
        a = urllib.parse.urlsplit("//" + addr)
        got_host, got_port = (a.hostname or "").lower(), a.port
    except ValueError:
        return False
    if not want_host or not got_host:
        return False
    port_ok = got_port is None or got_port == want_port
    if want_host == got_host and port_ok:
        return True
    got = _ip(got_host)
    if got is None:
        return False
    want = _ip(want_host)
    if want is not None:
        wanted = {want}
    else:
        try:
            wanted = {_ip(i[4][0]) for i in socket.getaddrinfo(want_host, want_port, proto=socket.IPPROTO_TCP)} - {None}
        except OSError:
            return False
    if got.is_loopback and wanted and all(w.is_loopback for w in wanted):
        return True
    return port_ok and got in wanted


def host_name_of(raw):
    """PC 이름을 중앙이 쓰는 모양으로 — 영문·숫자·-·_ 만, 32자 (중앙의 host_name_of 와 같은 규칙)."""
    return "".join(c for c in (raw or "") if c.isalnum() or c in "-_")[:32] or "pc"


def default_host():
    try:
        return host_name_of(socket.gethostname())
    except Exception:
        return "pc"


def normalize_url(text):
    """`192.168.0.10:8000` → `http://192.168.0.10:8000`. 비어 있으면 빈 문자열."""
    text = (text or "").strip().rstrip("/")
    if not text:
        return ""
    return text if "://" in text else "http://" + text


def new_pair_code():
    """화면에 띄울 4자리 — 0000 은 피한다 (눌러 놓고 안 바꾼 것처럼 보인다)."""
    while True:
        code = f"{secrets.randbelow(10000):04d}"
        if code != "0000":
            return code


def parse_beacon(data, sender_ip):
    """중앙의 방송이면 `http://ip:port`, 아니면 None."""
    try:
        info = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(info, dict) or info.get("app") != DISCOVERY_APP_ID:
        return None
    try:
        port = int(info.get("port") or 0)
    except (TypeError, ValueError):
        return None
    if not (0 < port < 65536):
        return None
    return f"http://{sender_ip}:{port}"


def parse_beacon_info(data, sender_ip):
    """중앙의 방송이면 {url, id, name}, 아니면 None. 중앙은 늘 ID 를 싣는다 — ID 가 없는 방송은 중앙이 아니다."""
    url = parse_beacon(data, sender_ip)
    if not url:
        return None
    info = json.loads(data.decode("utf-8"))
    central_id = str(info.get("id") or "")
    if not central_id:
        return None
    return {"url": url, "id": central_id, "name": str(info.get("name") or "")}


def normalize_join_key(text):
    """연결 키 — 숫자 4자리 ('12 34' · '12-34' → '1234'). 모양이 아니면 빈칸 (중앙과 같은 규칙, pin_join.normalize_pin).

    사용자 결정(2026-10-22): 'K7Q2-M9XA-3PTR' 같은 긴 키는 PC 마다 치기 힘들고 오래 걸린다 → 숫자 4자리. 키는 중앙에 보내지
    않는다 — 붙을 때 짝 맞추기(pin_join, SPAKE2)로 서로 같은 키를 아는지만 확인한다. 예전 꼴(영문 · 8 · 12글자)은 빈칸."""
    return pin_join.normalize_pin(text)


def pick_central(found, remembered=(), try_any=False):
    """들린 중앙들 중 붙을 곳 — 예전에 붙었던 중앙, 없으면 하나뿐일 때만.

    연결 키가 있으면(try_any) 여럿이어도 차례로 해 본다 — 키에는 중앙 ID 가 없지만, 짝 맞추기가 그 키의 중앙인지 가려 준다
    (아니면 그 주소를 빼고 다음). 키도 없이 중앙이 둘 이상 들리면 None — 아무 데나 붙지 않는다 (층마다 중앙이 있는 행사장).
    """
    known = next((f for f in found if f.get("id") and f["id"] in remembered), None)
    if known:
        return known
    urls = {f["url"] for f in found}
    if len(urls) == 1:
        return found[0]
    if try_any and found:
        return min(found, key=lambda f: f["url"])   # 늘 같은 차례로
    return None


def find_centrals(timeout, stop=None, port=None, settle=2.5):
    """timeout 초 동안 중앙의 방송을 모은다 → [{url, id, name}]. 첫 방송 뒤 settle 초 더 듣는다
    (여럿이 들리는 행사장에서 연결 키로 차례로 해 보려면 다 들어야 한다)."""
    port = DISCOVERY_PORT if port is None else port   # 기본값을 정의할 때 굳히지 않는다 — 포트를 바꾸면 따라가게
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("", port))
    except OSError as e:
        logger.warning("[중앙제어] 중앙 찾기 포트 %d 를 열 수 없습니다 (%s)", port, e)
        sock.close()
        return []
    sock.settimeout(0.3)
    deadline = time.monotonic() + timeout
    found = {}
    try:
        while time.monotonic() < deadline and not (stop and stop.is_set()):
            try:
                data, (ip, _port) = sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            info = parse_beacon_info(data, ip)
            if not info:
                continue
            found.setdefault(info["url"], info)
            if len(found) == 1:
                deadline = min(deadline, time.monotonic() + settle)
        return list(found.values())
    finally:
        sock.close()


def _fake_on():
    from . import fake_printers

    return fake_printers.active() is not None


def clean_row_settings(value):
    """중앙이 보낸 줄 설정을 아는 칸 · 아는 모양만 남겨 저장할 꼴로. 모양이 틀리면 None."""
    if not isinstance(value, dict):
        return None

    def text(key, limit):
        v = value.get(key)
        return v[:limit] if isinstance(v, str) else ""

    def pair(key, kind):
        v = value.get(key)
        if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v):
            return [kind(x) for x in v]
        return None

    return {"by": text("by", 16), "kind": text("kind", 32), "kind_label": text("kind_label", 32),
            "kind_paper_mm": pair("kind_paper_mm", float) or [], "kind_image_px": pair("kind_image_px", int) or [],
            "paper": text("paper", 64), "offset": pair("offset", int), "label": text("label", 40)}


def key_change_warning(old_key, new_key, current_central_id, waiting):
    """바꾸기 전 점검 — 키를 바꾸는데 보낼 줄에 장이 있으면 물을 말, 아니면 None.

    보낼 줄의 장은 지금 중앙에 보내려다 답을 못 받은 것이다 (받았을 수도 있다). 다른 중앙의 키면 그 장들은 새 중앙으로 보내지
    않고 '모름' 으로 남긴다 (_send_held — 옛 중앙이 이미 받아 뽑았으면 두 장이 되므로). 숫자 4자리 키에는 중앙 ID 가 없어
    같은 중앙의 새 키인지 미리 알 수 없다 — 장이 있으면 묻는다 (같은 중앙이면 그대로 보낸다). 붙은 중앙도 옛 키도 없었으면 묻지 않는다.
    """
    new = normalize_join_key(new_key)
    old = normalize_join_key(old_key)
    if not waiting or not new or new == old or not (old or current_central_id):
        return None
    where = f"지금 중앙({current_central_id})" if current_central_id else "지금 중앙"
    return (f"보낼 줄에 {waiting}장이 있습니다 — {where}으로 보내려다 답을 못 받은 장입니다.\n\n"
            "새 키가 다른 중앙의 키라면 이 장들은 그 중앙으로 보내지 않고 '나왔는지 모름' 으로 남깁니다 (옛 중앙이 이미 받아 "
            "뽑았으면 두 장이 되므로). 옛 중앙 대시보드에서 그 장들이 나왔는지 보고, 안 나온 장만 사이트에서 다시 인쇄하세요. "
            "같은 중앙에서 키만 바꾼 것이면 그대로 보냅니다.\n\n그래도 바꿀까요?")


def describe_row_settings(row):
    """'종류 포토카드 · 용지 4x6 · 보정 3,-2' — 로그 · 화면용."""
    parts = [f"종류 {row.get('kind_label') or row.get('kind')}" if row.get("kind") else "사용 안 함"]
    if row.get("paper"):
        parts.append(f"용지 {row['paper']}")
    if row.get("offset"):
        parts.append(f"보정 {row['offset'][0]},{row['offset'][1]}")
    if row.get("label"):
        parts.append(f"이름 {row['label']}")
    return " · ".join(parts)


def central_job_status(status):
    """중앙의 작업 상태 → 이 프로그램의 `/print-jobs` 상태 (queued / printing / done / error)."""
    if status == "completed":
        return "done"
    if status == "failed":
        return "error"
    if status in ("processing", "printing", "check"):
        return "printing"
    return "queued"


def multipart_parts(fields, file_field, filename, data, content_type="image/png"):
    """multipart/form-data 본문을 조각으로 — (content_type 헤더 값, [앞, 그림, 뒤], 길이).

    그림은 받은 그대로 한 조각이다 — 본문을 이어 붙이면 그림만큼(스티커 20MB+) 메모리를 한 번 더 쓴다 (중앙 개편 D1-9)."""
    boundary = "----coredot" + uuid.uuid4().hex
    out = io.BytesIO()
    for key, value in fields.items():
        if value is None or value == "":
            continue
        out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n".encode("utf-8"))
        out.write(str(value).encode("utf-8"))
        out.write(b"\r\n")
    safe_name = "".join(ch for ch in (filename or "card.png") if ch >= " " and ch != '"') or "card.png"
    out.write(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
              f"filename=\"{safe_name}\"\r\nContent-Type: {content_type}\r\n\r\n".encode("utf-8"))
    head = out.getvalue()
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return f"multipart/form-data; boundary={boundary}", [head, data, tail], len(head) + len(data) + len(tail)


# ── 중앙과 이야기하기 ─────────────────────────

class CentralClient:
    """중앙 프린터앱을 부르는 손잡이 — 이 PC 의 토큰(X-Agent-Token)으로. API 키는 없앴다 (중앙도 받지 않는다)."""

    def __init__(self, target, token="", timeout=30.0):
        self.target = normalize_url(target)
        self.token = token or ""
        self.timeout = timeout

    def _request(self, method, path, body=None, content_type="application/json", timeout=None, length=None):
        req = urllib.request.Request(self.target + path, data=body, method=method)
        if body is not None:
            req.add_header("Content-Type", content_type)
        if length is not None:
            req.add_header("Content-Length", str(length))   # 조각 본문 — 길이를 주지 않으면 chunked 로 간다
        if self.token:
            req.add_header("X-Agent-Token", self.token)
        return urllib.request.urlopen(req, timeout=timeout or self.timeout)

    def post_json(self, path, payload, timeout=None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with self._request("POST", path, body, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}

    def get_json(self, path, timeout=None):
        with self._request("GET", path, timeout=timeout) as r:
            if r.status == 204:
                return None
            raw = r.read()
        return json.loads(raw) if raw else None

    def download(self, path, timeout=None):
        with self._request("GET", path, timeout=timeout) as r:
            return r.read()

    def post_multipart(self, path, fields, file_field, filename, data, content_type="image/png", timeout=None):
        header, parts, length = multipart_parts(fields, file_field, filename, data, content_type)
        with self._request("POST", path, parts, content_type=header, timeout=timeout, length=length) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}


def _http_detail(exc):
    """HTTPError 의 본문에서 중앙이 적어 준 사유(detail)를 꺼낸다."""
    try:
        body = json.loads(exc.read().decode("utf-8", errors="replace"))
        detail = body.get("detail") if isinstance(body, dict) else None
        if isinstance(detail, str):
            return detail
        if detail:
            return json.dumps(detail, ensure_ascii=False)
    except Exception:
        pass
    return f"HTTP {exc.code}"


# ── 이 PC 의 프린터 (윈도우) ───────────────────

_PRINTER_STATUS_FLAGS = (
    (0x00000080, "offline", "프린터가 오프라인입니다 (전원·케이블 확인)"),
    (0x00000008, "error", "용지 걸림"),
    (0x00000010, "error", "용지(카드)가 없습니다"),
    (0x00400000, "error", "덮개가 열려 있습니다"),
    (0x00000002, "error", "프린터 오류"),
    (0x00000001, "paused", "프린터가 일시 중지 상태입니다"),
    (0x00000200, "busy", "인쇄 중"),
)


def central_driver(config_get, printer):
    """중앙의 '드라이버 설정' 으로 그 프린터에 고른 설정 (DEVMODE bytes). 없거나 깨졌으면 None."""
    from . import devmode

    stored = (config_get(KEY_DRIVER, {}) or {}).get(printer)
    return devmode.decode(stored) if isinstance(stored, str) and stored else None


def keep_central_driver(config, printer, blob, paper):
    """중앙의 '드라이버 설정' 으로 고른 설정을 그 프린터에 저장한다 (이 PC 의 프린터 줄과 따로)."""
    from . import devmode

    settings = dict(config.get(KEY_DRIVER, {}) or {})
    papers = dict(config.get(KEY_DRIVER_PAPER, {}) or {})
    settings[printer] = devmode.encode(blob)
    papers[printer] = {k: paper[k] for k in ("name", "width_mm", "height_mm", "landscape") if k in paper} \
        if isinstance(paper, dict) else {}
    config.set(KEY_DRIVER, settings)
    config.set(KEY_DRIVER_PAPER, papers)


def forget_central_driver(config, printer):
    """중앙의 '드라이버 설정 지우기' — 그 프린터는 다시 윈도우 기본 설정 + 용지 칸으로. 지운 것이 있었나."""
    settings = dict(config.get(KEY_DRIVER, {}) or {})
    papers = dict(config.get(KEY_DRIVER_PAPER, {}) or {})
    had = settings.pop(printer, None) is not None
    papers.pop(printer, None)
    config.set(KEY_DRIVER, settings)
    config.set(KEY_DRIVER_PAPER, papers)
    return had


def mark_configured(entries, rows):
    """보고할 프린터마다 '이 PC 에서 쓰려고 설정해 둔 것인지'와 그 별칭을 붙인다.

    중앙은 이 표시로 그 PC 의 프린터 중 쓰는 것만 앞에 보이고(OneNote·PDF 같은 것은 접어 둔다),
    별칭이 종류 이름(포토카드 · 스티커 …)과 같으면 그 종류로 저절로 지정한다 — 중앙에서 다시 고르지 않게.

    프린터 줄에 **용지를 정해 두었으면 그 용지**를 알린다 (윈도우 기본 용지가 아니라 이 프로그램이 실제로 찍는 용지).
    중앙은 그 크기로 종류를 고른다 (10×15cm → 포토카드) — 키오스크 사이트가 용지 크기로 프린터를 찾는 것과 같은 기준.
    """
    for item in entries:
        mine = [r for r in rows if r.get("printer") == item.get("name")]
        item["configured"] = bool(mine)
        item["alias"] = next((aliases.primary_alias(r) for r in mine if aliases.primary_alias(r)), "")
        paper = next((r["paper"] for r in mine if r.get("devmode") and isinstance(r.get("paper"), dict)
                      and r["paper"].get("width_mm") and r["paper"].get("height_mm")), None)
        if paper:
            item["paper"] = {"name": paper.get("name", ""), "width_mm": paper["width_mm"], "height_mm": paper["height_mm"]}
    return entries


class LocalPrinters:
    """윈도우 프린터 쪽 — 보고(목록·상태·대기열·용지)와 인쇄. 인쇄는 이 프로그램의 큐(`jobs`)를 탄다.

    submit / get_job 은 `app.api.jobs` 의 것을 받는다 (순환 import 를 피하려고 주입).
    """

    def __init__(self, submit, get_job, config_get, cancel=None):
        self.submit = submit
        self.get_job = get_job
        self.config_get = config_get
        self.cancel = cancel or (lambda job_id: False)
        self._papers_cache = {}   # 프린터 → (시각, 용지 목록)
        self._paper_cache = {}    # 프린터 → (시각, 지금 기본 용지) — 3초마다 드라이버를 깨우지 않게
        self._driver_papers = {}  # (프린터, 설정 지문) → 중앙 드라이버 설정의 용지 — 용지를 함께 적지 않은 예전(≤2.10.10) 설정

    # -- 보고 --------------------------------------------------------------
    def report(self):
        from . import aliases, devmode, fake_printers, printing, usbport

        spool = fake_printers.active()
        if spool is not None:
            # 가짜 프린터(부하 시험) — 상태 · 대기열은 가짜 대기열에서. 프린터가 없는 PC 에서도 되게 '가짜 프린터 1 · 2' 를 더한다
            names = [e["name"] for e in printing.get_available_printers()]
            names += [n for n in fake_printers.NAMES if n not in names]
            # 가짜 이름에는 용지를 싣지 않는다 — 중앙이 용지 크기로 포토카드에 저절로 지정해, 행사 중이면 진짜 손님 카드가 가짜로
            # 갔다 (다시 점검의 리뷰). 부하 시험에서는 대시보드에서 종류를 직접 고른다
            out = [{"name": n, "status": spool.status(n), "jobs": spool.jobs(n),
                    "paper": None if n in fake_printers.NAMES else self._current_paper(n, devmode),
                    "papers": self.papers(n)} for n in names]
            out = mark_configured(out, aliases.load_rows(self.config_get))
            for e in out:
                if e["name"] in fake_printers.NAMES:
                    e["configured"], e["alias"] = True, e["name"]
                e["central_driver"] = self.central_driver_paper(e["name"])
            return out
        presence = usbport.usb_port_presence()
        out = []
        for entry in printing.get_available_printers():
            name = entry["name"]
            out.append({
                "name": name,
                "status": self._status(name, presence),
                "jobs": self._jobs(name),
                "paper": self._current_paper(name, devmode),
                "papers": self.papers(name),
                # 드라이버 이름 — 중앙이 넘기기만 하는 PC 에 비상용 줄로 보낸다 (같은 프린터를 옮겨 꽂았나를 이것으로, 16-12)
                "driver": printing.driver_name(name),
                # 중앙의 '드라이버 설정' 으로 고른 것의 용지 (없으면 None) — 중앙 화면이 무엇으로 찍는지 보인다 (2.10.11)
                "central_driver": self.central_driver_paper(name),
            })
        return mark_configured(out, aliases.load_rows(self.config_get))

    def _status(self, name, presence):
        import win32print

        from . import usbport

        result = {"state": "unknown", "detail": "", "queued": 0}
        try:
            handle = win32print.OpenPrinter(name)
            try:
                info = win32print.GetPrinter(handle, 2)
            finally:
                win32print.ClosePrinter(handle)
        except Exception as e:
            result.update(state="offline", detail=f"프린터를 열 수 없습니다 ({e})")
            return result
        result["queued"] = int(info.get("cJobs", 0) or 0)
        if usbport.is_disconnected(info.get("pPortName"), presence):
            result.update(state="disconnected", detail="연결 안 됨 (이 PC 에 꽂혀 있지 않습니다)")
            return result
        if int(info.get("Attributes", 0) or 0) & 0x00000400:   # WORK_OFFLINE
            result.update(state="offline", detail="프린터가 오프라인입니다 (전원·케이블 확인)")
            return result
        status = int(info.get("Status", 0) or 0)
        result["state"] = "ready"
        for bit, state, detail in _PRINTER_STATUS_FLAGS:
            if status & bit:
                result.update(state=state, detail=detail)
                break
        return result

    def queue_docs(self, name):
        """그 프린터의 윈도우 대기열에 있는 문서 이름들 (가짜 프린터면 가짜 대기열). 못 읽으면 None."""
        from . import fake_printers

        spool = fake_printers.active()
        jobs = spool.jobs(name) if spool is not None else self._jobs(name)
        return None if jobs is None else {str(j.get("doc", "")) for j in jobs}

    @staticmethod
    def _jobs(name):
        """윈도우 대기열의 작업들 `{doc, status}` — 중앙이 "그 카드가 나왔는가"를 판단하는 근거. 해석하지 않고 날것."""
        import win32print

        try:
            handle = win32print.OpenPrinter(name)
            try:
                jobs = win32print.EnumJobs(handle, 0, 999, 1) or []
            finally:
                win32print.ClosePrinter(handle)
        except Exception:
            return None   # 못 읽었다 — 빈 목록이면 중앙이 넘긴 장을 모두 '나왔다' 로 읽는다
        # id = 윈도우 인쇄 작업 ID — 문서 이름을 바꾸는 드라이버에서도 중앙이 그 장을 따라간다
        return [{"doc": str(j.get("pDocument", "")), "status": int(j.get("Status", 0) or 0), "id": int(j.get("JobId", 0) or 0)}
                for j in jobs]

    def _current_paper(self, name, devmode):
        """드라이버의 지금 기본 용지 (60초 캐시). paper_info 는 드라이버를 깨워 프린터마다 수백 ms —
        3초마다 신호를 보내는데 꺼진 네트워크 프린터에서 수 초씩 멈추면 중앙이 이 PC 를 '끊김'으로 본다."""
        hit = self._paper_cache.get(name)
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        info = devmode.paper_info(name)
        paper = {"name": info.get("name", ""), "width_mm": info["width_mm"], "height_mm": info["height_mm"]} if info else {}
        self._paper_cache[name] = (time.monotonic(), paper)
        return paper

    def papers(self, name):
        """드라이버가 아는 용지들 `[{name, id, width_mm, height_mm}]` (60초 캐시). 못 읽으면 빈 목록."""
        from . import fake_printers

        if fake_printers.active() is not None and name in fake_printers.NAMES:
            return [dict(p) for p in fake_printers.PAPERS]
        hit = self._papers_cache.get(name)
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        papers = []
        try:
            import win32print

            handle = win32print.OpenPrinter(name)
            try:
                port = str(win32print.GetPrinter(handle, 2).get("pPortName") or "")
            finally:
                win32print.ClosePrinter(handle)
            names = win32print.DeviceCapabilities(name, port, 16) or []    # DC_PAPERNAMES
            ids = win32print.DeviceCapabilities(name, port, 2) or []       # DC_PAPERS
            sizes = win32print.DeviceCapabilities(name, port, 3) or []     # DC_PAPERSIZE
            for i, paper_name in enumerate(names):
                size = sizes[i] if i < len(sizes) else {}
                papers.append({
                    "name": str(paper_name).strip(),
                    "id": int(ids[i]) if i < len(ids) else 0,
                    "width_mm": round(float(size.get("x", 0)) / 10, 1),
                    "height_mm": round(float(size.get("y", 0)) / 10, 1),
                })
        except Exception as e:
            logger.debug("용지 목록 조회 실패 (%s): %s", name, e)
            papers = []
        self._papers_cache[name] = (time.monotonic(), papers)
        return papers

    # -- 인쇄 --------------------------------------------------------------
    def devmode_for(self, printer, paper):
        """중앙의 지시로 뽑을 때 쓸 드라이버 설정 — 정하는 곳은 중앙 하나다 (2.10.11, 사용자 결정 2026-10-28).

        1. 중앙의 '드라이버 설정' 으로 고른 설정이 있으면 **그것 그대로** — 용지 칸(paper)보다 먼저다
        2. 없으면 윈도우 기본 설정에, 중앙의 용지 칸에서 고른 용지(paper)가 있으면 그 용지만 바꿔서
        3. 둘 다 없으면 윈도우 기본 설정 (None)

        이 PC 의 프린터 줄 속성은 보지 않는다 — 예전엔 줄 속성 위에 용지 칸이 덮어 '드라이버 창에서 고른 용지가 안 먹는다' 가
        났다 (현장 2026-10-24). 줄은 이 PC 가 혼자 뽑을 때만 쓴다.
        """
        from . import devmode, fake_printers

        if fake_printers.active() is not None and printer in fake_printers.NAMES:
            if paper and paper not in {p["name"] for p in fake_printers.PAPERS}:
                raise ValueError(f"가짜 프린터에 {paper!r} 용지가 없습니다")
            return None   # 가짜 프린터 — 드라이버가 없다
        blob = central_driver(self.config_get, printer)
        if blob:
            base = devmode.validated(printer, blob)
            if base is not None:
                return base
            logger.warning("[중앙제어] %s 의 드라이버 설정을 지금 드라이버에서 쓸 수 없어 %s 찍습니다 — 중앙 대시보드에서 "
                           "드라이버 설정을 다시 고르세요", printer, "용지 칸의 용지로" if paper else "윈도우 기본 설정으로")
        if not paper:
            return None
        match = next((p for p in self.papers(printer) if p["name"] == paper), None)
        if match is None:
            raise ValueError(f"프린터 {printer!r} 드라이버에 {paper!r} 용지가 없습니다 — 중앙 대시보드에서 다시 고르세요")
        return devmode.with_paper(devmode.default_devmode(printer), match["id"], paper)

    def central_driver_paper(self, printer):
        """중앙의 드라이버 설정이 있으면 그 용지 {name, width_mm, height_mm, landscape} (모르면 빈 dict), 없으면 None.
        중앙 화면이 '드라이버 설정: 10×15 · 세로' 로 보인다."""
        from . import devmode

        stored = (self.config_get(KEY_DRIVER, {}) or {}).get(printer)
        if not (isinstance(stored, str) and stored):
            return None
        kept = (self.config_get(KEY_DRIVER_PAPER, {}) or {}).get(printer)
        if not isinstance(kept, dict):
            key = (printer, hash(stored))
            if key not in self._driver_papers:
                try:
                    self._driver_papers[key] = devmode.paper_info(printer, devmode.decode(stored)) or {}
                except Exception:
                    self._driver_papers[key] = {}
            kept = self._driver_papers[key]
        return {k: kept[k] for k in ("name", "width_mm", "height_mm", "landscape") if k in kept}

    def cancel_document(self, printer, title):
        """그 프린터의 윈도우 대기열에서 문서 이름이 title 인 작업을 지운다. 지운 수."""
        from . import fake_printers

        spool = fake_printers.active()
        if spool is not None:
            return spool.cancel(printer, title)
        import win32print

        n = 0
        # 이 프로그램이 넣은 작업만 지우므로 '사용' 권한이면 된다 (관리자 권한이 없는 키오스크 PC 에서 거부되지 않게)
        handle = win32print.OpenPrinter(printer, {"DesiredAccess": win32print.PRINTER_ACCESS_USE})
        try:
            for job in win32print.EnumJobs(handle, 0, 999, 1) or []:
                if str(job.get("pDocument") or "") == title:
                    win32print.SetJob(handle, job["JobId"], 0, None, win32print.JOB_CONTROL_DELETE)
                    n += 1
        finally:
            win32print.ClosePrinter(handle)
        return n

    def print_file(self, path, printer, title, paper="", offset=None,
                   queue_wait=QUEUE_WAIT_SECONDS, wait=PRINT_WAIT_SECONDS):
        """이 PC 의 인쇄 큐로 넣고 윈도우에 넘어갈 때까지 기다린다. 결과 문자열은 중앙 장부의 모양.

        파일은 큐에 들어가는 순간 큐의 것이다(인쇄 뒤 큐가 지운다). 큐에 넣기 전에 실패하면 여기서 지운다.
        큐가 앞 작업에 막혀 queue_wait 안에 그 장을 잡지 못하면 큐에서 빼고 실패로 알린다 — 빼지 않고
        실패만 알리면 중앙이 다른 프린터로 보낸 뒤 이 큐가 나중에 찍어 같은 카드가 두 장 나온다.
        """
        try:
            blob = self.devmode_for(printer, paper)
            from . import printing

            if _pages(path) > 1 and not printing.supports_duplex(printer, blob):
                # 양면 카드(두 쪽짜리)를 양면을 못 하는 프린터로 — 찍으면 뒷면이 다음 카드 한 장에 찍혀 버려진다.
                # 큐에 넣기 전이라 안 나온 것이 확실하다 — 중앙이 양면이 되는 다른 프린터로 보낼 수 있다
                raise RuntimeError(f"{printer} 는 양면 인쇄를 할 수 없습니다 — 양면 카드(앞 · 뒤 두 쪽)는 양면 프린터로")
            job_id = self.submit(path, printer, filename=title, devmode_blob=blob, offset=offset)
        except Exception as e:
            _remove_quietly(path)
            raise NotSpooled(f"{type(e).__name__}: {e}") from e
        ledger = f"gdi -> {printer}|doc={title}|printer={printer}"
        started = time.monotonic()
        while True:
            job = self.get_job(job_id)
            if job is None:
                raise RuntimeError("인쇄 작업이 사라졌습니다")
            if job["status"] == "done":
                return Printed(ledger, job.get("win_job"))
            if job["status"] == "error":
                if job.get("error") == __import__("app.jobs", fromlist=["x"]).CANCELLED_MESSAGE:
                    raise NotSpooled("앱 종료로 이 PC 의 큐에서 취소됐습니다 — 윈도우에 넘기기 전이라 다시 보내도 됩니다")
                raise RuntimeError(job.get("error") or "인쇄 실패")
            waited = time.monotonic() - started
            if job["status"] == "queued" and waited > queue_wait and self.cancel(job_id):
                raise NotSpooled(f"{queue_wait:.0f}초 동안 이 PC 의 인쇄 큐가 앞 작업에 막혀 있어 뺐습니다 — 다른 프린터로")
            if waited > wait:
                # 이미 그리고 있는 장 — 거둘 수 없다. 넘긴 것으로 답하되 '끝냈다' 는 이 PC 큐가 정말 넘긴 뒤에 적는다.
                # 예전엔 바로 끝냈다고 적어, 아직 윈도우 대기열에 없는 장을 중앙이 '나왔다' 로 읽었다 (누락)
                logger.warning("[중앙제어] %s 가 %.0f초째 인쇄 중 — 넘긴 것으로 답하고 끝까지 지켜봅니다", title, waited)
                return StillSpooling(ledger, job_id)
            time.sleep(0.2)

    @staticmethod
    def test_page(printer, alias=""):
        """프린터 이름을 크게 찍은 식별용 한 장 — 같은 기종 여러 대를 구분하려고. 임시 파일 경로."""
        from datetime import datetime

        from PIL import Image, ImageDraw, ImageFont

        dpi = 300
        w, h = int(86 / 25.4 * dpi), int(54 / 25.4 * dpi)
        img = Image.new("RGB", (w, h), "white")
        draw = ImageDraw.Draw(img)
        draw.rectangle([12, 12, w - 12, h - 12], outline="#888888", width=3)

        def font(size):
            for candidate in ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/arial.ttf"):
                if os.path.exists(candidate):
                    return ImageFont.truetype(candidate, size)
            return ImageFont.load_default()

        def fit(text, start):
            size = start
            while size > 28:
                f = font(size)
                if draw.textlength(text, font=f) <= w - 140:
                    return f
                size -= 4
            return font(28)

        y = 70
        f = fit(printer, 76)
        draw.text((70, y), printer, fill="black", font=f)
        y += f.size + 24
        if alias:
            f = fit(alias, 64)
            draw.text((70, y), alias, fill="#3730a3", font=f)
        stamp = datetime.now().strftime("시험 인쇄 · %m-%d %H:%M")
        draw.text((70, h - 70 - 34), stamp, fill="#888888", font=font(34))
        fd, path = tempfile.mkstemp(prefix="printer-test-", suffix=".png")
        os.close(fd)
        img.save(path, dpi=(dpi, dpi))
        return path


# ── 중앙제어 본체 ──────────────────────────────

class CentralLink:
    """중앙과의 연결 하나 — GUI 가 켜고 끈다. 상태는 `state`, 화면에 보일 번호는 `code`.

    printers: LocalPrinters (또는 시험용 가짜 — report / print_file / test_page 만 있으면 된다).
    on_event(kind, value): GUI 콜백 — "state"(상태 이름) / "code"(번호 또는 "") / "url"(찾은 주소).
    client_factory: 시험용 — CentralClient 대신 쓸 것.
    """

    def __init__(self, config, printers, on_event=None, client_factory=CentralClient):
        self.config = config
        self.printers = printers
        self.on_event = on_event or (lambda kind, value: None)
        self.client_factory = client_factory
        # 이 PC 의 이름 — 설정에 적어 둔 것(KEY_HOST), 없으면 윈도우 이름. 중앙이 '-2' 를 붙여 준 이름은 그 중앙에서만 쓴다
        self.base_host = host_name_of(config.get(KEY_HOST, "") or "") if config.get(KEY_HOST, "") else default_host()
        self.host = self.base_host
        self._bad_urls = {}             # 중앙이 아니었던 · 서명이 맞지 않은 주소 → 그때(monotonic) — BAD_URL_SECONDS 동안 고르지 않는다
        self._signed_at = ""            # 마지막으로 본 서명의 '닿은 주소' (옮겨 온 서명 알림에)
        self._pin_wrong = set()         # 이 연결 키를 모르는 중앙 주소 (짝 맞추기가 맞지 않음) — 켤 때(키를 바꾸면) 지운다
        self._rejoin = False            # 화면에서 키를 새로 넣었다 — 토큰이 있어도 그 키로 붙어 본다 (다른 중앙으로 옮기기)
        self.client = None
        self.state = "off"
        self.code = ""
        self._stop = threading.Event()
        self._unauthorized = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        # 켤 때마다 1씩 — 옛 스레드는 자기 세대가 아니면 스스로 끝난다. 예전엔 끈 뒤 20초 안에 다시 켜면
        # 옛 스레드(긴 폴링 대기)가 살아 있어 start() 가 조용히 돌아가고 영영 안 켜졌다
        self._gen = 0
        self._connected = None
        self._ip_cache = None
        self._warned = set()       # 한 번만 말할 경고들 (같은 경고가 3초마다 쌓이지 않게)
        # 끝낸 명령 id — 신호에 "이 보고를 만들기 전에 끝낸 것"으로 실어 중앙이 대기열 보고를 믿을지 가린다
        # 끝낸 · 실패한 · 넘기는 중인 지시와 '직접 뽑았으니 빼 달라' 를 디스크에 — 다시 켜져도 남는다
        # 일지는 보낼 줄과 같은 폴더의 commands.json (app/ledger.py) — 설정과 같은 자리, 예전 exe 옆 일지는 옮겨 온다.
        # 시험의 가짜 설정(경로 없음)은 디스크에 쓰지 않는다
        from . import ledger

        path, legacy = ledger.paths_of(config)
        self.journal = Journal(ledger.journal_path(path, legacy) if path else None, keep=FINISHED_KEEP)
        self.finished = self.journal.finished
        self.failed = self.journal.failed   # finished 가운데 실패한 것 — 같은 신호에 싣는다
        self.boot = uuid.uuid4().hex[:12]   # 켤 때마다 — 중앙이 '다시 켜졌다' 를 안다
        # 프린터마다 지시를 처리하는 줄 — 한 프린터의 큰 그림 받기 · 인쇄가 다른 프린터의 지시를 막지 않게.
        # 예전엔 지시를 하나씩 처리해서, 스티커 그림(20MB)을 받는 동안 같은 PC 의 포토카드 지시를 30초 안에 못 가져가
        # 중앙이 거둬 갔다 (다른 포토카드 프린터가 없으면 '실패')
        self._lanes = {}
        self._lanes_lock = threading.Lock()
        # 신호를 곧바로 보낼 일 — 지시를 끝냄 · 넘긴 문서가 윈도우 대기열에서 빠짐 (D1-8: 3초를 기다리지 않는다)
        self._beat_now = threading.Event()
        self._watch_docs = {}          # (프린터, 문서) → 지켜보기 시작한 때 (monotonic)
        self._watch_lock = threading.Lock()
        # 중앙에 보냈다가 답을 못 받고 이 PC 에서 직접 뽑은 장의 열쇠 — 다시 붙으면 중앙에서 빼게 한다
        self.withdraw = self.journal.withdraw
        self.central_caps = None        # 중앙이 알려 온 기능 (/session 의 caps) — 아직 못 물었으면 None
        self.images = ImageCache()      # 중앙에 넘긴 장의 그림 — 그 장의 지시가 오면 내려받지 않고 뽑는다 (D1-8)
        self._papers_sent = {}          # 프린터 이름 → (실어 보낸 용지 목록, 때) — 지금 중앙에 (D1-9)
        self._devmodes_sent = {}        # 프린터 이름 → (실어 보낸 줄의 드라이버 설정 지문, 때) — 비상용 줄 사본 (16-12)
        self.kinds_ready = None         # 중앙에 지금 뽑을 프린터가 있는 종류 (신호의 답, 넘기기만 하는 PC — 비상용 줄을 끌지)
        self._papers_for = None
        self._session_at = 0.0
        self._tls = threading.local()   # 스레드마다 그 스레드의 세대
        # 중앙의 [줄로 만들기] — 화면이 있으면 화면이 줄을 더한다(화면이 줄 목록의 주인). 없으면(시험 · 화면 없이) 설정에 바로
        self.make_row = None            # make_row(printer, alias)
        # 중앙의 '드라이버 설정 창 열기' (개편 C-7) — 화면이 있으면 화면이 연다. open_driver(printer, timeout) → 결과 글,
        # close_driver(printer) → 결과 글. 없으면(시험 · 화면 없이) 그 지시는 실패로 답한다
        self.open_driver = None
        self.close_driver = None
        self._rows_asked = {}           # 프린터 → 마지막으로 만들려 한 때 (되풀이 막기)
        # 이 PC 를 중앙으로 — 켜져 있으면 저장된 주소 · 키 대신 이 PC 의 중앙(central_host.CentralHost)에 그 키로 붙는다
        self.local = None
        self._local_key = ("", -LOCAL_KEY_SECONDS)
        self.device_id = self._ensure_device_id()
        self.central_id = ""            # 지금 붙은 중앙의 ID (방송 · /central/info)
        self._rediscover = False        # 저장된 주소 대신 한 번 방송으로 찾기
        self._last_ok = 0.0
        self._unreachable_since = 0.0   # 중앙 주소에 처음 닿지 않은 때 (붙기 전)
        self._poll_error_said = False   # 지시 받기 실패를 이미 알렸는지 (되풀이를 한 번만)
        # 정리하고 끄는 중 (개편 C-5, app/giveback.py) — 신호에 leaving 을 싣는다. 중앙은 이 PC 의 프린터에 새 장을 보내지 않는다
        self.leaving = False
        # leaving 을 실은 신호가 중앙에 닿았다 — 그 전에 만들어 보내던 신호(leaving 없음)가 늦게 닿아 중앙의 '정리 중' 을 푸는 일이
        # 없게, 정리하고 끄기는 이것을 기다린 뒤 leave 를 부른다 (신호는 한 스레드가 차례로 보낸다 — 무선 시험 T 가 찾음)
        self._leaving_sent = threading.Event()
        self._handling = 0              # 지금 처리 중인 지시 수 (정리하고 끌 때 다 끝나기를 기다린다)
        # 이 PC 가 인쇄 지시를 받은 (중앙 ID, 번호) — 중앙이 죽었을 때 그 장은 '넘긴 장(나왔을 수 있음)' 이다 (C-6, C 끝 검토)
        self.handled_print_nos = set()
        self._handling_lock = threading.Lock()
        self._readonly_failed_at = -READONLY_RETRY   # 끈 뒤 보기 전용으로 묻다 실패한 때 (실패하면 잠시 묻지 않는다)

    # -- 상태 ---------------------------------------------------------------
    @property
    def enabled(self):
        return bool(self.config.get(KEY_ENABLED, False))

    @property
    def connected(self):
        return self.state == "connected"

    @property
    def role(self):
        """프린터가 어디에 있나 — agent(이 PC) · forward(중앙 PC, 넘기기만)."""
        return ROLE_FORWARD if self.config.get(KEY_ROLE, ROLE_AGENT) == ROLE_FORWARD else ROLE_AGENT

    @property
    def forward_only(self):
        return self.role == ROLE_FORWARD

    @property
    def join_key(self):
        if self.local is not None:
            # 이 PC 의 중앙 — 루프백이라 키가 보인다. 사람이 키를 옮겨 적지 않아도 된다
            key, at = self._local_key
            if not key or time.monotonic() - at > LOCAL_KEY_SECONDS:
                key = normalize_join_key(self.local.join_key()) or key
                self._local_key = (key, time.monotonic())
            return key
        return normalize_join_key(self.config.get(KEY_JOIN, "") or "")

    def _ensure_device_id(self):
        device = str(self.config.get(KEY_DEVICE, "") or "")
        mine = machine_fingerprint()
        made_on = str(self.config.get(KEY_DEVICE_MACHINE, "") or "")
        if mine and made_on and made_on != mine:
            # 다른 PC 에서 만든 기기 ID · 토큰 — 설정(또는 폴더)째 옮겨 왔거나 PC 이름을 바꿨다. 새 기기로 다시 붙는다
            self._say("다른 PC(또는 이름을 바꾸기 전)의 설정입니다 — 기기 ID · 중앙 토큰을 새로 합니다. 연결 키가 있으면 저절로, "
                      "없으면 연결 번호로 다시 붙습니다", logging.WARNING)
            device = ""
            self.config.set(KEY_CENTRALS, {})
        if len(device) < 8:
            device = uuid.uuid4().hex[:16]
            self.config.set(KEY_DEVICE, device)
        if mine and made_on != mine:
            self.config.set(KEY_DEVICE_MACHINE, mine)
        return device

    # -- 중앙마다 기억하는 토큰 ------------------------------------------------
    def _centrals(self):
        value = self.config.get(KEY_CENTRALS, {}) or {}
        return dict(value) if isinstance(value, dict) else {}

    def _token_for(self, central_id):
        """이 중앙에 붙었던 토큰. **모르는 중앙에는 빈칸** — 예전엔 마지막 토큰(다른 중앙의 것)을 보냈다. 그 중앙이 가짜면 그
        토큰으로 진짜 중앙에 이 PC 인 척 붙을 수 있었다 (B6)."""
        if not central_id:
            return ""
        known = self._centrals().get(central_id)
        return known["token"] if isinstance(known, dict) and known.get("token") else ""

    def _host_for(self, central_id):
        """그 중앙에서 쓰는 이 PC 의 이름 — 그 중앙이 '-2' 를 붙여 줬으면 그것, 아니면 이 PC 의 이름."""
        known = self._centrals().get(central_id) if central_id else None
        host = host_name_of(known.get("host") or "") if isinstance(known, dict) and known.get("host") else ""
        return host or self.base_host

    def _remember(self, token, host=None):
        if self.central_id:
            centrals = self._centrals()
            before = centrals.get(self.central_id) if isinstance(centrals.get(self.central_id), dict) else {}
            centrals[self.central_id] = {**before, "token": token, "host": host or self.host,
                                         "url": self.client.target if self.client else ""}
            self.config.set(KEY_CENTRALS, centrals)

    def _pin_proof(self, central_id):
        """그 중앙이 서명을 할 줄 안다고 적어 둔다 — 다음부터 서명 없이 답하는 그 ID 의 중앙은 가짜로 본다."""
        centrals = self._centrals()
        known = centrals.get(central_id) if isinstance(centrals.get(central_id), dict) else {}
        if not known.get("proof"):
            centrals[central_id] = {**known, "proof": True}
            self.config.set(KEY_CENTRALS, centrals)

    def _drop_token(self):
        if self.central_id:
            centrals = self._centrals()
            if centrals.pop(self.central_id, None) is not None:
                self.config.set(KEY_CENTRALS, centrals)
        if self.client:
            self.client.token = ""

    def _adopt_host(self, host):
        """중앙이 정해 준 이름 — 같은 이름의 다른 PC 가 있으면 -2 · -3. **그 중앙에서만** 쓴다 (_remember 가 중앙마다 적는다).
        예전엔 전역 이름(KEY_HOST)으로 저장해, 다른 중앙으로 옮겨도 '-2' 로 붙었다."""
        host = host_name_of(host or "")
        if host and host != self.host:
            self._say(f"같은 이름의 PC 가 있어 중앙이 이 PC 를 '{host}' 로 부릅니다 (원래 {self.host})")
            self.host = host
            self.on_event("host", host)

    @property
    def target(self):
        return self.client.target if self.client else ""

    @property
    def _host_q(self):
        """주소에 넣는 PC 이름 — 퍼센트 인코딩. PC 이름이 한글이면(host_name_of 는 한글을 남긴다) 그대로 넣은 주소는
        보내기 전에 UnicodeEncodeError 라, 신호(이름이 본문에 실림)만 가고 지시를 영영 못 받았다 — 아무 기록 없이."""
        return urllib.parse.quote(self.host, safe="")

    def _stale(self):
        """이 스레드가 옛 세대(주소 · 키를 바꾸기 전)의 것인가 — 늦게 끝나며 새 연결의 상태를 덮지 않게."""
        gen = getattr(self._tls, "gen", None)
        return gen is not None and gen != self._gen

    def _set_state(self, state):
        if self._stale():
            return
        if state != self.state:
            self.state = state
            self.on_event("state", state)

    def _set_code(self, code):
        if self._stale():
            return
        if code != self.code:
            self.code = code
            self.on_event("code", code)

    def _warn_once(self, key, message):
        if key not in self._warned:
            self._warned.add(key)
            self._say(message, logging.WARNING)

    def _current(self, gen):
        return gen == self._gen and not self._stop.is_set()

    def _say(self, message, level=logging.INFO):
        logger.log(level, "[중앙제어] %s", message)

    # -- 켜고 끄기 ------------------------------------------------------------
    def start(self):
        """켠다. 끄는 중인 옛 스레드가 남아 있어도 새 세대로 바로 시작한다 (옛 것은 스스로 끝난다)."""
        with self._lock:
            if self._thread and self._thread.is_alive() and not self._stop.is_set():
                return  # 이미 돌고 있다
            self._gen += 1
            gen = self._gen
            self._stop.clear()
            self.leaving = False
            self._unauthorized.clear()
            self._warned.clear()
            self._pin_wrong.clear()
            self._bad_urls.clear()      # 켤 때 다시 본다 — 묻기만 하는 것이라 가짜면 또 막힌다
            self._thread = threading.Thread(target=self._run, args=(gen,), daemon=True, name=f"central-link-{gen}")
            self._thread.start()

    def stop(self, timeout=1.0):
        """끈다. 화면을 붙잡지 않는다 — "나 간다"는 링크 스레드가 끝나며 보낸다."""
        if self.withdraw:
            self._say(f"중앙에 '직접 뽑았으니 빼 달라' 를 아직 {len(self.withdraw)}장 못 보냈습니다 — 중앙제어를 끄면 중앙도 "
                      "그 장을 뽑을 수 있습니다. 중앙 대시보드에서 두 장인지 확인하세요", logging.WARNING)
        with self._lock:
            self._stop.set()
            self._gen += 1   # 옛 세대 무효 — 늦게 끝나는 스레드가 상태를 덮지 않게
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout)
        self._set_code("")
        self._set_state("off")

    def forget_token(self):
        """연결 해제 — 토큰을 버린다. 켜져 있으면 연결 키로 다시 붙거나(키가 있으면) 새 번호를 띄운다."""
        self._drop_token()
        self._unauthorized.set()

    def key_changed(self):
        """화면에서 연결 키를 새로 넣었다 — 다음 연결에서 토큰이 있어도 그 키로 붙어 본다. 키에 중앙 ID 가 없어, 같은 네트워크의
        다른 중앙으로 옮기려고 넣은 키인지 알 수 없다 — 지금 중앙이 그 키를 알면 그대로(새 토큰), 모르면 키를 아는 중앙을 찾는다.
        맞는 중앙이 없으면 '키 확인 필요' — 키를 지우면 예전 중앙에 토큰으로 다시 붙는다."""
        self._rejoin = True

    # -- 실행 ---------------------------------------------------------------
    def _run(self, gen=None):
        gen = self._gen if gen is None else gen
        self._tls.gen = gen
        self._say(f"켜짐 — 이 PC: {self.host}")
        try:
            while self._current(gen):
                url = self._find_url(gen)
                if not url:
                    continue
                client = self.client_factory(url, token="")
                central_id, reachable, verdict = self._probe_central(client)
                with self._lock:
                    if not self._current(gen):
                        break   # 그 사이 주소 · 키가 바뀌어 새 세대가 돈다 — 옛 연결로 덮지 않는다
                    if reachable:
                        self._adopt_central(client, central_id)
                    else:
                        self._keep_central_while_down(client, url)
                if verdict in ("fake", "elsewhere", "not-central"):
                    # 서명하던 ID 의 중앙이라면서 서명하지 못한다 / 다른 주소에서 받은 서명을 내민다 / 중앙이 아니다(ID · 닿은 주소의
                    # 서명이 없음 — 중앙은 늘 싣는다) — 키도 토큰도 연결 번호도 보내지 않고 다른 곳을 찾는다
                    self._set_state("fake")
                    self._warn_once(f"fake-{url}", {
                        "fake": f"{url} 의 중앙이 이 PC 의 토큰으로 서명하지 못했습니다 — 가짜 중앙일 수 있어 토큰을 보내지 않고 "
                                "같은 네트워크에서 다시 찾습니다",
                        "not-central": f"{url} 는 중앙이 아닙니다 (중앙 ID · 서명이 없음) — 아무것도 보내지 않고 같은 네트워크에서 "
                                       "다시 찾습니다. 주소가 맞는지 보세요",
                        "elsewhere": f"{url} 에서 받은 서명이 다른 주소({self._signed_at}) 의 것입니다 — 진짜 중앙의 서명을 옮겨 주는 기기"
                                     "(또는 공유기의 포트 넘기기)라 토큰을 보내지 않고 같은 네트워크에서 다시 찾습니다",
                    }[verdict])
                    self._bad_urls[url] = time.monotonic()
                    self._rediscover = True
                    self._stop.wait(RETRY_SECONDS)
                    continue
                self.host = self._host_for(self.central_id)
                key = self.join_key
                if not reachable:
                    # 주소에 닿지 않는다 — 저장된 주소면 행사장을 옮겼을 수 있다. 오래 안 되면 방송으로 그 중앙을 찾는다
                    # (키가 없어도 — 예전엔 연결 번호로 붙은 PC 는 저장된 주소만 붙들고 다시 찾지 않았다)
                    if not self._unreachable_since:
                        self._unreachable_since = time.monotonic()
                    self._set_state("unreachable")
                    self._warn_once("unreachable", f"중앙({url})에 닿지 않습니다 — 계속 시도합니다")
                    if time.monotonic() - self._unreachable_since > REDISCOVER_SECONDS:
                        self._say(f"중앙 주소에 {int(REDISCOVER_SECONDS)}초 넘게 닿지 않아 같은 네트워크에서 키의 중앙을 찾습니다")
                        self._rediscover = True
                        self._unreachable_since = 0.0
                    self._stop.wait(RETRY_SECONDS)
                    continue
                self._unreachable_since = 0.0
                self._warned.discard("unreachable")
                self.client.token = self._token_for(self.central_id) if verdict != "token-unproven" else ""
                if self._rejoin and key and self.local is None:
                    self.client.token = ""   # 화면에서 키를 새로 넣었다 — 그 키로 붙어 본다 (맞으면 새 토큰, 다른 중앙이면 옮긴다)
                if not self.client.token:
                    ok = self._join(gen) if key else self._pair(gen)
                    if not ok:
                        continue
                self._serve(gen)
        finally:
            if gen == self._gen:   # 새 세대가 이미 돌고 있으면 그쪽 상태를 덮지 않는다
                self._set_code("")
                self._set_state("off")
            self._say("꺼짐")

    def _is_bad(self, url):
        """그 주소를 막아 둔 지 BAD_URL_SECONDS 안인가 — 지났으면 풀고 다시 묻게 한다."""
        at = self._bad_urls.get(url)
        if at is None:
            return False
        if time.monotonic() - at < BAD_URL_SECONDS:
            return True
        self._bad_urls.pop(url, None)
        return False

    def _probe_central(self, client):
        """(그 주소의 중앙 ID, 닿았는지, 판정) — 토큰을 보내기 전에 그 중앙이 진짜인지 본다 (B6, 중앙 /central/info 의 토큰 서명).

        판정 — ok: 서명 확인(또는 보낼 토큰이 없음) / down: 닿지 않음 · 중앙 쪽 오류 /
        not-central: ID 나 닿은 주소의 서명이 없다 — 중앙은 늘 싣는다 (다른 프로그램 · 그런 척하는 기기) /
        fake: 확인했던 ID 가 서명 없이 답함 — 가짜가 확실하다 / elsewhere: 다른 주소에서 받은 서명 /
        token-unproven: 토큰 서명이 맞지 않음 (해제됐거나 다른 기기) — 토큰을 보내지 않고 키로, 없으면 연결 번호로 붙는다.
        연결 키는 여기서 보지 않는다 — 숫자 4자리라 키로 만든 서명은 맞혀진다. 키로 붙을 때 짝 맞추기가 확인한다 (_join)."""
        nonce = secrets.token_hex(16)
        try:
            info = client.get_json(f"/central/info?nonce={nonce}&host={self._host_q}", timeout=5) or {}
        except urllib.error.HTTPError as e:
            # 404 = 그 주소의 프로그램은 /central/info 를 모른다 — 중앙이 아니다. 그 밖(5xx …)은 중앙 쪽 사정 — 닿지 않은 것으로
            return ("", True, "not-central") if e.code == 404 else ("", False, "down")
        except Exception:
            return "", False, "down"
        if not isinstance(info, dict) or not str(info.get("id") or ""):
            return "", True, "not-central"
        central_id = str(info.get("id") or "")
        if central_id and self._host_for(central_id) != self.host and self._token_for(central_id):
            # 그 중앙에서는 다른 이름('-2')으로 붙어 있다 — 그 이름으로 다시 묻는다
            host = self._host_for(central_id)
            try:
                again = client.get_json(f"/central/info?nonce={nonce}&host={urllib.parse.quote(host, safe='')}", timeout=5)
                info = again if isinstance(again, dict) else info
            except Exception:
                pass
        token = self._token_for(central_id)
        known = self._centrals().get(central_id) if central_id else None
        pinned = isinstance(known, dict) and bool(known.get("proof"))
        if "addr" not in info:
            return central_id, True, ("fake" if pinned else "not-central")
        addr = str(info.get("addr") or "")
        self._signed_at = addr
        if not addr_matches(client.target, addr):
            return central_id, True, "elsewhere"   # 서명은 이 PC 가 찾아간 주소의 것이 아니다 — 옮겨 온 서명
        if not token:
            return central_id, True, "ok"
        secret = hashlib.sha256(token.encode("utf-8")).hexdigest()
        expected = central_proof(secret, nonce, f"{self._host_for(central_id)}|{addr}")
        if hmac.compare_digest(str(info.get("token_proof") or ""), expected):
            self._pin_proof(central_id)
            return central_id, True, "ok"
        return central_id, True, "token-unproven"

    def _find_url(self, gen=None):
        """저장된 주소, 없으면(또는 그 주소에 오래 닿지 않으면) 방송을 듣는다. stop 이 서면 빈 문자열.

        예전에 붙었던 중앙을 먼저 고른다 — 같은 네트워크에 중앙이 여럿이어도, 행사장을 옮겨도. 없으면 하나만 들릴 때만 붙고,
        연결 키가 있으면 여럿이어도 차례로 해 본다 (짝 맞추기가 맞지 않은 주소는 빼고 — 다 아니면 '키 확인 필요').
        """
        gen = self._gen if gen is None else gen
        if self.local is not None:
            return self.local.url   # 이 PC 를 중앙으로 — 찾을 것 없이 이 PC 의 중앙
        saved = normalize_url(self.config.get(KEY_URL, ""))
        rediscover, self._rediscover = self._rediscover, False
        key = self.join_key
        if saved and not rediscover and not (key and saved in self._pin_wrong):
            return saved
        self._set_state("finding")
        if "finding" not in self._warned:
            self._warned.add("finding")
            self._say(f"같은 네트워크에서 중앙을 찾는 중… ({int(DISCOVERY_WAIT_SECONDS)}초씩 계속)")
        started = time.monotonic()
        heard = find_centrals(DISCOVERY_WAIT_SECONDS, self._stop)
        heard = [h for h in heard if not self._is_bad(h.get("url"))]   # 중앙이 아니었던 · 가짜였던 주소는 한동안 고르지 않는다
        if key:
            fresh = [h for h in heard if h.get("url") not in self._pin_wrong]
            if (heard and not fresh) or (not heard and saved and saved in self._pin_wrong):
                return self._wait_for_right_key(gen)
            heard = fresh
        pick = pick_central(heard, set(self._centrals()), try_any=bool(key))
        if not pick and len(heard) > 1 and self._current(gen):
            names = ", ".join(f"{h.get('name') or '?'}({h['url']})" for h in heard)
            self._warn_once("many-centrals", f"중앙이 여럿 들립니다 — {names}. 연결 키를 넣으면 그 키의 중앙에 붙습니다")
        found = pick["url"] if pick else ""
        if found:
            self._warned.discard("finding")
            self._warned.discard("no-beacon")
            self._say(f"중앙을 찾았습니다 — {pick.get('name') or ''} {found}".replace("  ", " "))
            if saved and found != saved:
                # 저장해 둔 주소가 바뀌었다(행사장을 옮김 · 중앙 PC 의 주소가 바뀜) — 새 주소로 바꿔 둔다
                self.config.set(KEY_URL, found)
                self._say(f"중앙 주소가 바뀌었습니다: {saved} → {found}")
            self.on_event("url", found)
        elif saved and not (key and saved in self._pin_wrong):
            found = saved   # 방송으로 못 찾았다 — 저장된 주소로 다시 해 본다
        elif self._current(gen):
            self._warn_once("no-beacon", "중앙의 방송이 들리지 않습니다 — 중앙이 켜져 있는지 보거나 주소를 직접 적어 주세요")
            # 포트를 못 열어 바로 돌아왔으면 오래 쉰다 — 3초마다 같은 실패를 되풀이하지 않게
            quick = time.monotonic() - started < 1.0
            self._stop.wait(DISCOVERY_WAIT_SECONDS if quick else RETRY_SECONDS)
        return found or ""

    def _wait_for_right_key(self, gen):
        """들리는 중앙 어느 것도 이 연결 키를 모른다 — 키를 잘못 넣었다(대부분). 새 키를 넣고 [저장] 하면 다시 시작한다."""
        self._set_state("key")
        self._say("연결 키가 맞는 중앙이 없습니다 — 중앙 PC 대시보드 설정 탭의 숫자 4자리를 넣고 [저장] 하세요"
                  + (" (키를 지우면 예전에 붙었던 중앙에 다시 붙습니다)" if self._rejoin and self._centrals() else ""),
                  logging.WARNING)
        while self._current(gen):
            self._stop.wait(1.0)
        return ""

    def _join(self, gen=None):
        """연결 키(숫자 4자리)로 붙는다 — 짝 맞추기(pin_join). 키는 보내지 않는다.

        중앙의 확인값이 맞을 때(= 그 중앙이 이 키를 안다, 찾아간 주소의 중앙이다)만 끝 걸음을 보내 토큰과 중앙이 정한 PC 이름을
        받는다 → 저장하고 True. 맞지 않으면 — 키가 틀렸거나, 같은 네트워크의 다른 중앙이거나, 가짜 — 빈 확인값으로 끝 걸음을
        보내(진짜 중앙이면 기록한다) 그 주소를 빼고 다시 찾게 하고 False. 키를 지우거나 stop 이 서면 False."""
        gen = self._gen if gen is None else gen
        self._set_state("joining")
        while self._current(gen):
            key = self.join_key
            if not key:
                return False   # 키를 지웠다 — 연결 번호로
            target = self.client.target
            x, x_hex = pin_join.pc_start(key, self.central_id)
            try:
                started = self.client.post_json("/agents/join/start", {
                    "host": self.host, "device_id": self.device_id, "version": AGENT_VERSION, "x": x_hex}, timeout=10)
            except urllib.error.HTTPError as e:
                if self._join_refused(e, gen, first=True):
                    continue
                return False
            except Exception as e:
                self._set_state("unreachable")
                self._warn_once("join-net", f"중앙({target})에 닿지 않습니다 — {e}")
                self._stop.wait(RETRY_SECONDS)
                continue
            started = started if isinstance(started, dict) else {}
            k = None
            try:
                if str(started.get("id") or "") == self.central_id and addr_matches(target, str(started.get("addr") or "")):
                    k = pin_join.pc_finish(key, self.central_id, started["addr"], self.host, self.device_id, x, x_hex,
                                           started["y"])
            except (KeyError, TypeError, ValueError):
                k = None
            if k is None or not hmac.compare_digest(str(started.get("confirm") or ""), pin_join.confirm(k, "central")):
                # 이 중앙은 이 키를 모른다 — 빈 확인값을 보내 진짜 중앙이면 '틀림' 을 기록하게 하고, 다른 중앙을 찾는다
                try:
                    self.client.post_json("/agents/join/finish", {"session": str(started.get("session") or "")[:64],
                                                                  "confirm": ""}, timeout=5)
                except Exception:
                    pass
                if self.local is not None:
                    # 이 PC 의 중앙 — 키는 루프백으로 읽는다. 그 사이 [키 바꾸기] 를 했으면 다시 읽어 붙는다
                    self._local_key = ("", 0.0)
                    self._stop.wait(RETRY_SECONDS)
                    continue
                self._pin_wrong.add(target)
                self._say(f"연결 키가 {target} 의 중앙과 맞지 않습니다 — 같은 네트워크의 다른 중앙을 찾아봅니다")
                self._rediscover = True
                return False
            try:
                answer = self.client.post_json("/agents/join/finish", {
                    "session": started.get("session"), "confirm": pin_join.confirm(k, "pc")}, timeout=10)
            except urllib.error.HTTPError as e:
                if self._join_refused(e, gen, first=False):
                    continue
                return False
            except Exception as e:
                self._set_state("unreachable")
                self._warn_once("join-net", f"중앙({target})에 닿지 않습니다 — {e}")
                self._stop.wait(RETRY_SECONDS)
                continue
            token = (answer or {}).get("token")
            if not token:
                self._stop.wait(RETRY_SECONDS)
                continue
            self._warned.difference_update({w for w in self._warned if w.startswith("join-")})
            self._adopt_host((answer or {}).get("host"))
            self.client.token = token
            self._remember(token, self.host)
            self._pin_proof(self.central_id)   # 이 중앙은 키를 안다 — 다음부터 서명 없이 답하는 이 ID 는 가짜로 본다
            self._rejoin = False
            self._say(f"연결 키로 붙었습니다 — 이 PC: {self.host}")
            return True
        return False

    def _join_refused(self, e, gen, first):
        """짝 맞추기 중 중앙이 거절했다 — 다시 해 볼 것이면 True (기다린 뒤), 그만둘 것이면 False."""
        detail = _http_detail(e)
        reason = (e.headers.get("X-Central-Reason") if e.headers else "") or ""
        if e.code == 410 and not first:
            return True   # 절차가 오래됐다 — 처음부터
        if e.code == 403 and reason == "blocked":
            # 중앙에서 연결 해제한 PC — 운영자가 [다시 허용] 하면 붙는다. 막힌 시도는 세지 않으니 천천히 계속 묻는다
            self._set_state("blocked")
            self._warn_once("join-blocked", f"중앙에서 이 PC 의 연결을 해제했습니다 — {detail}")
            self._stop.wait(JOIN_WRONG_WAIT)
            return True
        if e.code == 403:
            # 중앙이 확인값을 받지 않았다 (중앙의 확인값은 맞았는데) — 되풀이하면 잠긴다. 새 키를 기다린다
            self._set_state("key")
            self._say(f"연결 키로 붙지 못했습니다 — {detail}. 중앙 PC 대시보드 설정 탭의 숫자 4자리를 넣고 [저장] 하세요",
                      logging.WARNING)
            while self._current(gen):
                self._stop.wait(1.0)
            return False
        if e.code == 429:
            self._set_state("locked")
            self._warn_once(f"join-429-{reason}", f"연결 키로 붙지 못했습니다 — {detail}")
            self._stop.wait(JOIN_WRONG_WAIT * 2)
            return True
        self._set_state("unreachable")   # 5xx · 400 — 중앙 쪽 사정이거나 이 판이 모르는 답
        self._warn_once(f"join-{e.code}", f"연결 키로 붙지 못했습니다 — {detail}")
        self._stop.wait(RETRY_SECONDS)
        return True

    def _pair(self, gen=None):
        """연결 번호 절차 — 토큰을 받을 때까지. 받으면 저장하고 True, stop 이 서면 False."""
        gen = self._gen if gen is None else gen
        self._set_state("pairing")
        code = new_pair_code()
        renewed_at = time.monotonic()
        reachable = None
        while self._current(gen):
            if time.monotonic() - renewed_at > PAIR_RENEW_SECONDS:
                code = new_pair_code()
                renewed_at = time.monotonic()
                reachable = None
            try:
                self.client.post_json("/agents/pair/offer", {
                    "host": self.host, "code": code, "ip": self._local_ip(), "version": AGENT_VERSION,
                    "device_id": self.device_id}, timeout=10)
            except Exception as e:
                if reachable is not False:
                    self._say(f"중앙({self.client.target})에 닿지 않습니다 — {e} (닿으면 연결 번호를 띄웁니다)", logging.WARNING)
                    self._set_code("")
                    self._set_state("unreachable")
                    reachable = False
                self._stop.wait(PAIR_POLL_SECONDS)
                continue
            if reachable is not True:
                self._set_state("pairing")
                self._say(f"연결 번호 {code[:2]} {code[2:]} — 중앙 대시보드의 '키오스크 PC'에서 {self.host} 를 고르고 이 번호를 치세요")
                self._set_code(code)
                reachable = True
            try:
                info = self.client.get_json(f"/agents/pair/status?host={self._host_q}&code={code}", timeout=10)
            except Exception:
                info = None
            token = info.get("token") if isinstance(info, dict) and info.get("paired") else None
            if token:
                self._adopt_host(info.get("host"))   # 같은 이름의 PC 가 있으면 중앙이 -2 를 붙여 준다
                self.client.token = token
                self._remember(token, self.host)
                self._set_code("")
                self._say(f"연결 번호로 등록됨 — 이 PC: {self.host}")
                return True
            self._stop.wait(PAIR_POLL_SECONDS)
        self._set_code("")
        return False

    def _serve(self, gen=None):
        """신호와 명령 — 끊기면 계속 다시 시도, 401/403 이면 토큰을 버리고 돌아간다."""
        gen = self._gen if gen is None else gen
        self._unauthorized.clear()
        self._set_state("disconnected")
        self._connected = None
        session = threading.Event()   # 이번 연결의 끝 — 명령 스레드는 긴 폴링이 돌아오는 대로 이걸 보고 끝난다
        heartbeat = threading.Thread(target=self._heartbeat_loop, args=(gen, session), daemon=True,
                                     name="central-heartbeat")
        heartbeat.start()
        # 넘기기만 하는 PC 는 지시를 받지 않는다 — 이 PC 의 프린터를 중앙이 쓰지 않는다
        if not self.forward_only:
            commands = threading.Thread(target=self._command_loop, args=(gen, session), daemon=True,
                                        name="central-commands")
            commands.start()
        self._session_at = 0.0
        self._last_ok = time.monotonic()
        while self._current(gen) and not self._unauthorized.is_set():
            time.sleep(0.2)
            if (self.local is None and normalize_url(self.config.get(KEY_URL, "")) and not self.connected
                    and time.monotonic() - self._last_ok > REDISCOVER_SECONDS):
                # 저장된 주소에 오래 닿지 않는다 — 중앙 PC 의 주소가 바뀌었거나(공유기 · 와이파이가 끊겼다 붙으며 새 주소) 행사장을
                # 옮겼을 수 있다. 같은 네트워크에서 붙었던 중앙(키가 있으면 키의 중앙)을 다시 찾는다. 예전엔 연결 키가 있을 때만 —
                # 연결 번호로 붙은 PC 는 옛 주소만 두드리다 코어닷프린트를 껐다 켜야 붙었다 (현장 2026-11-14)
                self._say(f"저장된 중앙 주소에 {int(REDISCOVER_SECONDS)}초 넘게 닿지 않아 같은 네트워크에서 다시 찾습니다")
                self._rediscover = True
                break
            if not heartbeat.is_alive() and self._current(gen) and not self._unauthorized.is_set():
                # 신호 스레드가 끝났다 — 신호가 없으면 중앙이 살아나도 이 PC 는 '끊김' 그대로다. 다시 띄운다
                self._say("중앙 신호가 멈춰 다시 시작합니다", logging.WARNING)
                heartbeat = threading.Thread(target=self._heartbeat_loop, args=(gen, session), daemon=True,
                                             name="central-heartbeat")
                heartbeat.start()
        session.set()
        # 신호 스레드만 기다린다(길어야 한 번의 요청). 명령 스레드의 긴 폴링(최대 35초)은 기다리지 않는다 —
        # 예전엔 그걸 기다려서 끄고 다시 켜면 20초 넘게 안 켜졌다
        heartbeat.join(timeout=12)
        if self._stop.is_set() and self._connected and self.client:
            # "나 간다" — 중앙이 TTL 을 기다리지 않고 바로 '끊김'으로. 신호 스레드가 끝난 뒤라 뒤늦은 신호가
            # 다시 살려 놓을 일이 없다. 못 보내도 그만이다
            try:
                self.client.post_json(f"/agents/{self._host_q}/bye", {}, timeout=3)
            except Exception:
                pass
        if self._unauthorized.is_set() and self._current(gen):
            self._say("연결이 해제되었습니다 — 토큰을 버리고 " + ("연결 키로 다시 붙습니다" if self.join_key
                                                             else "새 연결 번호를 냅니다"), logging.WARNING)
            self._drop_token()

    def _note(self, ok, why=""):
        if self._stale():
            return
        if ok:
            self._last_ok = time.monotonic()
        if ok != self._connected or (ok and self.state != "connected"):   # 상태가 어긋났으면 바로잡는다
            if ok:
                self._say(f"연결됨 — {self.client.target} · 이 PC: {self.host}")
            else:
                self._say(f"연결 끊김 — {why} (계속 다시 시도)", logging.WARNING)
            self._connected = ok
            self._set_state("connected" if ok else "disconnected")

    def _local_ip(self):
        """중앙을 향해 나가는 쪽의 내 주소 (참고 표시용). 60초 캐시 — 이름 풀이가 느린 망에서 신호마다 기다리지 않게."""
        cached = self._ip_cache
        if cached and cached[0] == self.client.target and time.monotonic() - cached[1] < 60:
            return cached[2]
        ip = ""
        try:
            target = self.client.target.split("://", 1)[-1].split("/", 1)[0]
            name, _, port = target.partition(":")
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((name, int(port or 80)))
                ip = s.getsockname()[0]
            finally:
                s.close()
        except Exception:
            ip = ""
        self._ip_cache = (self.client.target, time.monotonic(), ip)
        return ip

    def heartbeat_once(self):
        if self.withdraw:
            # '빼 달라' 를 신호보다 먼저 — 다시 붙자마자 신호가 이 PC 의 프린터를 살려 두면 워커가 이 PC 가 이미 뽑은 장을 이
            # PC 로 다시 넘길 수 있었다 (중앙 장애 뒤 되찾은 장 — C 끝 검토)
            try:
                self._send_withdrawals()
            except Exception:
                pass
        # 끝낸 명령을 **먼저** 적고 그다음 대기열을 읽는다 — 그래야 "after 에 있는 명령은 이 보고의
        # 대기열보다 먼저 윈도우로 넘어갔다"가 참이 된다 (중앙은 이것으로 '나왔다'를 판단한다)
        after = list(self.finished)
        failed = list(self.failed)   # after 다음에 읽는다 — after 에 든 실패는 반드시 여기에도 있다
        stages = dict(getattr(self.journal, "failed_stage", {}) or {})
        failed_stage = {i: stages[i] for i in failed if stages.get(i)}
        spooling = list(self.journal.spooling)
        printers = []
        if not self.forward_only:   # 넘기기만 하는 PC 는 프린터를 알리지 않는다 — 중앙이 이 PC 의 프린터를 쓰지 않게
            try:
                printers = self.printers.report()
                self._warned.discard("report")
            except Exception as e:
                self._warn_once("report", f"프린터 상태를 읽지 못했습니다: {e}")
                printers = None   # '없음' 이 아니라 '못 읽음' — 중앙은 지난 목록을 그대로 둔다 (빈 목록이면 후보가 0대)
        if printers:
            # 중앙이 그 줄에 적어 준 설정을 다시 알린다 — 중앙을 바꾸면 새 중앙이 이것으로 시작한다 (줄인 프린터만)
            stored = self.config.get(KEY_ROW_SETTINGS, {}) or {}
            if isinstance(stored, dict):
                for p in printers:
                    if isinstance(p, dict) and p.get("configured") and isinstance(stored.get(p.get("name")), dict):
                        p["row_settings"] = stored[p["name"]]
        printers, papers = self._trim_papers(printers)
        printers, devmodes = self._attach_devmodes(printers)
        logs = OUTBOX.take(LOG_PER_BEAT)
        payload = {"host": self.host, "ip": self._local_ip(), "version": AGENT_VERSION, "printers": printers,
                   "after": after, "failed": failed, "failed_stage": failed_stage, "spooling": spooling,
                   "boot": self.boot,
                   "journal_lost": bool(getattr(self.journal, "lost", False)),
                   "outbox": _outbox_stats(),
                   # 가짜 프린터(부하 시험)면 simulate — 중앙 대시보드에 빨간 띠 (이 PC 로 간 카드는 '완료' 인데 안 나온다)
                   # 넘기기만 하는 PC 는 뽑지 않는다 — 가짜를 켜도 그 PC 로 가는 카드가 없으니 빨간 띠를 띄우지 않는다
                   "mode": "simulate" if _fake_on() and not self.forward_only else "real",
                   "logs": logs, "role": self.role, "device_id": self.device_id,
                   # 이 PC 의 시계 — 중앙이 자기 시계와 견줘 틀리면 대시보드에 알린다 (보낼 줄 나이 · 사이트 대장이 이 시계로 잰다)
                   "now": time.time(),
                   # 판 · 기능 목록 — 중앙이 모르는 지시를 보내지 않게 (판 번호는 개편 동안 그대로라 그것으로는 못 가린다)
                   "caps": list(CAPS),
                   # 정리하고 끄는 중 — 끝까지 싣는다. 싣지 않은 신호(다시 켬)가 중앙의 '정리 중' 을 푼다 (개편 C-5)
                   "leaving": bool(self.leaving),
                   # 넘기기만 하는 PC 가 들고 있는 비상용 줄 묶음의 판 — 중앙의 것과 다르면 답에 새 묶음이 온다 (16-12)
                   "emergency_rev": emergency.rev(self.config),
                   # 지금 비상용 줄로 직접 뽑는 종류 — 중앙에 그 종류 프린터가 없는 동안 중앙은 그 장을 이 PC 로 돌려보낸다 (C 재검증)
                   "emergency_kinds": emergency.active_kinds() if self.forward_only else []}
        try:
            reply = self.client.post_json("/agents/heartbeat", payload, timeout=10)
            # 지금 뽑을 프린터가 있는 종류 (그것을 아는 중앙만 — 모르면 None: 비상용 줄은 닿는 대로 끈다). '닿음' 을 적기 전에 —
            # 비상용 줄 확인이 그 사이에 끊김 전의 답을 읽고 끄지 않게
            ready = reply.get("kinds_ready") if isinstance(reply, dict) else None
            self.kinds_ready = {str(k) for k in ready} if isinstance(ready, list) else None
            self._note(True)
            if payload.get("leaving"):
                self._leaving_sent.set()
            self._papers_sent.update(papers)
            self._devmodes_sent.update(devmodes)
            if isinstance(reply, dict) and isinstance(reply.get("emergency"), dict) and self.forward_only:
                emergency.keep(self.config, reply["emergency"])
            if isinstance(reply, dict) and reply.get("need_papers"):
                self._papers_sent = {}   # 그 중앙에 용지 목록이 없다 (새로 띄움) — 다음 신호에 다 싣는다
            try:
                self.apply_central_rows(reply)
            except Exception:   # 줄 적기가 틀어져도 신호 · 인쇄는 계속
                logger.exception("[중앙제어] 중앙이 보낸 프린터 줄 설정을 적지 못했습니다")
            self._send_withdrawals()
            self._check_session()
            return True
        except urllib.error.HTTPError as e:
            OUTBOX.put_back(logs)
            if e.code in (401, 403):
                # 401 = 연결 해제 / 403 = 이 토큰은 다른 PC 이름의 것(설정 파일을 복사해 온 경우) — 다시 번호를 낸다
                self._unauthorized.set()
            self._note(False, f"HTTP {e.code}" + (" — 연결이 해제되었거나 키·토큰이 이 PC 의 것이 아닙니다"
                                                  if e.code in (401, 403) else ""))
        except Exception as e:
            OUTBOX.put_back(logs)
            self._note(False, f"{type(e).__name__}: {e}")
        return False

    def _trim_papers(self, printers):
        """바뀌지 않은 용지 목록은 빼고 보낸다 (드라이버마다 수십 개, 신호는 0.5초마다도 간다). (보낼 목록, 실은 것) 을 돌려준다.

        지난 목록을 이어 쓰는 중앙(papers-kept)에만 — 그 기능을 모르는 중앙은 빠진 목록을 '용지 없음' 으로 읽는다.
        중앙이 바뀌면 처음부터, 같아도 PAPERS_EVERY 마다 한 번은 싣는다."""
        if not printers or not self.central_caps or "papers-kept" not in self.central_caps:
            return printers, {}
        target = (getattr(self.client, "target", ""), self.central_id)
        if self._papers_for != target:
            self._papers_for, self._papers_sent = target, {}
        now = time.monotonic()
        out, carried = [], {}
        for p in printers:
            if not isinstance(p, dict) or "papers" not in p:
                out.append(p)
                continue
            name = str(p.get("name"))
            sig = json.dumps(p["papers"], sort_keys=True, ensure_ascii=False, default=str)
            last = self._papers_sent.get(name)
            if last and last[0] == sig and now - last[1] < PAPERS_EVERY:
                out.append({k: v for k, v in p.items() if k != "papers"})
            else:
                out.append(p)
                carried[name] = (sig, now)
        return out, carried

    DEVMODES_EVERY = 600.0

    def _attach_devmodes(self, printers):
        """중앙의 드라이버 설정(DEVMODE — 중앙 지시 인쇄가 쓰는 것)을 그 프린터에 싣는다 — 중앙이 넘기기만 하는 PC 에 비상용 줄
        사본으로 보낸다 (16-12). 그 기능을 아는 중앙에만, 바뀌었을 때 · DEVMODES_EVERY 마다만 (수 KB). 지웠으면 한 번 빈 값을
        실어 중앙의 사본도 지우게 한다. (보낼 목록, 실은 것)."""
        if not printers or self.forward_only or not self.central_caps or "emergency-rows" not in self.central_caps:
            return printers, {}
        settings = self.config.get(KEY_DRIVER, {}) or {}
        now = time.monotonic()
        carried = {}
        out = []
        for p in printers:
            if not isinstance(p, dict):
                out.append(p)
                continue
            name = str(p.get("name"))
            blob = settings.get(name)
            blob = blob if isinstance(blob, str) and blob else ""
            last = self._devmodes_sent.get(name)
            if not blob and (last is None or last[0] == ""):
                out.append(p)   # 보낸 적도 없고 지금도 없다 (또는 지운 것을 이미 알렸다)
                continue
            sig = str(hash(blob)) if blob else ""
            if last and last[0] == sig and now - last[1] < self.DEVMODES_EVERY:
                out.append(p)
                continue
            out.append({**p, "devmode": blob})
            carried[name] = (sig, now)
        return out, carried

    def apply_central_rows(self, reply):
        """신호의 답 — 중앙이 프린터 줄마다 적어 준 설정(rows)을 저장하고, [줄로 만들기](make_rows) 를 한다 (B4).

        답에 줄 설정이 없으면 아무것도 안 한다. 이 PC 가 혼자 뽑는 방식은 바뀌지 않는다 (줄 고르기는 별칭 · 속성 그대로).
        """
        if not isinstance(reply, dict):
            return
        rows = reply.get("rows") if isinstance(reply.get("rows"), dict) else {}
        stored = self.config.get(KEY_ROW_SETTINGS, {}) or {}
        stored = dict(stored) if isinstance(stored, dict) else {}
        changed = []
        for name, value in rows.items():
            clean = clean_row_settings(value)
            if clean is not None and stored.get(name) != clean:
                stored[str(name)] = clean
                changed.append((str(name), clean))
        if changed:
            self.config.set(KEY_ROW_SETTINGS, stored)
            for name, clean in changed:
                self._say(f"중앙이 '{name}' 프린터 줄에 설정을 적었습니다 — {describe_row_settings(clean)}")
            self.on_event("rows", None)
        for name in reply.get("make_rows") or []:
            if isinstance(name, str) and name:
                self._make_row(name, (rows.get(name) or {}).get("kind_label") or "")

    def _make_row(self, printer, alias):
        now = time.monotonic()
        if now - self._rows_asked.get(printer, -ROW_ASK_AGAIN) < ROW_ASK_AGAIN:
            return
        self._rows_asked[printer] = now
        if self.make_row is not None:
            self.make_row(printer, alias)   # 화면이 줄을 더한다
            return
        rows = aliases.add_row(aliases.load_rows(self.config.get), printer, alias)
        if rows is None:
            self._warn_once(f"make-row-{printer}", f"중앙이 '{printer}' 의 프린터 줄을 만들라고 했지만 줄이 이미 있거나 "
                                                   f"꽉 찼습니다 (최대 {aliases.MAX_ROWS}줄)")
            return
        self.config.set("printer_rows", rows)
        self._say(f"중앙의 요청으로 프린터 줄을 만들었습니다 — {rows[-1]['alias'] or printer} → {printer}")

    def _adopt_central(self, client, central_id):
        """찾은 중앙을 쓴다. 다른 중앙(주소나 ID 가 다름)이면 앞 중앙에서 들은 것(기능 목록 · 실어 보낸 용지 목록)을 잊는다 —
        들고 가면 그 기능을 모르는 중앙에도 용지 목록을 빼고 보냈다 (D1 끝 검토). 같은 중앙에 다시 붙은 것이면 그대로 둔다."""
        before = (getattr(self.client, "target", None), self.central_id)
        self.client, self.central_id = client, central_id
        if before != (client.target, central_id):
            self.central_caps = None
            self._session_at = 0.0
            self._papers_sent, self._papers_for = {}, None
            self._devmodes_sent = {}

    def _keep_central_while_down(self, client, url):
        """닿지 않는 주소 — 붙었던 중앙을 그대로 안다. 예전엔 닿지 않는 답의 빈 ID 를 받아 들여, 45초 넘게 끊기거나(다시 찾기)
        끊긴 채 다시 켠 PC 에서 맡긴 장 되찾기(C-6) · 비상용 줄(16-12)이 켜지지 않았다 (C 재검증). 켜자마자 닿지 않으면 그 주소에서
        마지막으로 붙었던 중앙으로 안다 — 처음 보는 주소면 모른다."""
        if self.central_id and self.client is not None:
            return
        target = normalize_url(url)
        last = ""
        for cid, known in self._centrals().items():
            if cid and isinstance(known, dict) and normalize_url(known.get("url") or "") == target:
                last = cid
        if last and not self.central_id:
            self.central_id = last
        if self.client is None:
            self.client = client

    def _check_session(self):
        """중앙의 기능 목록(/session 의 caps)을 가끔 묻는다 — 이 PC 가 보낼 것 · 부를 것을 가린다 (판이 섞여도)."""
        if time.monotonic() - self._session_at < SESSION_CHECK_SECONDS and self.central_caps is not None:
            return
        self._session_at = time.monotonic()
        try:
            info = self.client.get_json("/session", timeout=5) or {}
        except Exception:
            return
        caps = info.get("caps") if isinstance(info, dict) else None
        self.central_caps = {str(c) for c in caps} if isinstance(caps, list) else set()

    def note_direct_print(self, job_key):
        """중앙에 보냈다가 답을 못 받아 이 PC 에서 직접 뽑았다 — 다시 붙으면 중앙에 알려 그 장을 빼게 한다."""
        if job_key:
            self.journal.note_withdraw(job_key)

    DRIVER_DIALOG_MAX = 600.0

    def _do_driver_dialog(self, command):
        """중앙의 '드라이버 설정 창 열기' (개편 C-7) — 이 PC 화면에 그 프린터 드라이버의 인쇄 설정 창. 결과 글:
        saved:central … (중앙의 드라이버 설정으로 저장 — 2.10.11 부터 늘 이것, 이 PC 의 프린터 줄과 따로) · cancelled ·
        closed (시간 상한 · 닫기 지시)."""
        printer = str(command.get("printer") or "")
        if self.forward_only:
            raise ValueError("넘기기만 하는 PC 입니다 — 이 PC 에는 그 프린터의 드라이버가 없습니다")
        if not printer:
            raise ValueError("프린터 이름이 없습니다")
        if self.open_driver is None:
            raise ValueError("이 PC 에 화면이 없어 드라이버 창을 띄울 수 없습니다")
        try:
            timeout = float(command.get("timeout") or 180)
        except (TypeError, ValueError):
            timeout = 180.0
        return self.open_driver(printer, min(max(timeout, 10.0), self.DRIVER_DIALOG_MAX), str(command.get("paper") or ""))

    def _do_driver_clear(self, command):
        """중앙의 '드라이버 설정 지우기' (2.10.11) — 그 프린터는 다시 윈도우 기본 설정 + 중앙의 용지 칸으로 찍는다.
        결과 글: cleared (지움) · none (지울 것이 없었음)."""
        printer = str(command.get("printer") or "")
        if not printer:
            raise ValueError("프린터 이름이 없습니다")
        if forget_central_driver(self.config, printer):
            self._say(f"중앙의 지시로 {printer} 의 드라이버 설정을 지웠습니다 — 윈도우 기본 설정 + 중앙의 용지로 찍습니다")
            return "cleared"
        return "none"

    def can_leave(self):
        """정리하고 끄기를 할 수 있나 (개편 C-5) — 붙어 있고, 프린터가 이 PC 에 있고, 중앙이 그 기능을 안다고 **알려 왔다**
        (아직 못 물었거나 그 기능이 없는 중앙이면 바로 끊는다)."""
        return bool(self.client and self.connected and not self.forward_only and self.central_caps is not None
                    and "leave" in self.central_caps)

    def pending_work(self):
        """아직 끝을 알리지 않은 일 — 처리 중인 지시 · 줄에 선 지시 · 윈도우 대기열에서 지켜보는 문서 · 넘기던 지시."""
        with self._lanes_lock:
            queued = sum(q.qsize() for q in self._lanes.values())
        with self._watch_lock:
            watched = len(self._watch_docs)
        with self._handling_lock:
            handling = self._handling
        return queued + watched + handling + len(self.journal.spooling)

    def central_has(self, cap):
        """중앙이 그 기능을 하는지 — 아직 못 물었으면 True: 불러 보고 답으로 가린다."""
        return self.central_caps is None or cap in self.central_caps

    def _send_withdrawals(self):
        if self.withdraw and not self.central_has("withdraw"):
            # 기능 목록으로 이미 안다 — 부르지 않는다
            self._warn_once("withdraw", "중앙이 직접 뽑은 장을 빼는 기능을 모릅니다 — 두 장 나갔는지 확인하세요")
            for k in list(self.withdraw):
                self.journal.drop_withdraw(k)
            return
        while self.withdraw:
            key = self.withdraw[0]
            try:
                result = self.client.post_json("/print-image/withdraw", {"job_key": key, "host": self.host}, timeout=5)
            except urllib.error.HTTPError as e:
                if 400 <= e.code < 500 and e.code not in (401, 403, 408, 429):
                    self.journal.drop_withdraw(key)   # 다시 보내도 같은 답 — 버리고 다음 열쇠로
                    continue
                return
            except Exception:
                return   # 다음 신호 때 다시
            # 중앙이 답했다 — 뺐거나 · 이미 넘겼거나 · 받는 중이라 표식을 남겼거나(pending: 접수가 끝나면 중앙이 뺀다)
            self.journal.drop_withdraw(key)
            no = (result or {}).get("print_no")
            what = (result or {}).get("result")
            if what == "withdrawn":
                self._say(f"#{int(no):04d} 은 이 PC 가 직접 뽑아 중앙 대기열에서 뺐습니다")
            elif what == "late":
                self._say(f"#{int(no):04d} 은 이 PC 가 직접 뽑았는데 중앙도 이미 프린터로 넘겼습니다 — 두 장 나갔을 수 있습니다",
                          logging.WARNING)

    def _heartbeat_loop(self, gen=None, session=None):
        gen = self._gen if gen is None else gen
        self._tls.gen = gen
        session = session or threading.Event()
        while self._current(gen) and not self._unauthorized.is_set() and not session.is_set():
            try:
                self.heartbeat_once()
            except Exception as e:
                # 신호를 꾸리다 예외 — 스레드가 죽으면 중앙이 살아나도 다시 붙지 않는다 (껐다 켜야 했다). 끊긴 것으로 두고 계속
                logger.exception("[중앙제어] 신호를 보내다 예외")
                self._note(False, f"{type(e).__name__}: {e}")
                self._stop.wait(RETRY_SECONDS)
            self._wait_beat()

    def _wait_beat(self):
        """다음 신호까지 — HEARTBEAT_SECONDS, 다만 지시를 끝냈거나 넘긴 문서가 윈도우 대기열에서 빠지면 곧바로 (그 장이 나왔다는
        것을 중앙이 2~3초 늦게 알아 그동안 그 프린터가 '바쁨' 으로 잡혔다 — A6 측정)."""
        deadline = time.monotonic() + HEARTBEAT_SECONDS
        while not self._stop.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return
            if self._beat_now.wait(min(BEAT_POLL, left)):
                self._beat_now.clear()
                return
            if self._watched_left():
                return

    def _watch_doc(self, printer, doc):
        with self._watch_lock:
            self._watch_docs[(printer, doc)] = time.monotonic()

    def _watched_left(self):
        """지켜보는 문서 가운데 윈도우 대기열에서 빠진 것이 있나 (있으면 지켜보기에서 뺀다)."""
        with self._watch_lock:
            now = time.monotonic()
            for key in [k for k, at in self._watch_docs.items() if now - at > WATCH_DOC_SECONDS]:
                del self._watch_docs[key]
            printers = sorted({p for p, _ in self._watch_docs})
        queue_docs = getattr(self.printers, "queue_docs", None)
        if not printers or queue_docs is None:
            return False
        left = False
        for printer in printers:
            try:
                docs = queue_docs(printer)
            except Exception:
                docs = None
            if docs is None:
                continue
            with self._watch_lock:
                for key in [k for k in self._watch_docs if k[0] == printer and k[1] not in docs]:
                    del self._watch_docs[key]
                    left = True
        return left

    def _command_loop(self, gen=None, session=None):
        gen = self._gen if gen is None else gen
        self._tls.gen = gen
        session = session or threading.Event()
        while self._current(gen) and not self._unauthorized.is_set() and not session.is_set():
            failed = False
            try:
                command = self.client.get_json(f"/agents/{self._host_q}/poll", timeout=POLL_TIMEOUT + 10)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    self._unauthorized.set()
                command, failed = None, True
            except Exception as e:
                if not self._poll_error_said:
                    # 3초마다 되풀이되는 실패를 조용히 삼키면 '연결됨' 인데 인쇄만 안 되는 까닭을 아무도 모른다 — 한 번은 남긴다
                    self._poll_error_said = True
                    self._say(f"중앙에서 인쇄 지시를 받지 못합니다 ({type(e).__name__}: {e})", logging.WARNING)
                command, failed = None, True
            else:
                self._poll_error_said = False
            if command is None:
                # 실패했으면 쉬었다가 — 바로 다시 두드리면 연결 거부·403 에서 중앙을 태운다
                if failed or self._connected is False:
                    self._stop.wait(RETRY_SECONDS)
                continue
            # 이미 가져온 명령은 끄는 중이라도 처리한다 — 중앙은 가져간 장을 '넘긴 것'으로 보므로 버리면 사라진다.
            # 그 프린터의 줄에 넘기고 곧바로 다음 지시를 받으러 간다
            try:
                self._dispatch(command)
            except Exception:
                # 지시 받기 스레드가 죽으면 '연결됨' 인데 인쇄 지시를 영영 못 받는다 — 남기고 계속
                logger.exception("[중앙제어] 지시를 줄에 넣다 예외")
                self._stop.wait(RETRY_SECONDS)

    LANE_IDLE_SECONDS = 60.0

    def _dispatch(self, command):
        """지시를 그 프린터의 줄에. 같은 프린터의 지시는 온 순서대로, 다른 프린터의 지시는 따로 돈다."""
        if command.get("type") in ("cancel", "driver-dialog", "driver-dialog-close", "driver-clear"):
            # 지우기는 줄을 기다리지 않는다 — 그 프린터의 줄이 막혀 있을 때 쓰는 것이다. 드라이버 창은 사람이 고를 때까지 떠 있다 —
            # 그 프린터의 인쇄 줄을 붙잡지 않게 따로 (개편 C-7). 드라이버 설정 지우기도 인쇄 줄을 기다리지 않는다
            threading.Thread(target=self.handle, args=(command,), daemon=True,
                             name=f"central-{command.get('type')}").start()
            return
        printer = str(command.get("printer") or "")
        with self._lanes_lock:
            lane = self._lanes.get(printer)
            if lane is None:
                lane = queue.Queue()
                self._lanes[printer] = lane
                threading.Thread(target=self._lane_loop, args=(printer, lane), daemon=True,
                                 name=f"central-lane-{printer[:24]}").start()
            lane.put(command)

    def _lane_loop(self, printer, lane):
        while True:
            try:
                command = lane.get(timeout=self.LANE_IDLE_SECONDS)
            except queue.Empty:
                with self._lanes_lock:
                    if lane.empty():           # 넣는 쪽도 이 잠금 안에서 넣는다 — 비었으면 정말 끝
                        self._lanes.pop(printer, None)
                        return
                continue
            with self._handling_lock:
                self._handling += 1
            try:
                self.handle(command)
            except Exception:   # handle 은 스스로 실패를 알린다 — 여기까지 오면 줄이 죽지 않게만
                logger.exception("[중앙제어] 지시 처리 중 예외 — %s", printer)
            finally:
                with self._handling_lock:
                    self._handling -= 1

    # -- 명령 ---------------------------------------------------------------
    def handle(self, command):
        cmd_id = str(command.get("id") or "")
        kind = command.get("type")
        if command.get("ack") and cmd_id and not self._ack(cmd_id):
            # 늦게 도착한 지시 — 중앙은 확인을 기다리다 이 장을 다른 프린터로 보냈다. 뽑으면 두 장이다
            no = command.get("print_no")
            self._say(f"지시 {kind}{f' #{int(no):04d}' if no else ''} 를 버립니다 — 중앙이 받았다는 확인을 기다리다 다른 프린터로 "
                      "보냈습니다", logging.WARNING)
            return
        stage = ""
        if kind == "print" and command.get("print_no"):
            try:
                self.handled_print_nos.add((self.central_id, int(command["print_no"])))
            except (TypeError, ValueError):
                pass
        try:
            if kind == "print":
                result = self._do_print(command)
            elif kind == "test-print":
                result = self._do_test_print(command)
            elif kind == "cancel":
                result = self._do_cancel(command)
            elif kind == "driver-dialog":
                result = self._do_driver_dialog(command)
            elif kind == "driver-dialog-close":
                printer = str(command.get("printer") or "")
                result = self.close_driver(printer) if self.close_driver else "none"
            elif kind == "driver-clear":
                result = self._do_driver_clear(command)
            else:
                raise ValueError(f"모르는 명령: {kind!r}")
            ok, error = True, ""
            self._say(f"지시 {kind} 완료 — {result}")
        except CommandFailed as e:
            ok, result, stage = False, "", e.stage
            error = f"{type(e.error).__name__}: {e.error}"[:500]
            self._say(f"지시 {kind} 실패 ({stage}) — {error}", logging.WARNING)
        except Exception as e:
            ok, result, error = False, "", f"{type(e).__name__}: {e}"[:500]
            self._say(f"지시 {kind} 실패 — {error}", logging.WARNING)
        if cmd_id and isinstance(result, StillSpooling):
            # 아직 이 PC 큐가 그리고 있다 — 끝냈다는 기록은 넘긴 뒤에 (그때까지 중앙은 '확인 안 됨' 으로 본다)
            threading.Thread(target=self._finish_when_spooled, args=(cmd_id, result.job_id), daemon=True,
                             name="central-spool-watch").start()
        elif cmd_id:
            # failed 를 finished 보다 먼저, 그리고 디스크에 — 다시 켜져도 '끝냈다 · 실패했다' 가 남는다
            self.journal.finish(cmd_id, ok, stage)
            self._beat_now.set()   # 끝냈다 — 중앙이 이 지시 뒤의 보고를 곧바로 받게
        if ok and kind == "print" and isinstance(result, str) and not isinstance(result, StillSpooling):
            # 이 PC 큐가 아직 그리는 장은 윈도우 대기열에 없다 — 지켜보면 첫 번에 '빠졌다' 로 읽혀 신호만 하나 버렸다
            title = str(command.get("title") or "")
            if title:
                self._watch_doc(str(command.get("printer") or ""), title)   # 윈도우 대기열에서 빠지면 곧바로 알린다
        # 결과 알림은 따로 — 무선이 끊긴 동안 알림을 붙잡고 있으면 같은 프린터의 다음 지시가 '받았다' 를 못 보내
        # 중앙이 분실로 보고 다른 프린터로 돌렸다
        win_job = getattr(result, "win_job", None)
        threading.Thread(target=self._report, args=(cmd_id, ok, str(result), error, stage, win_job), daemon=True,
                         name="central-report").start()

    SPOOL_WATCH_SECONDS = 6 * 3600

    def _finish_when_spooled(self, cmd_id, job_id):
        """늦게 넘어가는 장 — 이 PC 큐가 윈도우에 넘기면 '끝냄', 실패하면 '실패' 로 적는다. 사라지면 적지 않는다
        (다시 켜졌을 때처럼 '넘기던 중' 으로 남아 중앙이 사람에게 맡긴다)."""
        get_job = getattr(self.printers, "get_job", None)
        deadline = time.monotonic() + self.SPOOL_WATCH_SECONDS
        while get_job and time.monotonic() < deadline:
            try:
                job = get_job(job_id)
            except Exception:
                job = {"status": "printing"}
            if job is None:
                logger.warning("[중앙제어] 지켜보던 장(%s)이 이 PC 큐에서 사라졌습니다 — 중앙이 사람에게 맡깁니다", job_id)
                return
            if job.get("status") == "done":
                self.journal.finish(cmd_id, True)
                self._beat_now.set()   # 끝냈다 — 중앙이 곧바로 안다
                return
            if job.get("status") == "error":
                self.journal.finish(cmd_id, False)
                self._beat_now.set()
                self._say(f"늦게 넘기던 장이 실패했습니다 — {job.get('error') or ''}", logging.WARNING)
                return
            time.sleep(1.0)   # _stop 은 중앙제어를 끄면 켜진 채라 기다리지 않고 돌아온다 — 쉬지 않고 돌던 것
        self._say(f"오래 넘기지 못한 장({job_id})이 있습니다 — 중앙에는 '확인 필요' 로 남습니다. 프린터를 확인하세요",
                  logging.WARNING)

    ACK_RETRY_SECONDS = 2.0

    def _ack(self, cmd_id):
        """중앙에 '이 지시를 받았다'. 200 이면 뽑고(True), 409 면 버린다(False). 답을 못 받으면 답이 올 때까지 다시 —
        중앙은 확인이 없으면 다른 프린터로 보내므로, 받았는지 모르는 채로 뽑으면 두 장이 될 수 있다."""
        while True:
            try:
                self.client.post_json(f"/agents/{self._host_q}/ack", {"id": cmd_id, "boot": self.boot}, timeout=10)
                return True
            except urllib.error.HTTPError as e:
                if e.code in (409, 401, 403):
                    return False
                if 400 <= e.code < 500:
                    # 다시 보내도 같은 답이다(400 · 422 …) — 예전엔 끝없이 다시 보내 이 프린터 줄이 막혔다. 뽑지 않는다:
                    # 중앙은 확인이 없으니 분실로 보고 다른 프린터로 보낸다
                    logger.warning("[중앙제어] 지시 %s 의 '받았다' 를 중앙이 거절했습니다 (%s) — 뽑지 않습니다", cmd_id, e.code)
                    return False
            except Exception:
                pass
            if self._stop.is_set():
                return False   # 끄는 중 — 뽑지 않는다. 중앙은 확인이 없으니 다른 프린터로, 다시 켜지면 기록이 없으니 다시 보낸다
            self._stop.wait(self.ACK_RETRY_SECONDS)

    def _report(self, cmd_id, ok, result, error, stage="", win_job=None):
        """결과를 알린다 — 와이파이가 잠깐 끊겨도 RESULT_RETRY_SECONDS 동안 계속 (끄는 중이면 몇 번만).

        못 알려도 두 장은 안 된다: 중앙은 가져간 명령의 결과가 없으면 '넘긴 것'으로 두고 다음 신호로 판단한다.
        """
        deadline = time.monotonic() + RESULT_RETRY_SECONDS
        attempt = 0
        while True:
            attempt += 1
            try:
                body = {"id": cmd_id, "ok": ok, "result": result, "error": error, "stage": stage}
                if isinstance(win_job, int):
                    body["job_id"] = win_job   # 윈도우 인쇄 작업 ID — 중앙이 대기열의 문서를 이 ID 로 맞춘다
                self.client.post_json(f"/agents/{self._host_q}/result", body, timeout=10)
                return
            except Exception as e:
                if attempt == 1:
                    logger.warning("[중앙제어] 결과를 중앙에 알리지 못했습니다 — %s (계속 다시 시도)", e)
                give_up = time.monotonic() >= deadline or (self._stop.is_set() and attempt >= 3)
                if give_up:
                    logger.warning("[중앙제어] 결과를 끝내 알리지 못했습니다 — 중앙은 다음 신호로 판단합니다")
                    return
                time.sleep(min(2.0 * attempt, 10.0))

    def _do_print(self, command):
        print_no = int(command["print_no"])
        printer = str(command["printer"])
        title = str(command.get("title") or f"card-{print_no:04d}")
        self._say(f"지시 — #{print_no:04d} 을(를) {printer} 로")
        try:
            data = self._kept_image(command, print_no)
            if data is None:
                # 지시 id 를 함께 — 그 사이 중앙이 초기화돼 번호가 다른 손님 것이면 410 (옛 지시로 남의 카드를 뽑지 않게)
                data = self.client.download(f"/jobs/{print_no}/image?cmd={command.get('id') or ''}", timeout=60)  # 스티커는 20MB 가 넘는다
            fd, path = tempfile.mkstemp(prefix=f"card_{print_no:04d}_", suffix=".png")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except Exception as e:
            raise CommandFailed("download", e)   # 그림을 못 받았다 — 안 나온 것이 확실하다
        self.journal.spool(str(command.get("id") or ""))   # 여기서부터 꺼지면 나왔는지 모른다
        # 파일은 print_file 이 큐에 넘기면 큐의 것(인쇄 뒤 큐가 지운다), 넘기기 전에 실패하면 print_file 이 지운다
        try:
            return self.printers.print_file(path, printer, title, paper=str(command.get("paper") or ""),
                                            offset=_offset_of(command))
        except NotSpooled as e:
            raise CommandFailed("queue", e)
        except Exception as e:
            raise CommandFailed("spool", e)

    def _kept_image(self, command, print_no):
        """이 PC 가 중앙에 넘긴 그 장이면 들고 있는 그림 (없으면 None — 내려받는다).

        지금 그 지시인지는 그림 없이 묻는다 (probe — 초기화 · 다시 보냄이면 410, 내려받을 때와 같은 막음).
        그 기능(image-cache)을 모르는 중앙에는 묻지 않는다 — probe 를 몰라 그림을 통째로 보낸다."""
        sha = str(command.get("sha256") or "")
        if not sha or not self.central_caps or "image-cache" not in self.central_caps:
            return None
        data = self.images.get(sha)
        if data is None:
            return None
        self.client.download(f"/jobs/{print_no}/image?cmd={command.get('id') or ''}&probe=true", timeout=10)
        return data

    def _do_cancel(self, command):
        """중앙이 강행 재출력한 장의 원래 장 — 이 PC 의 윈도우 대기열에서 지운다 (걸려 멈춘 장이 고친 뒤 또 나오지 않게)."""
        printer = str(command["printer"])
        title = str(command.get("title") or "")
        cancel = getattr(self.printers, "cancel_document", None)
        if cancel is None or not title:
            raise RuntimeError("이 판은 윈도우 대기열에서 지우지 못합니다")
        n = cancel(printer, title)
        self._say(f"중앙의 지시로 {printer} 의 {title} 을 윈도우 대기열에서 {'지웠습니다' if n else '찾지 못했습니다'}",
                  logging.WARNING if n else logging.INFO)
        return f"지움 {n}장" if n else "없음"

    def _do_test_print(self, command):
        printer = str(command["printer"])
        path = self.printers.test_page(printer, str(command.get("alias") or ""))
        return self.printers.print_file(path, printer, "printer-test", paper=str(command.get("paper") or ""),
                                        offset=_offset_of(command))

    # -- 사이트 → 중앙 전달 ---------------------------------------------------
    def forward_print(self, data, filename, kind="", name="", ref="", source="", content_type="image/png",
                      tag=None):
        """키오스크 사이트가 보낸 카드를 중앙 큐로 넘긴다. 중앙의 작업(JSON) 을 돌려준다.

        tag: 사이트가 붙인 꼬리표 그대로 (width_mm · height_mm · paper · job_key · code · kiosk) — 중앙이 용지 크기로
        종류를 고르고, 같은 열쇠를 한 번만 받는다.
        중앙에 닿지 않으면 CentralUnavailable (호출자는 이 PC 에서 바로 인쇄), 중앙이 거절하면 CentralRefused.
        """
        if not self.connected or not self.client:
            raise CentralUnavailable("중앙에 연결돼 있지 않습니다")
        # 중앙은 source/name/ref 를 64자로 받는다 — 넘으면 422 로 카드가 통째로 거절됐다
        fields = {
            "kind": (kind or "")[:32],
            "name": (name or "")[:FIELD_MAX],
            "ref": (ref or "")[:FIELD_MAX],
            "source": (source or f"kiosk-{self.host}")[:FIELD_MAX],
            "host": self.host,
        }
        limits = {"width_mm": 16, "height_mm": 16, "paper": 32, "job_key": 128, "code": FIELD_MAX, "kiosk": FIELD_MAX,
                  "replaces": 64}
        for key, limit in limits.items():
            value = str((tag or {}).get(key) or "").strip()
            if value:
                fields[key] = value[:limit]
        try:
            job = self.client.post_multipart("/print-image", fields, "file", filename, data, content_type,
                                             timeout=FORWARD_TIMEOUT)
        except urllib.error.HTTPError as e:
            detail = _http_detail(e)
            if e.code in (401, 403):
                self._unauthorized.set()
                raise CentralUnavailable(f"연결이 해제되었습니다 ({detail})")   # 이 PC 에서 바로 찍는다
            if e.code in (400, 409, 413):
                # 설정 문제(모르는 종류 등) — 숨기지 않고 사이트에 그대로
                raise CentralRefused(e.code, detail, (e.headers.get("X-Central-Reason") if e.headers else "") or "")
            # 422(형식)·5xx — 중앙 쪽 사정이다. 손님 앞에서 멈추지 말고 이 PC 에서 찍는다.
            # 503 + no-printer 는 '중앙에 그 종류 프린터가 없다' — 중앙이 받지 않았다 (열쇠도 풀어 둔다).
            # 그 밖의 5xx 는 받아 둔 뒤에 났을 수 있다 — 직접 뽑고 '내가 뽑았다' 를 알려 빼게 한다 (못 받았으면 'unknown' 으로 끝)
            reason = (e.headers.get("X-Central-Reason") if e.headers else "") or ""
            raise CentralUnavailable(detail, maybe_received=e.code >= 500 and reason not in ("no-printer", "resetting"),
                                     no_printer=reason == "no-printer")
        except urllib.error.URLError as e:
            # 연결 자체가 안 됨(거절·주소 없음) — 중앙은 이 장을 못 받았다. 시간 초과는 받았을 수도 있다
            reason = getattr(e, "reason", None)
            # 연결 거부 · 주소 없음 = 보내지도 못했다. 리셋 · 시간 초과 = 보내는 도중이나 답을 기다리다 — 받았을 수도
            sure_not = isinstance(reason, (ConnectionRefusedError, socket.gaierror))
            raise CentralUnavailable(f"{type(e).__name__}: {e}", maybe_received=not sure_not)
        except Exception as e:
            raise CentralUnavailable(f"{type(e).__name__}: {e}", maybe_received=True)
        self._say(f"카드를 중앙으로 — #{int(job.get('print_no') or 0):04d} ({job.get('kind') or '종류 미정'})")
        if not self.forward_only:
            self.images.add(data)   # 넘기기만 하는 PC 는 뽑지 않는다 — 들고 있을 까닭이 없다
        return job

    def job_status(self, print_no, key=""):
        """중앙 작업의 상태 — 이 프로그램의 `/print-jobs` 모양으로. 중앙에 닿지 않으면 None.

        key(사이트의 열쇠)를 주면 중앙이 그 열쇠의 장인지 대조한다 — 초기화로 번호가 다시 쓰였으면 다른 손님의 장이다.
        중앙이 그 장을 모르면(404) status 'unknown' — 사이트가 '확인 필요' 로 운영자에게 맡긴다."""
        client = self.client
        readonly = False
        if not client or not self.connected:
            # 중앙제어를 끈 뒤에도 중앙에 남은 장(이 PC 에 맞는 줄이 없어 돌려받지 않은 장 · 끄기 전에 보낸 장)은 보기 전용으로
            # 상태를 계속 묻는다 (16-10 #1) — 이번에 붙어 서명을 확인한 그 중앙에, 그 토큰으로. 켜진 채 끊긴 동안은 묻지 않는다
            # (10초씩 붙잡지 않는다 — 사이트의 5초 상태 묻기가 밀렸다). 실패하면 READONLY_RETRY 동안 묻지 않는다
            if (not client or not getattr(client, "token", "") or self.enabled or self.state != "off"
                    or time.monotonic() - self._readonly_failed_at < READONLY_RETRY):
                return None
            readonly = True
        query = f"?key={urllib.parse.quote(key)}" if key else ""
        try:
            job = client.get_json(f"/jobs/{int(print_no)}{query}", timeout=3 if readonly else 4)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"id": f"central-{int(print_no)}", "status": "unknown", "print_no": int(print_no),
                        "printer": "중앙", "file": "", "central_status": None,
                        "error": "중앙에 이 장이 없습니다 (중앙이 초기화됐을 수 있습니다) — 나왔는지 직접 확인하세요"}
            if readonly:
                self._readonly_failed_at = time.monotonic()
            return None
        except Exception:
            if readonly:
                self._readonly_failed_at = time.monotonic()
            return None
        if not isinstance(job, dict):
            return None
        # print_job 은 "PC/프린터|card-0007" — 사이트가 보여 줄 수 있게 프린터 이름만
        printer = (job.get("print_job") or "").partition("|")[0] or job.get("printer") or "중앙"
        return {
            "id": f"central-{int(print_no)}",
            "status": central_job_status(job.get("status")),
            "file": job.get("fields", {}).get("artwork", "") if isinstance(job.get("fields"), dict) else "",
            "printer": printer,
            "error": job.get("error"),
            "print_no": int(print_no),
            "central_status": job.get("status"),
        }


def lookup_by_key(link, job_key):
    """중앙에 그 열쇠의 장을 묻는다 — (상태, 작업 dict). 상태: found · processing · before-reset · unknown · None(못 물음)."""
    if link is None or not link.client or not link.connected:
        return None, None
    try:
        job = link.client.get_json(f"/jobs/by-key/{urllib.parse.quote(job_key, safe='')}", timeout=4)
    except urllib.error.HTTPError as e:
        reason = (e.headers.get("X-Central-Reason") if e.headers else "") or ""
        if e.code == 425:
            return "processing", None
        if e.code == 409 and reason == "before-reset":
            return "before-reset", None
        if e.code == 404:
            return "unknown", None
        return None, None
    except Exception:
        return None, None
    return ("found", job) if isinstance(job, dict) and job.get("print_no") else (None, None)


def _offset_of(command):
    raw = command.get("offset")
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            return int(raw[0]), int(raw[1])
        except (TypeError, ValueError):
            return None
    return None


def _pages(path):
    """지시로 받은 그림의 쪽 수 (양면 카드면 2). 열어 보지 못하면 1 — 그 오류는 예전처럼 찍을 때 난다."""
    from . import duplex

    try:
        return duplex.pages(path)
    except Exception:
        return 1


class NotSpooled(RuntimeError):
    """윈도우에 넘기기 전에 실패했다 (드라이버 설정 · 큐에 넣기 · 큐가 막혀 뺌) — 안 나온 것이 확실하다."""


class CommandFailed(Exception):
    """지시 처리 실패 + 어느 단계였는지 (download · queue · spool) — 중앙이 다시 보낼지 정한다."""

    def __init__(self, stage, error):
        super().__init__(str(error))
        self.stage = stage
        self.error = error


class Journal:
    """끝낸 · 실패한 · 윈도우에 넘기는 중인 지시 id — 디스크에 남긴다 (프로그램이 다시 켜져도).

    중앙은 '이 PC 가 다시 켜졌는데 그 지시를 끝냈다는 기록이 없다' 로 안 나온 장을 알아 다시 보낸다. 메모리에만 두면
    다시 켜진 뒤 끝낸 장도 '기록 없음' 이 되어 두 장, 넘기던 장은 구별할 수 없다.
    """

    def __init__(self, path=None, keep=50):
        self.path = path
        self._lock = threading.Lock()
        data = {}
        self.lost = False   # 일지를 읽지 못했다 — 끝낸 기록이 없으니 중앙은 다시 켜진 장을 사람에게 맡긴다
        if path:
            try:
                with open(path, "r", encoding="utf-8-sig") as f:   # BOM 이 붙어도 (메모장)
                    data = json.load(f) or {}
            except FileNotFoundError:
                data = {}
            except (OSError, ValueError) as e:
                logger.warning("[중앙제어] 일지(%s)를 읽지 못했습니다 — %s. 깨진 파일은 .bad 로 옮깁니다", path, e)
                self.lost = True
                try:
                    os.replace(path, path + ".bad")
                except OSError:
                    pass
                data = {}
        self.finished = collections.deque([str(i) for i in data.get("finished", [])][-keep:], maxlen=keep)
        self.failed = collections.deque([str(i) for i in data.get("failed", [])][-keep:], maxlen=keep)
        # 실패한 단계(download · queue · spool) — 결과를 끝내 못 보내도 신호로 알려 중앙이 다시 보낼지 정한다
        stages = data.get("failed_stage") if isinstance(data.get("failed_stage"), dict) else {}
        self.failed_stage = {str(k): str(v) for k, v in stages.items() if str(k) in self.failed}
        self.spooling = collections.deque([str(i) for i in data.get("spooling", [])][-keep:], maxlen=keep)
        # '빼 달라' 는 따로 넉넉히 — 끝낸 지시 수(50)로 자르면 오래 끊긴 동안 직접 뽑은 장의 열쇠가 소리 없이 빠졌다
        self.withdraw = collections.deque([str(i) for i in data.get("withdraw", [])][-WITHDRAW_KEEP:],
                                          maxlen=WITHDRAW_KEEP)

    def _save(self):
        if not self.path:
            return
        tmp = None
        try:
            folder = os.path.dirname(self.path) or "."
            fd, tmp = safefile.new_temp(folder, "journal.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"finished": list(self.finished), "failed": list(self.failed),
                           "failed_stage": {i: s for i, s in self.failed_stage.items() if i in self.failed},
                           "spooling": list(self.spooling), "withdraw": list(self.withdraw)}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            tmp = None
        except OSError as e:
            logger.warning("[중앙제어] 지시 기록을 저장하지 못했습니다: %s", e)
        finally:
            if tmp:
                _remove_quietly(tmp)

    def spool(self, cmd_id):
        """윈도우에 넘기기 직전 — 여기서 꺼지면 나왔는지 모른다 (중앙이 다시 보내지 않고 사람이 보게 한다)."""
        with self._lock:
            if cmd_id and cmd_id not in self.spooling:
                self.spooling.append(cmd_id)
                self._save()

    def finish(self, cmd_id, ok, stage=""):
        """끝 — 실패면 failed 를 finished 보다 **먼저** (신호가 그 사이에 만들어져도 '끝냄' 만 실리지 않게).
        stage: 실패한 단계 — 윈도우에 넘기기 전(download · queue)이면 중앙이 사람 없이 다시 보낸다."""
        with self._lock:
            if not ok:
                if stage:
                    self.failed_stage[cmd_id] = stage
                self.failed.append(cmd_id)
                for old in [i for i in self.failed_stage if i not in self.failed]:
                    del self.failed_stage[old]   # failed 에서 밀려난 것
            self.finished.append(cmd_id)
            try:
                self.spooling.remove(cmd_id)
            except ValueError:
                pass
            self._save()

    def note_withdraw(self, job_key):
        if job_key and len(self.withdraw) >= WITHDRAW_KEEP and job_key not in self.withdraw:
            logger.warning("[중앙제어] '빼 달라' 가 %d개를 넘어 가장 오래된 것을 버립니다 — %s", WITHDRAW_KEEP, self.withdraw[0])
        with self._lock:
            if job_key and job_key not in self.withdraw:
                self.withdraw.append(job_key)
                self._save()

    def drop_withdraw(self, job_key):
        with self._lock:
            try:
                self.withdraw.remove(job_key)
            except ValueError:
                return
            self._save()


#: api 가 보낼 줄을 열면 채운다 — () → (장 수, 가장 오래 든 장의 나이 초). 신호에 실어 중앙이 알린다
outbox_stats = None


def _outbox_stats():
    try:
        count, oldest = outbox_stats() if outbox_stats else (0, 0)
    except Exception:
        count, oldest = 0, 0
    return {"count": int(count), "oldest_s": int(oldest)}


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# ── 중앙 로그 탭으로 보낼 경고 ─────────────────

class LogOutbox(logging.Handler):
    """이 프로그램의 경고(WARNING 이상)를 모아 두었다가 중앙 신호에 실어 보낸다 — 중앙 로그 탭에 이 PC 이름으로.

    용지 · 이름이 엇갈림, 중앙에 닿지 않아 직접 뽑음, 줄을 못 정해 거절 같은 일을 그 PC 앞에 가지 않아도 보게.
    중앙과의 연결 자체에 대한 말([중앙제어] …)은 싣지 않는다 — 중앙이 이미 안다.
    중앙에 연결돼 있지 않으면 쌓이기만 하고(상한 LOG_KEEP), 다시 붙으면 그때 간다.
    """

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self._lines = collections.deque(maxlen=LOG_KEEP)
        self._lock_lines = threading.Lock()

    def emit(self, record):
        try:
            message = record.getMessage()
            if message.startswith("[중앙제어]"):
                return
            level = "error" if record.levelno >= logging.ERROR else "warning"
            # 중앙의 다른 줄과 같은 꼴 (시간대 포함 ISO) — 중앙이 그대로 시각으로 쓴다
            ts = datetime.datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="seconds")
            with self._lock_lines:
                self._lines.append({"ts": ts, "level": level, "message": message[:500]})
        except Exception:
            pass

    def take(self, limit):
        with self._lock_lines:
            out = []
            while self._lines and len(out) < limit:
                out.append(self._lines.popleft())
            return out

    def put_back(self, lines):
        with self._lock_lines:
            for line in reversed(lines or []):
                self._lines.appendleft(line)


OUTBOX = LogOutbox()
OUTBOX.keep_on_reset = True   # server.attach_app_logging 이 화면 핸들러를 갈아 끼워도 남게
logging.getLogger("app").addHandler(OUTBOX)


# ── 공유 인스턴스 (GUI 가 만들고 API 가 쓴다) ────────

_link = None
_link_lock = threading.Lock()


def get_link():
    return _link


def set_link(link):
    global _link
    with _link_lock:
        _link = link


def kind_for_request(requested_printer, rows):
    """사이트가 보낸 `printer` 값(별칭)을 중앙의 종류로 — 별칭을 중앙의 종류 이름과 같게 두면 맞는다.

    별칭이 아니라 윈도우 프린터 이름이면 그 프린터를 쓰는 맨 위 줄의 별칭 — 예전엔 빈 값이 가 중앙이 자기 기본 종류로
    받아 다른 용지일 수 있었다. 어느 줄에도 없으면(빈 값 포함) 빈 문자열: 중앙이 크기 · 그림으로 정한다.
    """
    from . import aliases

    row = aliases.find_alias(requested_printer, rows) or aliases.first_row_for(str(requested_printer or ""), rows)
    return aliases.primary_alias(row) if row else ""

