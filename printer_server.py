# -*- coding: utf-8 -*-
"""
프린터 API 서버 - 단일 실행 파일 버전
GUI 런처와 FastAPI 서버가 통합된 버전
Python 설치 없이 단독 실행 가능
"""
import os
import sys
import traceback

def _get_error_log_path():
    """error.log 경로 반환"""
    return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "error.log")

def show_startup_error(title, message):
    """시작 시 에러를 사용자에게 보여주는 함수 (GUI 초기화 전에도 동작)"""
    # 항상 파일에 기록
    try:
        with open(_get_error_log_path(), "w", encoding="utf-8") as f:
            f.write(f"{title}\n{message}\n")
    except Exception:
        pass
    # 팝업 시도
    try:
        import tkinter as tk
        from tkinter import messagebox as mb
        root = tk.Tk()
        root.withdraw()
        mb.showerror(title, message)
        root.destroy()
    except Exception:
        pass

try:
    import tkinter as tk
    from tkinter import messagebox
    import customtkinter as ctk
    import logging
    import threading
    import queue
    import time
    import tempfile
    import shutil
    import webbrowser
    from typing import Optional
    import json
    import winreg
    import subprocess

    # 버전 정보
    VERSION = "2.3.0"
    APP_NAME = "코어닷투데이 프린터 API 서버"
    APP_COPYRIGHT = "© 2026 CoreDot Today"
    HELP_URL = "https://github.com/CoreDotToday/coredot-printer/blob/main/help.md"
    REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    REGISTRY_VALUE_NAME = "코어닷투데이 프린터서버"

    # 서버 기본 포트
    DEFAULT_PORT = 8000
    PORT_MIN = 1024
    PORT_MAX = 65535

    # 콤보박스 표시용: "프린터이름  ·  상태" 구분자
    STATUS_SEP = "  ·  "
    # 상태 색상 키 → CTk 색상
    STATUS_COLORS = {
        "green": "#4CAF50",
        "orange": "#FFC107",
        "red": "#f44336",
        "gray": "gray",
    }

    CHANGELOG = [
        ("2.3.0", "2026-04-25", [
            "[수정] /print-image API 요청 시 선택된 프린터가 아닌 Windows 기본 프린터로 인쇄되던 문제",
            "[개선] 프린터 선택이 자동 실행 설정과 무관하게 config에 저장되도록 변경",
            "[추가] 프린터 상태 표시 (준비됨/오프라인/용지 걸림 등, 색상 라벨)",
            "[추가] 서버 포트 설정 기능 (기본 8000, 1024~65535)",
            "[수정] 포트가 사용 중일 때 GUI가 뜨지 않던 문제 — /health 기반 중복 감지로 변경",
            "[수정] 서버 시작 실패 시 UI가 '실행 중' 상태로 고착되던 문제",
            "[개선] 릴리스 노트 창 리디자인 (태그·색상 구분)",
        ]),
        ("2.2.0", "2026-03-05", [
            "[추가] Windows 시스템 종료 API (POST /shutdown)",
            "[개선] 자동 실행 레지스트리 등록 실패 시 오류 알림",
            "[수정] 소스(.py) 실행 시 자동 시작 경로 등록 오류",
        ]),
        ("2.1.0", "2026-03-05", [
            "[추가] 키오스크 Chrome 종료 API (POST /close-kiosk)",
        ]),
        ("2.0.0", "2026-03-04", [
            "[추가] 서버 시작 시 크롬 키오스크(풀스크린) 모드 자동 열기",
            "[추가] 키오스크 URL 저장/삭제 관리",
            "[추가] Windows 시작 시 자동 실행 (토글 가능)",
            "[추가] 선택한 프린터 설정 저장/복원",
            "[변경] 빌드 시스템 Nuitka로 전환 (백신 차단 문제 해결)",
            "[개선] 시작 시 에러 메시지 팝업 표시",
        ]),
        ("1.0.0", "2025-12-03", [
            "[신규] 최초 릴리스",
            "[추가] FastAPI 기반 프린터 API 서버",
            "[추가] 여백 없는 이미지 인쇄",
            "[추가] Tkinter GUI 런처",
        ]),
    ]

    # Windows 전용 모듈
    import win32print
    import win32ui
    from PIL import Image, ImageWin

    # FastAPI / uvicorn
    from fastapi import FastAPI, File, UploadFile, BackgroundTasks, Form
    from fastapi.middleware.cors import CORSMiddleware
    import uvicorn
except Exception as e:
    show_startup_error(
        "프린터 서버 시작 실패",
        f"필수 모듈을 로드할 수 없습니다.\n\n"
        f"오류: {type(e).__name__}: {e}\n\n"
        f"상세:\n{traceback.format_exc()}\n\n"
        f"이 오류가 계속되면 고객지원에 문의해주세요."
    )
    sys.exit(1)

# ============================================================
# 설정 파일 관리
# ============================================================

def get_config_path():
    """config.json 경로 반환 (exe 또는 스크립트와 같은 디렉토리)"""
    return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "config.json")

def load_config():
    """설정 파일 로드"""
    try:
        with open(get_config_path(), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}

def save_config(config):
    """설정 파일 저장"""
    try:
        with open(get_config_path(), "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def get_configured_port():
    """config.json의 port 값을 읽어 검증 후 반환. 잘못된 값이면 DEFAULT_PORT"""
    try:
        value = int(load_config().get("port", DEFAULT_PORT))
        if PORT_MIN <= value <= PORT_MAX:
            return value
    except (TypeError, ValueError):
        pass
    return DEFAULT_PORT

def get_exe_path():
    """실행 파일 경로 반환"""
    exe = os.path.abspath(sys.argv[0])
    # .py로 실행 중이면 pythonw.exe 경로와 함께 반환
    if exe.lower().endswith('.py'):
        python = sys.executable
        # pythonw.exe 사용 (콘솔 창 숨김)
        pythonw = python.replace('python.exe', 'pythonw.exe')
        if os.path.exists(pythonw):
            return f'{pythonw}" "{exe}'
        return f'{python}" "{exe}'
    return exe

def set_auto_start(enabled):
    """Windows 시작 시 자동 실행 등록/해제"""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_SET_VALUE)
        if enabled:
            exe_path = get_exe_path()
            winreg.SetValueEx(key, REGISTRY_VALUE_NAME, 0, winreg.REG_SZ, f'"{exe_path}"')
        else:
            try:
                winreg.DeleteValue(key, REGISTRY_VALUE_NAME)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True, None
    except Exception as e:
        return False, str(e)

def is_auto_start_enabled():
    """레지스트리에 자동 실행이 등록되어 있는지 확인"""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0, winreg.KEY_READ)
        winreg.QueryValueEx(key, REGISTRY_VALUE_NAME)
        winreg.CloseKey(key)
        return True
    except Exception:
        return False

# ============================================================
# 크롬 키오스크 모드
# ============================================================

def find_chrome():
    """Windows에서 Chrome 실행 파일 경로를 탐색"""
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None

def open_chrome_kiosk(url, zoom=100):
    """Chrome을 키오스크(풀스크린) 모드로 실행"""
    global _kiosk_process
    chrome = find_chrome()
    if not chrome:
        return False, "Chrome을 찾을 수 없습니다. Chrome이 설치되어 있는지 확인해주세요."
    try:
        # 별도 사용자 데이터 디렉토리로 독립 인스턴스 실행 (기존 크롬과 충돌 방지)
        kiosk_data_dir = os.path.join(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()), "CoreDotKiosk", "ChromeData")
        scale_factor = zoom / 100.0
        proc = subprocess.Popen([
            chrome,
            "--kiosk",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={kiosk_data_dir}",
            f"--force-device-scale-factor={scale_factor}",
            url,
        ])
        _kiosk_process = proc
        return True, None
    except Exception as e:
        return False, str(e)

# ============================================================
# FastAPI 서버 설정
# ============================================================

_kiosk_process = None   # 키오스크 Chrome 프로세스 참조
_selected_printer: Optional[str] = None   # GUI에서 선택된 프린터 (API 엔드포인트가 참조)

api = FastAPI(title="프린터 API 서버")

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

def get_default_printer():
    """Windows 시스템 기본 프린터 이름 반환"""
    try:
        return win32print.GetDefaultPrinter()
    except:
        return None

def get_selected_printer():
    """GUI에서 선택된 프린터 이름 반환 (없으면 None)"""
    return _selected_printer

def set_selected_printer(name):
    """GUI의 프린터 선택을 모듈 상태에 반영"""
    global _selected_printer
    _selected_printer = name or None

def get_available_printers():
    """설치된 모든 프린터 목록을 반환"""
    printers = []
    try:
        printer_enum = win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        )
        default_printer = get_default_printer()
        for printer in printer_enum:
            printers.append({
                "name": printer[2],
                "is_default": printer[2] == default_printer
            })
    except:
        pass
    return printers

# 프린터 상태 비트 → (한글 라벨, 색상 키). winspool.h PRINTER_STATUS_* 값
_PRINTER_STATUS_FLAGS = [
    (0x00000008, "용지 걸림", "red"),
    (0x00400000, "덮개 열림", "red"),
    (0x00000002, "오류", "red"),
    (0x00000080, "오프라인", "red"),
    (0x00001000, "사용 불가", "red"),
    (0x00200000, "메모리 부족", "red"),
    (0x00100000, "사용자 조치 필요", "red"),
    (0x00000040, "용지 문제", "orange"),
    (0x00000010, "용지 없음", "orange"),
    (0x00040000, "토너 없음", "orange"),
    (0x00000001, "일시중지", "orange"),
    (0x00020000, "토너 부족", "orange"),
    (0x00000800, "출력함 가득 참", "orange"),
    (0x00000400, "인쇄 중", "green"),
    (0x00004000, "처리 중", "green"),
    (0x00002000, "대기 중", "green"),
    (0x00000200, "사용 중", "green"),
    (0x00010000, "예열 중", "green"),
    (0x00008000, "초기화 중", "green"),
    (0x01000000, "절전 중", "green"),
    (0x00000100, "통신 중", "green"),
    (0x00000020, "수동 급지", "green"),
]
# "오프라인으로 사용" — 사용자가 명시적으로 끈 경우 (PRINTER_ATTRIBUTE_WORK_OFFLINE)
_PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x00000400

def get_printer_status(name):
    """프린터 상태를 (라벨, 색상) 튜플로 반환. 색상 키: green/orange/red/gray"""
    try:
        h = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(h, 2)
        finally:
            win32print.ClosePrinter(h)
    except Exception:
        return ("조회 실패", "gray")

    if info.get('Attributes', 0) & _PRINTER_ATTRIBUTE_WORK_OFFLINE:
        return ("오프라인으로 사용", "red")

    status = info.get('Status', 0)
    if status == 0:
        return ("준비됨", "green")

    for bit, label, color in _PRINTER_STATUS_FLAGS:
        if status & bit:
            return (label, color)

    return ("알 수 없음", "gray")

def print_without_margins(path: str, printer: str):
    """여백 없이 이미지 인쇄"""
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    image = Image.open(path)

    hdc = win32ui.CreateDC()
    hdc.CreatePrinterDC(printer)

    printable_area = hdc.GetDeviceCaps(110), hdc.GetDeviceCaps(111)
    printer_margins = (
        hdc.GetDeviceCaps(112),
        hdc.GetDeviceCaps(113)
    )

    hdc.StartDoc(path)
    hdc.StartPage()

    dib = ImageWin.Dib(image)
    dib.draw(hdc.GetHandleOutput(), (
        -printer_margins[0],
        -printer_margins[1],
        printable_area[0] - printer_margins[0],
        printable_area[1] - printer_margins[1]
    ))

    hdc.EndPage()
    hdc.EndDoc()
    hdc.DeleteDC()

@api.get("/printers")
async def list_printers():
    """설치된 프린터 목록 조회"""
    try:
        printers = get_available_printers()
        default_printer = get_default_printer()
        return {
            "printers": printers,
            "default": default_printer,
            "count": len(printers)
        }
    except Exception as e:
        return {"error": str(e), "printers": [], "default": None}

@api.post("/print-image")
async def print_image(
    file: UploadFile = File(...),
    printer: Optional[str] = Form(None),
    tasks: BackgroundTasks = BackgroundTasks(),
):
    """이미지를 지정된 프린터로 인쇄 (여백 없이)"""
    suffix = os.path.splitext(file.filename)[1] or ".png"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    # 우선순위: 요청 파라미터 > GUI 선택 > Windows 시스템 기본
    target_printer = printer or get_selected_printer() or get_default_printer()

    tasks.add_task(print_without_margins, tmp_path, target_printer)
    tasks.add_task(lambda p=tmp_path: os.remove(p))

    return {
        "status": "queued",
        "file": file.filename,
        "printer": target_printer
    }

@api.get("/health")
async def health_check():
    """서버 상태 확인"""
    return {"status": "ok"}

@api.post("/close-kiosk")
async def close_kiosk():
    """키오스크 Chrome 프로세스 종료"""
    global _kiosk_process
    if _kiosk_process is None:
        return {"status": "no_process"}
    try:
        _kiosk_process.terminate()
        _kiosk_process = None
        return {"status": "closed"}
    except Exception as e:
        _kiosk_process = None
        return {"status": "error", "message": str(e)}

@api.post("/shutdown")
async def shutdown_windows():
    """Windows 시스템 종료"""
    try:
        subprocess.Popen(["shutdown", "/s", "/t", "5"], creationflags=subprocess.CREATE_NO_WINDOW)
        return {"status": "ok", "message": "5초 후 시스템이 종료됩니다."}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# ============================================================
# GUI 런처
# ============================================================

class QueueLogHandler(logging.Handler):
    """logging 핸들러 — 로그를 큐 콜백으로 전달"""
    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def emit(self, record):
        try:
            msg = self.format(record)
            self.callback(msg + "\n")
        except Exception:
            pass


class UvicornServer:
    """백그라운드에서 실행되는 uvicorn 서버"""
    def __init__(self, host="0.0.0.0", port=8000, log_callback=None):
        self.host = host
        self.port = port
        self.log_callback = log_callback
        self.server = None
        self.thread = None
        self.is_running = False

    def start(self):
        if self.is_running:
            return

        self.is_running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _setup_log_redirect(self):
        """uvicorn 로그를 GUI 콜백으로 리다이렉트"""
        if not self.log_callback:
            return
        handler = QueueLogHandler(self.log_callback)
        handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))
        for name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
            logger = logging.getLogger(name)
            logger.handlers = [handler]
            logger.propagate = False

    def _run(self):
        config = uvicorn.Config(
            api,
            host=self.host,
            port=self.port,
            log_level="info",
            access_log=True
        )
        self.server = uvicorn.Server(config)

        # 로그 출력 리다이렉트
        self._setup_log_redirect()
        if self.log_callback:
            self.log_callback(f"Uvicorn running on http://{self.host}:{self.port}\n")

        try:
            self.server.run()
        except Exception as e:
            if self.log_callback:
                self.log_callback(f"서버 오류: {e}\n")
        finally:
            self.is_running = False

    def stop(self):
        if self.server and self.is_running:
            self.server.should_exit = True
            self.is_running = False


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

        self.root = ctk.CTk()
        self.root.title(f"{APP_NAME}  v{VERSION}")
        self.root.geometry("680x800")
        self.root.resizable(False, False)

        # 아이콘 설정
        try:
            base_path = os.path.dirname(os.path.abspath(__file__))
            icon_path = os.path.join(base_path, 'printer.ico')
            if not os.path.exists(icon_path):
                icon_path = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), 'printer.ico')
            if os.path.exists(icon_path):
                self.root.iconbitmap(icon_path)
        except:
            pass

        # 서버 관련 변수
        self.server = None
        self.is_running = False
        self.log_queue = queue.Queue()
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()   # raw 이름만 저장 (콤보 표시값 아님)
        self._printer_statuses = {}              # name → (라벨, 색상키)
        self.auto_start_var = tk.BooleanVar(value=False)

        # 키오스크 관련 변수
        self.kiosk_url_var = tk.StringVar()
        self.kiosk_auto_open_var = tk.BooleanVar(value=False)
        self.kiosk_zoom_var = tk.StringVar(value="100")

        # 저장된 URL 목록 (CTkOptionMenu용)
        self._saved_urls = []

        # UI 초기화
        self.setup_ui()

        # 프린터 목록 로드
        self.load_printers()

        # 저장된 설정 적용
        self._apply_saved_config()

        # 종료 시 정리
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def log(self, message):
        """로그 메시지를 큐에 추가"""
        self.log_queue.put(message)

    def load_printers(self):
        """설치된 프린터 목록 + 상태 로드"""
        try:
            self.available_printers = []
            self._printer_statuses = {}
            printers = get_available_printers()
            default_printer = get_default_printer()

            display_values = []
            for printer in printers:
                name = printer["name"]
                self.available_printers.append(name)
                label, color = get_printer_status(name)
                self._printer_statuses[name] = (label, color)
                display_values.append(f"{name}{STATUS_SEP}{label}")

            # 현재 선택 보존: 목록에서 사라졌으면 기본 프린터로 대체
            current = self.selected_printer.get()
            if current not in self.available_printers:
                current = default_printer if default_printer in self.available_printers else ""
                self.selected_printer.set(current)

            # 모듈 상태 반영 (API 엔드포인트가 참조)
            set_selected_printer(current)

            if hasattr(self, 'printer_combo'):
                self.printer_combo.configure(values=display_values or [""])
                self._set_combo_display(current)
                self._update_status_label()

            if not self.available_printers:
                self.log_text.insert(tk.END, "경고: 설치된 프린터가 없습니다.\n")
            else:
                count = len(self.available_printers)
                self.log_text.insert(tk.END, f"프린터 {count}개 감지: {', '.join(self.available_printers)}\n")
            self.log_text.see(tk.END)

        except Exception as e:
            self.log_text.insert(tk.END, f"프린터 목록 로드 실패: {str(e)}\n")
            self.log_text.see(tk.END)

    def _set_combo_display(self, name):
        """콤보박스의 표시값을 '이름 · 상태'로 설정"""
        if not name:
            self.printer_combo.set("")
            return
        label = self._printer_statuses.get(name, ("", ""))[0]
        self.printer_combo.set(f"{name}{STATUS_SEP}{label}" if label else name)

    def _update_status_label(self):
        """선택된 프린터의 상태를 라벨에 반영"""
        name = self.selected_printer.get()
        if not name:
            self.printer_status_label.configure(text="", text_color="gray")
            return
        label, color = self._printer_statuses.get(name, ("상태 조회 필요", "gray"))
        self.printer_status_label.configure(
            text=f"● {label}",
            text_color=STATUS_COLORS.get(color, "gray")
        )

    def refresh_printers(self):
        """프린터 목록 새로고침"""
        self.log_text.insert(tk.END, "\n프린터 목록을 새로고침합니다...\n")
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

        # 포트 설정
        ctk.CTkLabel(info_frame, text="   포트:", font=ctk.CTkFont(family="맑은 고딕", size=12)).pack(side='left', padx=(10, 2))
        self.port_entry = ctk.CTkEntry(
            info_frame,
            textvariable=self.port_var,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            width=70
        )
        self.port_entry.pack(side='left', padx=2)
        ctk.CTkButton(
            info_frame,
            text="저장",
            command=self._save_port,
            font=ctk.CTkFont(family="맑은 고딕", size=12),
            fg_color="#4CAF50",
            hover_color="#66BB6A",
            width=60,
            corner_radius=6
        ).pack(side='left', padx=2)

        # 프린터 선택 프레임
        printer_frame = create_labeled_frame(self.root, "프린터 설정")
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

        # 키오스크 설정 프레임
        kiosk_frame = create_labeled_frame(self.root, "키오스크 설정")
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

    def start_server(self):
        if self.is_running:
            return

        self.log_text.insert(tk.END, f"\n{'='*50}\n")
        self.log_text.insert(tk.END, "서버를 시작합니다...\n")
        self.log_text.see(tk.END)

        try:
            port = get_configured_port()
            self.url_label.configure(text=f"http://localhost:{port}")
            self.server = UvicornServer(
                host="0.0.0.0",
                port=port,
                log_callback=self.log
            )
            self.server.start()
            self.is_running = True

            # 서버 시작 대기 후 상태 확인
            self.root.after(1000, self._check_server_started)

            self.update_ui_state(running=True)

        except Exception as e:
            self.log_text.insert(tk.END, f"오류: {str(e)}\n")
            self.log_text.see(tk.END)

    def _check_server_started(self):
        """서버가 정상적으로 시작되었는지 확인"""
        if self.is_running and self.server and self.server.is_running:
            self.log_text.insert(tk.END, "\n✓ 서버가 성공적으로 시작되었습니다!\n")
            self.log_text.see(tk.END)

            # 키오스크 자동 열기
            if self.kiosk_auto_open_var.get() and self.kiosk_url_var.get().strip():
                self.root.after(500, self._open_kiosk_chrome)
        elif self.is_running:
            # 서버 시작 실패 — 포트 바인드 실패 등. UI 상태 되돌리고 사용자에게 알림
            port = get_configured_port()
            self.log_text.insert(tk.END, f"\n✗ 서버 시작 실패 (포트 {port})\n")
            self.log_text.see(tk.END)
            self.is_running = False
            self.server = None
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

        self.log_text.insert(tk.END, "\n서버를 중지합니다...\n")
        self.log_text.see(tk.END)

        try:
            if self.server:
                self.server.stop()
        except:
            pass

        self.server = None
        self.is_running = False

        self.log_text.insert(tk.END, "서버가 중지되었습니다.\n")
        self.log_text.insert(tk.END, f"{'='*50}\n")
        self.log_text.see(tk.END)

        self.update_ui_state(running=False)

    def restart_server(self):
        self.log_text.insert(tk.END, "\n서버를 재시작합니다...\n")
        self.stop_server()
        self.root.after(1000, self.start_server)

    def update_log(self):
        """큐에서 로그를 가져와 UI 업데이트"""
        try:
            while True:
                line = self.log_queue.get_nowait()
                self.log_text.insert(tk.END, line)
                self.log_text.see(tk.END)
        except queue.Empty:
            pass

        self.root.after(100, self.update_log)

    def update_ui_state(self, running):
        """UI 상태 업데이트"""
        port = get_configured_port()
        if running:
            self.status_indicator.configure(text_color="lime")
            self.status_label.configure(text="서버 실행 중")
            self.start_button.configure(state='disabled')
            self.stop_button.configure(state='normal')
            self.restart_button.configure(state='normal')
            self.info_label.configure(text=f"서버가 실행 중입니다 - http://localhost:{port}")
        else:
            self.status_indicator.configure(text_color="red")
            self.status_label.configure(text="서버 중지됨")
            self.start_button.configure(state='normal')
            self.stop_button.configure(state='disabled')
            self.restart_button.configure(state='disabled')
            self.info_label.configure(text="준비됨")

    def _apply_saved_config(self):
        """저장된 설정을 로드하여 적용"""
        config = load_config()
        saved_printer = config.get("printer", "")
        auto_start = config.get("auto_start", False)

        # 저장된 포트 복원 + URL 라벨 갱신
        port = get_configured_port()
        self.port_var.set(str(port))
        self.url_label.configure(text=f"http://localhost:{port}")

        # 저장된 프린터가 현재 설치된 목록에 있으면 선택
        if saved_printer and saved_printer in self.available_printers:
            self.selected_printer.set(saved_printer)
            self._set_combo_display(saved_printer)
            self.log_text.insert(tk.END, f"저장된 프린터 선택: {saved_printer}\n")
            self.log_text.see(tk.END)

        # 현재 선택을 모듈 상태 + 상태 라벨에 반영
        set_selected_printer(self.selected_printer.get())
        self._update_status_label()

        # 자동 실행 상태 반영
        self.auto_start_var.set(auto_start and is_auto_start_enabled())
        self._update_auto_start_info()

        # 키오스크 설정 로드
        saved_urls = config.get("saved_urls", [])
        self._saved_urls = saved_urls
        self._update_kiosk_url_menu()
        kiosk_url = config.get("kiosk_url", "")
        if kiosk_url:
            self.kiosk_url_var.set(kiosk_url)
        self.kiosk_auto_open_var.set(config.get("kiosk_auto_open", False))
        self.kiosk_zoom_var.set(str(config.get("kiosk_zoom", 100)))

        # 자동 실행이면 서버 자동 시작
        if self.auto_start_var.get():
            self.log_text.insert(tk.END, "자동 실행 모드: 서버를 시작합니다...\n")
            self.log_text.see(tk.END)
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

        # 레지스트리 등록/해제
        success, error = set_auto_start(enabled)
        if not success:
            messagebox.showerror("자동 실행 오류", f"레지스트리 등록에 실패했습니다.\n\n{error}")
            self.auto_start_var.set(False)
            return

        # 설정 파일 저장
        config = load_config()
        config["auto_start"] = enabled
        if enabled:
            config["printer"] = printer
        save_config(config)

        self._update_auto_start_info()

        if enabled:
            self.log_text.insert(tk.END, f"자동 실행 설정됨 (프린터: {printer})\n")
        else:
            self.log_text.insert(tk.END, "자동 실행 해제됨\n")
        self.log_text.see(tk.END)

    def _update_auto_start_info(self):
        """자동 실행 상태 라벨 업데이트"""
        if self.auto_start_var.get():
            config = load_config()
            printer = config.get("printer", "")
            self.auto_start_info.configure(text=f"(프린터: {printer})")
        else:
            self.auto_start_info.configure(text="")

    def _on_printer_changed(self, display_value=None):
        """프린터 선택이 변경될 때 호출. 콤보는 '이름 · 상태' display를 전달"""
        # display에서 raw 이름 추출
        if display_value and STATUS_SEP in display_value:
            printer = display_value.split(STATUS_SEP)[0]
        else:
            printer = display_value or ""

        if not printer or printer not in self.available_printers:
            return

        self.selected_printer.set(printer)

        # 모듈 상태 갱신 — API 엔드포인트가 참조
        set_selected_printer(printer)

        # 상태 라벨 갱신
        self._update_status_label()

        # 선택 저장 (재시작 시 복원 + auto_start 레지스트리 경로)
        config = load_config()
        config["printer"] = printer
        save_config(config)

        if self.auto_start_var.get():
            set_auto_start(True)
            self._update_auto_start_info()
            self.log_text.insert(tk.END, f"자동 실행 프린터 변경: {printer}\n")
        else:
            self.log_text.insert(tk.END, f"프린터 선택: {printer}\n")
        self.log_text.see(tk.END)

    def _save_kiosk_url(self):
        """현재 입력된 URL을 저장 목록에 추가"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            messagebox.showwarning("경고", "URL을 입력해주세요.")
            return

        config = load_config()
        saved_urls = config.get("saved_urls", [])
        if url not in saved_urls:
            saved_urls.append(url)
            config["saved_urls"] = saved_urls
        config["kiosk_url"] = url
        save_config(config)

        self._saved_urls = saved_urls
        self._update_kiosk_url_menu()
        self.log_text.insert(tk.END, f"키오스크 URL 저장됨: {url}\n")
        self.log_text.see(tk.END)

    def _delete_kiosk_url(self):
        """현재 선택된 URL을 저장 목록에서 삭제"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            return

        config = load_config()
        saved_urls = config.get("saved_urls", [])
        if url in saved_urls:
            saved_urls.remove(url)
            config["saved_urls"] = saved_urls
            if config.get("kiosk_url") == url:
                config["kiosk_url"] = saved_urls[0] if saved_urls else ""
            save_config(config)

            self._saved_urls = saved_urls
            self._update_kiosk_url_menu()
            self.kiosk_url_var.set(config.get("kiosk_url", ""))
            self.log_text.insert(tk.END, f"키오스크 URL 삭제됨: {url}\n")
            self.log_text.see(tk.END)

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

        config = load_config()
        config["kiosk_zoom"] = zoom_val
        save_config(config)
        self.log_text.insert(tk.END, f"키오스크 확대율 저장됨: {zoom_val}%\n")
        self.log_text.see(tk.END)

    def _save_port(self):
        """서버 포트 저장 — 다음 서버 시작 시 적용"""
        raw = self.port_var.get().strip()
        try:
            port_val = int(raw)
        except ValueError:
            messagebox.showwarning("경고", "숫자를 입력해주세요.")
            self.port_var.set(str(get_configured_port()))
            return

        if port_val < PORT_MIN or port_val > PORT_MAX:
            messagebox.showwarning("경고", f"포트는 {PORT_MIN}~{PORT_MAX} 사이로 입력해주세요.")
            self.port_var.set(str(get_configured_port()))
            return

        config = load_config()
        config["port"] = port_val
        save_config(config)

        self.url_label.configure(text=f"http://localhost:{port_val}")

        if self.is_running:
            self.log_text.insert(tk.END, f"포트 저장됨: {port_val} (재시작 후 적용)\n")
            messagebox.showinfo("알림", f"포트가 {port_val}로 저장되었습니다.\n서버 재시작 후 적용됩니다.")
        else:
            self.log_text.insert(tk.END, f"포트 저장됨: {port_val}\n")
        self.log_text.see(tk.END)

    def _on_kiosk_auto_open_changed(self):
        """키오스크 자동 열기 체크박스 변경 시 호출"""
        config = load_config()
        config["kiosk_auto_open"] = self.kiosk_auto_open_var.get()
        save_config(config)

    def _open_kiosk_chrome(self):
        """키오스크 모드로 크롬 열기"""
        url = self.kiosk_url_var.get().strip()
        if not url:
            return
        config = load_config()
        zoom = config.get("kiosk_zoom", 100)
        success, error = open_chrome_kiosk(url, zoom=zoom)
        if success:
            self.log_text.insert(tk.END, f"크롬 키오스크 모드 열기: {url}\n")
        else:
            self.log_text.insert(tk.END, f"크롬 열기 실패: {error}\n")
        self.log_text.see(tk.END)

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
                # "[태그] 내용" 파싱
                if change.startswith("[") and "]" in change:
                    close = change.index("]")
                    tag = change[1:close]
                    body = change[close+1:].lstrip()
                    if tag in self._CHANGELOG_TAG_COLORS:
                        text.insert(tk.END, "  ")
                        text.insert(tk.END, f"[{tag}]", f"t_{tag}")
                        text.insert(tk.END, f"  {body}\n")
                        continue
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
            result = messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?")
            if result:
                self.stop_server()
                time.sleep(0.5)
                self.root.destroy()
        else:
            self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    # 작업 디렉토리를 exe가 있는 디렉토리로 변경 (레지스트리 자동 실행 시 CWD가 System32일 수 있음)
    os.chdir(os.path.dirname(os.path.abspath(sys.argv[0])))

    # 콘솔 창 숨기기 + 작업표시줄 제거 (Nuitka onefile 호환)
    try:
        import ctypes
        _hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if _hwnd:
            GWL_EXSTYLE = -20
            WS_EX_APPWINDOW = 0x00040000
            WS_EX_TOOLWINDOW = 0x00000080
            style = ctypes.windll.user32.GetWindowLongW(_hwnd, GWL_EXSTYLE)
            style = (style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW
            ctypes.windll.user32.SetWindowLongW(_hwnd, GWL_EXSTYLE, style)
            ctypes.windll.user32.ShowWindow(_hwnd, 0)
    except Exception:
        pass

    # stderr를 로그 파일로 리다이렉트 (에러 진단용)
    _error_log_path = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "error.log")
    try:
        sys.stdout = open(os.devnull, 'w')
        sys.stderr = open(_error_log_path, 'w', encoding='utf-8')
    except:
        pass

    try:
        # 중복 실행 방지 — /health 응답으로 '우리 서버'인지 식별.
        # 포트를 쓰는 게 남의 프로세스면 GUI는 띄워서 사용자가 포트를 바꿀 수 있게 한다.
        _configured_port = get_configured_port()
        import urllib.request
        try:
            with urllib.request.urlopen(
                f"http://localhost:{_configured_port}/health", timeout=1
            ) as _resp:
                _body = _resp.read().decode("utf-8", errors="replace")
            if '"status"' in _body and '"ok"' in _body:
                messagebox.showwarning(
                    "경고",
                    f"프린터 API 서버가 이미 실행 중입니다.\n(포트 {_configured_port})"
                )
                sys.exit(0)
        except Exception:
            # 포트가 비어있거나 다른 서비스가 점유 중 — GUI는 계속 띄움
            pass

        app = PrinterAPILauncher()
        app.run()
    except Exception as e:
        show_startup_error(
            "프린터 서버 실행 오류",
            f"오류: {type(e).__name__}: {e}\n\n"
            f"상세:\n{traceback.format_exc()}\n\n"
            f"이 오류가 계속되면 고객지원에 문의해주세요."
        )
