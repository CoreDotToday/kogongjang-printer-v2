# -*- coding: utf-8 -*-
"""쉬운 기록 — 현장 직원이 알아야 할 일만 쉬운 한국어 한 줄로 (1.0.2).

화면의 [기록] 탭과 [기본] 탭 아래 '최근 기록' 이 이것을 보인다. 예:

    15:29  증서 1장을 받았습니다 (EPSON L8050 Series)
    15:31  용지가 없습니다 (EPSON L8050 Series)          ← 빨강
    15:35  다시 정상입니다 (EPSON L8050 Series)           ← 초록
    16:02  새 판 v1.0.3 을 받았습니다 — 오늘 밤 22시 이후나 다음에 켤 때 바뀝니다
    23:10  밤 시간이라 새 판 v1.0.3 으로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다

기술 기록(USB 상태 바이트 · 경로 · 오류 코드 · 작업 번호)은 지금처럼 logger → server.log · [자세히 보기] 에만 남는다.
여기는 메모리에 최근 MAX_LINES 줄만 들고 있는다 (다시 켜면 비어 있다). 어느 스레드에서 불러도 된다.

글을 만드는 함수(print_received 등)는 (글, 등급) 을 돌려주는 순수 함수다 — 시험은 tests/test_events.py.
등급: INFO(보통) · OK(정상 복귀 — 초록) · WARN(알아 둘 일 — 주황) · BAD(문제 — 빨강).
"""
import threading
import time
from collections import deque

MAX_LINES = 200

INFO, OK, WARN, BAD = "info", "ok", "warn", "bad"


class Feed:
    """쉬운 기록 한 줄씩 — {seq, at, time, text, level}. seq 는 1 부터 늘어난다 (화면이 '어디까지 봤나' 로 쓴다)."""

    def __init__(self, max_lines=MAX_LINES, clock=time.time):
        self._lines = deque(maxlen=max_lines)
        self._lock = threading.Lock()
        self._seq = 0
        self._clock = clock

    def add(self, text, level=INFO):
        text = " ".join(str(text or "").split())
        if not text:
            return None
        at = self._clock()
        with self._lock:
            self._seq += 1
            line = {"seq": self._seq, "at": at, "time": time.strftime("%H:%M", time.localtime(at)),
                    "text": text, "level": level if level in (INFO, OK, WARN, BAD) else INFO}
            self._lines.append(line)
            return dict(line)

    def since(self, seq):
        """seq 뒤에 온 줄들 (오래된 것부터)."""
        with self._lock:
            return [dict(line) for line in self._lines if line["seq"] > seq]

    def recent(self, count):
        """마지막 count 줄 (오래된 것부터)."""
        with self._lock:
            lines = list(self._lines)
        return [dict(line) for line in lines[-count:]] if count > 0 else []

    def clear(self):
        with self._lock:
            self._lines.clear()


feed = Feed()


def note(text_or_pair, level=INFO):
    """한 줄 남기기 — note("글") 또는 note(print_received(...)) 처럼 (글, 등급) 을 그대로. 실패해도 부른 쪽을 막지 않는다."""
    try:
        if isinstance(text_or_pair, tuple):
            text_or_pair, level = text_or_pair
        return feed.add(text_or_pair, level)
    except Exception:
        return None


def _on(printer):
    return f" ({printer})" if printer else ""


# ---- 프로그램 · 키오스크 화면 ------------------------------------------------------------------
def server_started():
    return "프로그램을 시작했습니다 — 키오스크의 인쇄를 받습니다", OK


def server_failed(port):
    return f"프로그램을 시작하지 못했습니다 — 다른 프로그램이 {port} 번을 쓰고 있을 수 있습니다 ([고급 설정] 의 포트)", BAD


def server_stopped():
    return "프로그램을 멈췄습니다 — 지금은 인쇄를 받지 않습니다", WARN


def kiosk_opened():
    return "키오스크 화면을 열었습니다", INFO


def kiosk_open_failed():
    return "키오스크 화면을 열지 못했습니다 — 크롬이 깔려 있는지 확인하세요", BAD


def kiosk_closed():
    return "키오스크 화면이 닫혔습니다", WARN


_kiosk_lock = threading.Lock()
_kiosk_open = None   # 마지막으로 안 키오스크 화면 상태 (None = 아직 모름)


def kiosk_state(running, opened=False):
    """키오스크 화면이 떠 있는지 새로 알았을 때 — 바뀌었으면 한 줄 남기고 그 (글, 등급), 아니면 None.
    화면을 연 곳(gui, opened=True) · 닫은 곳(/close-kiosk) · 화면 지켜보기(gui, 윈도우) 가 같이 불러 같은 일을 두 번 적지 않는다."""
    global _kiosk_open
    with _kiosk_lock:
        prev, _kiosk_open = _kiosk_open, bool(running)
    if opened:
        pair = kiosk_opened()
    elif prev == _kiosk_open:
        return None
    elif _kiosk_open:
        pair = ("키오스크 화면이 떠 있습니다", INFO)   # 이 프로그램이 열지 않았는데 떠 있다 (업데이트로 다시 켜짐 등)
    elif prev:
        pair = kiosk_closed()
    else:
        return None
    note(pair)
    return pair


# ---- 인쇄 ------------------------------------------------------------------------------------
def print_received(printer=""):
    return f"증서 1장을 받았습니다{_on(printer)}", INFO


def print_sent(printer=""):
    return f"증서 1장을 프린터로 보냈습니다{_on(printer)}", INFO


def print_failed(printer=""):
    return f"증서 1장을 프린터로 보내지 못했습니다{_on(printer)} — 프린터를 확인하세요", BAD


def print_duplicate():
    return "같은 증서가 한 번 더 와서 다시 뽑지 않았습니다 (중복)", INFO


def test_print_sent(printer=""):
    return f"시험 인쇄 1장을 보냈습니다{_on(printer)}", INFO


# 받지 않은 까닭 (HTTP 400 의 detail) → 쉬운 말. 앞에 있는 것부터 맞춰 본다
_REJECT_REASONS = (
    ("양면", "이 프린터는 양면 인쇄를 못 합니다"),
    ("프린터를 찾을 수 없습니다", "보낼 프린터를 찾지 못했습니다 — 프린터 줄을 확인하세요"),
    ("용지", "용지 크기에 맞는 프린터를 정하지 못했습니다 — 프린터 줄의 [속성] 을 확인하세요"),
    ("줄을 하나로 정할 수 없습니다", "용지 크기에 맞는 프린터를 정하지 못했습니다 — 프린터 줄의 [속성] 을 확인하세요"),
    ("PDF", "PDF 모양이 맞지 않습니다"),
    ("이미지", "그림 파일이 아닙니다"),
    ("너무 큽니다", "파일이 너무 큽니다"),
    ("대기열이 가득", "인쇄가 너무 많이 밀려 있습니다 — 잠시 뒤 다시"),
)


def plain_reject(reason):
    text = str(reason or "")
    for key, plain in _REJECT_REASONS:
        if key in text:
            return plain
    return "키오스크가 보낸 내용이 맞지 않습니다"


def print_rejected(reason):
    return f"증서를 받지 않았습니다 — {plain_reject(reason)}", BAD


# ---- 프린터 상태 (app/printwatch.py 의 문제 글) ---------------------------------------------------
# 그대로 써도 쉬운 글은 그대로 두고, 기술 말이 섞인 것만 바꾼다
_PROBLEM_TEXTS = (
    ("연결 안 됨", "프린터 USB 선이 빠졌습니다 (선 · 전원을 확인하세요)"),
    ("프린터를 열 수 없습니다", "프린터를 찾을 수 없습니다 (전원 · 선을 확인하세요)"),
    ("프린터가 USB 로 알림", "용지가 없습니다"),
    ("대기열 막힘", "인쇄가 넘어가지 않습니다 — 프린터를 확인하세요 (막힘)"),
    ("대기열이 막혔습니다", "인쇄가 넘어가지 않습니다 — 프린터를 확인하세요 (막힘)"),
    ("잉크(토너)", "잉크가 없습니다"),
    ("일시 중지", "프린터가 일시 중지되어 있습니다"),
)


def plain_problem(problem):
    text = str(problem or "").strip()
    for key, plain in _PROBLEM_TEXTS:
        if key in text:
            return plain
    return text or "프린터에 문제가 있습니다"


def printer_problem(printer, problem):
    return f"{plain_problem(problem)}{_on(printer)}", BAD


def printer_ok(printer):
    return f"다시 정상입니다{_on(printer)}", OK


def printer_swapped(printer, live):
    """줄의 USB 프린터가 뽑혀 있어 같은 기종으로 꽂힌 다른 대기열로 보낼 때 (app/livequeue.py, 1.0.3). 바뀔 때만 남긴다."""
    return f"줄의 프린터가 꽂혀 있지 않아 같은 기종의 다른 프린터로 보냅니다 ({printer} → {live})", WARN


# ---- 인터넷 (app/network.py 의 {type, label, ssid}) ---------------------------------------------
def network_changed(before, after):
    """연결이 바뀌었을 때 한 줄. 바뀌지 않았거나 '알 수 없음' 이면 None."""
    kind = (after or {}).get("type")
    prev = (before or {}).get("type")
    if kind in (None, "unknown") or kind == prev:
        return None
    if kind == "offline":
        return "인터넷이 끊겼습니다 — 키오스크 화면이 멈출 수 있습니다", BAD
    name = {"wifi": "Wi-Fi", "lan": "유선(랜선)"}.get(kind, "다른 연결")
    ssid = (after or {}).get("ssid") if kind == "wifi" else ""
    where = f"{name} {ssid}".strip() if ssid else name
    if prev == "offline":
        return f"인터넷이 다시 연결되었습니다 ({where})", OK
    return f"인터넷: {where} 로 연결되어 있습니다", INFO


# ---- 업데이트 ---------------------------------------------------------------------------------
def update_downloaded(tag, when="다음에 켤 때 바뀝니다"):
    """when — 언제 바뀌는지 (app/updater.py when_text: '오늘 밤 22시 이후나 다음에 켤 때 바뀝니다')."""
    return f"새 판 {tag} 을 받았습니다 — {when}", INFO


def update_swapping(tag):
    return f"새 판 {tag} 로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다", WARN


def update_night(tag):
    """밤 시간대 · 인쇄 없음 — 저절로 바꿀 때."""
    return f"밤 시간이라 새 판 {tag} 으로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다", WARN


def update_applied(version):
    return f"새 판 v{version} 으로 바뀌었습니다 (설정은 그대로)", OK


# ---- 설정 ------------------------------------------------------------------------------------
def settings_saved(what):
    return f"설정을 저장했습니다 — {what}", INFO


# ---- 키오스크 크롬 카메라 자동 허용 (app/chromepolicy.py, 1.0.3) -----------------------------------
def camera_policy_set():
    return "카메라 자동 허용을 설정했습니다 — 키오스크 크롬을 다시 열면 적용됩니다", OK


def camera_policy_already():
    return "카메라 자동 허용이 이미 설정되어 있습니다 — 안 되면 키오스크 크롬을 다시 여세요", INFO


def camera_policy_refused():
    return "카메라 자동 허용을 설정하지 않았습니다 — 관리자 권한 창에서 [예] 를 눌러야 합니다", WARN


def camera_policy_failed():
    return "카메라 자동 허용을 설정하지 못했습니다 — 손님 화면에 '카메라 허용?' 이 뜨면 [허용] 을 누르세요", BAD
