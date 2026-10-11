# -*- coding: utf-8 -*-
"""customtkinter GUI 런처."""
import copy
import logging
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog
from tkinter import messagebox

import customtkinter as ctk
from PIL import ImageDraw   # 가이드 박스 오버레이용 (compose가 이미 PIL 의존)

from . import APP_COPYRIGHT, APP_NAME, DEFAULT_PORT, HELP_URL, PORT_MAX, PORT_MIN, VERSION
from . import autostart, diag, kiosk
from . import compose
from . import template as tpl
from .api import jobs, set_selected_printer
from .changelog import CHANGELOG, parse_change
from .config import get_config
from .netutil import get_local_ip
from .printing import get_available_printers, get_default_printer, get_printer_status
from .server import UvicornServer

logger = logging.getLogger(__name__)

# 콤보박스 표시용: "프린터이름  ·  상태" 구분자
STATUS_SEP = "  ·  "
# 상태 색상 키 → CTk 색상
STATUS_COLORS = {
    "green": "#4CAF50",
    "orange": "#FFC107",
    "red": "#f44336",
    "gray": "gray",
}

MAX_LOG_LINES = 1000          # GUI 로그 최대 줄 수 (링 버퍼)
STATUS_REFRESH_MS = 30_000    # 프린터 상태 자동 갱신 주기
SERVER_POLL_MS = 200          # 서버 시작 판정 폴링 주기
SERVER_POLL_MAX = 25          # 최대 폴링 횟수 (약 5초)

LIVE_PREVIEW_DEBOUNCE_MS = 300   # 편집 중 미리보기 재렌더 디바운스
LIVE_PREVIEW_DPI = 72            # 내장 미리보기 렌더 해상도 (A4 → 595×842px)
PREVIEW_MAX_W = 250              # 미리보기 표시 최대 폭(px)
PREVIEW_MAX_H = 340              # 미리보기 표시 최대 높이(px)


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

        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME}  v{VERSION}")
        self.root.geometry("680x800")
        self.root.resizable(False, True)   # 세로만 조절 가능 — 1366×768 등 낮은 화면에서 하단이 잘리지 않게
        self.root.minsize(680, 700)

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
        self.allow_external_var = tk.BooleanVar(value=True)
        self.allow_remote_control_var = tk.BooleanVar(value=False)

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()   # raw 이름만 저장 (콤보 표시값 아님)
        self._printer_statuses = {}              # name → (라벨, 색상키)
        self._printers_loading = False           # 백그라운드 조회 재진입 방지
        self._printers_loaded = False   # 최초 조회 완료 여부
        self.auto_start_var = tk.BooleanVar(value=False)

        # 키오스크 관련 변수
        self.kiosk_url_var = tk.StringVar()
        self.kiosk_auto_open_var = tk.BooleanVar(value=False)
        self.kiosk_zoom_var = tk.StringVar(value="100")
        self._saved_urls = []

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
        self.setup_ui()

        # 비프린터 설정(포트·외부접속·키오스크)은 프린터 조회를 기다리지 않고 즉시 복원
        self._apply_saved_settings()

        # 인쇄 작업 워커 기동
        jobs.start()

        # 프린터 목록 로드 (백그라운드) 후 프린터 관련 설정 적용
        self.load_printers(then=self._apply_saved_printer)

        # 프린터 상태 자동 갱신 타이머
        self.root.after(STATUS_REFRESH_MS, self._auto_refresh_printers)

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
        """프린터 목록·상태를 백그라운드 스레드에서 조회 (GUI 블로킹 방지).

        then: 조회 완료 후 GUI 스레드에서 실행할 콜백 (설정 적용 등).
        """
        if self._printers_loading:
            return
        self._printers_loading = True

        def worker():
            try:
                printers = get_available_printers()
                default = get_default_printer()
                statuses = {p["name"]: get_printer_status(p["name"]) for p in printers}
            except Exception as e:
                logger.warning("프린터 조회 실패: %s", e)
                printers, default, statuses = [], None, {}
            self.root.after(0, lambda: self._apply_printer_data(printers, default, statuses, then))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_printer_data(self, printers, default_printer, statuses, then=None):
        """백그라운드 조회 결과를 GUI에 반영 (GUI 스레드에서 실행)."""
        self._printers_loading = False
        changed = (not self._printers_loaded
                   or [p["name"] for p in printers] != self.available_printers)
        self._printers_loaded = True
        self.available_printers = [p["name"] for p in printers]
        self._printer_statuses = statuses

        display_values = [
            f"{name}{STATUS_SEP}{statuses.get(name, ('', ''))[0]}"
            for name in self.available_printers
        ]

        # 현재 선택 보존. 아직 아무것도 선택되지 않았을 때만 기본 프린터로 대체한다.
        # 선택된 프린터가 목록에서 잠시 사라진 경우(USB 분리·절전)는 선택을 유지하고
        # '미연결'로 표시 — 되돌아오면 그대로 다시 쓰인다.
        current = self.selected_printer.get()
        if not current:
            current = default_printer if default_printer in self.available_printers else ""
            self.selected_printer.set(current)

        # 모듈 상태 반영 (API 엔드포인트가 참조)
        set_selected_printer(current)

        self.printer_combo.configure(values=display_values or [""])
        self._set_combo_display(current)
        self._update_status_label()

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

    def _set_combo_display(self, name):
        """콤보박스의 표시값을 '이름 · 상태'로 설정"""
        if not name:
            self.printer_combo.set("")
            return
        label = self._printer_status_for(name)[0]
        self.printer_combo.set(f"{name}{STATUS_SEP}{label}" if label else name)

    def _printer_status_for(self, name):
        """선택 프린터의 (라벨, 색상키). 목록에 없으면 '미연결'."""
        if self._printers_loaded and name not in self.available_printers:
            return ("미연결", "red")
        return self._printer_statuses.get(name, ("상태 조회 필요", "gray"))

    def _update_status_label(self):
        """선택된 프린터의 상태를 라벨에 반영"""
        name = self.selected_printer.get()
        if not name:
            self.printer_status_label.configure(text="", text_color="gray")
            return
        label, color = self._printer_status_for(name)
        self.printer_status_label.configure(
            text=f"● {label}",
            text_color=STATUS_COLORS.get(color, "gray")
        )

    def refresh_printers(self):
        """프린터 목록 새로고침"""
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

        # 하단 정보
        bottom_frame = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom_frame.pack(fill='x', padx=10, pady=5)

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

        # 프린터 선택 프레임
        printer_frame = create_labeled_frame(parent, "프린터 설정")
        printer_frame.pack(fill='x', padx=10, pady=5)

        printer_select_frame = ctk.CTkFrame(printer_frame, fg_color="transparent")
        printer_select_frame.pack(fill='x', padx=10, pady=8)

        ctk.CTkLabel(printer_select_frame, text="선택된 프린터:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=5)

        # variable= 바인딩하지 않음 — 콤보는 "이름 · 상태" 표시용,
        # self.selected_printer는 raw 이름 유지 (_on_printer_changed에서 동기화)
        self.printer_combo = ctk.CTkComboBox(
            printer_select_frame,
            state='readonly',
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=280,
            command=self._on_printer_changed
        )
        self.printer_combo.pack(side='left', padx=5)

        ctk.CTkButton(
            printer_select_frame,
            text="새로고침",
            command=self.refresh_printers,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="#FFC107",
            text_color="black",
            hover_color="#FFD54F",
            width=80,
            corner_radius=6
        ).pack(side='left', padx=5)

        # 선택된 프린터 상태 라벨 ("● 준비됨" 등)
        self.printer_status_label = ctk.CTkLabel(
            printer_frame,
            text="",
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            text_color="gray",
            anchor='w'
        )
        self.printer_status_label.pack(fill='x', padx=16, pady=(0, 2))

        ctk.CTkLabel(
            printer_frame,
            text="※ API 요청 시 프린터를 지정하지 않으면 위에서 선택된 프린터가 기본값으로 사용됩니다. 상태는 '새로고침'으로 갱신됩니다.",
            font=ctk.CTkFont(family="맑은 고딕", size=11),
            text_color="gray",
            wraplength=620,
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

    def _build_kiosk_tab(self, parent):
        # 키오스크 설정 프레임
        kiosk_frame = create_labeled_frame(parent, "키오스크 설정")
        kiosk_frame.pack(fill='x', padx=10, pady=5)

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

        kiosk_option_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        kiosk_option_frame.pack(fill='x', padx=10, pady=(0, 4))

        ctk.CTkCheckBox(
            kiosk_option_frame,
            text="서버 시작 시 크롬 자동 열기 (풀스크린)",
            variable=self.kiosk_auto_open_var,
            command=self._on_kiosk_auto_open_changed,
            font=ctk.CTkFont(family="맑은 고딕", size=12)
        ).pack(side='left')

        kiosk_zoom_frame = ctk.CTkFrame(kiosk_frame, fg_color="transparent")
        kiosk_zoom_frame.pack(fill='x', padx=10, pady=(0, 8))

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
            f"포트를 변경한 후 다시 시도해주세요."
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
        """큐에서 로그를 가져와 UI 업데이트"""
        try:
            while True:
                self._append_log(self.log_queue.get_nowait())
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

        # 키오스크 설정 로드
        self._saved_urls = self.config.get("saved_urls", [])
        self._update_kiosk_url_menu()
        kiosk_url = self.config.get("kiosk_url", "")
        if kiosk_url:
            self.kiosk_url_var.set(kiosk_url)
        self.kiosk_auto_open_var.set(self.config.get("kiosk_auto_open", False))
        self.kiosk_zoom_var.set(str(self.config.get("kiosk_zoom", 100)))

    def _apply_saved_printer(self):
        """프린터 관련 저장 설정을 적용 (프린터 목록 로드 완료 후 호출)."""
        saved_printer = self.config.get("printer", "")
        auto_start = self.config.get("auto_start", False)

        # 저장된 프린터를 선택 — 지금 목록에 없어도(미연결) 선택을 유지해 재연결 시 그대로 사용
        if saved_printer:
            self.selected_printer.set(saved_printer)
            self._set_combo_display(saved_printer)
            if saved_printer in self.available_printers:
                self._append_log(f"저장된 프린터 선택: {saved_printer}\n")
            else:
                self._append_log(f"저장된 프린터 '{saved_printer}'가 현재 연결되어 있지 않습니다 (미연결). "
                                 f"연결되면 자동으로 사용됩니다.\n")

        # 현재 선택을 모듈 상태 + 상태 라벨에 반영
        set_selected_printer(self.selected_printer.get())
        self._update_status_label()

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

    def _on_printer_changed(self, display_value=None):
        """프린터 선택이 변경될 때 호출. 콤보는 '이름 · 상태' display를 전달"""
        if display_value and STATUS_SEP in display_value:
            printer = display_value.split(STATUS_SEP)[0]
        else:
            printer = display_value or ""

        if not printer or printer not in self.available_printers:
            return

        self.selected_printer.set(printer)
        set_selected_printer(printer)
        self._update_status_label()
        self.config.set("printer", printer)

        if self.auto_start_var.get():
            autostart.set_auto_start(True)
            self._update_auto_start_info()
            self._append_log(f"자동 실행 프린터 변경: {printer}\n")
        else:
            self._append_log(f"프린터 선택: {printer}\n")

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
        success, error = kiosk.open_kiosk(url, zoom=self.config.get("kiosk_zoom", 100))
        if success:
            self._append_log(f"크롬 키오스크 모드 열기: {url}\n")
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
                job_id = jobs.submit(path, printer, filename=f"{template['name']}.png")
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

    def on_closing(self):
        """프로그램 종료 시 처리"""
        if self.is_running:
            if not messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?"):
                return
            self.stop_server()
        cancelled = jobs.drain()   # 아직 시작 안 한 인쇄의 임시 파일 정리 (워커는 데몬이라 그냥 죽음)
        if cancelled:
            logger.warning("종료로 취소된 대기 인쇄 작업: %d건", cancelled)
        self.root.destroy()

    def run(self):
        diag.mark("mainloop")
        self.root.mainloop()
