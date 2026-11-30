# -*- coding: utf-8 -*-
"""customtkinter GUI 런처 — 코끼리공장 프린터 창. 색 · 글꼴 · 버튼 모양은 app/theme.py (아이마음 관리자 화면처럼, 1.0.2)."""
import copy
import ctypes
import logging
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog
from tkinter import messagebox

import customtkinter as ctk
from PIL import ImageDraw   # 가이드 박스 오버레이용 (compose가 이미 PIL 의존)

from . import APP_COPYRIGHT, APP_DIR_NAME, APP_NAME, APP_NAME_EN, DEFAULT_PORT, HELP_URL, PORT_MAX, PORT_MIN, VERSION
from . import aliases, autostart, cleanup, devmode, diag, infopage, network, place, updater
from . import kiosk, theme, touch
from . import compose
from . import template as tpl
from .api import jobs, print_idle, set_selected_printer, start_monitors, watch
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
STATUS_SEP = "  ·  "          # 프린터 선택 목록의 "프린터 이름  ·  연결됨" 구분자

# 크롬 142 부터 공개(HTTPS) 키오스크 사이트가 이 프로그램(localhost)을 부르면 크롬이 '로컬 네트워크' 허용을 묻는다. 이 프로그램이 여는
# 키오스크 크롬은 그 검사를 끄고 연다 (kiosk.DISABLED_FEATURES — 묻는 창이 안 떠 인쇄가 끊긴 키오스크가 있었다, 현장 2026-10-26).
# 크롬 설정 · 정책은 건드리지 않는다 (관리자 권한 변경은 디펜더가 막았다 — 2026-10-24). 손으로 연 크롬에서는 여전히 묻는다
CHROME_LOCAL_NETWORK_HINT = (
    "이 프로그램이 연 키오스크 크롬은 '로컬 네트워크' 허용을 묻지 않고 이 프로그램으로 인쇄를 보냅니다 (그 키오스크 창에서만). "
    "크롬을 손으로 열어 사이트를 쓰면 처음 인쇄할 때 크롬이 물으니 [허용] 을 누르세요.")

MAX_LOG_LINES = 1000          # GUI 로그 최대 줄 수 (링 버퍼)
STATUS_REFRESH_MS = 30_000    # 프린터 상태 자동 갱신 주기
SERVER_POLL_MS = 200          # 서버 시작 판정 폴링 주기
SERVER_POLL_MAX = 25          # 최대 폴링 횟수 (약 5초)

MAX_KIOSK_ARG_ROWS = 5        # 키오스크 시작 옵션 입력 칸 최대 수
DROPDOWN_REOPEN_GUARD_SEC = 0.3   # 드롭다운이 닫힌 직후 이 시간 안의 열기 요청은 무시 (다시 눌러 닫기)
WINDOW_WIDTH = 720            # 1.0.2: 680 → 720 — 카드 둘레 여백 (아이마음 디자인)
WINDOW_HEIGHT = 870           # 처음 열 때의 창 높이 (1.0.2: 840 → 870 — 머리줄 · 정보 카드)
WINDOW_MIN_HEIGHT = 720       # 이 높이에서도 시작 버튼과 하단 정보 줄이 보인다 (로그 창만 줄어든다)
MAX_PRINTER_ROWS = aliases.MAX_ROWS   # 프린터 줄 최대 수 (첫 줄 = 기본 프린터 포함)
EXTRA_ROW_GAP = 4             # 추가한 줄 사이 간격
EXTRA_ROW_HEIGHT = 28 + EXTRA_ROW_GAP   # 줄 하나가 차지하는 높이 (위젯 28 + 간격)
KIOSK_ARGS_MENU_LABEL = "저장된 옵션"
KIOSK_ARGS_MENU_EMPTY = "(저장된 옵션 없음)"

LIVE_PREVIEW_DEBOUNCE_MS = 300   # 편집 중 미리보기 재렌더 디바운스
LIVE_PREVIEW_DPI = 72            # 내장 미리보기 렌더 해상도 (A4 → 595×842px)
PREVIEW_MAX_W = 250              # 미리보기 표시 최대 폭(px)
PREVIEW_MAX_H = 340              # 미리보기 표시 최대 높이(px)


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


def create_labeled_frame(parent, title, card=False):
    """LabelFrame 대체 헬퍼 — 둥근 묶음(카드 안) 또는 흰 카드(하늘색 바탕 위) + 보라 제목"""
    frame = theme.card(ctk, parent) if card else theme.section(ctk, parent)
    label = ctk.CTkLabel(frame, text=title, font=theme.font(ctk, 14, "bold"), text_color=theme.PURPLE)
    label.pack(anchor='w', padx=14, pady=(10, 4))
    return frame


class PrinterAPILauncher:
    def __init__(self):
        theme.apply(ctk)   # 밝은 바탕 · 흰 카드 · 아이마음 색 · 맑은 고딕

        self.config = get_config()

        diag.fix_tcl_paths()   # 짧은 이름이 겹치는 PC 에서 Tcl 이 init.tcl 을 못 찾지 않게 — Tk 를 만들기 바로 전에
        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME} ({APP_NAME_EN})  v{VERSION}")
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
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
        self.log_queue = queue.Queue()
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.allow_external_var = tk.BooleanVar(value=False)
        self.allow_remote_control_var = tk.BooleanVar(value=False)
        self.site_var = tk.StringVar()             # 지점 이름 (app/place.py)

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()   # 기본 프린터 (첫 줄의 프린터)
        self._printer_connected = {}             # 프린터 이름 → 연결 여부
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
        self._extra_rows_height = 0        # 추가한 줄(프린터·시작 옵션) 때문에 늘린 창 높이
        self._fit_pending = False          # 창이 그려진 뒤 높이를 다시 맞출 예약 여부

        # 템플릿 탭 상태
        self._templates = {}               # id(파일명 스템) → 정규화된 템플릿
        self._template_param_widgets = {}  # param → {"type", "widget"|"path_var"}
        self._template_busy = False        # 크게 보기/테스트 인쇄 재진입 방지
        self._working_template = None      # 편집 중 작업 사본 (deepcopy)
        self._edit_element = None          # 편집 필드가 바인딩된 요소 (콤보 전환 시 플러시 대상)
        self._template_dirty = False       # 미저장 편집 여부
        self._suspend_traces = False       # 프로그램적 값 설정 중 trace 무시
        self._live_after_id = None         # 디바운스 예약 id
        self._live_generation = 0          # 낡은 렌더 폐기용 세대 토큰
        self._preview_ctk_image = None     # CTkImage 참조 유지 (GC 방지)
        # 요소 편집 필드 변수
        self._el_x_var = tk.StringVar(); self._el_y_var = tk.StringVar()
        self._el_w_var = tk.StringVar(); self._el_h_var = tk.StringVar()
        self._el_size_var = tk.StringVar(); self._el_font_var = tk.StringVar()
        self._el_align_var = tk.StringVar(); self._el_valign_var = tk.StringVar()
        self._bg_var = tk.StringVar()
        self._guide_var = tk.BooleanVar(value=True)
        for var in (self._el_x_var, self._el_y_var, self._el_w_var, self._el_h_var,
                    self._el_size_var, self._el_font_var, self._el_align_var,
                    self._el_valign_var, self._bg_var):
            var.trace_add("write", lambda *_: self._on_edit_field_changed())

        # 템플릿·배경·폰트 기본 자원 준비 (data/ 폴더)
        tpl.ensure_default_data()

        # UI 초기화
        make_dropdowns_toggle()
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

        # 자동 업데이트 — 새 판을 1시간마다 확인해 받아 둔다. 바꾸는 건 켤 때(printer_server.py → updater.apply_on_boot)와
        # [지금 바꾸기] 뿐이다 — 낮에 손님이 있을 때 저절로 꺼졌다 켜지지 않게 (1.0.2, app/updater.py).
        # 업데이트 스레드는 끄라고만 알리고(_quit_for_update), 실제로 닫는 건 GUI 스레드(update_log)가 한다
        self._quit_for_update = False
        self.updater = updater.Updater(self.config, print_idle,
                                       lambda: setattr(self, "_quit_for_update", True))
        self.updater.start()
        from . import api as _api_module   # /status 에 업데이트 상태를 싣게
        _api_module.update_status_source = self.updater
        if self.updater.enabled():
            self._append_log(f"자동 업데이트 켜짐 — {self.updater.repo()} 의 새 판을 1시간마다 확인해 받아 두고, "
                             f"다음에 켤 때 바꿉니다 (지금 바꾸려면 [지금 바꾸기])\n")
        elif updater.frozen() and not self.updater.repo():
            self._append_log("자동 업데이트 꺼짐 — 새 판을 올릴 저장소가 정해지지 않았습니다\n")
        if updater.AFTER_UPDATE_ARG in sys.argv:
            self._append_log(f"새 판 v{VERSION} 으로 바뀌었습니다 (설정 · 인쇄 기록은 그대로)\n")

        # 프린터 목록 로드 (백그라운드) 후 프린터 관련 설정 적용
        self.load_printers(then=self._apply_saved_printer)

        # 연결 종류 · 인쇄 막힘 표시 갱신 (상태 줄 오른쪽) · 업데이트 한 줄
        self.root.after(2000, self._refresh_health)
        self.root.after(1000, self._refresh_update_ui)

        # 프린터 상태 자동 갱신 타이머
        self.root.after(STATUS_REFRESH_MS, self._auto_refresh_printers)
        # 옛 판이 풀어 둔 프로그램 폴더(판마다 120~130MB) 정리 — 켜는 데 방해되지 않게 조금 뒤, 뒤 스레드에서 (app/cleanup.py)
        self.root.after(20000, cleanup.start)

        # 종료 시 정리
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        # 창이 만들어졌으니 onefile 스플래시를 내리고 기동 단계를 기록
        diag.dismiss_onefile_splash()
        diag.mark("gui created", f"log_dir={diag.log_dir()}")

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
                printers, default, connected = [], None, {}
            self.root.after(0, lambda: self._apply_printer_data(printers, default, connected, then))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_printer_data(self, printers, default_printer, connected, then=None):
        """백그라운드 조회 결과를 GUI에 반영 (GUI 스레드에서 실행)."""
        self._printers_loading = False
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
            row["combo"].configure(values=self._printer_choices(row["combo"].get()))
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

        # 업데이트 버튼 — 낮에는 저절로 바꾸지 않는다. 받아 둔 새 판은 켤 때 바뀌고, 지금 바꾸려면 [지금 v… 로 바꾸기]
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
        self.health_label = ctk.CTkLabel(
            health_row, text="", font=f(12, "bold"), text_color=theme.MUTE, fg_color=theme.NONE_BG,
            corner_radius=12, height=24, anchor='w', justify='left', wraplength=600)
        self.health_label.pack(side='left')

        # ── 탭 ── [기본] = 서버+키오스크 한 화면 (운영 시 한눈에), [템플릿] = 조판 기능 분리
        self.tabview = ctk.CTkTabview(self.root, height=460, fg_color=theme.CARD, corner_radius=theme.CARD_RADIUS)
        self.tabview.pack(fill='x', padx=16, pady=(0, 4))
        try:
            self.tabview._segmented_button.configure(font=f(13, "bold"), height=32)
        except Exception:   # customtkinter 안쪽 이름이 바뀌면 기본 글꼴 그대로
            pass
        tab_basic = self.tabview.add("기본")
        self._build_server_tab(tab_basic)
        self._build_kiosk_tab(tab_basic)
        self._build_template_tab(self.tabview.add("템플릿"))

        # 제어 버튼 — [▶ 시작] 주황, [■ 중지] 빨간 테두리, [↻ 재시작] 보라 테두리
        button_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        button_frame.pack(fill='x', padx=16, pady=8)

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

        # 로그 출력 창 — 흰 카드
        log_frame = create_labeled_frame(self.root, "서버 로그", card=True)
        log_frame.pack(fill='both', expand=True, padx=16, pady=(4, 6))

        self.log_text = ctk.CTkTextbox(
            log_frame,
            wrap=tk.WORD,
            height=200,
            font=f(12),
        )
        self.log_text.pack(fill='both', expand=True, padx=12, pady=(0, 12))

        # 하단 정보 (상태 문구·고객지원·버전) — 로그 창보다 먼저 자리를 받게 한다.
        # pack은 배치 순서대로 공간을 나눠 주는데, 로그 창은 원하는 높이가 커서 남은 공간을 전부 가져간다.
        # 뒤에 배치하면 창이 넉넉하지 않을 때 이 줄이 아예 그려지지 않는다 (창을 아래로 늘려야만 보였다).
        bottom_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom_frame.pack(side='bottom', fill='x', padx=18, pady=(0, 8), before=log_frame)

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

        # 로그 업데이트 타이머
        self.update_log()

    def _build_server_tab(self, parent):
        port_frame = ctk.CTkFrame(parent, fg_color="transparent")
        port_frame.pack(fill='x', padx=10, pady=(8, 0))
        ctk.CTkLabel(port_frame, text="포트:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)
        self.port_entry = ctk.CTkEntry(
            port_frame,
            textvariable=self.port_var,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=70
        )
        self.port_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            port_frame,
            text="저장",
            command=self._save_port,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        # 지점 이름(예: 동탄 1호점) — 관리자 화면에 이 이름으로 뜨고 "동탄" 지역으로 묶인다 (키오스크 사이트가 GET /status 로 읽는다)
        ctk.CTkLabel(port_frame, text="지점 이름:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=(20, 5))
        self.site_entry = ctk.CTkEntry(
            port_frame, textvariable=self.site_var, placeholder_text="예: 동탄점",
            font=ctk.CTkFont(family="맑은 고딕", size=12), width=150)
        self.site_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            port_frame, text="저장", command=self._save_site,
            font=ctk.CTkFont(family="맑은 고딕", size=12), width=60,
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

        ctk.CTkLabel(
            printer_frame,
            text="※ 첫 줄 = 기본 프린터. 사이트가 용지 크기를 보내면 [속성]에서 그 용지로 정해 둔 줄로 갑니다. "
                 "별칭 뒤에 쉼표로 사이트가 보내는 이름을 더 적으면(예: 포토카드, card) 같은 크기 줄을 그 이름으로 가릅니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            text_color=theme.MUTE,
            wraplength=580,
            justify='left'
        ).pack(padx=10, pady=(0, 4), anchor='w')

        # 자동 실행 체크박스
        auto_start_frame = ctk.CTkFrame(printer_frame, fg_color="transparent")
        auto_start_frame.pack(fill='x', padx=10, pady=(0, 8))

        self.auto_start_check = ctk.CTkCheckBox(
            auto_start_frame,
            text="Windows 시작 시 자동 실행",
            variable=self.auto_start_var,
            command=self._on_auto_start_changed,
            font=ctk.CTkFont(family="맑은 고딕", size=12)
        )
        self.auto_start_check.pack(side='left')

        self.auto_start_info = ctk.CTkLabel(
            auto_start_frame,
            text="",
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            text_color=theme.MUTE
        )
        self.auto_start_info.pack(side='left', padx=5)

        # 외부 접속 허용 체크박스
        self.allow_external_check = ctk.CTkCheckBox(
            auto_start_frame,
            text="외부 접속 허용 (같은 네트워크)",
            variable=self.allow_external_var,
            command=self._on_allow_external_changed,
            font=ctk.CTkFont(family="맑은 고딕", size=12)
        )
        self.allow_external_check.pack(side='left', padx=(20, 0))

        # 원격 제어 허용 (POST /shutdown, /close-kiosk를 같은 네트워크에서도 허용)
        remote_frame = ctk.CTkFrame(printer_frame, fg_color="transparent")
        remote_frame.pack(fill='x', padx=10, pady=(0, 8))
        self.allow_remote_control_check = ctk.CTkCheckBox(
            remote_frame,
            text="원격 제어 허용 — 다른 기기에서 /shutdown·/close-kiosk 호출 가능 (기본: 같은 PC만)",
            variable=self.allow_remote_control_var,
            command=self._on_allow_remote_control_changed,
            font=ctk.CTkFont(family="맑은 고딕", size=12)
        )
        self.allow_remote_control_check.pack(side='left')

    def _build_kiosk_tab(self, parent):
        # 키오스크 설정 프레임
        kiosk_frame = create_labeled_frame(parent, "키오스크 설정")
        kiosk_frame.pack(fill='x', padx=10, pady=5)
        # 크롬 142 부터 공개(HTTPS) 사이트가 이 PC(localhost)를 부르면 크롬이 '로컬 네트워크' 허용을 한 번 묻는다 — 화면에서 [허용].
        # 예전 [크롬 허용 미리 하기] 버튼(관리자로 크롬 정책 기록)은 다른 PC 의 디펜더가 막아 뺐다 (2026-10-24, 사용자 결정)
        ctk.CTkLabel(
            kiosk_frame, text=CHROME_LOCAL_NETWORK_HINT, font=ctk.CTkFont(family="맑은 고딕", size=11), text_color=theme.MUTE,
            wraplength=600, justify='left').pack(fill='x', padx=15, pady=(6, 0), anchor='w')

        kiosk_url_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        kiosk_url_frame.pack(fill='x', padx=10, pady=8)

        ctk.CTkLabel(kiosk_url_frame, text="URL:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)

        self.kiosk_url_entry = ctk.CTkEntry(
            kiosk_url_frame,
            textvariable=self.kiosk_url_var,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=220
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
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            kiosk_url_frame,
            text="삭제",
            command=self._delete_kiosk_url,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=60,
            **theme.DANGER
        ).pack(side='left', padx=2)

        # 확대율 + 자동 열기를 한 줄에 — 시작 옵션 칸이 들어갈 세로 공간 확보 (탭이 길어지면 로그 창이 줄어든다)
        kiosk_zoom_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        kiosk_zoom_frame.pack(fill='x', padx=10, pady=(0, 4))

        ctk.CTkLabel(kiosk_zoom_frame, text="확대율:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)

        self.kiosk_zoom_entry = ctk.CTkEntry(
            kiosk_zoom_frame,
            textvariable=self.kiosk_zoom_var,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=60
        )
        self.kiosk_zoom_entry.pack(side='left', padx=2)

        ctk.CTkLabel(kiosk_zoom_frame, text="%", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left')

        ctk.CTkButton(
            kiosk_zoom_frame,
            text="저장",
            command=self._save_kiosk_zoom,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=60,
            **theme.SECONDARY
        ).pack(side='left', padx=(10, 2))

        ctk.CTkCheckBox(
            kiosk_zoom_frame,
            text="서버 시작 시 크롬 자동 열기 (풀스크린)",
            variable=self.kiosk_auto_open_var,
            command=self._on_kiosk_auto_open_changed,
            font=ctk.CTkFont(family="맑은 고딕", size=12)
        ).pack(side='left', padx=(24, 0))

        # Chrome 시작 옵션 — 고정 옵션 뒤에 덧붙임 (다음에 키오스크를 열 때 적용). 기본 1칸, +로 칸 추가 / −로 제거
        self.kiosk_args_container = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        self.kiosk_args_container.pack(fill='x', padx=10, pady=(0, 4))
        self._add_kiosk_arg_row()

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

    def _build_template_tab(self, parent):
        select_row = ctk.CTkFrame(parent, fg_color="transparent")
        select_row.pack(fill='x', padx=10, pady=(8, 4))
        ctk.CTkLabel(select_row, text="템플릿:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)
        self.template_combo = ctk.CTkComboBox(
            select_row, state='readonly', width=200,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            command=self._on_template_selected
        )
        self.template_combo.pack(side='left', padx=5)
        ctk.CTkButton(
            select_row, text="새로고침", command=self._refresh_templates,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=80,
            **theme.SECONDARY
        ).pack(side='left', padx=5)

        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.pack(fill='both', expand=True, padx=10, pady=4)

        # ── 좌열: 편집 컨트롤 (스크롤) ──
        left = ctk.CTkScrollableFrame(body, width=360, fg_color="transparent")
        left.pack(side='left', fill='both', expand=True)

        f11 = ctk.CTkFont(family="맑은 고딕", size=11)
        f12 = ctk.CTkFont(family="맑은 고딕", size=12)

        bg_row = ctk.CTkFrame(left, fg_color="transparent")
        bg_row.pack(fill='x', pady=2)
        ctk.CTkLabel(bg_row, text="배경:", width=60, anchor='w', font=f12).pack(side='left', padx=2)
        self.bg_combo = ctk.CTkComboBox(bg_row, state='readonly', width=230, font=f11,
                                        variable=self._bg_var)
        self.bg_combo.pack(side='left', padx=2)

        el_row = ctk.CTkFrame(left, fg_color="transparent")
        el_row.pack(fill='x', pady=2)
        ctk.CTkLabel(el_row, text="요소:", width=60, anchor='w', font=f12).pack(side='left', padx=2)
        self.element_combo = ctk.CTkComboBox(el_row, state='readonly', width=230, font=f11,
                                             command=self._on_element_selected)
        self.element_combo.pack(side='left', padx=2)

        pos_row = ctk.CTkFrame(left, fg_color="transparent")
        pos_row.pack(fill='x', pady=2)
        self._pos_row = pos_row   # text_edit_frame 재-pack 시 기준 위젯
        ctk.CTkLabel(pos_row, text="위치(mm):", width=60, anchor='w', font=f11).pack(side='left', padx=2)
        for label, var in (("X", self._el_x_var), ("Y", self._el_y_var),
                           ("W", self._el_w_var), ("H", self._el_h_var)):
            ctk.CTkLabel(pos_row, text=label, font=f11).pack(side='left', padx=(6, 1))
            ctk.CTkEntry(pos_row, textvariable=var, width=52, font=f11).pack(side='left')

        # text 요소 전용 (선택 요소가 text가 아니면 pack_forget)
        self.text_edit_frame = ctk.CTkFrame(left, fg_color="transparent")
        self.text_edit_frame.pack(fill='x', pady=2)
        ctk.CTkLabel(self.text_edit_frame, text="크기(pt):", width=60, anchor='w', font=f11).pack(side='left', padx=2)
        ctk.CTkEntry(self.text_edit_frame, textvariable=self._el_size_var, width=52, font=f11).pack(side='left')
        ctk.CTkLabel(self.text_edit_frame, text="폰트:", font=f11).pack(side='left', padx=(8, 1))
        self.font_combo = ctk.CTkComboBox(self.text_edit_frame, state='readonly', width=130,
                                          font=f11, variable=self._el_font_var)
        self.font_combo.pack(side='left')
        ctk.CTkLabel(self.text_edit_frame, text="정렬:", font=f11).pack(side='left', padx=(8, 1))
        ctk.CTkComboBox(self.text_edit_frame, state='readonly', width=70, font=f11,
                        values=["left", "center", "right"],
                        variable=self._el_align_var).pack(side='left')
        ctk.CTkComboBox(self.text_edit_frame, state='readonly', width=75, font=f11,
                        values=["top", "middle", "bottom"],
                        variable=self._el_valign_var).pack(side='left', padx=(4, 0))

        opt_row = ctk.CTkFrame(left, fg_color="transparent")
        opt_row.pack(fill='x', pady=2)
        ctk.CTkCheckBox(opt_row, text="영역 가이드 표시", variable=self._guide_var,
                        command=self._schedule_live_preview, font=f11).pack(side='left', padx=2)
        ctk.CTkButton(opt_row, text="레이아웃 저장", command=self._save_layout,
                      font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
                      width=110,
                      **theme.SECONDARY).pack(side='right', padx=2)

        ctk.CTkLabel(left, text="─ 인쇄 파라미터 (미리보기 샘플값 겸용) ─",
                     font=f11, text_color=theme.MUTE).pack(pady=(8, 0))
        self.template_params_frame = ctk.CTkFrame(left, fg_color="transparent")
        self.template_params_frame.pack(fill='x', pady=2)

        action_row = ctk.CTkFrame(left, fg_color="transparent")
        action_row.pack(fill='x', pady=4)
        self.template_preview_button = ctk.CTkButton(
            action_row, text="크게 보기", command=self._template_preview,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            width=100, **theme.SECONDARY
        )
        self.template_preview_button.pack(side='left', padx=3)
        self.template_print_button = ctk.CTkButton(
            action_row, text="테스트 인쇄", command=self._template_test_print,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            width=100, **theme.SECONDARY
        )
        self.template_print_button.pack(side='left', padx=3)

        folder_row = ctk.CTkFrame(left, fg_color="transparent")
        folder_row.pack(fill='x', pady=(0, 4))
        for label, kind in (("템플릿 폴더", "templates"), ("배경 폴더", "backgrounds"), ("폰트 폴더", "fonts")):
            ctk.CTkButton(folder_row, text=label,
                          command=lambda k=kind: self._open_data_folder(k),
                          font=f11, width=85,
                          **theme.QUIET).pack(side='left', padx=3)

        # ── 우열: 내장 미리보기 ──
        right = ctk.CTkFrame(body, fg_color=theme.LAV_SOFT, corner_radius=theme.SECTION_RADIUS)
        right.pack(side='left', fill='y', padx=(8, 0))
        ctk.CTkLabel(right, text="미리보기", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"), text_color=theme.PURPLE).pack(pady=(8, 2))
        self.preview_label = ctk.CTkLabel(right, text="(템플릿 없음)", width=PREVIEW_MAX_W,
                                          height=PREVIEW_MAX_H, font=f11, text_color=theme.MUTE)
        self.preview_label.pack(padx=10, pady=4)
        self.preview_status = ctk.CTkLabel(right, text="", font=ctk.CTkFont(family="맑은 고딕", size=10),
                                           text_color=theme.MUTE, wraplength=PREVIEW_MAX_W)
        self.preview_status.pack(pady=(0, 8))

        self._refresh_templates()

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
            if self.kiosk_auto_open_var.get() and self.kiosk_url_var.get().strip():
                if updater.AFTER_UPDATE_ARG in sys.argv and kiosk.kiosk_running():
                    # 업데이트로 다시 켜졌다 — 키오스크 창은 그대로 떠 있다. 다시 열면 손님 화면이 처음으로 돌아간다
                    self._append_log("키오스크 창이 이미 떠 있어 그대로 둡니다\n")
                else:
                    if updater.AFTER_UPDATE_ARG in sys.argv and kiosk.close_legacy_kiosk():
                        # 1.0.1 → 1.0.2: 옛 판이 연 창(예전 프로필 CoreDotKiosk)은 새 판이 닫을 수 없다 — 한 번 닫고 새 프로필로 연다
                        self._append_log("예전 판이 연 키오스크 창을 닫고 새로 엽니다 (키오스크 크롬 프로필 이름이 바뀌었습니다)\n")
                    self.root.after(500, self._open_kiosk_chrome)
            return
        if self.server.is_alive() and attempts < SERVER_POLL_MAX:
            self.root.after(SERVER_POLL_MS, lambda: self._poll_server_started(attempts + 1, gen))
            return

        # 스레드 사망(포트 바인드 실패 등) 또는 타임아웃
        port = self.server.port
        self._append_log(f"\n✗ 서버 시작 실패 (포트 {port})\n")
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
        self.update_ui_state(running=False)

    def restart_server(self):
        self._append_log("\n서버를 재시작합니다...\n")
        self.stop_server()
        self.start_server()

    def update_log(self):
        """큐에서 로그를 가져와 UI 업데이트 · 자동 업데이트가 끄라고 했으면 닫기"""
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        if getattr(self, "_quit_for_update", False):
            self._remember_kiosk_inputs()
            self._finish_closing()   # 키오스크 크롬은 그대로 둔다 — 손님 화면이 끊기지 않게
            return
        self.root.after(100, self.update_log)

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
        self._update_url_label()
        if self.is_running:
            messagebox.showinfo("알림", f"외부 접속이 {state}으로 저장되었습니다.\n서버 재시작 후 적용됩니다.")

    def _on_allow_remote_control_changed(self):
        """원격 제어 허용 체크박스 — 즉시 적용 (요청마다 설정을 읽는다)."""
        allow = self.allow_remote_control_var.get()
        self.config.set("allow_remote_control", allow)
        state = "허용 (같은 네트워크)" if allow else "차단 (같은 PC만)"
        self._append_log(f"원격 제어(/shutdown, /close-kiosk) {state}\n")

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

    def _apply_saved_printer(self):
        """프린터 관련 저장 설정을 적용 (프린터 목록 로드 완료 후 호출)."""
        saved_printer = self.config.get("printer", "")
        auto_start = self.config.get("auto_start", False)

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
            if current and current != wanted:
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
            self.root.after(500, self.start_server)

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
        row["combo"].configure(values=self._printer_choices(saved["printer"]))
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
        row["summary"].configure(text=text, text_color=color)

    def _refresh_row_status(self, row, announce=False):
        """줄의 연결 표시등 갱신 (초록 연결됨 / 빨강 미연결). 프린터 목록을 조회할 때마다(30초 주기·새로고침) 불린다.

        announce: 연결 여부가 바뀌면 로그에 남긴다 — 운영 중 프린터가 빠지거나 돌아온 시점을 알 수 있게.
        """
        printer = row["combo"].get().strip()
        state = self._is_connected(printer) if printer else None
        previous, row["status"] = row["status"], state
        row["lamp"].configure(text_color=LAMP_COLORS[state])
        if announce and previous is not None and state is not None and previous != state:
            alias = row["entry"].get().strip()
            name = f"{alias} ({printer})" if alias else printer
            self._append_log(f"프린터 연결 상태 변경: {name} — "
                             f"{CONNECTION_TEXT[previous]} → {CONNECTION_TEXT[state]}\n")

    def _row_status_tip(self, row):
        printer = row["combo"].get().strip()
        if not printer:
            return "프린터를 선택하세요"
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
        return True

    def _remove_printer_row(self, row):
        """추가한 줄 제거 (첫 줄은 남긴다). 저장돼 있던 줄이면 설정에서도 지운다."""
        if row not in self._printer_rows or row is self._printer_rows[0]:
            return
        self._printer_rows.remove(row)
        row["frame"].destroy()
        self._fit_extra_rows()
        if row["saved"]:
            self._write_printer_rows()
            saved = row["saved"]
            detail = f"{saved['alias']} → {saved['printer']}" if saved["alias"] else saved["printer"]
            self._append_log(f"프린터 줄 제거됨: {detail}\n")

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
            return (self.root.winfo_screenheight() - 80) * height / self.root.winfo_height()
        except (ValueError, IndexError, ZeroDivisionError, tk.TclError):
            return None

    def _room_for_another_row(self):
        """줄을 하나 더 넣어도 시작 버튼·로그가 화면 안에 남는지 (낮은 화면에서 버튼이 밀려나지 않게)."""
        limit = self._screen_height_limit()
        if limit is None:
            return True
        return WINDOW_MIN_HEIGHT + self._extra_rows_planned() + EXTRA_ROW_HEIGHT <= limit

    def _fit_extra_rows(self):
        """추가한 줄만큼 창 높이를 조정 — 탭은 내용에 맞춰 늘어나므로, 창을 그대로 두면 로그 창이 그만큼 줄어든다."""
        # 줄어들 수 있는 한계도 같이 올린다 — 줄을 추가한 뒤 창을 줄여도 시작 버튼·하단 정보 줄이 가려지지 않게
        self.root.minsize(WINDOW_WIDTH, WINDOW_MIN_HEIGHT + self._extra_rows_planned())
        if not self.root.winfo_viewable():
            # 기동 중(저장된 줄 복원)에는 창 크기를 아직 알 수 없다 — 창이 그려진 뒤 한 번 다시 맞춘다
            if not self._fit_pending:
                self._fit_pending = True
                self.root.after(200, self._retry_fit_extra_rows)
            return
        extra = self._extra_rows_planned()
        delta = extra - self._extra_rows_height
        if not delta:
            return
        try:   # 화면 높이는 넘지 않게
            self.root.update_idletasks()   # 직전에 요청한 창 크기가 반영된 뒤 읽는다 (연속 호출 대비)
            width, height = (int(v) for v in self.root.geometry().split("+")[0].split("x"))
            limit = int(self._screen_height_limit() or height + delta)
            self.root.geometry(f"{width}x{max(min(height + delta, limit), WINDOW_MIN_HEIGHT)}")
            self._extra_rows_height = extra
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

    def _refresh_health(self):
        """상태 줄 오른쪽 — 인터넷 연결 종류와 인쇄 막힘. 막힌 프린터가 있으면 빨간 글로."""
        if getattr(self, "_closing", False):
            return
        report = watch.report()
        bad = [r for r in report if not r["ok"]]
        net = network.network.read() if network.network.cached() else None
        parts = [net["label"]] if net else []
        if place.device_id_unsaved():
            parts.append("기기 ID 저장 실패")
        if bad:
            first = bad[0]
            parts.append(f"인쇄 문제: {first['printer']} — {first['problem']}" + (f" 외 {len(bad) - 1}대" if len(bad) > 1 else ""))
            color, back = theme.BAD, theme.BAD_BG
        else:
            parts.append("인쇄 정상" if report else "")
            color, back = (theme.OK, theme.OK_BG) if report else (theme.MUTE, theme.NONE_BG)
        text = STATUS_SEP.join(p for p in parts if p)
        # 정상 초록 · 문제 빨강 알약 — 글이 없으면 바탕도 지운다
        self.health_label.configure(text=f"  ●  {text}  " if text else "", text_color=color,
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
        lines.append("받아 둔 새 판은 PC(프로그램)를 켤 때 바뀝니다. 클릭하면 바뀐 점")
        return "\n".join(lines)

    def _refresh_update_ui(self):
        """버전 옆 한 줄과 [지금 바꾸기] 버튼 — 받아 둔 판이 있을 때만 버튼이 보인다."""
        if getattr(self, "_closing", False):
            return
        u = getattr(self, "updater", None)
        if u is not None:
            snap = u.snapshot()
            self.version_inline.configure(text=f"  ·  {updater.summary(snap, u.enabled())}",
                                          text_color=theme.WARN if snap["ready"] else theme.PURPLE)
            want = bool(snap["ready"]) and not snap["downloading"]
            if want:
                self.update_apply_button.configure(text=f"지금 {snap['ready']} 로 바꾸기")
            if want != self._update_apply_shown:
                if want:
                    self.update_apply_button.pack(side='left')
                else:
                    self.update_apply_button.pack_forget()
                self._update_apply_shown = want
            self.update_check_button.configure(state='disabled' if snap["downloading"] else 'normal')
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

        if self.is_running:
            self._append_log(f"포트 저장됨: {port_val} (재시작 후 적용)\n")
            messagebox.showinfo("알림", f"포트가 {port_val}로 저장되었습니다.\n서버 재시작 후 적용됩니다.")
        else:
            self._append_log(f"포트 저장됨: {port_val}\n")

    def _on_kiosk_auto_open_changed(self):
        """키오스크 자동 열기 체크박스 변경 시 호출"""
        self.config.set("kiosk_auto_open", self.kiosk_auto_open_var.get())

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
        else:
            self._append_log(f"크롬 열기 실패: {error}\n")

    # ── 템플릿 탭 ──────────────────────────────────

    def _refresh_templates(self):
        """템플릿 목록을 백그라운드에서 로드해 콤보 갱신."""
        if not self._confirm_discard_changes():
            return
        def worker():
            try:
                templates = {t["id"]: t for t in tpl.list_templates()}
            except Exception as e:
                logger.warning("템플릿 목록 로드 실패: %s", e)
                templates = {}
            self.root.after(0, lambda: self._apply_templates(templates))
        threading.Thread(target=worker, daemon=True).start()

    def _apply_templates(self, templates):
        self._templates = templates
        names = list(templates)
        current = self.template_combo.get()
        self.template_combo.configure(values=names or ["(템플릿 없음)"])
        if names:
            selected = current if current in names else names[0]
            self.template_combo.set(selected)
            self._on_template_selected(selected)
        else:
            self.template_combo.set("(템플릿 없음)")
            self._on_template_selected(None)

    def _confirm_discard_changes(self):
        """미저장 편집이 있으면 확인. True=계속 진행."""
        if not self._template_dirty:
            return True
        if messagebox.askyesno("변경 사항", "저장하지 않은 레이아웃 변경이 있습니다. 버리고 계속할까요?"):
            self._template_dirty = False
            return True
        return False

    def _on_template_selected(self, name):
        """작업 사본 생성 + 편집 필드·파라미터 폼 재구성."""
        if not self._confirm_discard_changes():
            # 콤보 표시를 현재 작업 사본으로 되돌림
            if self._working_template is not None:
                self.template_combo.set(self._working_template["id"])
            return
        template = self._templates.get(name) if name else None
        self._working_template = copy.deepcopy(template) if template else None
        self._template_dirty = False
        self._edit_element = None
        self._live_generation += 1   # 이전 템플릿의 진행 중 렌더 폐기

        # 파라미터 폼 재구성 (기존 로직 + 라이브 미리보기 trace)
        for child in self.template_params_frame.winfo_children():
            child.destroy()
        self._template_param_widgets = {}

        self._suspend_traces = True
        try:
            bg_values = ["(없음)"] + tpl.list_assets("backgrounds")
            self.bg_combo.configure(values=bg_values)
            self.font_combo.configure(values=tpl.list_assets("fonts") or [""])

            if self._working_template is None:
                self.element_combo.configure(values=[""])
                self.element_combo.set("")
                self._bg_var.set("(없음)")
                self.text_edit_frame.pack_forget()
                for var in (self._el_x_var, self._el_y_var, self._el_w_var, self._el_h_var):
                    var.set("")
                self.preview_label.configure(image="", text="(템플릿 없음)")
                return

            self._bg_var.set(self._working_template["background"] or "(없음)")

            element_labels = [f"{el['param']} ({el['type']})" for el in self._working_template["elements"]]
            self.element_combo.configure(values=element_labels)
            self.element_combo.set(element_labels[0])

            for el in self._working_template["elements"]:
                row = ctk.CTkFrame(self.template_params_frame, fg_color="transparent")
                row.pack(fill='x', pady=2)
                suffix = " *" if el["required"] else ""
                ctk.CTkLabel(
                    row, text=f"{el['param']}{suffix} ({el['type']})", width=130, anchor='w',
                    font=ctk.CTkFont(family="맑은 고딕", size=12)
                ).pack(side='left', padx=5)
                if el["type"] == "image":
                    path_var = tk.StringVar()
                    path_var.trace_add("write", lambda *_: self._schedule_live_preview())
                    ctk.CTkButton(
                        row, text="파일 선택",
                        command=lambda v=path_var: self._pick_image_file(v),
                        font=ctk.CTkFont(family="맑은 고딕", size=11),
                        width=75, **theme.QUIET
                    ).pack(side='left', padx=2)
                    ctk.CTkButton(
                        row, text="지우기",
                        command=lambda v=path_var: v.set(""),
                        font=ctk.CTkFont(family="맑은 고딕", size=11),
                        width=50, **theme.QUIET
                    ).pack(side='left', padx=2)
                    ctk.CTkLabel(
                        row, textvariable=path_var, anchor='w',
                        font=ctk.CTkFont(family="맑은 고딕", size=11), text_color=theme.MUTE
                    ).pack(side='left', padx=5, fill='x', expand=True)
                    self._template_param_widgets[el["param"]] = {"type": "image", "path_var": path_var}
                else:
                    text_var = tk.StringVar()
                    text_var.trace_add("write", lambda *_: self._schedule_live_preview())
                    entry = ctk.CTkEntry(row, textvariable=text_var,
                                         font=ctk.CTkFont(family="맑은 고딕", size=12), width=200)
                    entry.pack(side='left', padx=2)
                    self._template_param_widgets[el["param"]] = {"type": el["type"], "widget": entry}
        finally:
            self._suspend_traces = False

        self._on_element_selected(self.element_combo.get())

    def _selected_element(self):
        """요소 콤보의 현재 선택에 해당하는 작업 사본 요소. 없으면 None."""
        if self._working_template is None:
            return None
        display = self.element_combo.get()
        for el in self._working_template["elements"]:
            if f"{el['param']} ({el['type']})" == display:
                return el
        return None

    def _on_element_selected(self, _display=None):
        """선택 요소의 값을 편집 필드에 반영."""
        # 이전 요소에 바인딩된 편집값을 먼저 반영 (디바운스 대기 중 유실 방지)
        if self._edit_element is not None:
            try:
                self._parse_fields_into(self._edit_element)
            except ValueError:
                pass   # 무효 입력은 버림
        el = self._selected_element()
        self._edit_element = el
        if el is None:
            return
        self._suspend_traces = True
        try:
            x, y, w, h = el["box_mm"]
            self._el_x_var.set(f"{x:g}"); self._el_y_var.set(f"{y:g}")
            self._el_w_var.set(f"{w:g}"); self._el_h_var.set(f"{h:g}")
            if el["type"] == "text":
                self.text_edit_frame.pack(fill='x', pady=2, after=self._pos_row)
                self._el_size_var.set(f"{el['size_pt']:g}")
                self._el_font_var.set(el["font"])
                self._el_align_var.set(el["align"])
                self._el_valign_var.set(el["valign"])
            else:
                self.text_edit_frame.pack_forget()
        finally:
            self._suspend_traces = False
        self._schedule_live_preview()

    def _on_edit_field_changed(self):
        if self._suspend_traces:
            return
        self._template_dirty = True
        self._schedule_live_preview()

    def _parse_fields_into(self, el):
        """편집 필드 값을 주어진 요소에 반영. 잘못된 입력은 ValueError."""
        try:
            x = float(self._el_x_var.get()); y = float(self._el_y_var.get())
            w = float(self._el_w_var.get()); h = float(self._el_h_var.get())
        except ValueError:
            raise ValueError("위치 값은 숫자(mm)여야 합니다")
        if not all(math.isfinite(v) for v in (x, y, w, h)):
            raise ValueError("위치 값이 유효한 수가 아닙니다")
        if w <= 0 or h <= 0:
            raise ValueError("W/H는 양수여야 합니다")
        el["box_mm"] = [x, y, w, h]
        if el["type"] == "text":
            try:
                size_pt = float(self._el_size_var.get())
            except ValueError:
                raise ValueError("글자 크기는 숫자(pt)여야 합니다")
            if not math.isfinite(size_pt) or size_pt < tpl.MIN_FONT_PT:
                raise ValueError(f"글자 크기는 {tpl.MIN_FONT_PT}pt 이상이어야 합니다")
            el["size_pt"] = size_pt
            if self._el_font_var.get():
                el["font"] = self._el_font_var.get()
            el["align"] = self._el_align_var.get() or el["align"]
            el["valign"] = self._el_valign_var.get() or el["valign"]

    def _apply_fields_to_working(self):
        """편집 필드 값을 작업 사본에 반영. 잘못된 입력은 ValueError."""
        template = self._working_template
        if template is None:
            raise ValueError("템플릿이 선택되지 않았습니다")
        bg = self._bg_var.get()
        template["background"] = None if bg in ("", "(없음)") else bg
        el = self._edit_element or self._selected_element()
        if el is not None:
            self._parse_fields_into(el)
        return template

    def _save_layout(self):
        if self._working_template is None:
            messagebox.showwarning("경고", "템플릿을 선택해주세요.")
            return
        try:
            template = self._apply_fields_to_working()
            saved = tpl.save_template(template["id"], template)
        except ValueError as e:   # TemplateError 포함 (ValueError 상속)
            messagebox.showerror("저장 실패", str(e))
            return
        self._templates[saved["id"]] = saved
        self._working_template = copy.deepcopy(saved)
        self._template_dirty = False
        self._append_log(f"템플릿 레이아웃 저장됨: data/templates/{saved['id']}.json\n")
        self.preview_status.configure(text="저장됨", text_color=theme.OK)

    def _schedule_live_preview(self):
        """디바운싱 — 연속 변경은 마지막 한 번만 렌더."""
        if self._live_after_id is not None:
            try:
                self.root.after_cancel(self._live_after_id)
            except Exception:
                pass
        self._live_after_id = self.root.after(LIVE_PREVIEW_DEBOUNCE_MS, self._update_live_preview)

    def _update_live_preview(self):
        self._live_after_id = None
        if not hasattr(self, "preview_status"):
            return   # setup_ui 완료 전 trace로 예약된 경우 방어
        if self._working_template is None:
            return
        try:
            template = self._apply_fields_to_working()
        except ValueError as e:
            self.preview_status.configure(text=f"입력값 확인 필요: {e}", text_color=theme.WARN)
            return   # 직전 미리보기 유지

        try:
            params = self._collect_template_params()
        except OSError as e:
            self.preview_status.configure(text=f"이미지 파일 오류: {e}", text_color=theme.WARN)
            return
        # 필수 text/qr 파라미터가 비어 있으면 샘플값으로 미리보기 (인쇄에는 적용 안 됨)
        for el in template["elements"]:
            if el["required"] and not params.get(el["param"]):
                if el["type"] == "text":
                    params[el["param"]] = "홍길동"
                elif el["type"] == "qr":
                    params[el["param"]] = "https://example.com"

        self._live_generation += 1
        gen = self._live_generation
        preview_tpl = {**copy.deepcopy(template), "dpi": LIVE_PREVIEW_DPI}
        guide_el = self._selected_element() if self._guide_var.get() else None
        guide_box = list(guide_el["box_mm"]) if guide_el else None

        def worker():
            try:
                img = compose.render(preview_tpl, params)
                if guide_box:
                    draw = ImageDraw.Draw(img)
                    x = tpl.mm_to_px(guide_box[0], LIVE_PREVIEW_DPI)
                    y = tpl.mm_to_px(guide_box[1], LIVE_PREVIEW_DPI)
                    w = tpl.mm_to_px(guide_box[2], LIVE_PREVIEW_DPI)
                    h = tpl.mm_to_px(guide_box[3], LIVE_PREVIEW_DPI)
                    draw.rectangle([x, y, x + w - 1, y + h - 1], outline=(220, 60, 60), width=1)
                error = None
            except tpl.TemplateParamError as e:
                img, error = None, str(e)
            except Exception as e:
                logger.warning("라이브 미리보기 렌더 실패: %s", e)
                img, error = None, f"렌더 오류: {e}"
            self.root.after(0, lambda: self._apply_live_preview(gen, img, error))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_live_preview(self, gen, img, error):
        if gen != self._live_generation:
            return   # 더 새로운 렌더가 예약/완료됨
        if error:
            self.preview_status.configure(text=f"입력값 확인 필요: {error}", text_color=theme.WARN)
            return
        scale = min(PREVIEW_MAX_W / img.width, PREVIEW_MAX_H / img.height)
        size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
        self._preview_ctk_image = ctk.CTkImage(light_image=img, dark_image=img, size=size)
        self.preview_label.configure(image=self._preview_ctk_image, text="")
        self.preview_status.configure(
            text="실제 인쇄와 동일 렌더러 · 저해상도 표시", text_color=theme.MUTE)

    def _pick_image_file(self, path_var):
        path = filedialog.askopenfilename(
            title="이미지 선택",
            filetypes=[("이미지", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"), ("모든 파일", "*.*")]
        )
        if path:
            path_var.set(path)

    def _collect_template_params(self):
        """입력 위젯에서 파라미터 dict 구성. 이미지 파일은 bytes로 읽는다."""
        params = {}
        for param, spec in self._template_param_widgets.items():
            if spec["type"] == "image":
                path = spec["path_var"].get().strip()
                if path:
                    with open(path, "rb") as f:
                        params[param] = f.read()
            else:
                value = spec["widget"].get().strip()
                if value:
                    params[param] = value
        return params

    def _run_template_render(self, template, on_done):
        """백그라운드 렌더 공통부. on_done(image or None, error or None)는 GUI 스레드에서 호출."""
        if self._template_busy:
            return
        self._template_busy = True
        self.template_preview_button.configure(state='disabled')
        self.template_print_button.configure(state='disabled')
        try:
            params = self._collect_template_params()
        except OSError as e:
            self._template_render_done()
            messagebox.showerror("오류", f"이미지 파일을 읽을 수 없습니다.\n{e}")
            return

        def worker():
            try:
                image = compose.render(template, params)
                error = None
            except tpl.TemplateParamError as e:
                image, error = None, str(e)
            except Exception as e:
                logger.warning("조판 실패: %s", e)
                image, error = None, f"조판 중 오류가 발생했습니다: {e}"
            self.root.after(0, lambda: (self._template_render_done(), on_done(image, error)))

        threading.Thread(target=worker, daemon=True).start()

    def _template_render_done(self):
        self._template_busy = False
        self.template_preview_button.configure(state='normal')
        self.template_print_button.configure(state='normal')

    def _template_preview(self):
        if self._working_template is None:
            messagebox.showwarning("경고", "템플릿을 선택해주세요.")
            return
        try:
            template = copy.deepcopy(self._apply_fields_to_working())
        except ValueError as e:
            messagebox.showwarning("입력 오류", str(e))
            return
        preview_template = {**template, "dpi": 150}

        def on_done(image, error):
            if error:
                messagebox.showwarning("미리보기 실패", error)
                return
            try:
                fd, path = tempfile.mkstemp(suffix=".png")
                os.close(fd)
                image.save(path, "PNG")
                self._append_log(f"미리보기 생성: {template['name']} → {path}\n")
                self._open_path(path)
            except Exception as e:
                logger.warning("미리보기 결과 처리 실패: %s", e)
                messagebox.showerror("오류", f"결과 처리 중 오류가 발생했습니다.\n{e}")

        self._run_template_render(preview_template, on_done)

    def _template_test_print(self):
        if self._working_template is None:
            messagebox.showwarning("경고", "템플릿을 선택해주세요.")
            return
        try:
            template = copy.deepcopy(self._apply_fields_to_working())
        except ValueError as e:
            messagebox.showwarning("입력 오류", str(e))
            return
        printer = self.selected_printer.get()
        if not printer:
            messagebox.showwarning("경고", "먼저 [기본] 탭에서 프린터를 선택해주세요.")
            return
        if not messagebox.askyesno("테스트 인쇄", f"'{template['name']}' 템플릿을 '{printer}'로 인쇄할까요?"):
            return

        def on_done(image, error):
            if error:
                messagebox.showwarning("인쇄 실패", error)
                return
            try:
                fd, path = tempfile.mkstemp(suffix=".png")
                os.close(fd)
                image.save(path, "PNG", dpi=(template["dpi"], template["dpi"]))
                first = self._printer_rows[0]
                blob = first["devmode"] if first["combo"].get().strip() == printer else None
                job_id = jobs.submit(path, printer, filename=f"{template['name']}.png", devmode_blob=blob)
                self._append_log(f"테스트 인쇄 제출: {template['name']} → {printer} (job {job_id[:8]})\n")
            except Exception as e:
                logger.warning("테스트 인쇄 결과 처리 실패: %s", e)
                messagebox.showerror("오류", f"결과 처리 중 오류가 발생했습니다.\n{e}")

        self._run_template_render(template, on_done)

    def _open_data_folder(self, kind):
        path = os.path.join(tpl.data_dir(), kind)
        try:
            os.makedirs(path, exist_ok=True)
            self._open_path(path)
        except OSError as e:
            messagebox.showerror("오류", f"폴더를 열 수 없습니다.\n{e}")

    def _open_path(self, path):
        """OS 기본 앱으로 파일/폴더 열기 (Windows 우선, 실패는 로그만)."""
        try:
            if hasattr(os, "startfile"):
                os.startfile(path)   # noqa: Windows 전용
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as e:
            logger.warning("열기 실패 (%s): %s", path, e)
            self._append_log(f"열기 실패: {path} ({e})\n")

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
        cancelled = jobs.drain()   # 아직 시작 안 한 인쇄의 임시 파일 정리 (워커는 데몬이라 그냥 죽음)
        if cancelled:
            logger.warning("종료로 취소된 대기 인쇄 작업: %d건", cancelled)
        self.root.destroy()

    def run(self):
        diag.mark("mainloop")
        self.root.mainloop()
