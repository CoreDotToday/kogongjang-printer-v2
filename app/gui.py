# -*- coding: utf-8 -*-
"""customtkinter GUI 런처 — 코끼리공장 프린터 창. 색 · 글꼴 · 버튼 모양은 app/theme.py (아이마음 관리자 화면처럼, 1.0.2)."""
import ctypes
import logging
import os
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox

import customtkinter as ctk

from . import APP_COPYRIGHT, APP_DIR_NAME, APP_NAME, APP_NAME_EN, DEFAULT_PORT, HELP_URL, PORT_MAX, PORT_MIN, VERSION
from . import aliases, autostart, cleanup, devmode, diag, events, infopage, network, place, updater
from . import chromepolicy, kiosk, livequeue, theme, touch
from .api import jobs, print_idle, print_quiet_for, set_selected_printer, start_monitors, watch
from .changelog import CHANGELOG, parse_change
from .config import allow_external, bind_host, get_config
from .netutil import get_local_ip
from .printing import get_available_printers, get_default_printer, is_printer_connected
from .server import UvicornServer, attach_app_logging
from .usbport import usb_port_presence

logger = logging.getLogger(__name__)

# 프린터 연결 표시 — 연결 여부만 보여 준다 (True 연결됨 / False 미연결 / None 아직 모름)
LAMP_COLORS = theme.LAMP
CONNECTION_TEXT = {True: "연결됨", False: "미연결", None: ""}
def health_pills(net, report, id_unsaved=False):
    """상태 줄 알약 셋 — [(글, 등급)] (인터넷 · 인쇄 · 기기 ID). 등급 'ok' · 'bad' · 'mute', 글이 비면 감춘다.
    1.0.4: 예전엔 한 알약에 다 넣어 프린터가 빠지면 인터넷(Wi-Fi · LAN)까지 빨갛게 보였다 — 저마다 따로 칠한다."""
    if not net:
        net_pill = ("", "mute")
    elif net.get("type") == network.OFFLINE or net.get("internet") is False:
        label = net.get("label") or ""
        net_pill = (label if net.get("type") == network.OFFLINE else f"{label} · 인터넷 안 됨", "bad")
    elif net.get("type") == network.UNKNOWN:
        net_pill = (net.get("label") or "", "mute")
    else:
        net_pill = (net.get("label") or "", "ok")
    bad = [r for r in report if not r["ok"]]
    if bad:
        first = bad[0]
        print_pill = (f"인쇄 문제: {first['printer']} — {first['problem']}" + (f" 외 {len(bad) - 1}대" if len(bad) > 1 else ""),
                      "bad")
    else:
        print_pill = ("인쇄 정상", "ok") if report else ("", "mute")
    return [net_pill, print_pill, ("기기 ID 저장 실패", "bad") if id_unsaved else ("", "mute")]


STATUS_SEP = "  ·  "          # 프린터 선택 목록의 "프린터 이름  ·  연결됨" 구분자

# 크롬 142 부터 공개(HTTPS) 키오스크 사이트가 이 프로그램(localhost)을 부르면 크롬이 '로컬 네트워크' 허용을 묻는다. 이 프로그램이 여는
# 키오스크 크롬은 그 검사를 끄고 연다 (kiosk.DISABLED_FEATURES — 묻는 창이 안 떠 인쇄가 끊긴 키오스크가 있었다, 현장 2026-10-26).
# 크롬 설정 · 정책은 건드리지 않는다 (관리자 권한 변경은 디펜더가 막았다 — 2026-10-24). 손으로 연 크롬에서는 여전히 묻는다
CHROME_LOCAL_NETWORK_HINT = (
    "이 프로그램이 연 키오스크 크롬은 '로컬 네트워크' 허용을 묻지 않고 이 프로그램으로 인쇄를 보냅니다 (그 키오스크 창에서만). "
    "크롬을 손으로 열어 사이트를 쓰면 처음 인쇄할 때 크롬이 물으니 [허용] 을 누르세요.")

# 카메라 자동 허용 — 크롬 정책 (app/chromepolicy.py, 1.0.3). 윈도우 크롬은 전용 프로필 설정(1.0.1)만으로는 여전히 물었다
CAMERA_POLICY_HINT = (
    "키오스크 URL 의 사이트가 묻지 않고 카메라를 쓰게 크롬 정책에 넣습니다 — 관리자 권한 창에서 [예]. 키오스크 크롬을 다시 열면 "
    "적용됩니다. 키오스크 URL 을 바꾸면 다시 눌러야 합니다.")
CAMERA_STATUS_TEXT = {True: ("● 설정됨", theme.OK), False: ("● 안 됨", theme.BAD)}
CAMERA_STATUS_DELAY_MS = 400   # URL 칸에 적는 동안은 미뤘다가 한 번 읽는다

MAX_LOG_LINES = 1000          # GUI 기술 기록([기록] 탭의 [자세히 보기]) 최대 줄 수 (링 버퍼)
TAB_BASIC = "기본"
TAB_LOG = "기록"               # 1.0.2 — 예전 [템플릿] 탭 자리. 쉬운 기록(app/events.py) + [자세히 보기] 기술 기록
RECENT_LINES = 3              # [기본] 탭 아래 '최근 기록' 줄 수
ADVANCED_OPEN_KEY = "gui_advanced_open"   # [고급 설정] 을 펴 두었는지 (설정에 남는다)
KIOSK_WATCH_MS = 20_000       # 키오스크 화면이 닫혔는지 보는 주기 (윈도우)
KIOSK_WATCH_GRACE_SEC = 15.0  # 연 뒤 이만큼은 보지 않는다 — 크롬이 뜨는 사이 '닫혔습니다' 로 보지 않게
#: 쉬운 기록 등급 → 글자 색 (문제 빨강 · 정상 복귀 초록 · 알아 둘 일 주황)
FEED_COLORS = {events.INFO: theme.INK, events.OK: theme.OK, events.WARN: theme.WARN, events.BAD: theme.BAD}
STATUS_REFRESH_MS = 60_000    # 프린터 목록 · 줄 표시등 자동 갱신 주기 (1.0.4: 30초 → 60초 — 인쇄 막힘 · 빠짐은 상태 줄이 10초마다 따로 본다)
SERVER_POLL_MS = 200          # 서버 시작 판정 폴링 주기
UPDATE_QUIT_WAIT_SEC = 20     # 업데이트로 끌 때 서버를 멈춘 뒤 받아 둔 장이 윈도우로 넘어가기를 기다리는 상한 (교체 스크립트는 60초까지 기다린다)
SERVER_POLL_MAX = 75          # 최대 폴링 횟수 (약 15초 — 1.0.4: 5초 → 15초, 저사양 PC 가 켜지는 중이면 서버가 늦게 뜬다)

MAX_KIOSK_ARG_ROWS = 5        # 키오스크 시작 옵션 입력 칸 최대 수
DROPDOWN_REOPEN_GUARD_SEC = 0.3   # 드롭다운이 닫힌 직후 이 시간 안의 열기 요청은 무시 (다시 눌러 닫기)
WINDOW_WIDTH = 720            # 1.0.2: 680 → 720 — 카드 둘레 여백 (아이마음 디자인)
WINDOW_HEIGHT = 870           # 처음 열 때의 창 높이 — 화면이 넉넉할 때 (1.0.2: 840 → 870 — 머리줄 · 정보 카드)
#: 이 높이에서도 시작 버튼 · 하단 정보 줄 · 최근 기록 3줄이 보이고 [기본] 탭의 칸은 스크롤로 닿는다 (1.0.2: 720 → 600 —
#: 1366×768 · 125% 배율 화면에서 창 아래가 잘렸다). 처음 높이는 화면 작업 영역에 맞춰 줄인다 (start_height)
WINDOW_MIN_HEIGHT = 600
TITLE_BAR = 32                # 창 제목 줄 · 테두리 (geometry 높이에 들지 않는다, 배율 1 기준)
SCREEN_MARGIN = 8             # 작업 영역 아래에 남길 틈
FALLBACK_TASKBAR = 48         # 작업 영역을 못 읽으면 화면 높이에서 이만큼을 작업 표시줄로 뺀다
MAX_PRINTER_ROWS = aliases.MAX_ROWS   # 프린터 줄 최대 수 (첫 줄 = 기본 프린터 포함)
EXTRA_ROW_GAP = 4             # 추가한 줄 사이 간격
EXTRA_ROW_HEIGHT = 28 + EXTRA_ROW_GAP   # 줄 하나가 차지하는 높이 (위젯 28 + 간격)
#: 창 크기를 끄는 동안 미뤘다가 멈춘 뒤 한 번만 하는 일(스크롤 막대 보이기 · 큰 카드 다시 그리기)의 기다림 (1.0.3 — 크기 조절 렉)
RESIZE_SETTLE_MS = 120
#: 끄는 중(마우스 단추를 누른 채)이면 탭 카드를 풀지 않고 이만큼 뒤 다시 본다 — 그래도 이 시간이 지나면 푼다 (1.0.5, 단추 상태를 잘못 읽어도 멈춰 있지 않게)
RESIZE_HOLD_MAX_MS = 10_000
#: Tk 가 윈도우에 등록하는 창 클래스 — 크기가 바뀌면 창 전체를 다시 칠하는 CS_VREDRAW(0x1) · CS_HREDRAW(0x2) 가 붙어 있다 (1.0.5)
TK_WINDOW_CLASSES = ("TkTopLevel", "TkChild")
_CS_FULL_REDRAW = 0x0001 | 0x0002
_GCL_STYLE = -26
# 저사양 PC (1.0.4) — 창이 가만히 있어도 1초에 63번 깨던 것을 줄인다 (맥 실측: 한 코어의 2.8%)
LOG_POLL_MS = 250             # 기술 기록 · 쉬운 기록 큐를 비우는 주기 — 새 기록이 있을 때 (예전 100ms)
LOG_POLL_IDLE_MS = 1_000      # 새 기록이 없으면 이만큼까지 두 배씩 늘린다 (기록이 들어오면 다시 LOG_POLL_MS)
APPEARANCE_LOOP_MS = 60_000   # customtkinter 밝은/어두운 모드 확인 (예전 30ms — 이 앱은 밝은 모드로 고정)
SCALING_LOOP_MS = 2_000       # customtkinter 화면 배율(DPI) 확인 (예전 100ms — 모니터를 옮길 때만 바뀐다)
TEXTBOX_LOOP_MS = 5_000       # 기록 칸의 스크롤 막대 확인 (예전 200ms — 글을 넣고 뺄 때는 따로 바로 본다)
KIOSK_ARGS_MENU_LABEL = "저장된 옵션"
KIOSK_ARGS_MENU_EMPTY = "(저장된 옵션 없음)"


def work_area(root):
    """(위, 높이) 물리 픽셀 — 화면에서 작업 표시줄을 뺀 자리 (주 모니터). 윈도우가 아니거나 못 읽으면 (0, 화면 높이 − 작업 표시줄)."""
    if os.name == "nt":
        try:
            from ctypes import wintypes

            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):   # SPI_GETWORKAREA
                if rect.bottom > rect.top:
                    return rect.top, rect.bottom - rect.top
        except Exception as e:
            logger.debug("작업 영역을 읽지 못했습니다: %s", e)
    return 0, root.winfo_screenheight() - FALLBACK_TASKBAR


def start_height(work_px, scaling=1.0):
    """처음 창 높이 (geometry 단위) — 작업 영역(물리 픽셀)에 제목 줄까지 들어가게, WINDOW_MIN_HEIGHT ~ WINDOW_HEIGHT.
    1366×768(작업 영역 약 728) → 688, 1920×1080 · 125%(약 1032 / 1.25) → 785, 넉넉하면 870."""
    usable = work_px / max(float(scaling or 1.0), 0.5) - TITLE_BAR - SCREEN_MARGIN
    return int(max(WINDOW_MIN_HEIGHT, min(WINDOW_HEIGHT, usable)))


class Tooltip:
    """위젯에 마우스를 올리면 짧은 설명을 띄운다. 글자는 띄울 때마다 text_func로 구한다 (상태처럼 바뀌는 값용)."""

    def __init__(self, widget, text_func):
        self._widget = widget
        self._text_func = text_func
        self._tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event=None):
        text = self._text_func()
        if self._tip is not None or not text:
            return
        self._tip = tip = tk.Toplevel(self._widget)
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        tk.Label(tip, text=text, bg=theme.NAVY, fg="white", font=(theme.FONT, 9), padx=10, pady=6,
                 wraplength=440, justify='left').pack()
        tip.wm_geometry(f"+{self._widget.winfo_rootx() + 18}+{self._widget.winfo_rooty() + 22}")

    def _hide(self, _event=None):
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


def make_dropdowns_toggle():
    """드롭다운(프린터 선택·저장된 URL 등)이 열려 있을 때 같은 자리를 다시 누르면 닫히기만 하게 한다.

    Windows에서는 열린 메뉴 바깥을 누르면 메뉴가 닫힌 뒤 그 클릭이 아래 위젯에 그대로 전달된다.
    그래서 콤보박스를 다시 누르면 닫히자마자 또 열려, 몇 번을 눌러도 목록이 계속 떠 있었다.
    메뉴가 닫힌 직후(DROPDOWN_REOPEN_GUARD_SEC 이내)의 열기 요청은 그 클릭으로 보고 무시한다.
    customtkinter의 모든 드롭다운이 이 메뉴를 쓰므로 한 번만 호출하면 된다.
    """
    from customtkinter.windows.widgets.core_widget_classes import DropdownMenu
    if getattr(DropdownMenu, "_toggle_patched", False):
        return
    original_open = DropdownMenu.open

    def open_unless_just_closed(self, x, y):
        if time.monotonic() - getattr(self, "_closed_at", 0.0) < DROPDOWN_REOPEN_GUARD_SEC:
            return
        try:
            original_open(self, x, y)      # Windows에서는 메뉴가 닫힐 때까지 여기서 기다린다
        finally:
            self._closed_at = time.monotonic()

    DropdownMenu.open = open_unless_just_closed
    DropdownMenu._toggle_patched = True


def _noop():
    return None


def make_scrollbars_light():
    """customtkinter 스크롤 막대가 그릴 때마다 update_idletasks 를 부르지 않게 한다 (1.0.3 — 창 크기 조절 렉).

    CTkScrollbar._draw 는 끝에 self._canvas.update_idletasks() 를 부른다. 스크롤되는 칸은 크기가 바뀔 때마다 막대의 set 을
    부르므로, 창을 끄는 동안 걸음마다 창 전체의 배치 · 다시 그리기가 그 자리에서 몇 번씩 돌았다 (맥 실측: 끌기 150걸음에
    set 326번 · 8.4초). 막대의 캔버스는 Tk 가 쉴 때 어차피 다시 그리므로 그 호출만 빈 함수로 막는다 (위젯을 만들기 전에 한 번)."""
    from customtkinter import CTkScrollbar
    if getattr(CTkScrollbar, "_light_patched", False):
        return
    original_init = CTkScrollbar.__init__

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        try:
            self._canvas.update_idletasks = _noop   # 이 캔버스에서만 — 인스턴스 속성이 메서드를 가린다
        except AttributeError:   # customtkinter 안쪽 이름이 바뀌면 예전처럼
            pass

    CTkScrollbar.__init__ = init
    CTkScrollbar._light_patched = True


def root_configure_only_for_itself(root):
    """CTk 창은 <Configure> 를 창 자신에 걸어 두는데, 창 태그는 모든 자식 위젯의 이벤트에도 붙어 끌기 한 걸음에 수백 번 불렸다
    (맥 실측: 150걸음에 41,478번). 창 자신의 크기가 바뀔 때만 부르게 바꿔 건다 (CTk 가 거는 건 그 하나뿐)."""
    handler = getattr(root, "_update_dimensions_event", None)
    if handler is None:
        return

    def on_configure(event):
        if event.widget is root:
            handler(event)
    tk.Tk.bind(root, "<Configure>", on_configure)


def _user32():
    """ctypes user32 — 클래스 스타일 읽기 · 쓰기 인자형을 64비트에 맞춰 둔다."""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetClassLongPtrW.restype = ctypes.c_size_t
    user32.GetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetClassLongPtrW.restype = ctypes.c_size_t
    user32.SetClassLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_size_t]
    user32.GetClassNameW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
    return user32


def no_full_redraw_on_resize(root, user32=None):
    """윈도우 — Tk 창 클래스(TkTopLevel · TkChild)에서 '크기가 바뀌면 창 전체 다시 칠하기'(CS_HREDRAW · CS_VREDRAW)를 끈다 (1.0.5).

    윈도우의 Tk 위젯은 저마다 진짜 창(HWND)이라, 이 플래그가 있으면 바깥 창 높이가 1px 바뀔 때마다 위젯 300여 개가 모두 다시
    칠해졌다 (윈도우 실측: 끌기 한 걸음 75ms · 초당 13번 — 맥 수정(freeze_while_resizing)으로 붙잡아 둔 카드도 칠한다. 파이썬 시간은
    1% 미만). 끄면 한 걸음 8ms. 새로 드러난 자리는 윈도우가 그대로 칠하고, 위젯 크기가 바뀌면 Tk 가 스스로 다시 그린다 (캡처 비교: 멈춘
    뒤 화면 같음). 클래스 단위라 지금 · 나중의 모든 Tk 창에 적용된다. 바꾼 클래스 이름 목록을 돌려준다 (비Windows · 실패 시 [])."""
    if os.name != "nt":
        return []
    try:
        user32 = user32 or _user32()
        root.update_idletasks()   # 바깥 틀(wrapper) 창이 만들어진 뒤
        handles = {root.winfo_id()}
        try:
            handles.add(int(root.wm_frame(), 16))
        except (tk.TclError, ValueError):
            pass
        changed = []
        for handle in handles:
            name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(handle, name, 64)
            if name.value not in TK_WINDOW_CLASSES or name.value in changed:
                continue
            style = user32.GetClassLongPtrW(handle, _GCL_STYLE)
            if style & _CS_FULL_REDRAW:
                user32.SetClassLongPtrW(handle, _GCL_STYLE, style & ~_CS_FULL_REDRAW)
            changed.append(name.value)
        return sorted(changed)
    except Exception as e:   # 예전처럼 (느릴 뿐)
        logger.debug("창 클래스 다시 칠하기 플래그를 끄지 못했습니다: %s", e)
        return []


def mouse_button_down(user32=None):
    """윈도우 — 지금 주 마우스 단추(왼손잡이 설정이면 오른쪽)를 누르고 있는가. 비Windows · 못 읽으면 False (1.0.5)."""
    if os.name != "nt":
        return False
    try:
        user32 = user32 or ctypes.windll.user32
        key = 0x02 if user32.GetSystemMetrics(23) else 0x01   # SM_SWAPBUTTON → VK_RBUTTON / VK_LBUTTON
        return bool(user32.GetAsyncKeyState(key) & 0x8000)
    except Exception:
        return False


def next_log_poll(current, busy):
    """다음 기록 확인까지 (ms) — 새 기록이 있었으면 LOG_POLL_MS, 없으면 두 배씩 LOG_POLL_IDLE_MS 까지 (1.0.4)."""
    if busy:
        return LOG_POLL_MS
    return min(LOG_POLL_IDLE_MS, max(LOG_POLL_MS, current) * 2)


def quiet_ctk_loops(ctk_module):
    """customtkinter 가 창이 가만히 있어도 도는 주기 타이머를 늦춘다 (1.0.4 — 저사양 PC).
    밝은/어두운 모드 확인 30ms · 화면 배율 확인 100ms(윈도우에서는 그때마다 MonitorFromWindow · GetDpiForMonitor)를 늦춘다.
    안쪽 이름이 바뀌면 그대로 둔다."""
    for name, interval in (("AppearanceModeTracker", APPEARANCE_LOOP_MS), ("ScalingTracker", SCALING_LOOP_MS)):
        tracker = getattr(ctk_module, name, None)
        if tracker is not None and hasattr(tracker, "update_loop_interval"):
            tracker.update_loop_interval = interval


def quiet_textbox(box):
    """CTkTextbox 는 200ms 마다 스크롤 막대가 필요한지 본다 — 글을 넣고 뺄 때(insert · delete)는 따로 바로 보므로 늦춘다 (1.0.4)."""
    if hasattr(box, "_scrollbar_update_time"):
        box._scrollbar_update_time = TEXTBOX_LOOP_MS
    return box


_UNSET = object()


def configure_if_changed(widget, **options):
    """같은 값이면 configure 를 건너뛴다 (1.0.4) — customtkinter 는 configure 할 때마다 둥근 캔버스를 다시 그리는데,
    30초 · 5초 주기로 같은 값을 다시 넣는 곳이 많았다. 이 함수로만 바꾸는 옵션에 쓴다 (다른 곳에서 바꾸면 기억이 어긋난다)."""
    last = getattr(widget, "_shown_options", None)
    if last is None:
        last = {}
        try:
            widget._shown_options = last
        except AttributeError:
            widget.configure(**options)
            return True
    changed = {k: v for k, v in options.items() if last.get(k, _UNSET) != v}
    if changed:
        widget.configure(**changed)
        last.update(changed)
    return bool(changed)


def freeze_while_resizing(root, frame, delay_ms=RESIZE_SETTLE_MS, button_down=mouse_button_down, clock=time.monotonic):
    """창 높이를 끄는 동안 frame(탭 카드)을 끌기 시작한 때의 크기로 붙잡아 둔다 (1.0.4 — 창 크기 조절 렉).

    1.0.3 은 큰 카드 · 스크롤 막대의 다시 그리기만 미뤘는데, 스크롤 칸 안의 위젯 200여 개(입력 칸 · 버튼 · 체크 상자 —
    저마다 둥근 모서리를 캔버스에 그린다)는 칸 높이가 바뀔 때마다 그대로 다시 배치 · 다시 그리기가 돌았다 (맥 실측: 300걸음에
    크기 바뀜 신호 8만 번 · 8초). 끄는 동안은 pack 에서 빼서 place 로 같은 자리 · 같은 크기에 두고(줄어들면 아래 단추 줄이 카드
    아래쪽을 덮고, 늘어나면 카드 아래가 잠깐 비어 보인다), 멈추고 delay_ms 뒤 원래 pack 으로 돌려 한 번만 배치한다.
    customtkinter 의 pack · place 는 크기 인자를 막고 배율을 다시 곱하므로 tkinter 의 것을 그대로 부른다.

    1.0.5 — 윈도우에서 실제로 끌어 보니 단추를 누른 채 0.12초만 멈춰도 끄는 도중에 풀렸다 (2초 끌기에 6번 — 풀 때마다 카드 전체 배치).
    단추를 누르고 있으면(button_down) 풀지 않고 delay_ms 뒤 다시 본다. 처음 붙잡은 때부터 RESIZE_HOLD_MAX_MS 가 지나면 그래도 푼다."""
    state = {"job": None, "pack": None, "height": None, "since": None}

    def thaw():
        state["job"] = None
        if state["pack"] is not None and button_down() and clock() - state["since"] < RESIZE_HOLD_MAX_MS / 1000:
            state["job"] = root.after(delay_ms, thaw)   # 아직 끄는 중
            return
        info, state["pack"] = state["pack"], None
        if info is None:
            return
        try:
            tk.Place.place_forget(frame)
            tk.Pack.pack_configure(frame, **info)
        except tk.TclError:
            pass

    def on_configure(event):
        if event.widget is not root:
            return
        last, state["height"] = state["height"], event.height
        if last is None or last == event.height:
            return   # 처음 그릴 때 · 자리만 옮길 때는 그대로
        if state["pack"] is None:
            try:
                if not frame.winfo_ismapped() or frame.winfo_height() <= 1:
                    return
                info = tk.Pack.pack_info(frame)
                x, y, w, h = frame.winfo_x(), frame.winfo_y(), frame.winfo_width(), frame.winfo_height()
                tk.Pack.pack_forget(frame)
                tk.Place.place_configure(frame, x=x, y=y, width=w, height=h)
                tk.Misc.lower(frame)   # 줄어드는 동안 아래 단추 줄이 카드 위에 보이게
            except tk.TclError:
                return
            state["pack"] = info
            state["since"] = clock()
        if state["job"] is not None:
            root.after_cancel(state["job"])
        state["job"] = root.after(delay_ms, thaw)
    tk.Misc.bind(root, "<Configure>", on_configure, add="+")
    return state


def debounce_redraw(widget, delay_ms=RESIZE_SETTLE_MS):
    """큰 둥근 위젯(탭 카드)의 크기 변경 다시 그리기를 끄는 동안 미뤘다가 멈추고 delay_ms 뒤 한 번만 (1.0.3).
    customtkinter 는 크기가 1px 바뀔 때마다 둥근 모서리 다각형을 새로 계산해 그린다. 끄는 사이 카드 아래 끝이 잠깐 늦게 따라온다."""
    handler = getattr(widget, "_update_dimensions_event", None)
    if handler is None:
        return
    state = {"job": None, "event": None}

    def later():
        state["job"] = None
        try:
            handler(state["event"])
        except tk.TclError:
            pass

    def on_configure(event):
        state["event"] = event
        if state["job"] is not None:
            widget.after_cancel(state["job"])
        state["job"] = widget.after(delay_ms, later)
    tk.Misc.bind(widget, "<Configure>", on_configure)


def create_labeled_frame(parent, title, card=False):
    """LabelFrame 대체 헬퍼 — 둥근 묶음(카드 안) 또는 흰 카드(하늘색 바탕 위) + 보라 제목"""
    frame = theme.card(ctk, parent) if card else theme.section(ctk, parent)
    label = ctk.CTkLabel(frame, text=title, font=theme.font(ctk, 14, "bold"), text_color=theme.PURPLE)
    label.pack(anchor='w', padx=14, pady=(10, 4))
    return frame


class PrinterAPILauncher:
    def __init__(self):
        theme.apply(ctk)   # 밝은 바탕 · 흰 카드 · 아이마음 색 · 맑은 고딕
        quiet_ctk_loops(ctk)

        self.config = get_config()

        diag.fix_tcl_paths()   # 짧은 이름이 겹치는 PC 에서 Tcl 이 init.tcl 을 못 찾지 않게 — Tk 를 만들기 바로 전에
        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME} ({APP_NAME_EN})  v{VERSION}")
        self.root.geometry(self._start_geometry())
        self.root.resizable(False, True)   # 세로만 조절 가능 — 1366×768 등 낮은 화면에서 하단이 잘리지 않게
        self.root.minsize(WINDOW_WIDTH, WINDOW_MIN_HEIGHT)

        # 아이콘 설정
        try:
            candidates = [
                os.path.dirname(os.path.abspath(__file__)),                  # app/ (소스 실행)
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),  # 패키지 부모 = onefile 추출 루트
                os.path.dirname(os.path.abspath(sys.argv[0])),               # exe 배포 디렉토리
            ]
            for base in candidates:
                icon_path = os.path.join(base, 'printer.ico')
                if os.path.exists(icon_path):
                    self.root.iconbitmap(icon_path)
                    break
        except Exception as e:
            logger.debug("아이콘 로드 실패: %s", e)

        # 서버 관련 변수
        self.server = None
        self.is_running = False
        self._server_generation = 0
        # 업데이트로 다시 켜졌나 — 첫 서버 시작에서 한 번만 쓰고 지운다 (1.0.6). 예전엔 sys.argv 를 매번 봐서, 업데이트 뒤
        # 앱을 끄기 전까지 [재시작] · 주소 바꾸기가 떠 있는 키오스크 크롬을 그대로 두고 새 주소로 다시 열지 않았다 (현장 2026-12-01)
        self._after_update = updater.AFTER_UPDATE_ARG in sys.argv
        self.log_queue = queue.Queue()
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.allow_external_var = tk.BooleanVar(value=False)
        self.allow_remote_control_var = tk.BooleanVar(value=False)
        self.site_var = tk.StringVar()             # 지점 이름 (app/place.py)
        self.update_window_var = tk.StringVar()    # 밤에 저절로 바꾸는 시간대 (app/updater.py update_window)

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()   # 기본 프린터 (첫 줄의 프린터)
        self._printer_connected = {}             # 프린터 이름 → 연결 여부
        self._printer_swaps = {}                 # 뽑힌 줄 프린터 → (대신 쓰는 대기열, 포트) — app/livequeue.py (1.0.3)
        self._printers_loading = False           # 백그라운드 조회 재진입 방지
        self._printers_loaded = False   # 최초 조회 완료 여부
        self.auto_start_var = tk.BooleanVar(value=False)

        # 키오스크 관련 변수
        self.kiosk_url_var = tk.StringVar()
        self.kiosk_auto_open_var = tk.BooleanVar(value=False)
        self.kiosk_zoom_var = tk.StringVar(value="100")
        self._saved_urls = []
        self._kiosk_arg_rows = []          # 시작 옵션 입력 칸 [{frame, entry, menu}]
        self._saved_kiosk_args = []        # '저장된 옵션' 목록
        self._printer_rows = []            # 프린터 줄 [{frame, lamp, entry, combo, summary, devmode, paper, status, saved}]
        self._default_paper_cache = {}     # 프린터 → Windows 기본 설정의 용지 (드라이버 조회 결과, 새로고침 때 비움)
        self._extra_rows_height = 0        # 추가한 프린터 줄 · 편 [고급 설정] 때문에 늘린 창 높이
        self._kiosk_opened_at = None       # 이 프로그램이 키오스크 화면을 연 때 (monotonic) — 닫힘 지켜보기
        self._kiosk_watching = False
        self._fit_pending = False          # 창이 그려진 뒤 높이를 다시 맞출 예약 여부

        # 템플릿·배경·폰트 기본 자원을 exe 옆 data/ 에 풀지 않는다 (1.0.2) — [템플릿] 탭을 뺐고, /templates · /print-template API 는
        # data/ 가 없으면 exe 안의 기본 자원을 쓴다 (template.resolve_asset). 예전엔 켤 때마다 바탕 화면 · 다운로드의 exe 옆에 10MB 를 풀었다

        # UI 초기화
        make_dropdowns_toggle()
        make_scrollbars_light()
        root_configure_only_for_itself(self.root)
        self.setup_ui()

        # 터치 화면 보조 — 입력 칸을 터치하면 터치 키보드, 길게 누르면 편집 메뉴 (키보드 없는 키오스크용)
        touch.install(self.root)

        # app.* 로그를 서버를 켜기 전부터 로그 창·server.log 로
        attach_app_logging(self.log)

        # 비프린터 설정(포트·외부접속·키오스크)은 프린터 조회를 기다리지 않고 즉시 복원
        self._apply_saved_settings()

        # 인쇄 작업 워커 기동 + 인쇄 막힘 · 네트워크 종류 확인 (GET /status)
        jobs.start()
        start_monitors()

        # 자동 업데이트 — 새 판을 1시간마다 확인해 받아 둔다. 바꾸는 건 켤 때(printer_server.py → updater.apply_on_boot),
        # 밤 시간대(기본 22~05시, 인쇄가 10분 없을 때)와 [지금 바꾸기] 뿐이다 — 낮에 손님이 있을 때 저절로 꺼졌다 켜지지 않게
        # (1.0.2, app/updater.py). 업데이트 스레드는 끄라고만 알리고(_quit_for_update), 실제로 닫는 건 GUI 스레드(update_log)가 한다
        self._quit_for_update = False
        self.updater = updater.Updater(self.config, print_idle,
                                       lambda: setattr(self, "_quit_for_update", True),
                                       print_quiet_for=print_quiet_for)
        self.updater.start()
        from . import api as _api_module   # /status 에 업데이트 상태를 싣게
        _api_module.update_status_source = self.updater
        if self.updater.enabled():
            night = updater.format_window(self.updater.window())
            when = f"밤 {night} 사이 인쇄가 없을 때나 다음에 켤 때" if night else "다음에 켤 때"
            self._append_log(f"자동 업데이트 켜짐 — {self.updater.repo()} 의 새 판을 1시간마다 확인해 받아 두고, "
                             f"{when} 바꿉니다 (지금 바꾸려면 [지금 바꾸기])\n")
        elif updater.frozen() and not self.updater.repo():
            self._append_log("자동 업데이트 꺼짐 — 새 판을 올릴 저장소가 정해지지 않았습니다\n")
        if updater.AFTER_UPDATE_ARG in sys.argv:
            self._append_log(f"새 판 v{VERSION} 으로 바뀌었습니다 (설정 · 인쇄 기록은 그대로)\n")
            events.note(events.update_applied(VERSION))

        # 저장된 프린터를 먼저 고르고 서버를 바로 켠다 (1.0.4 — 프린터 목록 조회를 기다리지 않는다)
        saved_printer = self.config.get("printer", "")
        if saved_printer:
            self.selected_printer.set(saved_printer)
            set_selected_printer(saved_printer)
        self.root.after(1, self._start_on_launch)   # 창이 한 번 그려진 뒤 (묻는 창이 떠도 창 위에)
        # 윈도우 — 크기를 끌 때 위젯 창 300여 개를 모두 다시 칠하지 않게 (1.0.5, 바깥 틀 창이 생긴 뒤)
        self.root.after(0, lambda: no_full_redraw_on_resize(self.root))
        # 프린터 목록 로드 (백그라운드) 후 프린터 관련 설정 적용
        self.load_printers(then=self._apply_saved_printer)

        # 연결 종류 · 인쇄 막힘 표시 갱신 (상태 줄 오른쪽) · 업데이트 한 줄
        self.root.after(2000, self._refresh_health)
        self.root.after(1000, self._refresh_update_ui)

        # 프린터 상태 자동 갱신 타이머
        self.root.after(STATUS_REFRESH_MS, self._auto_refresh_printers)
        # 옛 판이 풀어 둔 프로그램 폴더(판마다 120~130MB) 정리 — 켜는 데 방해되지 않게 조금 뒤, 뒤 스레드에서 (app/cleanup.py)
        self.root.after(20000, cleanup.start)
        # 키오스크 화면이 닫혔는지 — 쉬운 기록에 한 줄 (윈도우)
        self.root.after(KIOSK_WATCH_MS, self._watch_kiosk)

        # 종료 시 정리
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        # 창이 만들어졌으니 onefile 스플래시를 내리고 기동 단계를 기록
        diag.dismiss_onefile_splash()
        diag.mark("gui created", f"log_dir={diag.log_dir()}")

    def _start_geometry(self):
        """처음 창 크기 · 자리 — 높이는 작업 영역에 맞춰(start_height), 화면에 넉넉히 들어가지 않으면 작업 영역 맨 위에 둔다
        (창 관리자가 아래로 비껴 놓으면 아래쪽 버튼이 잘린다). 자리(+x+y)는 물리 픽셀, 크기는 배율 전 단위다 (customtkinter)."""
        try:
            scaling = float(self.root._get_window_scaling())
        except Exception:
            scaling = 1.0
        try:
            top, work = work_area(self.root)
        except Exception:
            return f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}"
        height = start_height(work, scaling)
        if (height + TITLE_BAR + SCREEN_MARGIN) * scaling + 120 < work:
            return f"{WINDOW_WIDTH}x{height}"   # 넉넉하다 — 자리는 창 관리자에게
        try:
            x = max(0, int((self.root.winfo_screenwidth() - WINDOW_WIDTH * scaling) / 2))
        except Exception:
            x = 0
        return f"{WINDOW_WIDTH}x{height}+{x}+{max(0, int(top))}"

    def log(self, message):
        """로그 메시지를 큐에 추가"""
        self.log_queue.put(message)

    def _append_log(self, text):
        """로그 창에 텍스트 추가. MAX_LOG_LINES를 넘으면 앞에서 삭제 (링 버퍼)."""
        self.log_text.insert(tk.END, text)
        try:
            total = int(self.log_text.index("end-1c").split(".")[0])
            if total > MAX_LOG_LINES:
                self.log_text.delete("1.0", f"{total - MAX_LOG_LINES + 1}.0")
        except Exception as e:
            logger.debug("로그 버퍼 정리 실패: %s", e)
        self.log_text.see(tk.END)

    def load_printers(self, then=None):
        """프린터 목록·연결 여부를 백그라운드 스레드에서 조회 (GUI 블로킹 방지).

        then: 조회 완료 후 GUI 스레드에서 실행할 콜백 (설정 적용 등).
        """
        if self._printers_loading:
            return
        self._printers_loading = True

        def worker():
            try:
                printers = get_available_printers()
                default = get_default_printer()
                usb_presence = usb_port_presence()
                connected = {p["name"]: is_printer_connected(p["name"], usb_presence) for p in printers}
            except Exception as e:
                logger.warning("프린터 조회 실패: %s", e)
                printers, default, connected, usb_presence = [], None, {}, {}
            swaps = self._find_swaps(usb_presence)
            self.root.after(0, lambda: self._apply_printer_data(printers, default, connected, then, swaps))

        threading.Thread(target=worker, daemon=True).start()

    def _find_swaps(self, presence):
        """저장된 줄 가운데 USB 프린터가 뽑혀 같은 기종의 다른 대기열로 보내는 것 {줄 프린터: (대기열, 포트)} (1.0.3).
        인쇄 · 상태 확인과 같은 규칙(app/livequeue.py) — 줄에 '→ USB006 로 대신' 을 보이는 데만 쓴다. 뒤 스레드에서 부른다."""
        if os.name != "nt" or not presence:
            return {}
        try:
            names = list(dict.fromkeys(r["printer"] for r in aliases.load_rows(self.config.get) if r.get("printer")))
            if not names:
                return {}
            queues = livequeue.list_queues()
            swaps = {}
            for name in names:
                live = livequeue.live_queue(name, set(names) - {name}, presence, queues)
                if live and live != name:
                    swaps[name] = (live, livequeue.port_of(live, queues))
            return swaps
        except Exception as e:
            logger.debug("대신 쓸 대기열 조회 실패: %s", e)
            return {}

    def _apply_printer_data(self, printers, default_printer, connected, then=None, swaps=None):
        """백그라운드 조회 결과를 GUI에 반영 (GUI 스레드에서 실행)."""
        self._printers_loading = False
        self._printer_swaps = swaps or {}
        changed = (not self._printers_loaded
                   or [p["name"] for p in printers] != self.available_printers)
        self._printers_loaded = True
        self.available_printers = [p["name"] for p in printers]
        self._printer_connected = connected

        # 현재 선택 보존. 아직 아무것도 선택되지 않았을 때만 기본 프린터로 대체한다.
        # 선택된 프린터가 목록에서 잠시 사라진 경우(USB 분리·절전)는 선택을 유지하고
        # '미연결'로 표시 — 되돌아오면 그대로 다시 쓰인다.
        current = self.selected_printer.get()
        if not current:
            current = default_printer if default_printer in self.available_printers else ""
            self.selected_printer.set(current)

        # 모듈 상태 반영 (API 엔드포인트가 참조)
        set_selected_printer(current)

        first = self._printer_rows[0]
        if first["combo"].get() != current:
            first["combo"].set(current)
        for row in self._printer_rows:
            configure_if_changed(row["combo"], values=self._printer_choices(row["combo"].get()))
            self._refresh_row_summary(row)
            self._refresh_row_status(row, announce=True)

        # 주기 자동 갱신 시 로그 스팸 방지 — 목록이 실제로 바뀐 경우(최초 로드 포함)만 출력
        if changed:
            if not self.available_printers:
                self._append_log("경고: 설치된 프린터가 없습니다.\n")
            else:
                names = ", ".join(self.available_printers)
                self._append_log(f"프린터 {len(self.available_printers)}개 감지: {names}\n")

        if then:
            then()

    def _auto_refresh_printers(self):
        """주기적 프린터 상태 갱신 (창이 떠 있는 동안)."""
        self.load_printers()
        self.root.after(STATUS_REFRESH_MS, self._auto_refresh_printers)

    def _is_connected(self, name):
        """프린터 연결 여부. 첫 조회가 끝나기 전이면 None, 목록에 없는(Windows에서 지워진) 프린터는 False."""
        if not self._printers_loaded:
            return None
        return bool(self._printer_connected.get(name, False))

    def refresh_printers(self):
        """프린터 목록 새로고침 — 모든 프린터 줄의 선택지·연결 상태·용지 표시에 반영된다"""
        self._default_paper_cache.clear()
        self._append_log("\n프린터 목록을 새로고침합니다...\n")
        self._printers_loaded = False   # 수동 새로고침은 목록 불변이어도 결과 로그 출력
        self.load_printers()

    def setup_ui(self):
        f = lambda size=12, weight="normal", **kw: theme.font(ctk, size, weight, **kw)   # noqa: E731 — 맑은 고딕

        # ── 머리줄 (하늘색 바탕) — 코끼리공장 프린터 · 판 · 서버 상태 ──
        header = ctk.CTkFrame(self.root, fg_color="transparent")
        header.pack(fill='x', padx=16, pady=(10, 6))
        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.pack(side='left')
        ctk.CTkLabel(brand, text=APP_NAME, font=f(20, "bold"), text_color=theme.NAVY).pack(side='left')
        version_pill = ctk.CTkLabel(brand, text=f"v{VERSION}", font=f(12, "bold"), text_color="#ffffff",
                                    fg_color=theme.ORANGE, corner_radius=11, height=22, width=58, cursor="hand2")
        version_pill.pack(side='left', padx=(10, 0))
        version_pill.bind("<Button-1>", lambda e: self._show_changelog())
        ctk.CTkLabel(brand, text=APP_NAME_EN, font=f(11), text_color=theme.NAVY).pack(side='left', padx=(10, 0))

        # 서버 상태 — 흰 알약 안에 점 · 글자 (실행 중 초록 / 중지 빨강)
        status_frame = ctk.CTkFrame(header, fg_color=theme.CARD, corner_radius=18, height=36)
        status_frame.pack(side='right')
        self.status_indicator = ctk.CTkLabel(status_frame, text="●", font=f(16), text_color=theme.BAD, width=16)
        self.status_indicator.pack(side='left', padx=(14, 4), pady=4)
        self.status_label = ctk.CTkLabel(status_frame, text="서버 중지됨", font=f(13, "bold"), text_color=theme.INK)
        self.status_label.pack(side='left', padx=(0, 16), pady=4)

        # ── 서버 정보 카드 — 주소 · 판(업데이트) · 이 PC 의 상태 ──
        info_card = theme.card(ctk, self.root)
        info_card.pack(fill='x', padx=16, pady=(0, 8))
        info_frame = ctk.CTkFrame(info_card, fg_color="transparent")
        info_frame.pack(fill='x', padx=16, pady=(8, 2))

        ctk.CTkLabel(info_frame, text="서버 주소", font=f(12), text_color=theme.MUTE).pack(side='left', padx=(0, 6))
        self.url_label = ctk.CTkLabel(
            info_frame,
            text=f"http://localhost:{DEFAULT_PORT}",
            font=f(12, "bold"),
            text_color=theme.PURPLE
        )
        self.url_label.pack(side='left')

        # 버전 · 업데이트 한 줄 — 지금 판 · 새 판 · 받는 중 (클릭 시 릴리스 노트, 마우스를 올리면 자세히) (1.0.2)
        self.version_inline = ctk.CTkLabel(
            info_frame,
            text=f"  ·  v{VERSION}",
            font=f(12, underline=True),
            text_color=theme.PURPLE,
            cursor="hand2"
        )
        self.version_inline.pack(side='left')
        self.version_inline.bind("<Button-1>", lambda e: self._show_changelog())
        Tooltip(self.version_inline, self._update_tip)

        # 업데이트 버튼 — 낮에는 저절로 바꾸지 않는다. 받아 둔 새 판은 밤(인쇄 없을 때) · 켤 때 바뀌고, 지금 바꾸려면 [지금 v… 로 바꾸기]
        update_frame = ctk.CTkFrame(info_frame, fg_color="transparent")
        update_frame.pack(side='right')
        self.update_check_button = ctk.CTkButton(
            update_frame, text="업데이트 확인", command=self._on_check_update,
            font=f(11, "bold"), width=96, height=28, **theme.SECONDARY)
        self.update_check_button.pack(side='left', padx=(0, 4))
        self.update_apply_button = ctk.CTkButton(
            update_frame, text="지금 바꾸기", command=self._on_apply_update,
            font=f(11, "bold"), width=140, height=28, **theme.PRIMARY)
        self._update_apply_shown = False   # 받아 둔 판이 있을 때만 보인다

        # 이 PC 의 상태 — 인터넷 연결 종류 · 인쇄 막힘 (GET /status 와 같은 값). 어느 탭에 있든 보이게 정보 카드 아래 줄에
        health_row = ctk.CTkFrame(info_card, fg_color="transparent")
        health_row.pack(fill='x', padx=16, pady=(2, 8))
        # 알약 셋 — 인터넷 · 인쇄 · 기기 ID 를 따로 칠한다 (1.0.4 — 프린터가 빠져도 인터넷은 초록 그대로)
        self.health_labels = []
        for wrap in (220, 420, 160):
            pill = ctk.CTkLabel(
                health_row, text="", font=f(12, "bold"), text_color=theme.MUTE, fg_color="transparent",
                corner_radius=12, height=24, anchor='w', justify='left', wraplength=wrap)
            pill.pack(side='left', padx=(0, 6))
            self.health_labels.append(pill)
        self._health_shown = None
        # 받아 둔 새 판이 언제 바뀌는지 — '새 판은 오늘 밤 22시 이후 바뀜' (위 줄에 붙이면 [지금 바꾸기] 버튼이 밀려 잘린다)
        self.update_note = ctk.CTkLabel(health_row, text="", font=f(12, "bold"), text_color=theme.WARN)
        self.update_note.pack(side='right')

        # 하단 정보 (상태 문구·고객지원·버전)와 제어 버튼은 탭보다 먼저 아래쪽에 자리를 받는다 — 창이 작아도 가려지지 않게.
        # pack 은 배치 순서대로 공간을 나눠 준다 (탭은 남은 자리를 받고, [기본] 탭 안은 넘치면 스크롤된다)
        bottom_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom_frame.pack(side='bottom', fill='x', padx=18, pady=(0, 8))

        self.info_label = ctk.CTkLabel(bottom_frame, text="준비됨", font=f(12), text_color=theme.NAVY)
        self.info_label.pack(side='left')

        # 오른쪽 하단: 버전 및 고객지원 링크
        right_frame = ctk.CTkFrame(bottom_frame, fg_color="transparent")
        right_frame.pack(side='right')

        help_link = ctk.CTkLabel(
            right_frame,
            text="도움말",
            font=f(12, "bold", underline=True),
            text_color=theme.NAVY,
            cursor="hand2"
        )
        help_link.pack(side='left', padx=(0, 12))
        help_link.bind("<Button-1>", lambda e: webbrowser.open(HELP_URL))

        version_label = ctk.CTkLabel(
            right_frame,
            text=f"v{VERSION}",
            font=f(12, "bold", underline=True),
            text_color=theme.NAVY,
            cursor="hand2"
        )
        version_label.pack(side='left')
        version_label.bind("<Button-1>", lambda e: self._show_changelog())

        # 제어 버튼 — [▶ 시작] 주황, [■ 중지] 빨간 테두리, [↻ 재시작] 보라 테두리
        button_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        button_frame.pack(side='bottom', fill='x', padx=16, pady=8)

        self.start_button = ctk.CTkButton(
            button_frame,
            text="▶ 시작",
            command=self.start_server,
            font=f(15, "bold"),
            width=214,
            height=46,
            **theme.PRIMARY
        )
        self.start_button.pack(side='left', padx=(0, 8))

        self.stop_button = ctk.CTkButton(
            button_frame,
            text="■ 중지",
            command=self.stop_server,
            font=f(15, "bold"),
            width=214,
            height=46,
            state='disabled',
            **theme.DANGER
        )
        self.stop_button.pack(side='left', padx=8)

        self.restart_button = ctk.CTkButton(
            button_frame,
            text="↻ 재시작",
            command=self.restart_server,
            font=f(15, "bold"),
            width=214,
            height=46,
            state='disabled',
            **theme.SECONDARY
        )
        self.restart_button.pack(side='left', padx=(8, 0))

        # ── 탭 ── [기본] = 지점 · 프린터 · 키오스크 (자주 안 쓰는 칸은 [고급 설정] 안), [기록] = 지금 일어나는 일 (1.0.2 — 예전
        # [템플릿] 탭 자리. 아이마음 · 장난감 키오스크는 템플릿을 쓰지 않는다. /templates · /print-template API 는 그대로)
        self.tabview = ctk.CTkTabview(self.root, height=300, fg_color=theme.CARD, corner_radius=theme.CARD_RADIUS)
        self.tabview.pack(fill='both', expand=True, padx=16, pady=(0, 0))
        debounce_redraw(self.tabview)   # 창 높이를 끄는 동안 큰 흰 카드는 멈춘 뒤 한 번만 다시 그린다
        freeze_while_resizing(self.root, self.tabview)   # 끄는 동안 탭 카드 전체를 그 크기로 붙잡는다 (1.0.4)
        try:
            self.tabview._segmented_button.configure(font=f(13, "bold"), height=32)
        except Exception:   # customtkinter 안쪽 이름이 바뀌면 기본 글꼴 그대로
            pass
        tab_basic = self.tabview.add(TAB_BASIC)
        tab_log = self.tabview.add(TAB_LOG)
        for tab in (tab_basic, tab_log):   # 탭 바탕(흰 사각형)도 멈춘 뒤 한 번 — 바탕과 같은 색이라 늦어도 보이지 않는다
            debounce_redraw(tab)

        # [기본] 탭 아래 — 최근 기록 몇 줄 (먼저 아래에 자리를 받아 창이 작아도 보인다)
        self._build_recent_lines(tab_basic)
        # 나머지는 스크롤되는 칸 안 — [고급 설정] 을 펴서 넘치면 스크롤 (넘치지 않으면 스크롤 막대를 숨긴다)
        self.basic_body = ctk.CTkScrollableFrame(tab_basic, fg_color="transparent", corner_radius=0, height=200)
        self.basic_body.pack(fill='both', expand=True)
        debounce_redraw(getattr(self.basic_body, "_parent_frame", None))   # 스크롤 칸의 바깥 틀 (투명)

        self._hide_scrollbar_when_fits(self.basic_body)
        self._build_server_tab(self.basic_body)
        self._build_kiosk_tab(self.basic_body)
        self._build_advanced(self.basic_body)
        self._build_log_tab(tab_log)

        # 로그 업데이트 타이머
        self.update_log()

    def _build_server_tab(self, parent):
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        site_frame = ctk.CTkFrame(parent, fg_color="transparent")
        site_frame.pack(fill='x', padx=10, pady=(4, 0))
        # 지점 이름(예: 동탄 1호점) — 관리자 화면에 이 이름으로 뜨고 "동탄" 지역으로 묶인다 (키오스크 사이트가 GET /status 로 읽는다)
        ctk.CTkLabel(site_frame, text="지점 이름:", font=font).pack(side='left', padx=5)
        self.site_entry = ctk.CTkEntry(
            site_frame, textvariable=self.site_var, placeholder_text="예: 동탄점", font=font, width=180)
        self.site_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            site_frame, text="저장", command=self._save_site, font=font, width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        # 프린터 설정 — 제목 옆에 새로고침(전체 프린터 목록·상태), 그 아래 프린터 줄
        printer_frame = theme.section(ctk, parent)
        printer_frame.pack(fill='x', padx=10, pady=5)

        printer_header = ctk.CTkFrame(printer_frame, fg_color="transparent")
        printer_header.pack(fill='x', padx=10, pady=(8, 4))
        ctk.CTkLabel(
            printer_header, text="프린터 설정",
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"), text_color=theme.PURPLE
        ).pack(side='left')
        ctk.CTkButton(
            printer_header,
            text="새로고침",
            command=self.refresh_printers,
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            width=70,
            height=24,
            **theme.SECONDARY
        ).pack(side='left', padx=(10, 0))

        # 프린터 줄 — 첫 줄이 기본 프린터(끝에 +), +로 추가한 줄은 끝에 −
        self.printer_rows_container = ctk.CTkFrame(printer_frame, fg_color="transparent")
        self.printer_rows_container.pack(fill='x', padx=10, pady=(2, 0))
        self._add_printer_row()

        # 자동 실행 체크박스 (외부 접속 · 원격 제어 허용은 [고급 설정] 안)
        auto_start_frame = ctk.CTkFrame(printer_frame, fg_color="transparent")
        auto_start_frame.pack(fill='x', padx=10, pady=(4, 8))

        self.auto_start_check = ctk.CTkCheckBox(
            auto_start_frame,
            text="Windows 시작 시 자동 실행",
            variable=self.auto_start_var,
            command=self._on_auto_start_changed,
            font=font
        )
        self.auto_start_check.pack(side='left')

        self.auto_start_info = ctk.CTkLabel(
            auto_start_frame,
            text="",
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            text_color=theme.MUTE
        )
        self.auto_start_info.pack(side='left', padx=5)

    def _build_kiosk_tab(self, parent):
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        # 키오스크 설정 프레임 — 주소와 자동 열기만 (확대율 · 시작 옵션 · 크롬 안내는 [고급 설정] 안)
        kiosk_frame = create_labeled_frame(parent, "키오스크 설정")
        kiosk_frame.pack(fill='x', padx=10, pady=5)

        kiosk_url_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        kiosk_url_frame.pack(fill='x', padx=10, pady=(0, 4))

        ctk.CTkLabel(kiosk_url_frame, text="URL:", font=font).pack(side='left', padx=5)

        self.kiosk_url_entry = ctk.CTkEntry(
            kiosk_url_frame,
            textvariable=self.kiosk_url_var,
            font=font,
            width=260
        )
        self.kiosk_url_entry.pack(side='left', padx=(5, 2))
        # 적은 주소는 칸을 벗어나거나 Enter 면 남긴다 — [저장] 은 '저장된 URL' 목록에 더하는 것 (예전엔 [저장] 을 안 누르면
        # 다음에 켤 때 주소가 비어 있었다, 현장 2026-10-27)
        for sequence in ("<FocusOut>", "<Return>"):
            self.kiosk_url_entry.bind(sequence, lambda _event: self._remember_kiosk_inputs(), add="+")

        self.kiosk_url_menu = ctk.CTkOptionMenu(
            kiosk_url_frame,
            values=["(저장된 URL)"],
            command=self._on_kiosk_url_selected,
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            width=30
        )
        self.kiosk_url_menu.pack(side='left', padx=2)

        ctk.CTkButton(
            kiosk_url_frame,
            text="저장",
            command=self._save_kiosk_url,
            font=font,
            width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            kiosk_url_frame,
            text="삭제",
            command=self._delete_kiosk_url,
            font=font,
            width=60,
            **theme.DANGER
        ).pack(side='left', padx=2)

        auto_open_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        auto_open_frame.pack(fill='x', padx=10, pady=(0, 10))
        ctk.CTkCheckBox(
            auto_open_frame,
            text="서버 시작 시 크롬 자동 열기 (풀스크린)",
            variable=self.kiosk_auto_open_var,
            command=self._on_kiosk_auto_open_changed,
            font=font
        ).pack(side='left', padx=5)

    def _build_advanced(self, parent):
        """[고급 설정] — 현장에서 거의 손대지 않는 칸 (포트 · 외부 접속 · 원격 제어 · 확대율 · 시작 옵션 · 설명 글).
        기본은 접혀 있고, 편 상태는 설정(gui_advanced_open)에 남는다. 칸의 동작은 예전 그대로다."""
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        small = ctk.CTkFont(family="맑은 고딕", size=11)
        toggle_row = ctk.CTkFrame(parent, fg_color="transparent")
        toggle_row.pack(fill='x', padx=10, pady=(4, 2))
        self.advanced_button = ctk.CTkButton(
            toggle_row, text="", command=self._toggle_advanced,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"), width=130, height=28, **theme.QUIET)
        self.advanced_button.pack(side='left')
        ctk.CTkLabel(toggle_row, text="포트 · 외부 접속 · 원격 제어 · 업데이트 시간 · 확대율 · 시작 옵션", font=small,
                     text_color=theme.MUTE).pack(side='left', padx=(10, 0))

        adv = self.advanced_frame = theme.section(ctk, parent)
        self._advanced_open = False   # _apply_saved_settings 가 설정대로 편다

        # 서버 — 포트 · 외부 접속 허용 · 원격 제어 허용
        ctk.CTkLabel(adv, text="서버", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"),
                     text_color=theme.PURPLE).pack(anchor='w', padx=14, pady=(10, 2))
        port_frame = ctk.CTkFrame(adv, fg_color="transparent")
        port_frame.pack(fill='x', padx=10, pady=(0, 4))
        ctk.CTkLabel(port_frame, text="포트:", font=font).pack(side='left', padx=5)
        self.port_entry = ctk.CTkEntry(port_frame, textvariable=self.port_var, font=font, width=70)
        self.port_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            port_frame, text="저장", command=self._save_port, font=font, width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        # 외부 접속 허용 체크박스
        self.allow_external_check = ctk.CTkCheckBox(
            adv,
            text="외부 접속 허용 (같은 네트워크)",
            variable=self.allow_external_var,
            command=self._on_allow_external_changed,
            font=font
        )
        self.allow_external_check.pack(anchor='w', padx=15, pady=(2, 4))

        # 원격 제어 허용 (POST /shutdown, /close-kiosk를 같은 네트워크에서도 허용)
        self.allow_remote_control_check = ctk.CTkCheckBox(
            adv,
            text="원격 제어 허용 — 다른 기기에서 /shutdown·/close-kiosk 호출 가능 (기본: 같은 PC만)",
            variable=self.allow_remote_control_var,
            command=self._on_allow_remote_control_changed,
            font=font
        )
        self.allow_remote_control_check.pack(anchor='w', padx=15, pady=(2, 6))

        # 업데이트 시간 — 받아 둔 새 판을 밤에 저절로 바꾸는 시간대 (PC 시계). 비우면 끔 — 켤 때 · [지금 바꾸기] 로만 (1.0.2)
        ctk.CTkLabel(adv, text="업데이트", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"),
                     text_color=theme.PURPLE).pack(anchor='w', padx=14, pady=(6, 2))
        window_frame = ctk.CTkFrame(adv, fg_color="transparent")
        window_frame.pack(fill='x', padx=10, pady=(0, 2))
        ctk.CTkLabel(window_frame, text="밤에 바꾸는 시간:", font=font).pack(side='left', padx=5)
        self.update_window_entry = ctk.CTkEntry(
            window_frame, textvariable=self.update_window_var, placeholder_text="비우면 끔", font=font, width=120)
        self.update_window_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            window_frame, text="저장", command=self._save_update_window, font=font, width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)
        ctk.CTkLabel(
            adv, text=f"받아 둔 새 판을 이 시간에 인쇄가 10분 없으면 바꿉니다 (PC 시계, 기본 {updater.DEFAULT_WINDOW}). "
                      "비우면 밤에는 바꾸지 않고 켤 때 · [지금 바꾸기] 로만 바뀝니다.",
            font=small, text_color=theme.MUTE, wraplength=560, justify='left').pack(fill='x', padx=15, pady=(0, 6), anchor='w')

        # 키오스크 크롬 — 확대율 · 시작 옵션 · 로컬 네트워크 안내
        ctk.CTkLabel(adv, text="키오스크 크롬", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"),
                     text_color=theme.PURPLE).pack(anchor='w', padx=14, pady=(6, 2))
        kiosk_zoom_frame = ctk.CTkFrame(adv, fg_color="transparent")
        kiosk_zoom_frame.pack(fill='x', padx=10, pady=(0, 4))
        ctk.CTkLabel(kiosk_zoom_frame, text="확대율:", font=font).pack(side='left', padx=5)
        self.kiosk_zoom_entry = ctk.CTkEntry(kiosk_zoom_frame, textvariable=self.kiosk_zoom_var, font=font, width=60)
        self.kiosk_zoom_entry.pack(side='left', padx=2)
        ctk.CTkLabel(kiosk_zoom_frame, text="%", font=font).pack(side='left')
        ctk.CTkButton(
            kiosk_zoom_frame, text="저장", command=self._save_kiosk_zoom, font=font, width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=(10, 2))

        # Chrome 시작 옵션 — 고정 옵션 뒤에 덧붙임 (다음에 키오스크를 열 때 적용). 기본 1칸, +로 칸 추가 / −로 제거
        self.kiosk_args_container = ctk.CTkFrame(adv, fg_color="transparent")
        self.kiosk_args_container.pack(fill='x', padx=10, pady=(0, 4))
        self._add_kiosk_arg_row()

        # 카메라 자동 허용 — 크롬 정책(관리자 권한). 버튼 옆은 지금 키오스크 주소가 정책에 들어 있는지 (1.0.3)
        camera_frame = ctk.CTkFrame(adv, fg_color="transparent")
        camera_frame.pack(fill='x', padx=10, pady=(2, 0))
        self.camera_button = ctk.CTkButton(
            camera_frame, text="카메라 자동 허용 설정 (관리자 권한)", command=self._on_camera_policy, font=font, width=250,
            **theme.SECONDARY)
        self.camera_button.pack(side='left', padx=5)
        self.camera_status = ctk.CTkLabel(camera_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
                                          text_color=theme.MUTE)
        self.camera_status.pack(side='left', padx=(8, 0))
        ctk.CTkLabel(
            adv, text=CAMERA_POLICY_HINT, font=small, text_color=theme.MUTE,
            wraplength=560, justify='left').pack(fill='x', padx=15, pady=(2, 2), anchor='w')
        self._camera_status_job = None
        self._camera_busy = False
        self.kiosk_url_var.trace_add("write", lambda *_: self._schedule_camera_status())

        # 크롬 142 부터 공개(HTTPS) 사이트가 이 PC(localhost)를 부르면 크롬이 '로컬 네트워크' 허용을 한 번 묻는다 — 화면에서 [허용].
        # 예전 [크롬 허용 미리 하기] 버튼(관리자로 크롬 정책 기록)은 다른 PC 의 디펜더가 막아 뺐다 (2026-10-24, 사용자 결정)
        ctk.CTkLabel(
            adv, text=CHROME_LOCAL_NETWORK_HINT, font=small, text_color=theme.MUTE,
            wraplength=560, justify='left').pack(fill='x', padx=15, pady=(2, 6), anchor='w')

        # 프린터 줄 설명
        ctk.CTkLabel(adv, text="프린터 줄", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"),
                     text_color=theme.PURPLE).pack(anchor='w', padx=14, pady=(4, 2))
        ctk.CTkLabel(
            adv,
            text="※ 첫 줄 = 기본 프린터. 사이트가 용지 크기를 보내면 [속성]에서 그 용지로 정해 둔 줄로 갑니다. "
                 "별칭 뒤에 쉼표로 사이트가 보내는 이름을 더 적으면(예: 포토카드, card) 같은 크기 줄을 그 이름으로 가릅니다.",
            font=small,
            text_color=theme.MUTE,
            wraplength=560,
            justify='left'
        ).pack(padx=15, pady=(0, 10), anchor='w')
        self._show_advanced(False, remember=False)

    def _show_advanced(self, open_, remember=True):
        """[고급 설정] 펴기 · 접기. remember: 편 상태를 설정에 남긴다 (다음에 켤 때도 그대로)."""
        self._advanced_open = bool(open_)
        if self._advanced_open:
            self.advanced_frame.pack(fill='x', padx=10, pady=(2, 6))
        else:
            self.advanced_frame.pack_forget()
            # 아래로 내린 채 접으면 줄어든 칸이 보이는 곳 위로 밀려나 그려지지 않는다 — Tk 는 보이는 곳 밖의 캔버스 창을 숨기고,
            # 숨은 칸은 크기 바뀜(Configure)을 알리지 않아 스크롤 범위가 편 높이 그대로 남는다. 빈 칸(맥은 접기 전 그림)만
            # 보이고 위로 올려야 돌아왔다 (1.0.2 부터, 1.0.3 2차 점검에서 창을 띄워 찾음). 접으면 맨 위로
            canvas = getattr(getattr(self, "basic_body", None), "_parent_canvas", None)
            if canvas is not None:
                try:
                    canvas.yview_moveto(0)
                except tk.TclError:
                    pass
        self.advanced_button.configure(text=("고급 설정  ▾" if self._advanced_open else "고급 설정  ▸"))
        if remember:
            self.config.set(ADVANCED_OPEN_KEY, self._advanced_open)
        self._fit_extra_rows()

    def _toggle_advanced(self):
        self._show_advanced(not self._advanced_open)

    @staticmethod
    def _hide_scrollbar_when_fits(scrollable):
        """CTkScrollableFrame 의 스크롤 막대를 내용이 넘칠 때만 보인다 (customtkinter 5.2 안쪽 이름 — 바뀌면 늘 보인다)."""
        try:
            canvas, bar = scrollable._parent_canvas, scrollable._scrollbar
        except AttributeError:
            return

        pending = {"job": None}

        def check():
            pending["job"] = None
            try:
                if canvas.winfo_height() <= 1:
                    return   # 아직 그려지지 않았다
                fits = scrollable.winfo_reqheight() <= canvas.winfo_height() + 2
                shown = bool(bar.winfo_manager())
                if fits and shown:
                    bar.grid_remove()
                    canvas.yview_moveto(0)
                elif not fits and not shown:
                    bar.grid()
            except tk.TclError:
                pass

        def later(_event=None):
            # 창을 끄는 동안은 미뤘다가 멈춘 뒤 한 번 (1.0.3) — 막대를 넣고 빼면 칸 너비가 바뀌어 다시 배치가 돈다
            if pending["job"] is not None:
                canvas.after_cancel(pending["job"])
            pending["job"] = canvas.after(RESIZE_SETTLE_MS, check)
        scrollable.bind("<Configure>", later, add="+")
        canvas.bind("<Configure>", later, add="+")

    def _build_recent_lines(self, parent):
        """[기본] 탭 아래 — 쉬운 기록 최근 RECENT_LINES 줄 (app/events.py). [전체 보기] 는 [기록] 탭으로."""
        frame = ctk.CTkFrame(parent, fg_color=theme.LAV_SOFT, corner_radius=theme.SECTION_RADIUS)
        frame.pack(side='bottom', fill='x', padx=10, pady=(4, 6))
        head = ctk.CTkFrame(frame, fg_color="transparent")
        head.pack(fill='x', padx=12, pady=(6, 0))
        ctk.CTkLabel(head, text="최근 기록", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
                     text_color=theme.PURPLE).pack(side='left')
        more = ctk.CTkLabel(head, text="기록 전체 보기 ›", font=ctk.CTkFont(family="맑은 고딕", size=11, underline=True),
                            text_color=theme.PURPLE, cursor="hand2")
        more.pack(side='right')
        more.bind("<Button-1>", lambda e: self.tabview.set(TAB_LOG))
        self._recent_labels = []
        for _ in range(RECENT_LINES):
            label = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=11), anchor='w',
                                 justify='left', height=18, text_color=theme.MUTE)
            label.pack(fill='x', padx=14)
            self._recent_labels.append(label)
        ctk.CTkFrame(frame, fg_color="transparent", height=4).pack()
        self._refresh_recent_lines()

    def _refresh_recent_lines(self):
        lines = events.feed.recent(RECENT_LINES)
        if not lines:
            texts = [("아직 기록이 없습니다", theme.MUTE)] + [("", theme.MUTE)] * (RECENT_LINES - 1)
        else:
            texts = [(f"{line['time']}   {line['text']}", FEED_COLORS[line["level"]]) for line in lines]   # 새 줄이 아래
            texts += [("", theme.MUTE)] * (RECENT_LINES - len(texts))
        for label, (text, color) in zip(self._recent_labels, texts):
            label.configure(text=text, text_color=color)

    def _build_log_tab(self, parent):
        """[기록] 탭 — 쉬운 기록 (지금 일어나는 일) + [자세히 보기] 를 누르면 기술 기록(서버 로그)."""
        head = ctk.CTkFrame(parent, fg_color="transparent")
        head.pack(fill='x', padx=10, pady=(4, 2))
        ctk.CTkLabel(head, text="지금 일어나는 일", font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
                     text_color=theme.PURPLE).pack(side='left')
        ctk.CTkLabel(head, text=f"최근 {events.MAX_LINES}줄 · 빨강 = 확인할 일 · 초록 = 다시 정상",
                     font=ctk.CTkFont(family="맑은 고딕", size=11), text_color=theme.MUTE).pack(side='left', padx=(10, 0))

        self.feed_text = ctk.CTkTextbox(parent, wrap=tk.WORD, height=160, font=ctk.CTkFont(family="맑은 고딕", size=13))
        quiet_textbox(self.feed_text)
        self.feed_text.pack(fill='both', expand=True, padx=10, pady=(2, 4))
        self.feed_text.tag_config("time", foreground=theme.MUTE)
        for level, color in FEED_COLORS.items():
            self.feed_text.tag_config(f"lv_{level}", foreground=color)
        self.feed_text.configure(state='disabled')
        self._feed_seq = 0

        detail_row = ctk.CTkFrame(parent, fg_color="transparent")
        detail_row.pack(fill='x', padx=10, pady=(0, 4))
        self.detail_button = ctk.CTkButton(
            detail_row, text="자세히 보기  ▸", command=self._toggle_detail_log,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"), width=130, height=28, **theme.QUIET)
        self.detail_button.pack(side='left')
        ctk.CTkLabel(detail_row, text="기술 기록 — 문제를 물어볼 때 보여 주세요 (server.log 에도 남습니다)",
                     font=ctk.CTkFont(family="맑은 고딕", size=11), text_color=theme.MUTE).pack(side='left', padx=(10, 0))

        # 기술 기록(예전 '서버 로그' 칸) — 접혀 있어도 글은 계속 쌓인다
        self.log_text = ctk.CTkTextbox(parent, wrap=tk.WORD, height=200, font=ctk.CTkFont(family="맑은 고딕", size=12))
        quiet_textbox(self.log_text)
        self._detail_open = False

    def _toggle_detail_log(self):
        self._detail_open = not self._detail_open
        if self._detail_open:
            self.log_text.pack(fill='both', expand=True, padx=10, pady=(0, 8))
            self.log_text.see(tk.END)
        else:
            self.log_text.pack_forget()
        self.detail_button.configure(text="자세히 접기  ▾" if self._detail_open else "자세히 보기  ▸")

    def _pull_feed(self):
        """쉬운 기록의 새 줄을 [기록] 탭 · 최근 기록에 (update_log 가 LOG_POLL_MS 마다)."""
        lines = events.feed.since(self._feed_seq)
        if not lines:
            return False
        self._feed_seq = lines[-1]["seq"]
        box = self.feed_text
        box.configure(state='normal')
        for line in lines:
            box.insert(tk.END, f"{line['time']}   ", "time")
            box.insert(tk.END, f"{line['text']}\n", f"lv_{line['level']}")
        try:
            total = int(box.index("end-1c").split(".")[0])
            if total > events.MAX_LINES + 1:
                box.delete("1.0", f"{total - events.MAX_LINES}.0")
        except Exception as e:
            logger.debug("기록 칸 정리 실패: %s", e)
        box.see(tk.END)
        box.configure(state='disabled')
        self._refresh_recent_lines()
        return True

    def _add_kiosk_arg_row(self, text=""):
        """시작 옵션 입력 칸 추가. 첫 칸에는 +(칸 추가), 나머지 칸에는 −(칸 제거) 버튼이 붙는다."""
        first = not self._kiosk_arg_rows
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        frame = ctk.CTkFrame(self.kiosk_args_container, fg_color="transparent")
        frame.pack(fill='x', pady=(0, EXTRA_ROW_GAP))
        row = {"frame": frame}

        ctk.CTkLabel(frame, text="시작 옵션:" if first else "", font=font, width=64, anchor='w').pack(side='left', padx=5)

        # textvariable을 쓰면 placeholder가 표시되지 않아 Entry 값을 직접 읽고 쓴다 (_kiosk_arg_text/_set_kiosk_arg_text)
        row["entry"] = ctk.CTkEntry(
            frame, placeholder_text="예: --disable-pinch", font=font, width=220)
        row["entry"].pack(side='left', padx=(5, 2))
        if text:
            row["entry"].insert(0, text)
        # 적고 칸을 벗어나거나 Enter 면 그대로 남긴다 — [저장] 은 '저장된 옵션' 목록에 더하는 것 (예전엔 [저장] 을 안 누르면 다음에
        # 켤 때 칸이 비어 있었다 — 키오스크는 적은 옵션으로 열리니 된 줄 알았다, 현장 2026-10-27)
        for sequence in ("<FocusOut>", "<Return>"):
            row["entry"].bind(sequence, lambda _event: self._remember_kiosk_inputs(), add="+")

        # 고른 값은 입력 칸에 넣고 메뉴 표시는 고정 라벨로 되돌린다 — 긴 옵션이 줄을 밀어내지 않게
        row["menu"] = ctk.CTkOptionMenu(
            frame,
            values=[KIOSK_ARGS_MENU_EMPTY],
            command=lambda value, r=row: self._on_kiosk_arg_selected(r, value),
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            width=100,
            dynamic_resizing=False
        )
        row["menu"].set(KIOSK_ARGS_MENU_LABEL)
        row["menu"].pack(side='left', padx=2)

        ctk.CTkButton(
            frame,
            text="저장",
            command=lambda r=row: self._save_kiosk_arg(r),
            font=font,
            width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            frame,
            text="삭제",
            command=lambda r=row: self._delete_kiosk_arg(r),
            font=font,
            width=60,
            **theme.DANGER
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            frame,
            text="+" if first else "−",
            command=self._on_add_kiosk_arg_row if first else (lambda r=row: self._remove_kiosk_arg_row(r)),
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            width=30,
            **(theme.SECONDARY if first else theme.QUIET)
        ).pack(side='left', padx=2)

        self._kiosk_arg_rows.append(row)
        self._update_kiosk_arg_menus()
        self._fit_extra_rows()
        return row

    def _server_url(self):
        """표시용 서버 주소 — 외부 접속 허용 시 내부 IP, 차단 시 localhost."""
        host = get_local_ip() if allow_external(self.config) else "localhost"
        return f"http://{host}:{self.config.port}"

    def _update_url_label(self):
        self.url_label.configure(text=self._server_url())

    def start_server(self):
        if self.is_running:
            return

        self._append_log(f"\n{'=' * 50}\n서버를 시작합니다...\n")

        port = self.config.port
        host = bind_host(self.config)   # 기본은 같은 PC 만 (127.0.0.1) — 1.0.2
        self._update_url_label()
        self.server = UvicornServer(host=host, port=port, log_callback=self.log)
        self._server_generation += 1
        gen = self._server_generation
        self.server.start()
        self.is_running = True
        self.update_ui_state(running=True)
        self.root.after(SERVER_POLL_MS, lambda: self._poll_server_started(0, gen))

    def _poll_server_started(self, attempts, gen):
        """uvicorn started 속성을 폴링하여 시작 성공/실패를 판정."""
        if gen != self._server_generation or not self.is_running or self.server is None:
            return
        if self.server.started:
            self._append_log("\n✓ 서버가 성공적으로 시작되었습니다!\n")
            events.note(events.server_started())
            after_update, self._after_update = self._after_update, False   # 이번 한 번만 — 다음 [재시작]은 평소처럼 다시 연다
            if after_update:
                # 업데이트로 켜진 새 판 — 이 서버가 /health 에 답하면 '켜졌음' 표시를 남긴다. 교체 스크립트가 그 표시를 HEALTH_WAIT(180초)까지
                # 기다렸다가 안 오면 옛 판으로 되돌린다 (app/updater.py, 2026-12-02). 묻는 건 뒤 스레드에서 — 창을 붙잡지 않게
                updater.confirm_after_update(getattr(self.server, "port", None))
            if self.kiosk_auto_open_var.get() and self.kiosk_url_var.get().strip():
                if after_update and kiosk.kiosk_running():
                    # 업데이트로 다시 켜졌다 — 키오스크 창은 그대로 떠 있다. 다시 열면 손님 화면이 처음으로 돌아간다
                    self._append_log("키오스크 창이 이미 떠 있어 그대로 둡니다\n")
                    events.kiosk_state(True)
                else:
                    if after_update and kiosk.close_legacy_kiosk():
                        # 1.0.1 → 1.0.2: 옛 판이 연 창(예전 프로필 CoreDotKiosk)은 새 판이 닫을 수 없다 — 한 번 닫고 새 프로필로 연다
                        self._append_log("예전 판이 연 키오스크 창을 닫고 새로 엽니다 (키오스크 크롬 프로필 이름이 바뀌었습니다)\n")
                    self.root.after(1, self._open_kiosk_chrome)   # 예전 0.5초 쉼 — 서버는 이미 받을 수 있다 (1.0.4)
            return
        if self.server.is_alive() and attempts < SERVER_POLL_MAX:
            self.root.after(SERVER_POLL_MS, lambda: self._poll_server_started(attempts + 1, gen))
            return

        # 스레드 사망(포트 바인드 실패 등) 또는 타임아웃
        port = self.server.port
        self._append_log(f"\n✗ 서버 시작 실패 (포트 {port})\n")
        events.note(events.server_failed(port))
        self.server.stop()
        self.server = None
        self.is_running = False
        self.update_ui_state(running=False)
        messagebox.showerror(
            "서버 시작 실패",
            f"포트 {port}에서 서버를 시작하지 못했습니다.\n\n"
            f"다른 프로그램이 해당 포트를 사용 중일 수 있습니다 — 포트를 바꿔 보세요."
        )

    def stop_server(self):
        if not self.is_running:
            return

        self._server_generation += 1   # 진행 중인 시작 폴링 체인 무효화
        self._append_log("\n서버를 중지합니다...\n")
        if self.server:
            self.server.stop()   # should_exit 후 join(3초) — 포트 해제 보장
        self.server = None
        self.is_running = False
        self._append_log(f"서버가 중지되었습니다.\n{'=' * 50}\n")
        events.note(events.server_stopped())
        self.update_ui_state(running=False)

    def restart_server(self):
        self._append_log("\n서버를 재시작합니다...\n")
        self.stop_server()
        self.start_server()

    def update_log(self):
        """큐에서 로그를 가져와 UI 업데이트 · 자동 업데이트가 끄라고 했으면 닫기.
        새 기록이 없으면 다음 확인을 LOG_POLL_IDLE_MS 까지 두 배씩 늦춘다 (1.0.4 — 가만히 있을 때 1초에 4번 → 1번)."""
        busy = False
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
                busy = True
        except queue.Empty:
            pass
        try:
            busy = bool(self._pull_feed()) or busy
        except Exception as e:
            logger.debug("쉬운 기록 표시 실패: %s", e)
        if getattr(self, "_quit_for_update", False):
            self._remember_kiosk_inputs()
            self._finish_closing()   # 키오스크 크롬은 그대로 둔다 — 손님 화면이 끊기지 않게
            return
        self._log_poll_ms = next_log_poll(getattr(self, "_log_poll_ms", LOG_POLL_MS), busy)
        self.root.after(self._log_poll_ms, self.update_log)

    def update_ui_state(self, running):
        """UI 상태 업데이트"""
        if running:
            self.status_indicator.configure(text_color=theme.OK_DOT)
            self.status_label.configure(text="서버 실행 중")
            self.start_button.configure(state='disabled')
            self.stop_button.configure(state='normal')
            self.restart_button.configure(state='normal')
            self.info_label.configure(text=f"서버가 실행 중입니다 - {self._server_url()}")
        else:
            self.status_indicator.configure(text_color=theme.BAD)
            self.status_label.configure(text="서버 중지됨")
            self.start_button.configure(state='normal')
            self.stop_button.configure(state='disabled')
            self.restart_button.configure(state='disabled')
            self.info_label.configure(text="준비됨")

    def _on_allow_external_changed(self):
        """외부 접속 허용 체크박스 변경 시 호출. 서버 재시작 시 적용."""
        allow = self.allow_external_var.get()
        self.config.set("allow_external", allow)
        state = "허용" if allow else "차단 (같은 PC만)"
        suffix = " — 서버 재시작 후 적용됩니다." if self.is_running else ""
        self._append_log(f"외부 접속 {state}{suffix}\n")
        events.note(events.settings_saved(f"외부 접속 {'허용' if allow else '막음'}" + (" (재시작 뒤 적용)" if self.is_running else "")))
        self._update_url_label()
        if self.is_running:
            messagebox.showinfo("알림", f"외부 접속이 {state}으로 저장되었습니다.\n서버 재시작 후 적용됩니다.")

    def _on_allow_remote_control_changed(self):
        """원격 제어 허용 체크박스 — 즉시 적용 (요청마다 설정을 읽는다)."""
        allow = self.allow_remote_control_var.get()
        self.config.set("allow_remote_control", allow)
        state = "허용 (같은 네트워크)" if allow else "차단 (같은 PC만)"
        self._append_log(f"원격 제어(/shutdown, /close-kiosk) {state}\n")
        events.note(events.settings_saved(f"원격 제어 {'허용' if allow else '막음'}"))

    def _save_update_window(self):
        """[고급 설정] 의 업데이트 시간 저장 — 빈 칸이면 끔. 뒤 스레드가 설정을 그때그때 읽으므로 바로 적용된다."""
        raw = self.update_window_var.get().strip()
        try:
            window = updater.parse_window(raw)
        except ValueError as e:
            messagebox.showwarning("업데이트 시간", f"{e}\n\n예: 22:00-05:00 (비우면 밤에는 바꾸지 않습니다)")
            self.update_window_var.set(updater.format_window(updater.window_of(self.config)))
            return
        text = updater.format_window(window)
        self.config.set(updater.KEY_WINDOW, text)
        self.update_window_var.set(text)
        self._append_log(f"밤 업데이트 시간: {text or '끔 — 켤 때 · [지금 바꾸기] 로만 바꿉니다'}\n")
        events.note(events.settings_saved(f"밤 업데이트 시간 {text}" if text else "밤 업데이트 끔"))

    def _apply_saved_settings(self):
        """비프린터 설정(포트·외부접속·키오스크)을 복원. setup_ui 직후 동기 호출."""
        # 설정은 exe 가 어디 있든 %LOCALAPPDATA%\KogongjangPrinter 에 (app/config.py fixed_config_path) — 이번에 예전 자리에서
        # 이어받았으면, 또는 그 자리에 쓸 수 없어 exe 옆에 두면 로그 창에 한 줄
        migrated = getattr(self.config, "migrated_from", None)
        if isinstance(migrated, str):
            self._append_log(f"1.0.1 까지 쓰던 설정 · 인쇄 기록({migrated})을 복사해 왔습니다 — 기기 ID · 지점 이름 · 키오스크 주소 · "
                             f"프린터 줄이 그대로입니다. 이제 %LOCALAPPDATA%\\{APP_DIR_NAME} 만 씁니다 (옛 폴더는 그대로 둡니다)\n")
        imported = getattr(self.config, "imported", None)
        config_file = getattr(self.config, "file", None)
        if isinstance(imported, str) and isinstance(config_file, str):
            self._append_log(f"예전 설정({imported})을 이어받았습니다 — 이제 설정은 exe 가 어디 있든 "
                             f"{os.path.dirname(config_file)} 에 저장됩니다\n")
        if getattr(self.config, "beside_exe", False) is True:
            self._append_log(f"설정 자리(%LOCALAPPDATA%\\{APP_DIR_NAME})에 쓸 수 없어 이 프로그램 폴더에 저장합니다 — "
                             "exe 를 옮기면 설정이 따라가지 않습니다\n")
        # 지점 이름 복원 · 기기 ID 는 처음 켤 때 만든다
        self.site_var.set(place.site_name(self.config))
        place.device_id(self.config)
        if place.device_id_unsaved():
            self._append_log("⚠ 기기 ID 를 설정에 저장하지 못했습니다 — 다음에 켤 때 새 ID 가 생겨 관리자 화면에 다른 PC 로 "
                             f"보일 수 있습니다. 설정 폴더(%LOCALAPPDATA%\\{APP_DIR_NAME})에 쓸 수 있는지 확인하세요\n")

        # 저장된 포트 복원 + URL 라벨 갱신
        self.port_var.set(str(self.config.port))
        self._update_url_label()

        # 외부 접속 허용·원격 제어 상태 복원
        self.allow_external_var.set(allow_external(self.config))
        self.allow_remote_control_var.set(bool(self.config.get("allow_remote_control", False)))
        self.update_window_var.set(updater.format_window(updater.window_of(self.config)))

        # 키오스크 설정 로드
        self._saved_urls = self.config.get("saved_urls", [])
        self._update_kiosk_url_menu()
        kiosk_url = self.config.get("kiosk_url", "")
        if kiosk_url:
            self.kiosk_url_var.set(kiosk_url)
        self.kiosk_auto_open_var.set(self.config.get("kiosk_auto_open", False))
        self.kiosk_zoom_var.set(str(self.config.get("kiosk_zoom", 100)))
        saved_args = self.config.get("saved_kiosk_args", [])
        # 기본 옵션(--disable-direct-composition 등)은 목록에 늘 따로 붙는다 — 설정에는 사용자가 저장한 것만
        self._saved_kiosk_args = ([a for a in saved_args if isinstance(a, str) and not kiosk.is_builtin_saved_arg(a)]
                                  if isinstance(saved_args, list) else [])
        active_args = self.config.get("kiosk_args", [])
        if not isinstance(active_args, list):
            active_args = []
        active_args = [a.strip() for a in active_args if isinstance(a, str) and a.strip()]
        if active_args:
            self._set_kiosk_arg_text(self._kiosk_arg_rows[0], active_args[0])
            for text in active_args[1:MAX_KIOSK_ARG_ROWS]:
                self._add_kiosk_arg_row(text)
        self._update_kiosk_arg_menus()

        # 프린터 줄 복원 (첫 줄 = 기본 프린터)
        rows = aliases.load_rows(self.config.get)
        self._load_printer_row(self._printer_rows[0], rows[0])
        for saved in rows[1:]:
            self._add_printer_row(saved)
        if rows[0]["printer"]:
            self.selected_printer.set(rows[0]["printer"])

        # [고급 설정] 을 펴 두었으면 그대로 (기본은 접힘)
        self._show_advanced(self.config.get(ADVANCED_OPEN_KEY, False) is True, remember=False)
        self._refresh_camera_status()

    def _apply_saved_printer(self):
        """프린터 관련 저장 설정을 적용 (프린터 목록 로드 완료 후 호출)."""
        saved_printer = self.config.get("printer", "")

        # 저장된 프린터를 선택 — 지금 목록에 없어도(미연결) 선택을 유지해 재연결 시 그대로 사용
        if saved_printer:
            self.selected_printer.set(saved_printer)
            if saved_printer in self.available_printers:
                self._append_log(f"저장된 프린터 선택: {saved_printer}\n")
            else:
                self._append_log(f"저장된 프린터 '{saved_printer}'가 현재 연결되어 있지 않습니다 (미연결). "
                                 f"연결되면 자동으로 사용됩니다.\n")

        # 현재 선택을 모듈 상태에 반영
        set_selected_printer(self.selected_printer.get())

    def _start_on_launch(self):
        """자동 실행 상태 반영 · 자동 실행이면 서버 시작 — 켜자마자 (1.0.4).
        예전엔 프린터 목록 조회(EnumPrinters · 프린터마다 GetPrinter · USB 조회)가 끝나기를 기다린 뒤 0.5초를 더 쉬고 켰다.
        서버는 저장된 프린터 줄만 있으면 되므로 기다리지 않는다 — 스풀러가 멈춰 조회가 안 끝나도 서버 · 키오스크 크롬은 뜬다."""
        auto_start = self.config.get("auto_start", False)
        # 자동 실행 상태 반영. exe 를 옮겼거나 이름이 바뀌어 등록된 경로가 이 exe 가 아니면 — 묻고 바꾼다. 예전엔 켤 때 말없이
        # 고쳐 썼다 (윈도우 시작 프로그램을 몰래 바꾸는 모양 — 2026-10-24 디펜더 일과 함께 정리)
        try:
            if autostart.adopt_legacy() is True:   # 1.0.1 까지의 이름('코어닷투데이 프린터서버')으로 이 exe 가 등록돼 있었다
                self._append_log("Windows 자동 실행 등록을 새 이름('코끼리공장 프린터')으로 옮겼습니다\n")
        except Exception as e:
            logger.warning("자동 실행 옛 등록 확인 실패: %s", e)
        self.auto_start_var.set(auto_start and autostart.is_auto_start_enabled())
        if self.auto_start_var.get():
            current, wanted = autostart.registered_command(), autostart.expected_command()
            # 같은 exe 면 묻지 않는다 — 글자 그대로 견주면 대소문자 · 따옴표만 달라도 켤 때마다 묻고 답할 때까지 서버가 안 켜졌다 (1.0.4)
            if current and not autostart.is_this_exe(current) and self._after_update:
                # 밤 업데이트로 켜졌을 때는 묻지 않는다 (2026-12-02) — 아무도 답하지 않으면 서버가 안 켜지고, 교체 스크립트가
                # '새 판이 응답하지 않는다'며 멀쩡한 새 판을 되돌린 뒤 그 판을 이 PC 에서 다시 받지 않는다. 다음에 손으로 켤 때 묻는다.
                self._append_log("Windows 자동 실행이 다른 위치의 프로그램을 가리킵니다 — 업데이트 직후라 묻지 않고 넘어갑니다.\n")
            elif current and not autostart.is_this_exe(current):
                if messagebox.askyesno(
                        "Windows 시작 시 자동 실행",
                        f"Windows 를 켤 때 다른 위치의 이 프로그램이 켜지게 되어 있습니다:\n\n{current}\n\n"
                        f"지금 이 파일로 바꿀까요?\n\n{wanted}"):
                    ok, error = autostart.set_auto_start(True)
                    self._append_log("자동 실행을 이 실행 파일로 바꿨습니다.\n" if ok else f"자동 실행을 바꾸지 못했습니다: {error}\n")
                else:
                    self._append_log("자동 실행은 그대로 둡니다 — Windows 를 켜면 다른 위치의 프로그램이 켜집니다.\n")
        self._update_auto_start_info()

        # 자동 실행이면 서버 자동 시작
        if self.auto_start_var.get():
            self._append_log("자동 실행 모드: 서버를 시작합니다...\n")
            self.start_server()
        elif self._after_update:
            # 업데이트로 켜졌는데 서버 자동 시작이 꺼진 PC — 서버를 기다리면 교체 스크립트가 HEALTH_WAIT(180초) 뒤 멀쩡한 새 판을 되돌린다.
            # 창까지 떴으면 켜진 것으로 본다 (서버가 뜨는 PC 는 _poll_server_started 에서 /health 로 본다, 2026-12-02)
            updater.mark_update_ok()

    def _update_kiosk_url_menu(self):
        """키오스크 URL OptionMenu 값 갱신"""
        if self._saved_urls:
            self.kiosk_url_menu.configure(values=self._saved_urls)
        else:
            self.kiosk_url_menu.configure(values=["(저장된 URL 없음)"])

    def _on_kiosk_url_selected(self, value):
        """저장된 URL 목록에서 선택 시 Entry에 반영"""
        if value and not value.startswith("("):
            self.kiosk_url_var.set(value)

    def _on_auto_start_changed(self):
        """자동 실행 체크박스 변경 시 호출"""
        enabled = self.auto_start_var.get()
        printer = self.selected_printer.get()

        if enabled and not printer:
            messagebox.showwarning("경고", "먼저 프린터를 선택해주세요.")
            self.auto_start_var.set(False)
            return

        success, error = autostart.set_auto_start(enabled)
        if not success:
            messagebox.showerror("자동 실행 오류", f"레지스트리 등록에 실패했습니다.\n\n{error}")
            self.auto_start_var.set(False)
            return

        self.config.set("auto_start", enabled)
        if enabled and printer:
            self.config.set("printer", printer)

        self._update_auto_start_info()
        if enabled:
            self._append_log(f"자동 실행 설정됨 (프린터: {printer})\n")
        else:
            self._append_log("자동 실행 해제됨\n")
        events.note(events.settings_saved(f"Windows 시작 시 자동 실행 {'켬' if enabled else '끔'}"))

    def _update_auto_start_info(self):
        """자동 실행 상태 라벨 업데이트"""
        if self.auto_start_var.get():
            self.auto_start_info.configure(text=f"(프린터: {self.config.get('printer', '')})")
        else:
            self.auto_start_info.configure(text="")

    def _on_printer_changed(self, printer):
        """기본 프린터(첫 줄)가 바뀔 때 — 저장 버튼 없이 바로 적용한다 (요청에 printer가 없을 때 쓰이는 프린터)."""
        if not printer or printer not in self.available_printers:
            return

        self.selected_printer.set(printer)
        set_selected_printer(printer)
        self.config.set("printer", printer)
        first = self._printer_rows[0]
        first["saved"] = {"alias": first["saved"]["alias"], "printer": printer, "devmode": None, "paper": None}
        self._write_printer_rows()

        if self.auto_start_var.get():
            autostart.set_auto_start(True)
            self._update_auto_start_info()
            self._append_log(f"자동 실행 프린터 변경: {printer}\n")
        else:
            self._append_log(f"기본 프린터 선택: {printer}\n")
        events.note(events.settings_saved(f"기본 프린터 {printer}"))

    def _save_kiosk_url(self):
        """현재 입력된 URL을 저장 목록에 추가"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            messagebox.showwarning("경고", "URL을 입력해주세요.")
            return

        if url not in self._saved_urls:
            self._saved_urls.append(url)
            self.config.set("saved_urls", self._saved_urls)
        self.config.set("kiosk_url", url)

        self._update_kiosk_url_menu()
        self._append_log(f"키오스크 URL 저장됨: {url}\n")
        events.note(events.settings_saved("키오스크 주소"))

    def _delete_kiosk_url(self):
        """현재 선택된 URL을 저장 목록에서 삭제"""
        url = self.kiosk_url_var.get().strip()
        if not url or url not in self._saved_urls:
            return

        self._saved_urls.remove(url)
        self.config.set("saved_urls", self._saved_urls)
        if self.config.get("kiosk_url") == url:
            new_url = self._saved_urls[0] if self._saved_urls else ""
            self.config.set("kiosk_url", new_url)
        self._update_kiosk_url_menu()
        self.kiosk_url_var.set(self.config.get("kiosk_url", ""))
        self._append_log(f"키오스크 URL 삭제됨: {url}\n")
        events.note(events.settings_saved("저장된 키오스크 주소 하나를 지움"))

    def _save_kiosk_zoom(self):
        """확대율 저장"""
        zoom = self.kiosk_zoom_var.get().strip()
        try:
            zoom_val = int(zoom)
            if zoom_val < 50 or zoom_val > 300:
                messagebox.showwarning("경고", "확대율은 50~300 사이로 입력해주세요.")
                return
        except ValueError:
            messagebox.showwarning("경고", "숫자를 입력해주세요.")
            return

        self.config.set("kiosk_zoom", zoom_val)
        self._append_log(f"키오스크 확대율 저장됨: {zoom_val}%\n")
        events.note(events.settings_saved(f"키오스크 확대율 {zoom_val}%"))

    # ── 프린터 줄 (첫 줄 = 기본 프린터) ─────────────

    def _printer_choices(self, current=""):
        """줄의 프린터 선택 목록 — 프린터마다 "이름  ·  연결됨/미연결"로 보여 준다.

        지금 목록에 없는(뽑아 두었다가 Windows에서 사라진) 프린터도 연결은 유지할 수 있게 넣는다.
        고른 뒤에는 칸에 이름만 남긴다 (_on_row_printer_changed).
        """
        names = list(self.available_printers)
        if current and current not in names:
            names.append(current)
        choices = []
        for name in names:
            state = CONNECTION_TEXT[self._is_connected(name)]
            choices.append(f"{name}{STATUS_SEP}{state}" if state else name)
        return choices or [""]

    def _add_printer_row(self, saved=None):
        """프린터 줄 추가 — 연결 상태 표시등, 별칭, 프린터, 그 줄의 드라이버 속성.

        첫 줄은 기본 프린터(요청에 printer가 없을 때 사용)라 뺄 수 없고, 끝에 +(줄 추가)가 붙는다.
        별칭은 사이트가 printer 값으로 보낼 이름이고, 비우면 Windows 프린터 이름이 그 줄의 이름이 된다
        (같은 기종 여러 대는 Windows가 '… (복사 1)'처럼 이름을 나눠 준다). 같은 프린터로 줄을 여러 개 만들어
        용지를 다르게 쓸 수 있다. saved: 설정에서 복원한 줄 {alias, printer, devmode, paper}.
        """
        first = not self._printer_rows
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        frame = ctk.CTkFrame(self.printer_rows_container, fg_color="transparent")
        frame.pack(fill='x', pady=(0, EXTRA_ROW_GAP))
        row = {"frame": frame, "devmode": None, "paper": None, "status": None,
               "saved": {"alias": "", "printer": "", "devmode": None, "paper": None} if first else None}

        # 연결 표시등 — 초록 연결됨 / 빨강 미연결. 마우스를 올리면 글자로도 보여 준다
        row["lamp"] = ctk.CTkLabel(frame, text="●", font=font, width=14, text_color=theme.MUTE)
        row["lamp"].pack(side='left', padx=(4, 2))
        Tooltip(row["lamp"], lambda r=row: self._row_status_tip(r))

        row["entry"] = ctk.CTkEntry(
            frame, placeholder_text="별칭 (선택)", font=font, width=96)
        row["entry"].pack(side='left', padx=(0, 4))

        # 프린터를 바꾸면 속성은 버린다 — 드라이버 설정은 프린터마다 형식이 달라 옮겨 쓸 수 없다
        row["combo"] = ctk.CTkComboBox(
            frame, values=self._printer_choices(), state='readonly', font=font, width=198,
            command=lambda _value, r=row: self._on_row_printer_changed(r))
        row["combo"].set("")
        row["combo"].pack(side='left', padx=(0, 4))
        # 화살표뿐 아니라 이름 칸을 눌러도 목록이 열리게 한다 — 터치로 누르기에는 화살표가 작다
        row["combo"]._entry.bind("<Button-1>", row["combo"]._clicked, add="+")

        # 용지 크기·종류·방향 등 (드라이버 설정 창). 이 프로그램의 인쇄에만 적용된다
        ctk.CTkButton(
            frame, text="속성", command=lambda r=row: self._edit_row_properties(r),
            font=font, width=48, **theme.SECONDARY
        ).pack(side='left', padx=2)
        # 이 줄의 프린터 · 별칭 · 용지를 찍은 한 장 — 같은 기종 여러 대 중 어느 것인지 종이로 확인한다
        ctk.CTkButton(
            frame, text="시험", command=lambda r=row: self._test_print_row(r),
            font=font, width=40, **theme.QUIET
        ).pack(side='left', padx=2)
        ctk.CTkButton(
            frame, text="저장", command=lambda r=row: self._save_printer_row(r),
            font=font, width=48, **theme.SECONDARY
        ).pack(side='left', padx=2)
        ctk.CTkButton(
            frame, text="+" if first else "−",
            command=self._on_add_printer_row if first else (lambda r=row: self._remove_printer_row(r)),
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            width=30,
            **(theme.SECONDARY if first else theme.QUIET)
        ).pack(side='left', padx=2)

        # 이 줄로 인쇄될 용지 크기 — 파란색 ✔ 는 속성을 지정한 것, 회색은 Windows 기본 설정
        row["summary"] = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=11), anchor='w')
        row["summary"].pack(side='left', padx=(6, 0))
        # '→ USB006 로 대신' 은 줄 아래 따로 한 줄 — 대신 보낼 때만 보인다. 720 폭 창에서는 줄 끝의 용지 글도 이미 잘려
        # 그 뒤에 붙이면 전혀 보이지 않았다 (1.0.3 2차 점검)
        row["swap_note"] = ctk.CTkLabel(self.printer_rows_container, text="", anchor='w', height=16,
                                        font=ctk.CTkFont(family="맑은 고딕", size=11), text_color=theme.WARN)

        self._printer_rows.append(row)
        if saved:
            self._load_printer_row(row, saved)
        self._fit_extra_rows()
        return row

    def _load_printer_row(self, row, saved):
        """설정에서 읽은 값을 줄에 채운다."""
        row["entry"].delete(0, tk.END)
        if saved["alias"]:
            row["entry"].insert(0, saved["alias"])
        configure_if_changed(row["combo"], values=self._printer_choices(saved["printer"]))
        row["combo"].set(saved["printer"])
        row["devmode"] = devmode.decode(saved["devmode"])
        row["paper"] = saved["paper"] if row["devmode"] else None
        row["saved"] = dict(saved)
        self._refresh_row_summary(row)
        self._refresh_row_status(row)

    @staticmethod
    def _paper_size_text(paper):
        return f"{paper['width_mm']:g}×{paper['height_mm']:g}mm" if paper else ""

    def _default_paper(self, printer):
        """Windows 기본 설정으로 인쇄할 때의 용지 (드라이버 조회 — 프린터별로 한 번만 묻는다)."""
        if not printer:
            return None
        if printer not in self._default_paper_cache:
            self._default_paper_cache[printer] = devmode.paper_info(printer)
        return self._default_paper_cache[printer]

    def _refresh_row_summary(self, row):
        """이 줄로 인쇄될 용지 크기 표시."""
        if row["devmode"]:
            text = f"✔ {self._paper_size_text(row['paper']) or '속성 지정됨'}"
            color = theme.PURPLE
        else:
            text = self._paper_size_text(self._default_paper(row["combo"].get().strip()))
            color = theme.MUTE
        configure_if_changed(row["summary"], text=text, text_color=color)
        self._refresh_swap_note(row)

    def _swap_text(self, row):
        """'→ USB006 로 대신 — 꽂혀 있지 않아 같은 기종 EPSON … (2 복사) 로 보냅니다' — 이 줄의 USB 프린터가 뽑혀 같은 기종의
        다른 대기열로 보낼 때 (1.0.3). 아니면 빈 글자."""
        swap = getattr(self, "_printer_swaps", {}).get(row["combo"].get().strip())
        if not swap:
            return ""
        live, port = swap
        if not port:
            return f"→ {live} 로 대신 — 꽂혀 있지 않아 같은 기종으로 보냅니다"
        return f"→ {port} 로 대신 — 꽂혀 있지 않아 같은 기종 {live} 로 보냅니다"

    def _refresh_swap_note(self, row):
        """줄 아래 한 줄(_swap_text)을 대신 보낼 때만 보이고, 아니면 숨긴다."""
        note = row.get("swap_note")
        if note is None:
            return
        text = self._swap_text(row)
        if text:
            note.configure(text=text)
            if not note.winfo_manager():
                note.pack(after=row["frame"], fill='x', padx=(24, 0), pady=(0, EXTRA_ROW_GAP))
        elif note.winfo_manager():
            note.pack_forget()

    def _refresh_row_status(self, row, announce=False):
        """줄의 연결 표시등 갱신 (초록 연결됨 / 빨강 미연결). 프린터 목록을 조회할 때마다(30초 주기·새로고침) 불린다.

        announce: 연결 여부가 바뀌면 로그에 남긴다 — 운영 중 프린터가 빠지거나 돌아온 시점을 알 수 있게.
        """
        printer = row["combo"].get().strip()
        state = self._is_connected(printer) if printer else None
        previous, row["status"] = row["status"], state
        configure_if_changed(row["lamp"], text_color=LAMP_COLORS[state])
        if announce and previous is not None and state is not None and previous != state:
            alias = row["entry"].get().strip()
            name = f"{alias} ({printer})" if alias else printer
            self._append_log(f"프린터 연결 상태 변경: {name} — "
                             f"{CONNECTION_TEXT[previous]} → {CONNECTION_TEXT[state]}\n")

    def _row_status_tip(self, row):
        printer = row["combo"].get().strip()
        if not printer:
            return "프린터를 선택하세요"
        swap = getattr(self, "_printer_swaps", {}).get(printer)
        if swap:
            return (f"{printer}: {CONNECTION_TEXT[row['status']] or '확인 중'} — 같은 기종으로 꽂힌 "
                    f"{swap[0]}{f' ({swap[1]})' if swap[1] else ''} 로 대신 인쇄합니다")
        return f"{printer}: {CONNECTION_TEXT[row['status']] or '확인 중'}"

    def _on_add_printer_row(self):
        if len(self._printer_rows) >= MAX_PRINTER_ROWS:
            messagebox.showinfo("알림", f"프린터 줄은 최대 {MAX_PRINTER_ROWS}개입니다.")
            return
        if not self._room_for_another_row():
            messagebox.showinfo("알림", "화면 높이가 부족해 줄을 더 추가할 수 없습니다.")
            return
        self._add_printer_row()["entry"].focus_set()

    def _on_row_printer_changed(self, row):
        # 목록에서 고르면 "이름  ·  연결됨"이 들어온다 — 칸에는 이름만 남긴다
        row["combo"].set(row["combo"].get().split(STATUS_SEP)[0].strip())
        row["devmode"], row["paper"] = None, None
        self._refresh_row_summary(row)
        self._refresh_row_status(row)
        if row is self._printer_rows[0]:
            # 기본 프린터는 고르는 즉시 저장된다 — 다른 줄과 이름이 겹치면 받아들이지 않고 되돌린다
            printer = row["combo"].get().strip()
            error = self._row_conflict(row, row["saved"]["alias"], printer)
            if error:
                messagebox.showwarning("경고", error)
                self._load_printer_row(row, row["saved"])
                return
            self._on_printer_changed(printer)

    def _choose_printer_properties(self, printer, current_blob):
        """드라이버의 인쇄 설정 창으로 속성을 고른다. ("set", 설정, 용지) / ("reset", None, None) / None(취소).

        Windows의 '인쇄 기본 설정'을 바꾸는 것이 아니다 — 고른 결과를 이 프로그램이 저장해 두었다가
        인쇄할 때마다 함께 넘긴다 (다른 프로그램의 인쇄에는 영향이 없다).
        """
        if current_blob:
            answer = messagebox.askyesnocancel(
                "프린터 속성",
                "이 줄에 지정해 둔 속성이 있습니다.\n\n"
                "예: 속성 창을 열어 다시 지정\n"
                "아니요: 지정을 지우고 Windows 기본 설정으로 되돌리기")
            if answer is None:
                return None
            if not answer:
                return "reset", None, None
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            chosen = devmode.prompt(printer, hwnd, current_blob)
        except OSError as e:
            messagebox.showwarning("경고", f"프린터 속성 창을 열 수 없습니다.\n\n{e}")
            return None
        if chosen is None:      # 취소
            return None
        return "set", chosen, devmode.paper_info(printer, chosen)

    def _edit_row_properties(self, row):
        """이 줄의 속성 지정 — 이 줄로 들어온 인쇄에만 적용된다. 지정하면 바로 저장한다."""
        printer = row["combo"].get().strip()
        if not printer:
            messagebox.showwarning("경고", "먼저 프린터를 선택해주세요.")
            return
        result = self._choose_printer_properties(printer, row["devmode"])
        if result is None:
            return
        _action, row["devmode"], row["paper"] = result
        self._refresh_row_summary(row)
        self._save_printer_row(row)

    def _test_print_row(self, row):
        """이 줄의 정보(줄 이름 · 윈도우 프린터 이름 · 별칭 · 용지 · 포트 · PC)를 찍은 한 장을 그 줄의 속성으로 인쇄한다.

        같은 기종이 여러 대면 화면만으로는 어느 것이 어느 용지인지 모른다 — 나온 종이를 보고 별칭과 [속성]을 맞춘다.
        화면에 보이는 값 그대로 찍는다 (아직 저장하지 않았으면 종이에 그렇게 적힌다).
        """
        printer = row["combo"].get().strip()
        if not printer:
            messagebox.showwarning("경고", "먼저 프린터를 선택해주세요.")
            return
        alias = row["entry"].get().strip()
        index = self._printer_rows.index(row)
        custom = bool(row["devmode"])
        paper = row["paper"] if custom else self._default_paper(printer)
        current = [{"alias": r["entry"].get().strip(), "printer": r["combo"].get().strip(),
                    "devmode": r["devmode"], "paper": r["paper"]} for r in self._printer_rows]
        saved = row.get("saved") or {}
        unsaved = (saved.get("alias", "") != alias or saved.get("printer", "") != printer
                   or bool(saved.get("devmode")) != custom)
        info = {
            "printer": printer, "alias": alias, "index": index, "paper": paper, "custom": custom,
            "same_size": infopage.same_size_rows(current, index), "port": self._printer_port(printer),
            "host": place.host_name(), "site": place.site_name(self.config),
            "version": VERSION, "time": time.strftime("%Y-%m-%d %H:%M"), "unsaved": unsaved,
        }
        try:
            image = infopage.render(info)
            fd, path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            image.save(path, "PNG", dpi=(infopage.DPI, infopage.DPI))
            job_id = jobs.submit(path, printer, filename="printer-test", devmode_blob=row["devmode"])
        except Exception as e:
            logger.warning("시험 인쇄 실패 (%s): %s", printer, e)
            messagebox.showerror("오류", f"시험 인쇄를 보내지 못했습니다.\n{e}")
            return
        name = aliases.names_of(alias)[0] if aliases.names_of(alias) else printer
        events.note(events.test_print_sent(printer))
        self._append_log(f"시험 인쇄: {name} → {printer} "
                         f"({self._paper_size_text(paper) or '용지 모름'}{', 속성' if custom else ', 윈도우 기본'}) "
                         f"(job {job_id[:8]})\n")

    @staticmethod
    def _printer_port(printer):
        """윈도우 프린터의 포트 (USB001 · IP 주소 …). 못 읽으면 빈 글자."""
        try:
            import win32print

            handle = win32print.OpenPrinter(printer)
            try:
                return str(win32print.GetPrinter(handle, 2).get("pPortName") or "")
            finally:
                win32print.ClosePrinter(handle)
        except Exception:
            return ""

    def _row_conflict(self, row, alias, printer):
        """이 줄을 (별칭, 프린터)로 두면 저장된 다른 줄과 부딪히는지. 문제가 있으면 안내 메시지, 없으면 None.

        별칭은 비워도 된다 — 그 줄은 Windows 프린터 이름으로 불린다. 줄 이름(별칭 또는 프린터 이름)만 서로 다르면 된다.
        """
        others = [(r["saved"]["alias"], r["saved"]["printer"]) for r in self._printer_rows
                  if r is not row and r["saved"] and r["saved"]["printer"]]
        return aliases.validate(others + [(alias, printer)], self.available_printers)

    def _save_printer_row(self, row):
        """이 줄을 설정에 반영 (서버 재시작 없이 다음 인쇄 요청부터 적용). 성공 여부 반환.

        줄마다 따로 저장된다 — 아직 채우지 않은 다른 줄 때문에 막히지 않는다.
        """
        first = row is self._printer_rows[0]
        alias, printer = row["entry"].get().strip(), row["combo"].get().strip()
        if not printer:
            messagebox.showwarning("경고", "프린터를 선택해주세요.")
            return False
        error = self._row_conflict(row, alias, printer)
        if error:
            messagebox.showwarning("경고", error)
            return False
        row["saved"] = {
            "alias": alias,
            "printer": printer,
            "devmode": devmode.encode(row["devmode"]) if row["devmode"] else None,
            "paper": row["paper"] if row["devmode"] else None,
        }
        if first:
            self.selected_printer.set(printer)
            set_selected_printer(printer)
            self.config.set("printer", printer)
        self._write_printer_rows()
        detail = (f"{alias} → {printer}" if alias else printer) + (" (속성 지정됨)" if row["devmode"] else "")
        self._append_log(f"{'기본 프린터' if first else '프린터 줄'} 저장됨: {detail}\n")
        events.note(events.settings_saved(f"{'기본 프린터' if first else '프린터 줄'} {alias or printer}"))
        return True

    def _remove_printer_row(self, row):
        """추가한 줄 제거 (첫 줄은 남긴다). 저장돼 있던 줄이면 설정에서도 지운다."""
        if row not in self._printer_rows or row is self._printer_rows[0]:
            return
        self._printer_rows.remove(row)
        row["frame"].destroy()
        if row.get("swap_note") is not None:
            row["swap_note"].destroy()
        self._fit_extra_rows()
        if row["saved"]:
            self._write_printer_rows()
            saved = row["saved"]
            detail = f"{saved['alias']} → {saved['printer']}" if saved["alias"] else saved["printer"]
            self._append_log(f"프린터 줄 제거됨: {detail}\n")
            events.note(events.settings_saved(f"프린터 줄 {saved['alias'] or saved['printer']} 을 뺌"))

    def _write_printer_rows(self):
        """저장된 줄들을 설정에 기록 (첫 줄은 항상 포함 — 순서가 곧 의미다)."""
        self.config.set("printer_rows", [dict(r["saved"]) for r in self._printer_rows if r["saved"]])

    # ── 키오스크 시작 옵션 칸 ──────────────────────

    @staticmethod
    def _kiosk_arg_text(row):
        return row["entry"].get().strip()

    @staticmethod
    def _set_kiosk_arg_text(row, text):
        row["entry"].delete(0, tk.END)
        if text:
            row["entry"].insert(0, text)

    def _kiosk_arg_values(self):
        """입력 칸에 적힌 시작 옵션 목록 (빈 칸 제외) — 키오스크를 열 때 이 값이 쓰인다."""
        values = (self._kiosk_arg_text(row) for row in self._kiosk_arg_rows)
        return [value for value in values if value]

    def _persist_kiosk_args(self):
        """현재 칸 구성을 설정에 반영 (다음 실행 때 그대로 복원)."""
        self.config.set("kiosk_args", self._kiosk_arg_values())

    def _remember_kiosk_inputs(self):
        """키오스크 주소 · 시작 옵션 칸에 적힌 지금 값을 설정에 (바뀌었을 때만) — 칸을 벗어날 때 · Enter · 키오스크를 열 때 ·
        창을 닫을 때. 빈 주소는 지우지 않는다 (지우기는 [삭제])."""
        try:
            url = self.kiosk_url_var.get().strip()
            if url and url != self.config.get("kiosk_url", ""):
                self.config.set("kiosk_url", url)
            args = self._kiosk_arg_values()
            if args != self.config.get("kiosk_args", []):
                self.config.set("kiosk_args", args)
        except Exception:
            logger.exception("키오스크 주소 · 시작 옵션을 남기지 못했습니다")

    def _update_kiosk_arg_menus(self):
        """모든 칸의 '저장된 옵션' 메뉴 값 갱신"""
        values = kiosk.saved_args_menu(self._saved_kiosk_args) or [KIOSK_ARGS_MENU_EMPTY]
        for row in self._kiosk_arg_rows:
            row["menu"].configure(values=values)

    def _extra_rows_planned(self):
        """추가한 줄(둘째부터의 프린터 줄·시작 옵션 칸)이 차지하는 높이."""
        count = max(len(self._printer_rows) - 1, 0) + max(len(self._kiosk_arg_rows) - 1, 0)
        return count * EXTRA_ROW_HEIGHT

    def _screen_height_limit(self):
        """창이 쓸 수 있는 최대 높이 (geometry 단위). 창이 그려지기 전이면 None."""
        if not self.root.winfo_viewable():
            return None
        try:
            height = int(self.root.geometry().split("+")[0].split("x")[1])
            _top, work = work_area(self.root)
            return work * height / self.root.winfo_height() - TITLE_BAR - SCREEN_MARGIN
        except (ValueError, IndexError, ZeroDivisionError, tk.TclError):
            return None

    def _room_for_another_row(self):
        """줄을 하나 더 넣어도 시작 버튼·로그가 화면 안에 남는지 (낮은 화면에서 버튼이 밀려나지 않게)."""
        limit = self._screen_height_limit()
        if limit is None:
            return True
        return WINDOW_MIN_HEIGHT + self._extra_rows_planned() + EXTRA_ROW_HEIGHT <= limit

    def _extra_height_wanted(self):
        """창을 늘려 줄 높이 (geometry 단위) — 둘째부터의 프린터 줄 + 편 [고급 설정](그 안의 시작 옵션 칸 포함)."""
        height = max(len(self._printer_rows) - 1, 0) * EXTRA_ROW_HEIGHT
        if getattr(self, "_advanced_open", False):
            height += self._advanced_height()
        return height

    def _advanced_height(self):
        """[고급 설정] 묶음이 차지하는 높이 (geometry 단위). 못 재면 0."""
        try:
            self.advanced_frame.update_idletasks()
            pixels = self.advanced_frame.winfo_reqheight() + 8
            height = int(self.root.geometry().split("+")[0].split("x")[1])
            return int(pixels * height / max(self.root.winfo_height(), 1))
        except (AttributeError, ValueError, IndexError, tk.TclError):
            return 0

    def _fit_extra_rows(self):
        """추가한 줄 · 편 [고급 설정] 만큼 창 높이를 조정 — 화면 높이 안에서. 넘치는 만큼은 [기본] 탭 안이 스크롤된다.
        시작 버튼 · 하단 정보 줄 · 최근 기록은 탭보다 먼저 자리를 받으므로 창이 작아도 가려지지 않는다 (1.0.2)."""
        if not self.root.winfo_viewable():
            # 기동 중(저장된 줄 복원)에는 창 크기를 아직 알 수 없다 — 창이 그려진 뒤 한 번 다시 맞춘다
            if not self._fit_pending:
                self._fit_pending = True
                self.root.after(200, self._retry_fit_extra_rows)
            return
        extra = self._extra_height_wanted()
        delta = extra - self._extra_rows_height
        if not delta:
            return
        try:   # 화면 높이는 넘지 않게
            self.root.update_idletasks()   # 직전에 요청한 창 크기가 반영된 뒤 읽는다 (연속 호출 대비)
            width, height = (int(v) for v in self.root.geometry().split("+")[0].split("x"))
            limit = int(self._screen_height_limit() or height + delta)
            new_height = max(min(height + delta, max(limit, height)), WINDOW_MIN_HEIGHT)
            if new_height != height:
                self.root.geometry(f"{width}x{new_height}")
                self.root.update_idletasks()
                try:   # 창 관리자가 화면에 맞춰 덜 늘렸을 수 있다 — 실제로 바뀐 높이를 다시 읽는다
                    new_height = int(self.root.geometry().split("+")[0].split("x")[1])
                except (ValueError, IndexError):
                    pass
            self._extra_rows_height += new_height - height   # 실제로 늘린 만큼 — 접을 때 그만큼만 되돌린다
        except (ValueError, tk.TclError):
            pass

    def _retry_fit_extra_rows(self):
        self._fit_pending = False
        self._fit_extra_rows()

    def _on_add_kiosk_arg_row(self):
        if len(self._kiosk_arg_rows) >= MAX_KIOSK_ARG_ROWS:
            messagebox.showinfo(
                "알림",
                f"시작 옵션 칸은 최대 {MAX_KIOSK_ARG_ROWS}개입니다.\n"
                "한 칸에 여러 옵션을 공백으로 구분해 적을 수 있습니다.")
            return
        if not self._room_for_another_row():
            messagebox.showinfo("알림", "화면 높이가 부족해 칸을 더 추가할 수 없습니다.\n"
                                      "한 칸에 여러 옵션을 공백으로 구분해 적을 수 있습니다.")
            return
        self._add_kiosk_arg_row()["entry"].focus_set()

    def _remove_kiosk_arg_row(self, row):
        """추가한 칸 제거 (첫 칸은 남긴다)"""
        if row not in self._kiosk_arg_rows or row is self._kiosk_arg_rows[0]:
            return
        removed = self._kiosk_arg_text(row)
        self._kiosk_arg_rows.remove(row)
        row["frame"].destroy()
        self._fit_extra_rows()
        if removed:
            self._persist_kiosk_args()
            self._append_log(f"키오스크 시작 옵션 칸 제거: {removed} (다음에 열 때 적용)\n")
            events.note(events.settings_saved("키오스크 시작 옵션"))

    def _on_kiosk_arg_selected(self, row, value):
        """저장된 옵션 목록에서 선택 시 해당 칸에 반영"""
        row["menu"].set(KIOSK_ARGS_MENU_LABEL)
        if value and not value.startswith("("):
            self._set_kiosk_arg_text(row, value)
            self._persist_kiosk_args()

    def _save_kiosk_arg(self, row):
        """이 칸의 옵션을 저장 목록에 추가하고 현재 칸 구성을 설정에 반영"""
        text = self._kiosk_arg_text(row)
        if not text:
            messagebox.showwarning("경고", "시작 옵션을 입력해주세요.")
            return
        rejected = kiosk.rejected_extra_args(kiosk.parse_extra_args(text))
        if rejected:
            messagebox.showwarning(
                "경고",
                "사용할 수 없는 옵션이 있습니다:\n" + "\n".join(rejected) + "\n\n"
                "옵션은 '--'로 시작해야 하며, 프로필 경로(--user-data-dir)와 "
                "확대율(--force-device-scale-factor)은 지정할 수 없습니다 (확대율은 위 칸에서 설정)."
            )
            return

        if text not in self._saved_kiosk_args and not kiosk.is_builtin_saved_arg(text):
            self._saved_kiosk_args.append(text)
            self.config.set("saved_kiosk_args", self._saved_kiosk_args)
        self._persist_kiosk_args()
        self._update_kiosk_arg_menus()
        self._append_log(f"키오스크 시작 옵션 저장됨: {text} (다음에 열 때 적용)\n")
        events.note(events.settings_saved("키오스크 시작 옵션"))

    def _delete_kiosk_arg(self, row):
        """이 칸의 옵션을 저장 목록에서 삭제하고 칸을 비운다"""
        text = self._kiosk_arg_text(row)
        if not text:
            return
        if text in self._saved_kiosk_args:
            self._saved_kiosk_args.remove(text)
            self.config.set("saved_kiosk_args", self._saved_kiosk_args)
        self._set_kiosk_arg_text(row, "")
        self._persist_kiosk_args()
        self._update_kiosk_arg_menus()
        events.note(events.settings_saved("키오스크 시작 옵션"))
        if kiosk.is_builtin_saved_arg(text):
            self._append_log(f"키오스크 시작 옵션 칸을 비웠습니다: {text} — 기본 옵션이라 저장된 옵션 목록에는 남습니다\n")
        else:
            self._append_log(f"키오스크 시작 옵션 삭제됨: {text} (다음에 열 때 적용)\n")

    def _save_site(self):
        """지점 이름 저장 — 비워도 된다 (관리자 화면에는 PC 이름으로 보인다)."""
        name = place.clean_name(self.site_var.get())
        self.site_var.set(name)
        self.config.set(place.KEY_SITE, name)
        self._append_log(f"지점 이름을 저장했습니다: {name or '(비움)'}\n")
        events.note(events.settings_saved(f"지점 이름 {name or '(비움)'}"))

    def _refresh_health(self):
        """상태 줄 오른쪽 — 인터넷 연결 종류와 인쇄 막힘. 막힌 프린터가 있으면 빨간 글로."""
        if getattr(self, "_closing", False):
            return
        net = network.network.peek()   # 기억한 값만 — read() 는 기억이 지났으면 WMI 를 그 자리에서 읽어 창이 멈춘다
        pills = health_pills(net, watch.report(), place.device_id_unsaved())
        # 바뀐 것이 없으면 다시 그리지 않는다 — 5초마다 둥근 알약을 새로 그리면 창 크기를 바꿀 때 더 무겁다
        if pills != self._health_shown:
            self._health_shown = pills
            colors = {"ok": (theme.OK, theme.OK_BG), "bad": (theme.BAD, theme.BAD_BG), "mute": (theme.MUTE, theme.NONE_BG)}
            for label, (text, grade) in zip(self.health_labels, pills):
                color, back = colors[grade]
                # 정상 초록 · 문제 빨강 알약 — 글이 없으면 바탕도 지운다
                label.configure(text=f"  ●  {text}  " if text else "", text_color=color,
                                fg_color=back if text else "transparent")
        self.root.after(5000, self._refresh_health)

    # ── 업데이트 (1.0.2) ──────────────────────────────

    def _update_tip(self):
        snap = self.updater.snapshot() if getattr(self, "updater", None) else None
        if not snap:
            return ""
        lines = [f"지금 판 v{snap['version']}"]
        if snap["latest"]:
            lines.append(f"공개된 최신 판 {snap['latest']}")
        if snap["status"]:
            lines.append(snap["status"])
        if snap["checked_at"]:
            lines.append(f"마지막 확인 {snap['checked_at'][:16].replace('T', ' ')}")
        night = updater.format_window(self.updater.window())
        lines.append(f"받아 둔 새 판은 밤({night}) 인쇄가 없을 때나 PC(프로그램)를 켤 때 바뀝니다. 클릭하면 바뀐 점" if night
                     else "받아 둔 새 판은 PC(프로그램)를 켤 때 바뀝니다 (밤 업데이트 끔). 클릭하면 바뀐 점")
        return "\n".join(lines)

    def _refresh_update_ui(self):
        """버전 옆 한 줄과 [지금 바꾸기] 버튼 — 받아 둔 판이 있을 때만 버튼이 보인다."""
        if getattr(self, "_closing", False):
            return
        u = getattr(self, "updater", None)
        if u is not None:
            snap = u.snapshot()
            want = bool(snap["ready"]) and not snap["downloading"]
            shown = (updater.summary(snap, u.enabled()), bool(snap["ready"]), want,
                     f"새 판은 {u.when_short()}" if want else "", snap["ready"], bool(snap["downloading"]))
            # 바뀐 것이 없으면 그대로 — customtkinter 는 configure 할 때마다 캔버스를 다시 그린다 (1.0.4)
            if shown != getattr(self, "_update_ui_shown", None):
                self._update_ui_shown = shown
                summary, ready, want, note, tag, downloading = shown
                self.version_inline.configure(text=f"  ·  {summary}", text_color=theme.WARN if ready else theme.PURPLE)
                self.update_note.configure(text=note)
                if want:
                    self.update_apply_button.configure(text=f"지금 {tag} 로 바꾸기")
                if want != self._update_apply_shown:
                    if want:
                        self.update_apply_button.pack(side='left')
                    else:
                        self.update_apply_button.pack_forget()
                    self._update_apply_shown = want
                self.update_check_button.configure(state='disabled' if downloading else 'normal')
        self.root.after(2000, self._refresh_update_ui)

    def _on_check_update(self):
        """[업데이트 확인] — 한 시간을 기다리지 않고 바로 확인해 받는다 (바꾸지는 않는다)."""
        if self.updater.check_now():
            self._append_log("새 판을 확인합니다 — 있으면 받아 둡니다\n")
        else:
            self._append_log("자동 업데이트가 꺼져 있어 확인하지 않습니다 (exe 로 켰을 때만 · 설정 auto_update)\n")

    def _on_apply_update(self):
        """[지금 v… 로 바꾸기] — 확인 창 뒤 받아 둔 판으로 바꾼다. 인쇄 중이면 거절한다."""
        tag = self.updater.snapshot()["ready"]
        if not tag:
            return
        if not print_idle():
            messagebox.showwarning("업데이트", "지금 인쇄 중입니다.\n인쇄가 끝난 뒤 다시 눌러 주세요.")
            return
        if not messagebox.askyesno(
                "업데이트",
                f"지금 {tag} 로 바꿀까요?\n\n프로그램이 잠깐(10~30초) 꺼졌다 켜집니다. 그동안 인쇄를 받지 못합니다.\n"
                f"키오스크 화면 · 설정 · 기기 ID · 인쇄 기록은 그대로입니다."):
            return
        problem = self.updater.apply_now()
        if problem:
            text = {"busy": "지금 인쇄 중입니다.\n인쇄가 끝난 뒤 다시 눌러 주세요.",
                    "downloading": "새 판을 받는 중입니다.\n다 받은 뒤 다시 눌러 주세요.",
                    "no_update": "받아 둔 새 판이 없습니다.",
                    "applying": "이미 바꾸는 중입니다."}.get(problem, problem)
            messagebox.showwarning("업데이트", text)
            return
        self._append_log(f"{tag} 로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다\n")
        events.note(events.update_swapping(tag))

    def _save_port(self):
        """서버 포트 저장 — 다음 서버 시작 시 적용"""
        raw = self.port_var.get().strip()
        try:
            port_val = int(raw)
        except ValueError:
            messagebox.showwarning("경고", "숫자를 입력해주세요.")
            self.port_var.set(str(self.config.port))
            return

        if port_val < PORT_MIN or port_val > PORT_MAX:
            messagebox.showwarning("경고", f"포트는 {PORT_MIN}~{PORT_MAX} 사이로 입력해주세요.")
            self.port_var.set(str(self.config.port))
            return

        self.config.set("port", port_val)
        self._update_url_label()
        events.note(events.settings_saved(f"포트 {port_val}" + (" (재시작 뒤 적용)" if self.is_running else "")))

        if self.is_running:
            self._append_log(f"포트 저장됨: {port_val} (재시작 후 적용)\n")
            messagebox.showinfo("알림", f"포트가 {port_val}로 저장되었습니다.\n서버 재시작 후 적용됩니다.")
        else:
            self._append_log(f"포트 저장됨: {port_val}\n")

    def _on_kiosk_auto_open_changed(self):
        """키오스크 자동 열기 체크박스 변경 시 호출"""
        self.config.set("kiosk_auto_open", self.kiosk_auto_open_var.get())
        events.note(events.settings_saved(f"서버 시작 시 크롬 자동 열기 {'켬' if self.kiosk_auto_open_var.get() else '끔'}"))

    def _schedule_camera_status(self):
        """키오스크 URL 칸이 바뀌면 조금 뒤 한 번 '설정됨 / 안 됨' 을 다시 읽는다 (적는 글자마다 읽지 않게)."""
        if self._camera_status_job is not None:
            try:
                self.root.after_cancel(self._camera_status_job)
            except Exception:
                pass
        self._camera_status_job = self.root.after(CAMERA_STATUS_DELAY_MS, self._refresh_camera_status)

    def _refresh_camera_status(self):
        """버튼 옆 — 지금 키오스크 주소의 origin 이 크롬 정책(HKLM, 읽기는 권한 필요 없음)에 있는지."""
        self._camera_status_job = None
        url = self.kiosk_url_var.get().strip()
        try:
            state = chromepolicy.status(url)
        except Exception as e:
            logger.debug("카메라 정책 확인 실패: %s", e)
            state = None
        if state is None:
            text = ("윈도우에서만" if os.name != "nt" else
                    "키오스크 URL 이 없습니다" if not chromepolicy.site_origin(url) else "확인 못 함")
            color = theme.MUTE
        else:
            text, color = CAMERA_STATUS_TEXT[state]
        self.camera_status.configure(text=text, text_color=color)

    def _on_camera_policy(self):
        """[카메라 자동 허용 설정] — UAC 로 관리자 권한을 받아 크롬 정책에 키오스크 origin 을 넣는다 (뒤 스레드, 끝나면 기록에 한 줄)."""
        if self._camera_busy:
            return
        url = self.kiosk_url_var.get().strip()
        if not chromepolicy.site_origin(url):
            messagebox.showwarning("카메라 자동 허용", "먼저 키오스크 URL 을 적어 주세요.")
            return
        self._remember_kiosk_inputs()
        self._camera_busy = True
        self.camera_button.configure(state='disabled')
        self.camera_status.configure(text="관리자 권한 창을 확인하세요…", text_color=theme.WARN)

        def worker():
            try:
                result = chromepolicy.apply(url)
            except Exception as e:
                logger.exception("카메라 자동 허용 설정 실패")
                result = (chromepolicy.FAILED, str(e))
            self.root.after(0, lambda: self._camera_policy_done(*result))
        threading.Thread(target=worker, daemon=True, name="camera-policy").start()

    def _camera_policy_done(self, result, detail):
        self._camera_busy = False
        self.camera_button.configure(state='normal')
        if result == chromepolicy.SET:
            self._append_log(f"크롬 카메라 정책에 넣었습니다: {detail} — 키오스크 크롬을 다시 열면 적용됩니다\n")
            events.note(events.camera_policy_set())
        elif result == chromepolicy.ALREADY:
            self._append_log(f"크롬 카메라 정책에 이미 있습니다: {detail}\n")
            events.note(events.camera_policy_already())
        elif result == chromepolicy.REFUSED:
            self._append_log("카메라 자동 허용 — 관리자 권한 창에서 [아니요] 를 눌렀습니다\n")
            events.note(events.camera_policy_refused())
        else:
            self._append_log(f"카메라 자동 허용 설정 실패: {detail}\n")
            events.note(events.camera_policy_failed())
        self._refresh_camera_status()

    def _open_kiosk_chrome(self):
        """키오스크 모드로 크롬 열기"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            return
        self._remember_kiosk_inputs()   # 연 주소 · 옵션은 다음에 켤 때도 그대로
        extra_args = self._kiosk_arg_values()
        success, error = kiosk.open_kiosk(
            url, zoom=self.config.get("kiosk_zoom", 100), extra_args=extra_args)
        if success:
            self._append_log(f"크롬 키오스크 모드 열기: {url}\n")
            if extra_args:
                self._append_log(f"  시작 옵션: {' '.join(extra_args)}\n")
            self._kiosk_opened_at = time.monotonic()
            events.kiosk_state(True, opened=True)
        else:
            self._append_log(f"크롬 열기 실패: {error}\n")
            events.note(events.kiosk_open_failed())

    def _watch_kiosk(self):
        """키오스크 화면(이 프로그램이 연 크롬)이 닫혔는지 뒤 스레드로 본다 — 바뀌면 쉬운 기록에 한 줄 (events.kiosk_state).
        윈도우에서만 (창을 찾는 방법이 윈도우 관리 정보). 연 직후 KIOSK_WATCH_GRACE_SEC 동안은 보지 않는다."""
        if getattr(self, "_closing", False):
            return
        opened = self._kiosk_opened_at
        due = opened is None or time.monotonic() - opened >= KIOSK_WATCH_GRACE_SEC
        if os.name == "nt" and due and not self._kiosk_watching:
            self._kiosk_watching = True

            def worker():
                try:
                    running = kiosk.kiosk_running()
                    # 못 봤으면(None — WMI 실패) 적지 않는다. 보는 사이 새로 열었으면 이번 결과는 버린다
                    if running is not None and self._kiosk_opened_at == opened:
                        events.kiosk_state(running)
                except Exception as e:
                    logger.debug("키오스크 화면 확인 실패: %s", e)
                finally:
                    self._kiosk_watching = False
            threading.Thread(target=worker, daemon=True, name="kiosk-watch").start()
        self.root.after(KIOSK_WATCH_MS, self._watch_kiosk)

    # 변경 태그 → 색상 (릴리스 노트 창에서 사용)
    _CHANGELOG_TAG_COLORS = {
        "추가": theme.OK,
        "신규": theme.OK,
        "수정": theme.WARN,
        "버그": theme.WARN,
        "개선": theme.NAVY,
        "변경": theme.PURPLE,
    }

    def _show_changelog(self):
        """릴리스 노트 창 표시"""
        win = ctk.CTkToplevel(self.root)
        win.title(f"릴리스 노트 — {APP_NAME}")
        win.geometry("620x560")
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        # 헤더 (앱명 · 버전 · 저작권)
        header = ctk.CTkFrame(win, fg_color="transparent", corner_radius=0, height=100)
        header.pack(fill='x')
        header.pack_propagate(False)

        ctk.CTkLabel(
            header, text=f"{APP_NAME}  ·  {APP_NAME_EN}",
            font=ctk.CTkFont(family="맑은 고딕", size=17, weight="bold"),
            text_color=theme.NAVY, anchor='w'
        ).pack(fill='x', padx=18, pady=(14, 0))

        ctk.CTkLabel(
            header, text=f"Version {VERSION}",
            font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"),
            text_color=theme.PURPLE, anchor='w'
        ).pack(fill='x', padx=18, pady=(2, 0))

        ctk.CTkLabel(
            header, text=APP_COPYRIGHT,
            font=ctk.CTkFont(family="맑은 고딕", size=10),
            text_color=theme.NAVY, anchor='w'
        ).pack(fill='x', padx=18, pady=(0, 12))

        # 본문 — 색상 태그 적용된 Textbox (흰 카드)
        text = ctk.CTkTextbox(
            win, wrap=tk.WORD,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color=theme.CARD, text_color=theme.INK, corner_radius=theme.CARD_RADIUS, border_width=0,
            activate_scrollbars=True
        )
        text.pack(fill='both', expand=True, padx=14, pady=(4, 8))

        # tkinter Text 태그 설정 (CTkTextbox가 내부 Text에 위임)
        text.tag_config("version", foreground=theme.PURPLE, spacing1=12, spacing3=4)
        text.tag_config("date", foreground=theme.MUTE)
        text.tag_config("bullet", foreground=theme.INK)
        for tag, color in self._CHANGELOG_TAG_COLORS.items():
            text.tag_config(f"t_{tag}", foreground=color)

        for i, (version, date, changes) in enumerate(CHANGELOG):
            if i == 0:
                text.insert(tk.END, f"v{version}", "version")
            else:
                text.insert(tk.END, f"\nv{version}", "version")
            text.insert(tk.END, f"   ·   {date}\n\n", "date")

            for change in changes:
                tag, body = parse_change(change)
                if tag in self._CHANGELOG_TAG_COLORS:
                    text.insert(tk.END, "  ")
                    text.insert(tk.END, f"[{tag}]", f"t_{tag}")
                    text.insert(tk.END, f"  {body}\n")
                else:
                    text.insert(tk.END, f"  · {change}\n", "bullet")

        text.configure(state='disabled')

        # 하단 버튼 영역
        footer = ctk.CTkFrame(win, fg_color="transparent")
        footer.pack(fill='x', padx=10, pady=(0, 12))

        ctk.CTkButton(
            footer, text="도움말",
            command=lambda: webbrowser.open(HELP_URL),
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=100,
            **theme.QUIET
        ).pack(side='left')

        ctk.CTkButton(
            footer, text="닫기", command=win.destroy,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            width=100, **theme.PRIMARY
        ).pack(side='right')

    def on_closing(self):
        """프로그램 종료 시 처리"""
        self._remember_kiosk_inputs()   # 적어 두고 [저장] 을 안 누른 주소 · 옵션도 남긴다
        if self.is_running:
            if not messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?"):
                return
            self.stop_server()
        self._finish_closing()

    def _finish_closing(self):
        if getattr(self, "_closing", False):
            return
        if self.is_running:
            self.stop_server()
        self._closing = True
        updater_obj = getattr(self, "updater", None)
        if updater_obj is not None:
            updater_obj.stop()
        if getattr(self, "_quit_for_update", False) and not jobs.wait_idle(UPDATE_QUIT_WAIT_SEC):
            # [지금 바꾸기] 는 대기열이 빈 것을 보고 시작하지만, 서버를 멈추기 전 그 사이에 받은 장이 있을 수 있다 — 윈도우로 넘길 때까지 기다린다
            logger.warning("업데이트로 끄기 전 인쇄가 %d초 안에 끝나지 않았습니다", UPDATE_QUIT_WAIT_SEC)
        cancelled = jobs.drain()   # 아직 시작 안 한 인쇄의 임시 파일 정리 (워커는 데몬이라 그냥 죽음)
        if cancelled:
            logger.warning("종료로 취소된 대기 인쇄 작업: %d건", cancelled)
        self.root.destroy()

    def run(self):
        diag.mark("mainloop")
        self.root.mainloop()
