# -*- coding: utf-8 -*-
"""customtkinter GUI 런처."""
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

from . import APP_COPYRIGHT, APP_NAME, DEFAULT_PORT, HELP_URL, PORT_MAX, PORT_MIN, VERSION
from . import aliases, autostart, central, central_host, chrome_policy, devmode, diag, emergency, entrusted, fake_printers
from . import firewall
from . import giveback, infopage
from . import kiosk, touch
from . import compose
from . import template as tpl
from .api import jobs, set_selected_printer
from .changelog import CHANGELOG, parse_change
from .config import get_config
from .netutil import get_local_ip
from .printing import get_available_printers, get_default_printer, is_printer_connected
from .server import UvicornServer, attach_app_logging
from .usbport import usb_port_presence

logger = logging.getLogger(__name__)

# 프린터 연결 표시 — 연결 여부만 보여 준다 (True 연결됨 / False 미연결 / None 아직 모름)
LAMP_COLORS = {True: "#4CAF50", False: "#f44336", None: "gray"}
CONNECTION_TEXT = {True: "연결됨", False: "미연결", None: ""}
STATUS_SEP = "  ·  "          # 프린터 선택 목록의 "프린터 이름  ·  연결됨" 구분자

MAX_LOG_LINES = 1000          # GUI 로그 최대 줄 수 (링 버퍼)
STATUS_REFRESH_MS = 30_000    # 프린터 상태 자동 갱신 주기
SERVER_POLL_MS = 200          # 서버 시작 판정 폴링 주기
SERVER_POLL_MAX = 25          # 최대 폴링 횟수 (약 5초)

MAX_KIOSK_ARG_ROWS = 5        # 키오스크 시작 옵션 입력 칸 최대 수
DROPDOWN_REOPEN_GUARD_SEC = 0.3   # 드롭다운이 닫힌 직후 이 시간 안의 열기 요청은 무시 (다시 눌러 닫기)
WINDOW_WIDTH = 680
WINDOW_HEIGHT = 840           # 처음 열 때의 창 높이
WINDOW_MIN_HEIGHT = 720       # 이 높이에서도 시작 버튼과 하단 정보 줄이 보인다 (로그 창만 줄어든다)
KEY_FAKE = "fake_printers"      # 가짜 프린터 (부하 시험) — 켜 두면 다시 켜도 가짜로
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
        tk.Label(tip, text=text, bg="gray20", fg="white", font=("맑은 고딕", 9), padx=8, pady=4).pack()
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


def create_labeled_frame(parent, title):
    """LabelFrame 대체 헬퍼 — CTkFrame + 상단 타이틀 라벨"""
    frame = ctk.CTkFrame(parent, border_width=1, border_color="gray40")
    label = ctk.CTkLabel(frame, text=title, font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"))
    label.pack(anchor='w', padx=10, pady=(8, 4))
    return frame


class PrinterAPILauncher:
    def __init__(self):
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.config = get_config()

        diag.fix_tcl_paths()   # 짧은 이름이 겹치는 PC 에서 Tcl 이 init.tcl 을 못 찾지 않게 — Tk 를 만들기 바로 전에
        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME}  v{VERSION}")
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
        # 링크 · 지시 스레드 → GUI 스레드 (C 끝 검토): 다른 스레드에서 root.after 를 부르면 GUI 스레드가 드라이버 창(모달) 안에
        # 있는 동안 그 스레드가 막혀 신호가 멈췄다 — 줄에 넣고 GUI 스레드가 100ms 마다 꺼낸다
        self._gui_calls = queue.Queue()
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.allow_external_var = tk.BooleanVar(value=True)
        self.allow_remote_control_var = tk.BooleanVar(value=False)

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()   # 기본 프린터 (첫 줄의 프린터)
        self._printer_connected = {}             # 프린터 이름 → 연결 여부
        self._printers_loading = False           # 백그라운드 조회 재진입 방지
        self._printers_loaded = False   # 최초 조회 완료 여부
        self.auto_start_var = tk.BooleanVar(value=False)

        # 중앙제어 — 이 PC 의 프린터를 중앙 큐에 맡긴다 (app.central). 서버와 별개로 켜고 끈다
        self.central_enabled_var = tk.BooleanVar(value=False)
        self.central_url_var = tk.StringVar()
        self.central_host_var = tk.StringVar()
        self.central_link = None
        # 이 PC 를 중앙으로 — 중앙(central.exe)을 이 PC 에서 함께 켠다 (central_host)
        self.central_here_var = tk.BooleanVar(value=False)
        self.central_host = None
        # 가짜 프린터 (부하 시험) — 켜면 아무것도 인쇄하지 않는다 (fake_printers)
        self.fake_printers_var = tk.BooleanVar(value=False)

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

        # app.* 로그를 서버를 켜기 전부터 로그 창·server.log 로 — 중앙제어는 서버 없이도 돈다
        attach_app_logging(self.log)

        # 비프린터 설정(포트·외부접속·키오스크)은 프린터 조회를 기다리지 않고 즉시 복원
        self._apply_saved_settings()

        # 인쇄 작업 워커 기동
        jobs.start()

        # 중앙제어 — 설정이 켜져 있으면 바로 붙는다 (서버 시작과 무관)
        self.central_link = central.CentralLink(
            self.config,
            central.LocalPrinters(jobs.submit, jobs.get_job, self.config.get, cancel=jobs.cancel),
            on_event=self._post_central_event,
        )
        central.set_link(self.central_link)
        # 이 PC 를 중앙으로 — 켜 두었으면 중앙부터 켜고(이미 돌고 있으면 이어서 지켜보고) 그 중앙에 붙는다
        self.central_host = central_host.CentralHost(
            os.path.dirname(os.path.abspath(self.config.path)),
            on_state=lambda state, message: self._post_central_event("here", (state, message)))
        if self.central_here_var.get():
            self.central_link.local = self.central_host
            self.central_host.start()
        # 중앙의 [줄로 만들기] — 줄 목록은 화면이 쥐고 있어(저장할 때 통째로 쓴다) 화면이 더한다
        self.central_link.make_row = lambda printer, alias: self._post_central_event("make_row", (printer, alias))
        # 중앙의 '드라이버 설정 창 열기' (개편 C-7) — 링크 스레드가 부르면 GUI 스레드에서 연다
        self.central_link.open_driver = self._remote_driver_dialog
        self.central_link.close_driver = self._remote_close_driver
        self._driver_dialog = None   # (hwnd, 프린터, 닫혔나 dict) — 지금 떠 있는 원격 드라이버 창
        self.central_host_var.set(self.central_link.host)
        if self.central_enabled_var.get():
            self.central_link.start()

        # 프린터 목록 로드 (백그라운드) 후 프린터 관련 설정 적용
        self.load_printers(then=self._apply_saved_printer)

        # 프린터 상태 자동 갱신 타이머
        self.root.after(STATUS_REFRESH_MS, self._auto_refresh_printers)
        self.root.after(5000, self._refresh_outbox_count)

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
        # 상태 표시 프레임
        status_frame = ctk.CTkFrame(self.root, fg_color="gray20", corner_radius=8)
        status_frame.pack(fill='x', padx=10, pady=10)

        self.status_indicator = ctk.CTkLabel(status_frame, text="●", font=ctk.CTkFont(size=28), text_color="red")
        self.status_indicator.pack(side='left', padx=10, pady=10)

        self.status_label = ctk.CTkLabel(status_frame, text="서버 중지됨", font=ctk.CTkFont(family="맑은 고딕", size=16, weight="bold"))
        self.status_label.pack(side='left', padx=10)

        # 중앙제어 상태 — 어느 탭에 있든 보이게 상태 줄 오른쪽에 (연결 번호가 뜨면 여기에도 크게)
        self.central_status_label = ctk.CTkLabel(
            status_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"), text_color="gray")
        self.central_status_label.pack(side='right', padx=12)

        # 서버 정보
        info_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        info_frame.pack(fill='x', padx=10, pady=5)

        ctk.CTkLabel(info_frame, text="서버 주소:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)
        self.url_label = ctk.CTkLabel(
            info_frame,
            text=f"http://localhost:{DEFAULT_PORT}",
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            text_color="#5599FF"
        )
        self.url_label.pack(side='left')

        # 버전 표시 (클릭 시 릴리스 노트)
        version_inline = ctk.CTkLabel(
            info_frame,
            text=f"  ·  v{VERSION}",
            font=ctk.CTkFont(family="맑은 고딕", size=12, underline=True),
            text_color="#5599FF",
            cursor="hand2"
        )
        version_inline.pack(side='left')
        version_inline.bind("<Button-1>", lambda e: self._show_changelog())

        # ── 탭 ── [기본] = 서버+키오스크 한 화면 (운영 시 한눈에), [템플릿] = 조판 기능 분리
        self.tabview = ctk.CTkTabview(self.root, height=460)
        self.tabview.pack(fill='x', padx=10, pady=(0, 4))
        tab_basic = self.tabview.add("기본")
        self._build_server_tab(tab_basic)
        self._build_kiosk_tab(tab_basic)
        self._build_central_tab(self.tabview.add("중앙제어"))
        self._build_template_tab(self.tabview.add("템플릿"))

        # 제어 버튼
        button_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        button_frame.pack(fill='x', padx=10, pady=10)

        self.start_button = ctk.CTkButton(
            button_frame,
            text="▶ 시작",
            command=self.start_server,
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            text_color="white",
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            width=180,
            height=45,
            corner_radius=8
        )
        self.start_button.pack(side='left', padx=5)

        self.stop_button = ctk.CTkButton(
            button_frame,
            text="■ 중지",
            command=self.stop_server,
            fg_color="#f44336",
            hover_color="#EF5350",
            text_color="white",
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            width=180,
            height=45,
            corner_radius=8,
            state='disabled'
        )
        self.stop_button.pack(side='left', padx=5)

        self.restart_button = ctk.CTkButton(
            button_frame,
            text="↻ 재시작",
            command=self.restart_server,
            fg_color="#2196F3",
            hover_color="#42A5F5",
            text_color="white",
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            width=180,
            height=45,
            corner_radius=8,
            state='disabled'
        )
        self.restart_button.pack(side='left', padx=5)

        # 로그 출력 창
        log_frame = create_labeled_frame(self.root, "서버 로그")
        log_frame.pack(fill='both', expand=True, padx=10, pady=10)

        self.log_text = ctk.CTkTextbox(
            log_frame,
            wrap=tk.WORD,
            height=200,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="gray10",
            text_color="white"
        )
        self.log_text.pack(fill='both', expand=True, padx=5, pady=5)

        # 하단 정보 (상태 문구·고객지원·버전) — 로그 창보다 먼저 자리를 받게 한다.
        # pack은 배치 순서대로 공간을 나눠 주는데, 로그 창은 원하는 높이가 커서 남은 공간을 전부 가져간다.
        # 뒤에 배치하면 창이 넉넉하지 않을 때 이 줄이 아예 그려지지 않는다 (창을 아래로 늘려야만 보였다).
        bottom_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom_frame.pack(side='bottom', fill='x', padx=10, pady=5, before=log_frame)

        self.info_label = ctk.CTkLabel(bottom_frame, text="준비됨", font=ctk.CTkFont(family="맑은 고딕", size=12), text_color="gray")
        self.info_label.pack(side='left')

        # 오른쪽 하단: 버전 및 고객지원 링크
        right_frame = ctk.CTkFrame(bottom_frame, fg_color="transparent")
        right_frame.pack(side='right')

        help_link = ctk.CTkLabel(
            right_frame,
            text="고객지원",
            font=ctk.CTkFont(family="맑은 고딕", size=12, underline=True),
            text_color="#5599FF",
            cursor="hand2"
        )
        help_link.pack(side='left', padx=(0, 10))
        help_link.bind("<Button-1>", lambda e: webbrowser.open(HELP_URL))

        version_label = ctk.CTkLabel(
            right_frame,
            text=f"v{VERSION}",
            font=ctk.CTkFont(family="맑은 고딕", size=12, underline=True),
            text_color="#5599FF",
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
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            width=60,
            corner_radius=6
        ).pack(side='left', padx=2)

        # 프린터 설정 — 제목 옆에 새로고침(전체 프린터 목록·상태), 그 아래 프린터 줄
        printer_frame = ctk.CTkFrame(parent, border_width=1, border_color="gray40")
        printer_frame.pack(fill='x', padx=10, pady=5)

        printer_header = ctk.CTkFrame(printer_frame, fg_color="transparent")
        printer_header.pack(fill='x', padx=10, pady=(8, 4))
        ctk.CTkLabel(
            printer_header, text="프린터 설정",
            font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold")
        ).pack(side='left')
        ctk.CTkButton(
            printer_header,
            text="새로고침",
            command=self.refresh_printers,
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            fg_color="#FFC107",
            text_color="black",
            hover_color="#FFD54F",
            width=70,
            height=24,
            corner_radius=6
        ).pack(side='left', padx=(10, 0))

        # 프린터 줄 — 첫 줄이 기본 프린터(끝에 +), +로 추가한 줄은 끝에 −
        self.printer_rows_container = ctk.CTkFrame(printer_frame, fg_color="transparent")
        self.printer_rows_container.pack(fill='x', padx=10, pady=(2, 0))
        self._add_printer_row()
        # 중앙제어가 중앙에 붙어 있는 동안 — 사이트의 장을 어느 프린터로 보낼지는 중앙이 정한다 (개편 E, 계획 9장). 이 줄들은
        # 중앙에 닿지 않을 때(또는 중앙제어를 끄면) 쓰인다 — 붙어 있을 때만 보인다
        self.central_decides_label = ctk.CTkLabel(
            printer_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            text_color="#4CAF50", wraplength=580, justify='left')

        ctk.CTkLabel(
            printer_frame,
            text="※ 첫 줄 = 기본 프린터. 사이트가 용지 크기를 보내면 [속성]에서 그 용지로 정해 둔 줄로 갑니다. "
                 "별칭 뒤에 쉼표로 사이트가 보내는 이름을 더 적으면(예: 포토카드, card) 같은 크기 줄을 그 이름으로 가릅니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            text_color="gray",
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
            text_color="gray"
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

    # ── 중앙제어 탭 ──────────────────────────────
    def _build_central_tab(self, parent):
        """중앙제어 — 이 PC 의 프린터를 중앙 큐에 맡기고, 사이트의 카드는 중앙으로 넘긴다."""
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        frame = create_labeled_frame(parent, "중앙제어 (여러 PC 의 프린터를 중앙 한 곳에서)")
        frame.pack(fill='x', padx=10, pady=(8, 0))

        ctk.CTkLabel(
            frame,
            text="켜면 키오스크 사이트가 여기로 보낸 카드가 중앙 큐로 넘어가고, 중앙이 프린터를 정합니다. "
                 "프린터가 이 PC 에 있으면 이 PC 의 프린터가 중앙 대시보드에 나타나 중앙의 지시로 뽑고, "
                 "프린터가 중앙 PC 에 있으면 이 PC 는 넘기기만 합니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=580, justify='left'
        ).pack(padx=10, pady=(6, 4), anchor='w')

        # 이 PC 를 중앙으로 — 미니 PC 는 어느 것이든 중앙도 키오스크도 될 수 있다
        row_here = ctk.CTkFrame(frame, fg_color="transparent")
        row_here.pack(fill='x', padx=10, pady=(0, 2))
        ctk.CTkCheckBox(
            row_here, text="이 PC 를 중앙으로", variable=self.central_here_var,
            command=self._on_central_here_changed, font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold")
        ).pack(side='left')
        self.central_here_dot = ctk.CTkLabel(row_here, text="●", font=ctk.CTkFont(size=18), text_color="gray")
        self.central_here_dot.pack(side='left', padx=(20, 4))
        self.central_here_text = ctk.CTkLabel(row_here, text="꺼짐", font=font)
        self.central_here_text.pack(side='left')
        ctk.CTkButton(row_here, text="대시보드 열기", command=self._open_central_dashboard, font=font,
                      fg_color="#2196F3", hover_color="#42A5F5", width=110, corner_radius=6).pack(side='right')
        self.central_here_hint = ctk.CTkLabel(
            frame, text=f"켜면 이 PC 에서 중앙을 함께 켭니다 (처음이면 중앙 프로그램을 받습니다). 대시보드: "
                        f"http://localhost:{central_host.CENTRAL_PORT} — 다른 PC 의 코어닷프린트는 대시보드 설정 탭의 연결 키로 붙습니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=580, justify='left')
        self.central_here_hint.pack(padx=10, pady=(0, 6), anchor='w')

        # 방화벽 — 처음 뜨는 '액세스 허용' 에서 [취소] 를 누르면 다른 키오스크 PC 가 조용히 못 붙는다. 버튼 + [예] 한 번으로 (B6)
        row_fw = ctk.CTkFrame(frame, fg_color="transparent")
        row_fw.pack(fill='x', padx=10, pady=(0, 6))
        ctk.CTkButton(row_fw, text="방화벽 허용", command=self._allow_firewall, font=font,
                      fg_color="#2196F3", hover_color="#42A5F5", width=110, corner_radius=6).pack(side='left')
        self.firewall_label = ctk.CTkLabel(row_fw, text="방화벽 확인 중…", font=ctk.CTkFont(family="맑은 고딕", size=11),
                                           text_color="gray", wraplength=460, justify='left')
        self.firewall_label.pack(side='left', padx=(8, 0))
        self._refresh_firewall_status()

        row1 = ctk.CTkFrame(frame, fg_color="transparent")
        row1.pack(fill='x', padx=10, pady=(0, 4))
        self.central_check = ctk.CTkCheckBox(
            row1, text="중앙제어 사용", variable=self.central_enabled_var,
            command=self._on_central_enabled_changed, font=ctk.CTkFont(family="맑은 고딕", size=13, weight="bold"))
        self.central_check.pack(side='left')
        self.central_state_dot = ctk.CTkLabel(row1, text="●", font=ctk.CTkFont(size=18), text_color="gray")
        self.central_state_dot.pack(side='left', padx=(20, 4))
        self.central_state_text = ctk.CTkLabel(row1, text="꺼짐", font=font)
        self.central_state_text.pack(side='left')

        # 프린터가 어디에 있나 — 이 PC(중앙이 이 PC 의 프린터를 씀) / 중앙 PC(인쇄를 넘기기만)
        row_role = ctk.CTkFrame(frame, fg_color="transparent")
        row_role.pack(fill='x', padx=10, pady=(0, 4))
        ctk.CTkLabel(row_role, text="프린터 위치:", font=font).pack(side='left', padx=(0, 4))
        self.central_role_switch = ctk.CTkSegmentedButton(
            row_role, values=[central.ROLE_TEXT[central.ROLE_AGENT], central.ROLE_TEXT[central.ROLE_FORWARD]],
            command=self._on_central_role_changed, font=font)
        self.central_role_switch.set(central.ROLE_TEXT[
            central.ROLE_FORWARD if self.config.get(central.KEY_ROLE, central.ROLE_AGENT) == central.ROLE_FORWARD
            else central.ROLE_AGENT])
        self.central_role_switch.pack(side='left', padx=2)
        self.central_role_hint = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=11),
                                              text_color="gray", wraplength=580, justify='left')
        self.central_role_hint.pack(padx=10, pady=(0, 4), anchor='w')
        self._refresh_central_role_hint()

        row2 = ctk.CTkFrame(frame, fg_color="transparent")
        row2.pack(fill='x', padx=10, pady=(0, 4))
        ctk.CTkLabel(row2, text="중앙 주소:", font=font).pack(side='left', padx=(0, 4))
        self.central_url_entry = ctk.CTkEntry(
            row2, textvariable=self.central_url_var, font=font, width=260,
            placeholder_text="비우면 같은 네트워크에서 자동으로 찾습니다")
        self.central_url_entry.pack(side='left', padx=2)
        ctk.CTkButton(row2, text="저장", command=self._save_central_url, font=font,
                      fg_color="#4CAF50", hover_color="#66BB6A", width=60, corner_radius=6).pack(side='left', padx=2)
        ctk.CTkLabel(row2, text="이 PC 이름:", font=font).pack(side='left', padx=(16, 4))
        # 연결 키 — 중앙 PC 대시보드(설정 탭)에 보이는 키. 넣으면 번호를 칠 필요 없이 붙는다
        row_key = ctk.CTkFrame(frame, fg_color="transparent")
        row_key.pack(fill='x', padx=10, pady=(0, 4))
        ctk.CTkLabel(row_key, text="연결 키:", font=font).pack(side='left', padx=(0, 4))
        self.central_key_var = tk.StringVar(value=self.config.get(central.KEY_JOIN, "") or "")
        ctk.CTkEntry(row_key, textvariable=self.central_key_var, font=ctk.CTkFont(family="Consolas", size=16),
                     width=90, placeholder_text="숫자 4자리").pack(side='left', padx=2)
        ctk.CTkButton(row_key, text="저장", command=self._save_central_key, font=font,
                      fg_color="#4CAF50", hover_color="#66BB6A", width=60, corner_radius=6).pack(side='left', padx=2)
        ctk.CTkLabel(row_key, text="중앙 PC 대시보드의 설정 탭에 보이는 숫자 4자리 — 넣으면 번호 없이 붙고, 주소도 저절로 찾습니다",
                     font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=360,
                     justify='left').pack(side='left', padx=(8, 0))
        ctk.CTkLabel(row2, textvariable=self.central_host_var, font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
                     text_color="#5599FF").pack(side='left')

        # 연결 번호 — 페어링 중에만 보인다. 운영자가 중앙 대시보드에서 이 번호를 친다
        self.central_code_frame = ctk.CTkFrame(frame, fg_color="#2b2b1a", corner_radius=8)
        ctk.CTkLabel(self.central_code_frame, text="중앙제어 연결 번호", font=font, text_color="#FFC107").pack(pady=(8, 0))
        self.central_code_label = ctk.CTkLabel(
            self.central_code_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=44, weight="bold"), text_color="white")
        self.central_code_label.pack(pady=(0, 2))
        self.central_code_hint = ctk.CTkLabel(
            self.central_code_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=600)
        self.central_code_hint.pack(pady=(0, 8))

        # 중앙으로 보낼 줄 — 중앙에 닿지 않아 들고 있는 카드가 있으면 보인다 (닿으면 저절로 보낸다)
        self.central_outbox_label = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
                                                 text_color="#FFA726")
        self.central_outbox_label.pack(fill='x', padx=10)
        # 중앙 장애 때 맡긴 장 (개편 C-6) — 중앙에 3분 넘게 닿지 않을 때만 보인다. 운영자가 눌러야 뽑는다
        self.central_entrusted_frame = ctk.CTkFrame(frame, fg_color="#3a2222", corner_radius=8)
        self.central_entrusted_label = ctk.CTkLabel(
            self.central_entrusted_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            text_color="#FFCDD2", wraplength=430, justify='left')
        self.central_entrusted_label.pack(side='left', padx=8, pady=6)
        ctk.CTkButton(self.central_entrusted_frame, text="이 PC 에서 뽑기…", command=self._open_entrusted, font=font,
                      fg_color="#E53935", hover_color="#EF5350", width=130, corner_radius=6).pack(side='right', padx=8, pady=6)
        self._entrusted_anchor = self.central_outbox_label
        # 비상용 줄 (16-12) — 넘기기만 하는 PC 가 중앙 PC 프린터 설정 사본을 들고 있다가, 중앙이 죽어 같은 프린터를 꽂으면 켠다
        self.central_emergency_frame = ctk.CTkFrame(frame, fg_color="transparent")
        self.central_emergency_label = ctk.CTkLabel(
            self.central_emergency_frame, text="", font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray",
            wraplength=580, justify='left')
        self.central_emergency_label.pack(fill='x', anchor='w')
        self.central_emergency_buttons = ctk.CTkFrame(self.central_emergency_frame, fg_color="transparent")
        self.central_emergency_buttons.pack(fill='x', anchor='w')
        self._emergency_sig = None
        row3 = ctk.CTkFrame(frame, fg_color="transparent")
        row3.pack(fill='x', padx=10, pady=(0, 8))
        ctk.CTkButton(row3, text="연결 해제", command=self._on_central_forget, font=font,
                      fg_color="gray30", hover_color="gray40", width=170, corner_radius=6).pack(side='left')
        ctk.CTkLabel(
            row3,
            text="프린터가 이 PC 에 있을 때: 별칭(첫 이름)을 중앙의 종류 이름(포토카드 / 스티커 / A4)과 같게 두거나 "
                 "[속성]에서 용지를 정해 두면 중앙에서 그 종류로 저절로 지정됩니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=430, justify='left'
        ).pack(side='left', padx=(12, 0))

        # 가짜 프린터 (부하 시험) — 행사 중에는 끈다. 켜면 중앙 대시보드에도 빨간 띠가 뜬다
        row_fake = ctk.CTkFrame(frame, fg_color="transparent")
        row_fake.pack(fill='x', padx=10, pady=(0, 8))
        self.fake_printers_check = ctk.CTkCheckBox(
            row_fake, text="가짜 프린터 (부하 시험)", variable=self.fake_printers_var,
            command=self._on_fake_printers_changed, font=font)
        self.fake_printers_check.pack(side='left')
        ctk.CTkLabel(
            row_fake,
            text="켜면 이 PC 는 아무것도 인쇄하지 않고, 한 장에 20~25초 걸리는 것처럼 흉내 냅니다 (가끔 '용지 없음'). "
                 "행사 중에는 끄세요 — 카드가 '완료' 인데 나오지 않습니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=430, justify='left'
        ).pack(side='left', padx=(12, 0))

    def _apply_fake_printers(self, announce=True):
        """가짜 프린터를 켜고 끈다 — 인쇄 큐 · 프린터 보고가 그 자리에서 바뀐다. 창 제목에도 표시한다."""
        on = self.fake_printers_var.get()
        if on:
            fake_printers.enable(self.config.get("fake_print_seconds", "20-25"),
                                 self.config.get("fake_fault_rate", 0.05))
        else:
            fake_printers.disable()
        self.root.title(f"{APP_NAME}  v{VERSION}" + ("   ⚠ 가짜 프린터 — 인쇄하지 않음" if on else ""))
        if hasattr(self, "fake_printers_check"):
            self.fake_printers_check.configure(text_color="#f44336" if on else ("gray10", "gray90"))
        if on and announce:
            logging.getLogger("app.fake_printers").warning(
                "가짜 프린터를 켰습니다 — 이 PC 는 아무것도 인쇄하지 않습니다 (부하 시험). 행사 중에는 끄세요")

    def _on_fake_printers_changed(self):
        on = self.fake_printers_var.get()
        if on and not messagebox.askyesno(
                "가짜 프린터", "가짜 프린터를 켜면 이 PC 는 아무것도 인쇄하지 않습니다 (부하 시험용).\n"
                              "행사 중이면 손님 카드가 '완료' 인데 나오지 않습니다.\n\n켤까요?", icon="warning"):
            self.fake_printers_var.set(False)
            return
        self.config.set(KEY_FAKE, on)
        self._apply_fake_printers()
        self._append_log("가짜 프린터를 켰습니다 — 이 PC 는 인쇄하지 않습니다\n" if on else "가짜 프린터를 껐습니다 — 진짜로 인쇄합니다\n")

    def _firewall_ports(self):
        return [self.config.port, central_host.CENTRAL_PORT], [central.DISCOVERY_PORT]

    def _refresh_firewall_status(self):
        """방화벽 상태를 뒤에서 읽어 버튼 옆에 (관리자 권한 없이 읽는다 · 1~2초)."""
        folder = os.path.dirname(os.path.abspath(self.config.path))

        def work():
            state = firewall.status(folder)
            self._post_central_event("firewall", state)

        threading.Thread(target=work, daemon=True, name="firewall-status").start()

    def _show_firewall_status(self, state):
        if state is None:
            text, color = "방화벽 상태를 읽지 못했습니다 — 다른 PC 가 이 PC 에 붙지 못하면 [방화벽 허용] 을 누르세요", "gray"
        elif state["block"]:
            text, color = (f"막는 규칙 {state['block']}개 — 처음 뜬 '액세스 허용' 에서 [취소] 를 누른 흔적입니다. [방화벽 허용] 을 "
                           "눌러 [예] 하세요 (안 하면 다른 키오스크 PC 가 이 PC 에 붙지 못합니다)"), "#f44336"
        elif state["allow"]:
            text, color = "방화벽 허용됨 — 다른 키오스크 PC 가 이 PC(이 프로그램 · 중앙)에 닿습니다", "#4CAF50"
        else:
            text, color = ("이 PC 를 중앙으로 쓰거나 다른 PC 가 이 PC 에 붙어야 하면 [방화벽 허용] 을 눌러 [예] 하세요 "
                           "(윈도우가 처음 물을 때 [허용] 을 눌렀다면 이미 됩니다)"), "gray"
        try:
            self.firewall_label.configure(text=text, text_color=color)
        except (AttributeError, tk.TclError):
            pass

    def _allow_firewall(self):
        tcp, udp = self._firewall_ports()
        if not messagebox.askyesno(
                "방화벽 허용",
                "다른 키오스크 PC 가 이 PC 의 중앙 · 이 프로그램에 닿게 윈도우 방화벽을 엽니다 "
                f"(TCP {', '.join(map(str, tcp))} · UDP {', '.join(map(str, udp))}, 모든 네트워크).\n"
                "처음 뜬 '액세스 허용' 에서 [취소] 를 눌러 생긴 막는 규칙도 지웁니다.\n\n"
                "다음에 윈도우가 '이 앱이 디바이스를 변경하도록 허용하시겠어요?' 를 물으면 [예] 를 누르세요."):
            return
        folder = os.path.dirname(os.path.abspath(self.config.path))
        self.firewall_label.configure(text="방화벽 여는 중… (윈도우가 [예] 를 물으면 누르세요)", text_color="gray")

        def work():
            # 뒤에서 — UAC 창과 스크립트가 도는 동안 창이 '응답 없음' 이 되지 않게 (그때 창을 닫으면 키오스크 중계까지 꺼졌다)
            self._post_central_event("firewall_done", firewall.allow(folder, tcp, udp))

        threading.Thread(target=work, daemon=True, name="firewall-allow").start()

    def _open_central_dashboard(self):
        webbrowser.open(self.central_host.dashboard_url if self.central_host else
                        f"http://localhost:{central_host.CENTRAL_PORT}")

    def _handover_text(self):
        """바꾸기 전 점검 — 이 PC 중앙의 남은 장 · 키오스크 PC 들의 보낼 줄을 한 줄로. 남은 것이 없거나 못 물으면 빈칸."""
        check = self.central_host.handover() if self.central_host else None
        if not check or check.get("clear"):
            return ""
        return str(check.get("summary") or "")

    def _on_central_here_changed(self):
        here = self.central_here_var.get()
        if not self.central_host or not self.central_link:
            return
        if here:
            self.config.set(central.KEY_HERE, True)
            self._append_log("이 PC 를 중앙으로 — 중앙을 켭니다 (처음이면 중앙 프로그램을 받습니다)\n")
            self.central_link.local = self.central_host
            self.central_host.start()
            # 이 PC 의 코어닷프린트도 그 중앙에 붙는다 — 이 PC 의 프린터 · 키오스크 사이트도 중앙이 맡게
            self.central_enabled_var.set(True)
            self.config.set(central.KEY_ENABLED, True)
            self.central_link.stop(timeout=1.0)
            self.central_link.start()
            return
        left = self._handover_text()
        question = ("이 PC 의 중앙을 끕니다.\n키오스크 PC 들은 각자 인쇄로 넘어가고, 남은 장은 다시 켜면 이어집니다.")
        if left:
            question += (f"\n\n아직 남은 것이 있습니다 — {left}\n다른 PC 를 중앙으로 바꿀 거면 이 장들은 이 PC 에 남아 새 중앙으로 "
                         "가지 않습니다. 다 나온 뒤 바꾸세요.")
        if not messagebox.askyesno("이 PC 를 중앙으로 — 끄기", question + "\n\n끌까요?", icon="warning" if left else "question"):
            self.central_here_var.set(True)
            return
        self.config.set(central.KEY_HERE, False)
        self.central_link.local = None
        self._append_log("이 PC 의 중앙을 끕니다…\n")
        threading.Thread(target=self.central_host.stop, daemon=True, name="central-host-stop").start()
        if self.central_enabled_var.get():
            self.central_link.stop(timeout=1.0)
            self.central_link.start()   # 이제 저장된 주소 · 키의 중앙으로

    def _refresh_outbox_count(self):
        """중앙으로 보낼 줄에 남은 카드 수 — 중앙에 닿지 않는 동안 쌓인다. 5초마다."""
        if getattr(self, "_closing", False):
            return
        waiting = self._outbox_waiting()
        text = (f"중앙으로 보낼 카드 {waiting}장 — 중앙에 닿으면 저절로 보냅니다 (프로그램을 꺼도 남습니다)"
                if waiting else "")
        try:
            self.central_outbox_label.configure(text=text)
            self._refresh_entrusted()
            self._refresh_emergency()
            self.root.after(5000, self._refresh_outbox_count)
        except (RuntimeError, tk.TclError):
            pass

    def _refresh_emergency(self):
        """비상용 줄 — 준비됨 · 켜짐 · 종류 고르기 (16-12). 넘기기만 하는 PC 에만 보인다. 확인은 따로 스레드(emergency.start)."""
        link = self.central_link
        held = emergency.bundle(self.config) if link and link.forward_only else None
        if not held:
            self.central_emergency_frame.pack_forget()
            self._emergency_sig = None
            return
        active, waiting = emergency.active_rows(), emergency.pending()
        if active:
            text = ("비상용 줄 켜짐 — " + ", ".join(f"'{r['printer']}' → {r['kind_label']}" for r in active)
                    + " (중앙 PC 의 설정 그대로). 이 PC 에서 뽑습니다 — 중앙에 그 종류 프린터가 돌아오면 저절로 꺼집니다")
            color = "#FFA726"
        elif waiting:
            text = "중앙 PC 와 같은 프린터가 이 PC 에 있습니다 — 어느 종류인지 한 번 고르세요 (그 용지가 들어 있는 것)"
            color = "#FFA726"
        elif not held.get("printers"):
            # 중앙 PC 의 코어닷프린트가 붙어 있지 않다(그 PC 이름 · 루프백으로) — 사본에 프린터가 없다 (C 재검증: '준비됨' 으로 보였다)
            text = ("비상용 줄 사본에 중앙 PC 프린터가 없습니다 — 중앙 PC 에서 코어닷프린트를 켜고 중앙제어를 켜 두어야 "
                    "중앙이 죽었을 때 같은 프린터를 이 PC 에 꽂아 뽑을 수 있습니다")
            color = "gray"
        else:
            text = (f"비상용 줄 준비됨 — 중앙 PC 프린터 {len(held.get('printers') or [])}대의 설정 사본. 중앙이 "
                    f"{int(emergency.EMERGENCY_AFTER // 60)}분 넘게 안 닿을 때 같은 프린터를 이 PC 에 꽂으면 그 설정으로 뽑습니다 "
                    "(이 PC 에 그 프린터의 드라이버가 깔려 있어야 합니다)")
            color = "gray"
        self.central_emergency_label.configure(text=text, text_color=color)
        sig = repr(waiting)
        if sig != self._emergency_sig:
            self._emergency_sig = sig
            for child in self.central_emergency_buttons.winfo_children():
                child.destroy()
            for item in waiting:
                row = ctk.CTkFrame(self.central_emergency_buttons, fg_color="transparent")
                row.pack(fill='x', anchor='w', pady=1)
                ctk.CTkLabel(row, text=f"새 프린터 '{item['printer']}' —", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left')
                for kind, label in item["kinds"]:
                    ctk.CTkButton(row, text=label, width=90, corner_radius=6, font=ctk.CTkFont(family="맑은 고딕", size=12),
                                  command=lambda p=item["printer"], k=kind: self._choose_emergency(p, k)).pack(side='left', padx=3)
        if not self.central_emergency_frame.winfo_ismapped():
            self.central_emergency_frame.pack(fill='x', padx=10, pady=(0, 4), after=self._entrusted_anchor)

    def _choose_emergency(self, printer, kind):
        emergency.choose(printer, kind, self.config)
        self._append_log(f"[중앙제어] 비상용 줄 — '{printer}' 를 {kind} 로 골랐습니다\n")
        threading.Thread(target=lambda: emergency.check(self.central_link, self.config), daemon=True,
                         name="central-emergency-now").start()

    def _entrusted_cards(self):
        try:
            from . import api
            box = api._outbox
            return entrusted.offer(box, self.central_link) if box is not None and self.central_link else []
        except Exception:
            logger.exception("[중앙제어] 맡긴 장을 읽지 못했습니다")
            return []

    def _refresh_entrusted(self):
        """중앙에 3분 넘게 닿지 않으면 '중앙에 맡긴 장 N장 — [이 PC 에서 뽑기]' (개편 C-6)."""
        cards = self._entrusted_cards()
        if not cards:
            self.central_entrusted_frame.pack_forget()
            return
        handed = sum(1 for c in cards if c["handed"])
        text = (f"중앙에 {int(entrusted.OUTAGE // 60)}분 넘게 닿지 않습니다 — 중앙에 맡긴 장 {len(cards)}장 "
                f"(아직 안 나온 장 {len(cards) - handed}" + (f" · 나왔을 수 있는 장 {handed}" if handed else "") + ")")
        if not any(c["fits"] for c in cards):
            text += "\n이 PC 에 맞는 프린터 줄이 없습니다 — 프린터를 이 PC 에 연결하고 줄을 만들면 뽑을 수 있습니다 (프린터 위치 '이 PC 에')"
        self.central_entrusted_label.configure(text=text)
        if not self.central_entrusted_frame.winfo_ismapped():
            self.central_entrusted_frame.pack(fill='x', padx=10, pady=(2, 4), after=self._entrusted_anchor)
            self.central_status_label.configure(text=f"중앙제어: 중앙에 맡긴 장 {len(cards)}장 — 중앙제어 탭", text_color="#f44336")

    def _open_entrusted(self):
        """맡긴 장 고르기 — 안 나온 장은 골라 두고, 나왔을 수 있는 장(프린터로 넘긴 장)은 고르지 않은 채로."""
        from . import api

        box = api._outbox
        cards = self._entrusted_cards()
        if not cards:
            messagebox.showinfo("중앙에 맡긴 장", "지금 이 PC 에서 뽑을 맡긴 장이 없습니다 (중앙에 닿았거나 모두 끝났습니다).")
            return
        win = ctk.CTkToplevel(self.root)
        win.title("중앙에 맡긴 장 — 이 PC 에서 뽑기")
        win.attributes("-topmost", True)
        ctk.CTkLabel(win, text="중앙에 닿지 않습니다. 고른 장을 이 PC 에서 뽑습니다 — 중앙이 돌아오면 중앙에서 뺍니다.\n"
                               "'나왔을 수 있음' 은 중앙 PC 프린터 앞에서 안 나온 것을 확인한 뒤에만 고르세요 (두 장이 될 수 있습니다).",
                     font=ctk.CTkFont(family="맑은 고딕", size=12), wraplength=480, justify='left').pack(padx=14, pady=(14, 8))
        picks = []
        for c in cards:
            var = tk.BooleanVar(value=c["fits"] and not c["handed"])
            text = f"#{c['print_no']:04d}   " + ("나왔을 수 있음 (중앙이 프린터로 넘긴 장)" if c["handed"] else "아직 안 나옴")
            if not c["fits"]:
                text += " — 이 PC 에 맞는 줄 없음"
            box_ = ctk.CTkCheckBox(win, text=text, variable=var, font=ctk.CTkFont(family="맑은 고딕", size=12))
            if not c["fits"]:
                box_.configure(state="disabled")
            box_.pack(anchor='w', padx=20, pady=2)
            picks.append((c["key"], var))

        def go():
            keys = [k for k, v in picks if v.get()]
            win.destroy()
            if not keys:
                return
            link = self.central_link

            def run():
                n = entrusted.print_here(box, link, keys)
                self._post_central_event("notice", f"중앙에 맡긴 장 {n}장을 이 PC 에서 뽑았습니다 — 중앙이 돌아오면 중앙에서 뺍니다")
            threading.Thread(target=run, daemon=True, name="central-entrusted-print").start()

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill='x', padx=14, pady=(10, 14))
        ctk.CTkButton(row, text="고른 장 이 PC 에서 뽑기", command=go, fg_color="#E53935", hover_color="#EF5350",
                      font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left')
        ctk.CTkButton(row, text="닫기", command=win.destroy, fg_color="gray30", hover_color="gray40",
                      font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='right')

    def _outbox_waiting(self):
        try:
            from . import api
            box = api._outbox
            return len(box.waiting()) if box is not None else 0
        except Exception:
            return 0

    def _confirm_key_change(self, key):
        """바꾸기 전 점검 — 다른 중앙의 키로 바꾸는데 보낼 줄에 장이 있으면 묻는다. 그대로 가면 True."""
        warning = central.key_change_warning(self.config.get(central.KEY_JOIN, "") or "", key,
                                             self.central_link.central_id if self.central_link else "",
                                             self._outbox_waiting())
        return warning is None or messagebox.askyesno("다른 중앙으로 바꾸기", warning, icon="warning")

    def _save_central_key(self):
        text = self.central_key_var.get().strip()
        key = central.normalize_join_key(text)
        if text and not key:
            messagebox.showwarning("연결 키", "연결 키는 숫자 4자리입니다.\n"
                                           "중앙 PC 대시보드의 설정 탭에 보이는 숫자를 넣어 주세요.")
            return
        if key == (self.config.get(central.KEY_JOIN, "") or ""):
            self.central_key_var.set(key)
            return
        if not self._confirm_key_change(key):
            self.central_key_var.set(self.config.get(central.KEY_JOIN, "") or "")
            return
        self.central_key_var.set(key)
        self.config.set(central.KEY_JOIN, key)
        self._append_log(f"연결 키 저장: {'숫자 4자리' if key else '(지움 — 연결 번호로 붙습니다)'}\n")
        if self.central_link and self.central_enabled_var.get():
            self.central_link.stop(timeout=1.0)
            if key:
                self.central_link.key_changed()   # 토큰이 있어도 이 키로 붙어 본다 (다른 중앙으로 옮기려고 넣은 키일 수 있다)
            self.central_link.start()

    def _refresh_central_role_hint(self):
        forward = self.config.get(central.KEY_ROLE, central.ROLE_AGENT) == central.ROLE_FORWARD
        self.central_role_hint.configure(text=(
            "이 PC 는 인쇄를 중앙으로 넘기기만 합니다 (예전 중계기 자리) — 이 PC 의 프린터는 중앙에 알리지 않습니다. "
            "중앙에 닿지 않으면 카드를 들고 있다가 닿는 대로 보냅니다 (이 PC 기본 프린터로 새지 않게, 꺼도 남습니다)"
            if forward else
            "이 PC 의 프린터를 중앙이 씁니다 — 중앙 대시보드에 나타나고 중앙의 지시로 뽑습니다. "
            "중앙에 닿지 않거나 중앙에 그 종류 프린터가 없으면 이 PC 에서 뽑습니다 (중앙이 받았을 수도 있으면 30초 기다렸다가)"))

    def _on_central_role_changed(self, value):
        role = central.ROLE_FORWARD if value == central.ROLE_TEXT[central.ROLE_FORWARD] else central.ROLE_AGENT
        if role == self.config.get(central.KEY_ROLE, central.ROLE_AGENT):
            return
        self.config.set(central.KEY_ROLE, role)
        self._refresh_central_role_hint()
        self._append_log(f"중앙제어 프린터 위치: {central.ROLE_TEXT[role]}\n")
        # 돌고 있으면 다시 붙는다 — 신호에 실을 것과 지시를 받을지가 바뀐다
        if self.central_link and self.central_enabled_var.get():
            self.central_link.stop(timeout=1.0)
            self.central_link.start()

    def _apply_typed_central_inputs(self):
        """[저장] 을 안 누르고 [중앙제어 사용] 을 켰다 — 칸에 넣어 둔 키 · 주소를 쓴다. 키 모양이 틀렸으면 False.

        주소 칸은 방송으로 찾은 주소를 보여 주기도 한다 — 그것은 저장하지 않는다 (다음에도 찾게). 사람이 친 것만.
        """
        text = self.central_key_var.get().strip()
        key = central.normalize_join_key(text)
        if text and not key:
            messagebox.showwarning("연결 키", "연결 키는 숫자 4자리입니다.\n"
                                           "중앙 PC 대시보드의 설정 탭에 보이는 숫자를 넣어 주세요.")
            return False
        if key != (self.config.get(central.KEY_JOIN, "") or ""):
            if not self._confirm_key_change(key):
                self.central_key_var.set(self.config.get(central.KEY_JOIN, "") or "")
                return False
            self.central_key_var.set(key)
            self.config.set(central.KEY_JOIN, key)
            self._append_log(f"연결 키 저장: {'숫자 4자리' if key else '(지움 — 연결 번호로 붙습니다)'}\n")
            if key and self.central_link:
                self.central_link.key_changed()
        url = central.normalize_url(self.central_url_var.get())
        saved = central.normalize_url(self.config.get(central.KEY_URL, ""))
        if url != saved and url != getattr(self, "_central_found_url", ""):
            self.central_url_var.set(url)
            self.config.set(central.KEY_URL, url)
            self._append_log(f"중앙 주소 저장: {url or '(자동 찾기)'}\n")
        return True

    def _on_central_enabled_changed(self):
        enabled = self.central_enabled_var.get()
        if enabled and not self._apply_typed_central_inputs():
            self.central_enabled_var.set(False)
            return
        link = self.central_link
        if not enabled and link and link.forward_only and not messagebox.askyesno(
                "중앙제어 끄기",
                "이 PC 는 프린터가 중앙 PC 에 있는 '넘기기만' PC 입니다.\n\n"
                "중앙제어를 끄면 이 PC 키오스크의 카드가 중앙으로 가지 않고 이 PC 에서 뽑으려 합니다 — "
                "이 PC 에 맞는 프린터 줄이 없으면 카드가 나오지 않습니다.\n\n정말 끌까요?"):
            self.central_enabled_var.set(True)   # 넘기기만 PC 끄기 경고 창 — 확인해야 꺼진다 (user 281)
            return
        self.config.set(central.KEY_ENABLED, enabled)
        if not link:
            return
        if enabled:
            self._append_log("중앙제어를 켭니다...\n")
            link.start()
        elif link.can_leave():
            # 정리하고 끄기 (개편 C-5) — 새 장은 이미 이 PC 에서(KEY_ENABLED 를 껐다). 아직 안 넘긴 이 PC 의 장을 돌려받아 뽑고,
            # 넘긴 장의 끝을 알린 뒤 끊는다. 화면을 붙잡지 않게 따로 스레드에서
            self._append_log("중앙제어를 끕니다 — 아직 프린터로 안 넘긴 이 PC 의 장을 돌려받아 이 PC 에서 뽑은 뒤 끊습니다...\n")
            threading.Thread(target=self._leave_then_stop, args=(link,), daemon=True, name="central-leave").start()
        else:
            self._append_log("중앙제어를 끕니다 — 이 PC 에서 바로 인쇄합니다.\n")
            link.stop(timeout=1.0)

    def _leave_then_stop(self, link):
        from .api import _get_outbox

        summary = giveback.turn_off(link, _get_outbox(), progress=lambda text: self._post_central_event("leave", text))
        if summary:
            self._post_central_event("leave", summary.get("text") or "정리하고 끔")

    def _save_central_url(self):
        url = central.normalize_url(self.central_url_var.get())
        self.central_url_var.set(url)
        self.config.set(central.KEY_URL, url)
        self._append_log(f"중앙 주소 저장: {url or '(자동 찾기)'}\n")
        # 돌고 있으면 새 주소로 다시 붙는다
        if self.central_link and self.central_enabled_var.get():
            self.central_link.stop(timeout=1.0)
            self.central_link.start()

    def _on_central_forget(self):
        if not self.central_link:
            return
        if not messagebox.askyesno("연결 해제", "중앙과의 연결(토큰)을 지울까요?\n"
                                            "연결 키가 있으면 곧 다시 붙고, 없으면 새 연결 번호를 띄웁니다."):
            return
        self.central_link.forget_token()
        self._append_log("중앙 연결을 지웠습니다 — 켜져 있으면 "
                         + ("연결 키로 곧 다시 붙습니다.\n" if self.central_link.join_key else "곧 새 연결 번호가 뜹니다.\n"))

    def _post_central_event(self, kind, value):
        """링크 스레드 → GUI 스레드 (줄로 — 막히지 않는다). 창이 닫힌 뒤 늦게 끝난 스레드가 부르면 조용히 버린다."""
        if getattr(self, "_closing", False):
            return
        self._gui_calls.put(lambda: self._apply_central_event(kind, value))

    def _show_central_decides(self, connected):
        """프린터 설정 칸의 '지금은 중앙이 정함' — 붙어 있을 때만."""
        label = getattr(self, "central_decides_label", None)
        if label is None:
            return
        if not connected:
            label.pack_forget()
            return
        forward = bool(self.central_link and self.central_link.forward_only)
        label.configure(text=(
            "지금은 중앙이 정함 — 이 PC 는 사이트의 장을 중앙으로 넘기기만 합니다 (프린터는 중앙 PC 에). "
            "아래 줄은 중앙제어를 끄거나 비상용 줄일 때만 씁니다" if forward else
            "지금은 중앙이 정함 — 사이트의 장을 어느 프린터로 보낼지는 중앙이 정합니다 (이 PC 의 프린터도 중앙 대시보드에서). "
            "아래 줄 고르기는 중앙에 닿지 않을 때 · 중앙제어를 끄면 씁니다"))
        label.pack(after=self.printer_rows_container, padx=10, pady=(4, 2), anchor='w')

    def _apply_central_event(self, kind, value):
        """CentralLink 의 상태 변화를 화면에 (GUI 스레드에서)."""
        if kind == "state":
            colors = {"connected": "#4CAF50", "disconnected": "#f44336", "pairing": "#FFC107",
                      "finding": "#FFC107", "joining": "#FFC107", "key": "#f44336", "blocked": "#f44336",
                      "locked": "#f44336", "unreachable": "#f44336", "off": "gray"}
            self.central_state_dot.configure(text_color=colors.get(value, "gray"))
            self.central_state_text.configure(text=central.STATUS_TEXT.get(value, value))
            self._show_central_decides(value == "connected")
            if value == "off":
                self.central_status_label.configure(text="", text_color="gray")
            elif value == "pairing" and self.central_link and self.central_link.code:
                pass   # 번호 줄이 이미 상태 줄을 차지한다
            else:
                self.central_status_label.configure(
                    text=f"중앙제어: {central.STATUS_TEXT.get(value, value)}", text_color=colors.get(value, "gray"))
        elif kind == "code":
            if value:
                self.central_code_label.configure(text=f"{value[:2]} {value[2:]}")
                self.central_code_hint.configure(
                    text=f"중앙 대시보드의 '키오스크 PC' 에서 {self.central_link.host if self.central_link else ''} 를 고르고 "
                         f"이 번호를 치세요. (번호는 4분마다 바뀝니다)")
                self.central_code_frame.pack(fill='x', padx=10, pady=(0, 6))
                self.central_status_label.configure(text=f"중앙제어 연결 번호  {value[:2]} {value[2:]}", text_color="#FFC107")
                self.tabview.set("중앙제어")
            else:
                self.central_code_frame.pack_forget()
        elif kind in ("leave", "notice"):
            self.central_status_label.configure(text=f"중앙제어: {value}", text_color="#FFC107")
            self._append_log(f"[중앙제어] {value}\n")
        elif kind == "url":
            self._central_found_url = value   # 켤 때 '사람이 친 주소' 와 가르려고
            self.central_url_var.set(value)   # 찾은 주소를 보여만 준다 — 저장은 운영자가 (다음에도 찾게)
        elif kind == "host":
            self.central_host_var.set(value)  # 같은 이름의 PC 가 있어 중앙이 -2 를 붙여 준 이름
        elif kind == "firewall":
            self._show_firewall_status(value)
        elif kind == "firewall_done":
            ok, message = value
            self._append_log(f"방화벽 허용: {message}\n")
            (messagebox.showinfo if ok else messagebox.showwarning)("방화벽 허용", message)
            self._refresh_firewall_status()
        elif kind == "chrome_done":
            self._chrome_policy_done(*value)
        elif kind == "here":
            state, message = value
            colors = {"running": "#4CAF50", "failed": "#f44336", "restarting": "#FFC107", "off": "gray"}
            self.central_here_dot.configure(text_color=colors.get(state, "#FFC107"))
            text = central_host.STATE_TEXT.get(state, state)
            if state == "downloading" and self.central_host:
                got, total = self.central_host.progress
                text += f" ({got // 1048576}/{total // 1048576}MB)" if total else ""
            self.central_here_text.configure(text=text)
            if message and state in ("failed", "restarting"):
                self.central_here_hint.configure(text=message, text_color="#f44336" if state == "failed" else "#FFA726")
            elif state == "running":
                self.central_here_hint.configure(
                    text=f"중앙이 켜져 있습니다 — 대시보드 http://localhost:{central_host.CENTRAL_PORT}. "
                         "다른 PC 의 코어닷프린트는 대시보드 설정 탭의 연결 키로 붙습니다.", text_color="gray")
        elif kind == "rows":
            for row in self._printer_rows:    # 중앙이 줄에 적어 준 종류를 줄 옆에 보인다
                self._refresh_row_summary(row)
        elif kind == "make_row":
            self._make_row_from_central(*value)

    def _build_kiosk_tab(self, parent):
        # 키오스크 설정 프레임
        kiosk_frame = create_labeled_frame(parent, "키오스크 설정")
        kiosk_frame.pack(fill='x', padx=10, pady=5)
        # 크롬 142 부터 공개(HTTPS) 사이트가 이 PC(localhost)를 부르면 '로컬 네트워크' 허용 창을 띄운다 — 버튼 하나로 미리 (B6)
        chrome_row = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        chrome_row.pack(fill='x', padx=10, pady=(6, 0))
        ctk.CTkButton(
            chrome_row, text="크롬 허용 미리 하기", command=self._allow_chrome_local_network,
            font=ctk.CTkFont(family="맑은 고딕", size=12), fg_color="#2196F3", hover_color="#42A5F5", width=150,
            corner_radius=6).pack(side='left', padx=5)
        self.chrome_policy_label = ctk.CTkLabel(
            chrome_row, text="", font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray", wraplength=440,
            justify='left')
        self.chrome_policy_label.pack(side='left', padx=(8, 0))
        self._refresh_chrome_policy_status()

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
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            width=60,
            corner_radius=6
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            kiosk_url_frame,
            text="삭제",
            command=self._delete_kiosk_url,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="#f44336",
            hover_color="#EF5350",
            width=60,
            corner_radius=6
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
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            width=60,
            corner_radius=6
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
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            width=60,
            corner_radius=6
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            frame,
            text="삭제",
            command=lambda r=row: self._delete_kiosk_arg(r),
            font=font,
            fg_color="#f44336",
            hover_color="#EF5350",
            width=60,
            corner_radius=6
        ).pack(side='left', padx=2)

        ctk.CTkButton(
            frame,
            text="+" if first else "−",
            command=self._on_add_kiosk_arg_row if first else (lambda r=row: self._remove_kiosk_arg_row(r)),
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            fg_color="#2196F3" if first else "gray40",
            hover_color="#42A5F5" if first else "gray50",
            width=30,
            corner_radius=6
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
            fg_color="#FFC107", text_color="black", hover_color="#FFD54F",
            width=80, corner_radius=6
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
                      fg_color="#4CAF50", hover_color="#66BB6A",
                      width=110, corner_radius=6).pack(side='right', padx=2)

        ctk.CTkLabel(left, text="─ 인쇄 파라미터 (미리보기 샘플값 겸용) ─",
                     font=f11, text_color="gray").pack(pady=(8, 0))
        self.template_params_frame = ctk.CTkFrame(left, fg_color="transparent")
        self.template_params_frame.pack(fill='x', pady=2)

        action_row = ctk.CTkFrame(left, fg_color="transparent")
        action_row.pack(fill='x', pady=4)
        self.template_preview_button = ctk.CTkButton(
            action_row, text="크게 보기", command=self._template_preview,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            fg_color="#2196F3", hover_color="#42A5F5", width=100, corner_radius=6
        )
        self.template_preview_button.pack(side='left', padx=3)
        self.template_print_button = ctk.CTkButton(
            action_row, text="테스트 인쇄", command=self._template_test_print,
            font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold"),
            fg_color="#4CAF50", hover_color="#66BB6A", width=100, corner_radius=6
        )
        self.template_print_button.pack(side='left', padx=3)

        folder_row = ctk.CTkFrame(left, fg_color="transparent")
        folder_row.pack(fill='x', pady=(0, 4))
        for label, kind in (("템플릿 폴더", "templates"), ("배경 폴더", "backgrounds"), ("폰트 폴더", "fonts")):
            ctk.CTkButton(folder_row, text=label,
                          command=lambda k=kind: self._open_data_folder(k),
                          font=f11, fg_color="gray25", hover_color="gray35",
                          width=85, corner_radius=6).pack(side='left', padx=3)

        # ── 우열: 내장 미리보기 ──
        right = ctk.CTkFrame(body, fg_color="gray17", corner_radius=8)
        right.pack(side='left', fill='y', padx=(8, 0))
        ctk.CTkLabel(right, text="미리보기", font=ctk.CTkFont(family="맑은 고딕", size=12, weight="bold")).pack(pady=(8, 2))
        self.preview_label = ctk.CTkLabel(right, text="(템플릿 없음)", width=PREVIEW_MAX_W,
                                          height=PREVIEW_MAX_H, font=f11, text_color="gray")
        self.preview_label.pack(padx=10, pady=4)
        self.preview_status = ctk.CTkLabel(right, text="", font=ctk.CTkFont(family="맑은 고딕", size=10),
                                           text_color="gray", wraplength=PREVIEW_MAX_W)
        self.preview_status.pack(pady=(0, 8))

        self._refresh_templates()

    def _server_url(self):
        """표시용 서버 주소 — 외부 접속 허용 시 내부 IP, 차단 시 localhost."""
        host = get_local_ip() if self.config.get("allow_external", True) else "localhost"
        return f"http://{host}:{self.config.port}"

    def _update_url_label(self):
        self.url_label.configure(text=self._server_url())

    def start_server(self):
        if self.is_running:
            return

        self._append_log(f"\n{'=' * 50}\n서버를 시작합니다...\n")

        port = self.config.port
        host = "0.0.0.0" if self.config.get("allow_external", True) else "127.0.0.1"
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
            f"다른 프로그램이 해당 포트를 사용 중일 수 있습니다.\n"
            f"같은 PC 에 중앙 프로그램(central.exe)이나 키오스크 중계기(kiosk.exe)가 돌면 그쪽이 8000 을 씁니다 —\n"
            f"이 프로그램의 포트를 8001 로 바꾸세요. (중앙제어는 서버를 켜지 않아도 돕니다)"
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
        """큐에서 로그를 가져와 UI 업데이트 — 다른 스레드가 맡긴 화면 일도 여기서 (GUI 스레드)"""
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        try:
            while True:
                call = self._gui_calls.get_nowait()
                try:
                    call()
                except Exception:
                    logger.exception("화면 일 처리 중 예외")
        except queue.Empty:
            pass
        self.root.after(100, self.update_log)

    def update_ui_state(self, running):
        """UI 상태 업데이트"""
        if running:
            self.status_indicator.configure(text_color="lime")
            self.status_label.configure(text="서버 실행 중")
            self.start_button.configure(state='disabled')
            self.stop_button.configure(state='normal')
            self.restart_button.configure(state='normal')
            self.info_label.configure(text=f"서버가 실행 중입니다 - {self._server_url()}")
        else:
            self.status_indicator.configure(text_color="red")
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
        # 저장된 포트 복원 + URL 라벨 갱신
        self.port_var.set(str(self.config.port))
        self._update_url_label()

        # 외부 접속 허용·원격 제어 상태 복원
        self.allow_external_var.set(self.config.get("allow_external", True))
        self.allow_remote_control_var.set(bool(self.config.get("allow_remote_control", False)))

        # 중앙제어 설정 복원 (연결 자체는 CentralLink 가 만들어진 뒤 __init__ 에서)
        self.central_enabled_var.set(bool(self.config.get(central.KEY_ENABLED, False)))
        self.central_here_var.set(bool(self.config.get(central.KEY_HERE, False)))
        self.fake_printers_var.set(bool(self.config.get(KEY_FAKE, False)))
        self._apply_fake_printers(announce=False)
        self.central_url_var.set(central.normalize_url(self.config.get(central.KEY_URL, "")))

        # 키오스크 설정 로드
        self._saved_urls = self.config.get("saved_urls", [])
        self._update_kiosk_url_menu()
        kiosk_url = self.config.get("kiosk_url", "")
        if kiosk_url:
            self.kiosk_url_var.set(kiosk_url)
        self.kiosk_auto_open_var.set(self.config.get("kiosk_auto_open", False))
        self.kiosk_zoom_var.set(str(self.config.get("kiosk_zoom", 100)))
        self._refresh_chrome_policy_status()   # 저장된 키오스크 주소로 '미리 허용' 상태를 다시 본다
        saved_args = self.config.get("saved_kiosk_args", [])
        # 기본 옵션(--disable-direct-composition 등)은 목록에 늘 따로 붙는다 — 설정에는 사용자가 저장한 것만
        self._saved_kiosk_args = ([a for a in saved_args if isinstance(a, str) and not kiosk.is_builtin_saved_arg(a)]
                                  if isinstance(saved_args, list) else [])
        active_args = self.config.get("kiosk_args", [])
        if isinstance(active_args, str):
            active_args = [active_args]
        elif not isinstance(active_args, list):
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

        # 자동 실행 상태 반영. exe가 이동·이름 변경됐으면 레지스트리 경로를 현재 exe로 갱신
        self.auto_start_var.set(auto_start and autostart.is_auto_start_enabled())
        if self.auto_start_var.get():
            updated, error = autostart.ensure_current_path()
            if updated:
                self._append_log("자동 실행 경로를 현재 실행 파일로 갱신했습니다.\n")
            elif error:
                self._append_log(f"자동 실행 경로 갱신 실패: {error}\n")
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
        if enabled:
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
        self._refresh_chrome_policy_status()   # 새 주소면 '미리 허용' 을 다시 해야 한다고 보인다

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
        row["lamp"] = ctk.CTkLabel(frame, text="●", font=font, width=14, text_color="gray")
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
            font=font, fg_color="#2196F3", hover_color="#42A5F5", width=48, corner_radius=6
        ).pack(side='left', padx=2)
        # 이 줄의 프린터 · 별칭 · 용지를 찍은 한 장 — 같은 기종 여러 대 중 어느 것인지 종이로 확인한다
        ctk.CTkButton(
            frame, text="시험", command=lambda r=row: self._test_print_row(r),
            font=font, fg_color="gray35", hover_color="gray45", width=40, corner_radius=6
        ).pack(side='left', padx=2)
        ctk.CTkButton(
            frame, text="저장", command=lambda r=row: self._save_printer_row(r),
            font=font, fg_color="#4CAF50", hover_color="#66BB6A", width=48, corner_radius=6
        ).pack(side='left', padx=2)
        ctk.CTkButton(
            frame, text="+" if first else "−",
            command=self._on_add_printer_row if first else (lambda r=row: self._remove_printer_row(r)),
            font=ctk.CTkFont(family="맑은 고딕", size=14, weight="bold"),
            fg_color="#2196F3" if first else "gray40",
            hover_color="#42A5F5" if first else "gray50",
            width=30, corner_radius=6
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
        """이 줄로 인쇄될 용지 크기 표시 (+ 중앙이 이 줄에 적어 준 종류)."""
        if row["devmode"]:
            text = f"✔ {self._paper_size_text(row['paper']) or '속성 지정됨'}"
            color = "#5599FF"
        else:
            text = self._paper_size_text(self._default_paper(row["combo"].get().strip()))
            color = "gray"
        stored = self.config.get(central.KEY_ROW_SETTINGS, {}) or {}
        saved = stored.get(row["combo"].get().strip()) if isinstance(stored, dict) else None
        if isinstance(saved, dict):
            # 중앙에서 정한 것 — 중앙을 다른 PC 로 바꾸면 새 중앙이 이것으로 시작한다
            text = (text + "  ·  " if text else "") + f"중앙: {saved.get('kind_label') or saved.get('kind') or '사용 안 함'}"
        row["summary"].configure(text=text, text_color=color)

    def _make_row_from_central(self, printer, alias):
        """중앙의 [줄로 만들기] — 그 프린터의 줄을 끝에 더하고 저장한다 (이미 있으면 그대로)."""
        if any(r["combo"].get().strip() == printer for r in self._printer_rows):
            return
        saved_rows = [dict(r["saved"]) for r in self._printer_rows if r["saved"]]
        rows = aliases.add_row(saved_rows, printer, alias, self._installed_printer_names())
        if rows is None or len(self._printer_rows) >= MAX_PRINTER_ROWS or not self._room_for_another_row():
            self._append_log(f"중앙이 '{printer}' 의 프린터 줄을 만들라고 했지만 자리가 없습니다 (최대 {MAX_PRINTER_ROWS}줄)\n")
            return
        self._add_printer_row(rows[-1])
        self._write_printer_rows()
        self._append_log(f"중앙의 요청으로 프린터 줄을 만들었습니다: {rows[-1]['alias'] or printer} → {printer}\n")

    def _installed_printer_names(self):
        return list(self.available_printers)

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

    # -- 중앙의 '드라이버 설정 창 열기' (개편 C-7) -------------------------------------------------
    def _remote_driver_dialog(self, printer, timeout, paper=""):
        """링크 스레드에서 — GUI 스레드에서 창을 띄우고 끝을 기다린다. 결과 글 (central.CentralLink._do_driver_dialog)."""
        done = threading.Event()
        out = {}

        def show():
            try:
                out["result"] = self._show_driver_dialog(printer, timeout, paper)
            except Exception as e:   # 링크 스레드로 넘겨 '실패' 로 답한다
                out["error"] = e
            finally:
                done.set()
        self._gui_calls.put(show)
        if not done.wait(timeout + 60):
            # 닫으라고 했는데도 창이 남았다 (드라이버가 WM_CLOSE 를 받지 않음 등) — '닫힘' 이라고 하면 나중에 누른 확인이 아무도 모르게
            # 저장된다. 아직 열려 있다고 답한다 (C 끝 검토)
            return f"open: 창이 {int(timeout)}초가 지나도 닫히지 않았습니다 — 그 PC 앞에서 닫으세요"
        if "error" in out:
            raise out["error"]
        return out["result"]

    def _show_driver_dialog(self, printer, timeout, paper=""):
        """GUI 스레드 — 이 창을 잠깐 맨 위로(크롬 전체화면 뒤로 숨지 않게) 올리고 그 창을 주인으로 드라이버 창을 연다. 시간 상한이
        지나면 닫는다. 고른 설정은 그 프린터의 줄에, 줄이 없으면 중앙에서 정한 설정으로 따로 (줄을 새로 만들지 않는다)."""
        if self._driver_dialog is not None:
            raise ValueError("다른 드라이버 창이 이미 떠 있습니다 — 먼저 닫으세요")
        rows = [r for r in self._printer_rows if r["combo"].get().strip() == printer]
        # 중앙의 지시 인쇄가 쓰는 줄 — 중앙이 정한 용지와 같은 용지의 줄, 없으면 첫 줄 (central.LocalPrinters.devmode_for 와 같게)
        row = next((r for r in rows if paper and (r.get("paper") or {}).get("name") == paper), rows[0] if rows else None)
        stored = (self.config.get(central.KEY_DRIVER, {}) or {}).get(printer)
        current = row["devmode"] if row else (devmode.decode(stored) if isinstance(stored, str) and stored else None)
        get_parent = ctypes.windll.user32.GetParent
        get_parent.restype = ctypes.c_void_p   # HWND 를 부호 없이 (기본 c_int 는 0x80000000 넘으면 음수)
        hwnd = get_parent(self.root.winfo_id())
        state = {"closed": False}
        self._driver_dialog = (hwnd, printer, state)
        try:
            was_window = self.root.state()   # normal · iconic · withdrawn — 끝나면 되돌린다 (손님 화면 위에 남지 않게)
        except tk.TclError:
            was_window = "normal"

        def expire():
            state["closed"] = True
            devmode.close_dialogs_of(hwnd)
        timer = threading.Timer(timeout, expire)
        timer.daemon = True
        self._append_log(f"[중앙제어] 중앙의 지시로 {printer} 드라이버 설정 창을 엽니다 — {int(timeout)}초 안에 고르세요\n")
        try:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            timer.start()
            chosen = devmode.prompt(printer, hwnd, current)
        finally:
            timer.cancel()
            self._driver_dialog = None
            try:
                self.root.attributes("-topmost", False)
                if was_window == "iconic":
                    self.root.iconify()
                elif was_window == "withdrawn":
                    self.root.withdraw()
            except tk.TclError:
                pass
        if chosen is None:
            why = "closed" if state["closed"] else "cancelled"
            self._append_log(f"[중앙제어] {printer} 드라이버 창 — {'시간이 지나 · 중앙이 닫음' if state['closed'] else '취소'}\n")
            return why
        paper = devmode.paper_info(printer, chosen)
        text = devmode.describe(paper)
        if row is not None:
            before = (row["devmode"], row["paper"])
            row["devmode"], row["paper"] = chosen, paper
            self._refresh_row_summary(row)
            if not self._save_printer_row(row):
                row["devmode"], row["paper"] = before
                self._refresh_row_summary(row)
                raise ValueError("그 줄을 저장하지 못했습니다 (이 PC 화면에 저장 안 한 고친 내용이 있습니다) — 그 PC 의 [속성] 으로 "
                                 "고르세요")
            where = "row"
        else:
            saved = dict(self.config.get(central.KEY_DRIVER, {}) or {})
            saved[printer] = devmode.encode(chosen)
            self.config.set(central.KEY_DRIVER, saved)
            where = "central"
        self._append_log(f"[중앙제어] {printer} 드라이버 설정을 " + ("그 줄에" if where == "row" else "중앙에서 정한 설정으로")
                         + f" 저장했습니다 — {text}\n")
        return f"saved:{where} {text}".strip()

    def _remote_close_driver(self, printer):
        """중앙의 '닫기' — 그 프린터의 원격 드라이버 창이 떠 있으면 닫는다 (취소와 같다)."""
        current = self._driver_dialog
        if current is None or (printer and current[1] != printer):
            return "none"
        current[2]["closed"] = True
        return "closed" if devmode.close_dialogs_of(current[0]) else "none"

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
        link = self.central_link
        central_text = ("켬 · " + central.STATUS_TEXT.get(link.state, link.state)) if link and link.enabled else "꺼짐"
        info = {
            "printer": printer, "alias": alias, "index": index, "paper": paper, "custom": custom,
            "same_size": infopage.same_size_rows(current, index), "port": self._printer_port(printer),
            "host": link.host if link else central.default_host(), "central": central_text,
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

    def _refresh_chrome_policy_status(self):
        try:
            machine, user = chrome_policy.describe()
        except Exception:
            machine, user = [], []
        wanted = chrome_policy.origins([self.kiosk_url_var.get(), *self._saved_urls])
        state, where = chrome_policy.effective(machine, user, wanted)
        if state == "ok":
            text, color = f"미리 허용됨 ({where}) — 키오스크 화면에서 크롬이 묻지 않습니다", "#4CAF50"
        elif state == "machine-other":
            # 크롬은 이 PC 전체 목록이 있으면 이 사용자 목록을 보지 않는다 — 예전엔 이때도 초록이었다 (다시 점검의 리뷰)
            text, color = ("이 PC 전체 설정에 다른 사이트만 있어 크롬이 그것만 봅니다 — 버튼을 눌러 윈도우의 [예] 를 누르세요 "
                           "(이 사용자 범위로는 안 됩니다)"), "#f44336"
        else:
            text, color = ("처음 키오스크를 열면 크롬이 '로컬 네트워크의 기기 찾기 · 연결' 을 물을 수 있습니다 — 이 버튼으로 "
                           "미리 허용하거나, 화면에서 [허용] 을 누르세요 (안 하면 사이트의 인쇄가 이 프로그램으로 오지 않습니다)"), "gray"
        try:
            self.chrome_policy_label.configure(text=text, text_color=color)
        except (AttributeError, tk.TclError):
            pass

    def _allow_chrome_local_network(self):
        """키오스크 사이트 주소를 크롬 정책에 넣는다 — 이 사용자(바로) + 이 PC 전체(윈도우가 [예] 를 묻는다)."""
        wanted = chrome_policy.origins([self.kiosk_url_var.get(), *self._saved_urls])
        if not wanted:
            messagebox.showinfo("크롬 허용 미리 하기", "키오스크 사이트 주소(https://…)를 위 URL 칸에 넣고 [저장] 한 뒤 누르세요.")
            return
        if not messagebox.askyesno(
                "크롬 허용 미리 하기",
                "키오스크 사이트가 이 프로그램으로 인쇄를 보낼 때 크롬이 묻는 '로컬 네트워크의 기기 찾기 · 연결' 을 미리 허용해 둡니다:\n\n"
                + "\n".join(wanted)
                + "\n\n다음에 윈도우가 '이 앱이 디바이스를 변경하도록 허용하시겠어요?' 를 물으면 [예] 를 누르세요."):
            return
        user_ok = True
        try:
            chrome_policy.write_user(wanted)
        except Exception as e:
            user_ok = False
            logger.warning("크롬 허용을 이 사용자 범위에 넣지 못했습니다: %s", e)

        def work():
            # 뒤에서 — UAC 창이 떠 있는 동안 창이 '응답 없음' 이 되지 않게
            ok, message = chrome_policy.write_machine(wanted)
            self._post_central_event("chrome_done", (ok, message, user_ok, wanted))

        threading.Thread(target=work, daemon=True, name="chrome-policy").start()

    def _chrome_policy_done(self, ok, message, user_ok, wanted):
        self._refresh_chrome_policy_status()
        self._append_log(f"크롬 허용 미리 하기: {', '.join(wanted)} — {message}\n")
        if ok:
            messagebox.showinfo("크롬 허용 미리 하기", f"{message}.\n\n키오스크 화면을 다시 열면 적용됩니다.")
            return
        try:
            machine, user = chrome_policy.describe()
        except Exception:
            machine, user = [], []
        state, _ = chrome_policy.effective(machine, user, wanted)
        if state == "ok":
            extra = "이 사용자 범위에는 넣었습니다 — 크롬이 그것을 읽습니다."
        elif state == "machine-other":
            extra = "이 PC 전체 설정에 다른 사이트가 있어 크롬이 그것만 봅니다 — 이 버튼을 다시 눌러 [예] 를 누르세요."
        elif user_ok:
            extra = "이 사용자 범위에는 넣었습니다 — 그것으로 되는 PC 도 있습니다."
        else:
            extra = "이 사용자 범위에도 넣지 못했습니다."
        messagebox.showwarning("크롬 허용 미리 하기",
                               f"{message}.\n\n{extra} 키오스크 화면에서 크롬이 계속 물으면 화면에서 [허용] 을 누르세요.")

    def _open_kiosk_chrome(self):
        """키오스크 모드로 크롬 열기"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            return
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
                        fg_color="gray25", hover_color="gray35", width=75, corner_radius=6
                    ).pack(side='left', padx=2)
                    ctk.CTkButton(
                        row, text="지우기",
                        command=lambda v=path_var: v.set(""),
                        font=ctk.CTkFont(family="맑은 고딕", size=11),
                        fg_color="gray25", hover_color="gray35", width=50, corner_radius=6
                    ).pack(side='left', padx=2)
                    ctk.CTkLabel(
                        row, textvariable=path_var, anchor='w',
                        font=ctk.CTkFont(family="맑은 고딕", size=11), text_color="gray"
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
        self.preview_status.configure(text="저장됨", text_color="#4CAF50")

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
            self.preview_status.configure(text=f"입력값 확인 필요: {e}", text_color="#FFB454")
            return   # 직전 미리보기 유지

        try:
            params = self._collect_template_params()
        except OSError as e:
            self.preview_status.configure(text=f"이미지 파일 오류: {e}", text_color="#FFB454")
            return
        # 필수 text/qr 파라미터가 비어 있으면 샘플값으로 미리보기 (인쇄에는 적용 안 됨)
        for el in template["elements"]:
            if el["required"] and not params.get(el["param"]):
                if el["type"] == "text":
                    params[el["param"]] = "홍길동"
                elif el["type"] == "qr":
                    params[el["param"]] = "https://core.today"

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
            self.preview_status.configure(text=f"입력값 확인 필요: {error}", text_color="#FFB454")
            return
        scale = min(PREVIEW_MAX_W / img.width, PREVIEW_MAX_H / img.height)
        size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
        self._preview_ctk_image = ctk.CTkImage(light_image=img, dark_image=img, size=size)
        self.preview_label.configure(image=self._preview_ctk_image, text="")
        self.preview_status.configure(
            text="실제 인쇄와 동일 렌더러 · 저해상도 표시", text_color="gray")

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
        "추가": "#4CAF50",
        "신규": "#4CAF50",
        "수정": "#FFC107",
        "버그": "#FFC107",
        "개선": "#5599FF",
        "변경": "#BA68C8",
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
        header = ctk.CTkFrame(win, fg_color="gray17", corner_radius=0, height=84)
        header.pack(fill='x')
        header.pack_propagate(False)

        ctk.CTkLabel(
            header, text=APP_NAME,
            font=ctk.CTkFont(family="맑은 고딕", size=16, weight="bold"),
            anchor='w'
        ).pack(fill='x', padx=18, pady=(14, 0))

        ctk.CTkLabel(
            header, text=f"Version {VERSION}",
            font=ctk.CTkFont(family="맑은 고딕", size=13),
            text_color="#5599FF", anchor='w'
        ).pack(fill='x', padx=18, pady=(2, 0))

        ctk.CTkLabel(
            header, text=APP_COPYRIGHT,
            font=ctk.CTkFont(family="맑은 고딕", size=10),
            text_color="gray60", anchor='w'
        ).pack(fill='x', padx=18, pady=(0, 12))

        # 본문 — 색상 태그 적용된 Textbox
        text = ctk.CTkTextbox(
            win, wrap=tk.WORD,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="gray10", text_color="white",
            activate_scrollbars=True
        )
        text.pack(fill='both', expand=True, padx=10, pady=(10, 6))

        # tkinter Text 태그 설정 (CTkTextbox가 내부 Text에 위임)
        text.tag_config("version", foreground="#5599FF", spacing1=12, spacing3=4)
        text.tag_config("date", foreground="gray55")
        text.tag_config("bullet", foreground="gray70")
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
            footer, text="고객지원",
            command=lambda: webbrowser.open(HELP_URL),
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="gray25", hover_color="gray35",
            width=100, corner_radius=6
        ).pack(side='left')

        ctk.CTkButton(
            footer, text="닫기", command=win.destroy,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=100, corner_radius=6
        ).pack(side='right')

    def _confirm_close_with_central(self):
        """이 PC 의 중앙이 돌고 있다 — 같이 끌지, 창만 내릴지 묻는다. 'stop' / 'minimize' / None(취소)."""
        left = self._handover_text()
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("닫기 — 이 PC 의 중앙")
        dialog.transient(self.root)
        dialog.grab_set()
        font = ctk.CTkFont(family="맑은 고딕", size=12)
        text = "중앙도 꺼집니다. 키오스크 PC 들은 각자 인쇄로 넘어가고, 남은 장은 다시 켜면 이어집니다."
        if left:
            text += f"\n\n아직 남은 것이 있습니다 — {left}"
        ctk.CTkLabel(dialog, text=text, font=font, wraplength=420, justify='left').pack(padx=20, pady=(18, 12))
        choice = {"value": None}

        def pick(value):
            choice["value"] = value
            dialog.destroy()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(padx=20, pady=(0, 16), fill='x')
        ctk.CTkButton(buttons, text="끄기", command=lambda: pick("stop"), font=font, fg_color="#f44336",
                      hover_color="#e57373", width=110).pack(side='left', padx=4)
        ctk.CTkButton(buttons, text="창만 내리기", command=lambda: pick("minimize"), font=font, width=110).pack(side='left', padx=4)
        ctk.CTkButton(buttons, text="취소", command=lambda: pick(None), font=font, fg_color="gray40",
                      hover_color="gray50", width=80).pack(side='right', padx=4)
        dialog.protocol("WM_DELETE_WINDOW", lambda: pick(None))
        self.root.wait_window(dialog)
        return choice["value"]

    LOCAL_WAIT_SECONDS = 300.0

    def on_closing(self):
        """프로그램 종료 시 처리"""
        if getattr(self, "_closing_flow", "") == "leaving":
            # 정리하고 끄는 중에 다시 X — 기다리지 않고 닫을지
            if messagebox.askyesno("닫기", "정리하고 끄는 중입니다. 기다리지 않고 바로 닫을까요?\n\n"
                                         "이 PC 에서 아직 안 나온 돌려받은 장은 다음에 켤 때 뽑습니다. 아직 돌려받지 못한 장은 "
                                         "중앙이 2분 뒤 다시 맡습니다."):
                # 정리 스레드를 다음 장에서 멈추고 잠깐 기다린다 — 닫는 사이 돌려받은 장이 큐에 들어가 취소되지 않게 (C 재검증).
                # 못 멈췄어도 그 장은 켤 때 다시 뽑는다 (giveback.recover_local)
                giveback.EXIT_NOW.set()
                if giveback._turning_off.acquire(timeout=3.0):
                    giveback._turning_off.release()
                self._finish_closing()
            return
        link = self.central_link
        hosting = self.central_host and self.central_host.state not in ("off", "failed")
        if link and not hosting and link.can_leave():
            # 중앙제어가 켜진 채 닫는다 — 정리하고 끄기 (사용자 결정 2026-10-22): 아직 안 넘긴 이 PC 의 장을 돌려받아 이 PC 에서
            # 뽑고, 넘긴 장의 끝을 알리고, 그 장들이 이 PC 의 큐에서 다 나온 뒤 닫는다. 켜짐 설정은 그대로 — 다음에 켜면 이어서
            if self.is_running:
                if not messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?\n\n"
                                                 "중앙에 맡겨 둔, 아직 안 넘긴 이 PC 의 장을 돌려받아 이 PC 에서 뽑은 뒤 닫습니다."):
                    return
                self.stop_server()   # 새 장을 받지 않는다 — 정리하는 동안 사이트의 장이 중앙으로 새로 가지 않게
            self._closing_flow = "leaving"
            self._append_log("중앙제어를 정리하고 닫는 중 — 아직 안 넘긴 이 PC 의 장을 돌려받아 뽑은 뒤 닫습니다 (X 를 한 번 더 "
                             "누르면 바로 닫음)\n")
            from .api import _get_outbox

            def run():
                giveback.leave_for_exit(link, _get_outbox(), progress=lambda text: self._post_central_event("leave", text))
                self._gui_calls.put(lambda: self._wait_local_then_close(time.monotonic() + self.LOCAL_WAIT_SECONDS))
            threading.Thread(target=run, daemon=True, name="central-leave-exit").start()
            return
        if hosting:
            # 이 PC 의 중앙이 돌고 있다 — 같이 끈다 (뒤에서 몰래 도는 프로그램이 없게). 창만 내릴 수도 있다
            choice = self._confirm_close_with_central()
            if choice is None:
                return
            if choice == "minimize":
                self.root.iconify()
                return
            self._append_log("중앙을 끄는 중… (저장하고 끕니다)\n")
            self.root.update()
            self.central_host.stop()
        if self.is_running:
            if not messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?"):
                return
            self.stop_server()
        from .api import _get_outbox

        if giveback.pending_local(_get_outbox(), jobs.get_job):
            # 중앙에 닿지 않는 채 닫는다 — 되찾아 이 PC 에서 뽑는 장이 큐에 있다. 다 나온 뒤 닫는다 (C 재검증: 바로 닫아, 뽑던 장이
            # '빼 달라' 만 남긴 채 끊겼다)
            self._closing_flow = "leaving"
            self._append_log("이 PC 에서 뽑는 장이 다 나오면 닫습니다 (X 를 한 번 더 누르면 바로 닫음)\n")
            self._wait_local_then_close(time.monotonic() + self.LOCAL_WAIT_SECONDS)
            return
        self._finish_closing()

    def _wait_local_then_close(self, deadline):
        """돌려받은 장이 이 PC 의 큐에서 다 나오면 닫는다 (상한 LOCAL_WAIT_SECONDS — 넘으면 남은 장은 다음에 켤 때 뽑는다)."""
        from .api import _get_outbox

        if getattr(self, "_closing", False):
            return
        left = giveback.pending_local(_get_outbox(), jobs.get_job)
        if not left or time.monotonic() >= deadline:
            self._finish_closing()
            return
        self.central_status_label.configure(text=f"중앙제어: 돌려받은 장 {left}장이 이 PC 에서 나오면 닫힙니다", text_color="#FFC107")
        self.root.after(500, lambda: self._wait_local_then_close(deadline))

    def _finish_closing(self):
        if getattr(self, "_closing", False):
            return
        if self.is_running:
            self.stop_server()
        try:
            from .api import _get_outbox

            # 이 PC 의 큐에서 아직 시작하지 않은 돌려받은 장 · 되찾은 장 — 큐에서 빼고 되돌린다 (다음에 켤 때 뽑는다)
            giveback.before_exit(_get_outbox(), jobs.get_job, jobs.cancel, self.central_link)
        except Exception:
            logger.exception("닫기 전에 돌려받은 장을 되돌리지 못했습니다")
        if self.central_link:
            # 링크 스레드가 "나 간다"를 보낼 시간을 조금 준다 — 중앙 대시보드에서 이 PC 가 바로 '끊김'으로
            self.central_link.stop(timeout=3.0)
        self._closing = True
        cancelled = jobs.drain()   # 아직 시작 안 한 인쇄의 임시 파일 정리 (워커는 데몬이라 그냥 죽음)
        if cancelled:
            logger.warning("종료로 취소된 대기 인쇄 작업: %d건", cancelled)
        self.root.destroy()

    def run(self):
        diag.mark("mainloop")
        self.root.mainloop()
