import tkinter as tk
from tkinter import scrolledtext, ttk, messagebox
import subprocess
import threading
import os
import sys
import signal
import queue
import time
import shutil
import win32print

class PrinterAPILauncher:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("프린터 API 서버")
        self.root.geometry("650x550")
        self.root.resizable(False, False)

        # 아이콘 설정 (옵션)
        try:
            self.root.iconbitmap('printer.ico')
        except:
            pass

        # 프로세스 관련 변수
        self.process = None
        self.is_running = False
        self.output_queue = queue.Queue()

        # 프린터 관련 변수
        self.available_printers = []
        self.selected_printer = tk.StringVar()

        # UI 초기화
        self.setup_ui()

        # 프린터 목록 로드
        self.load_printers()

        # 종료 시 프로세스 정리
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def load_printers(self):
        """설치된 프린터 목록 로드"""
        try:
            self.available_printers = []
            printer_enum = win32print.EnumPrinters(
                win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
            )
            default_printer = win32print.GetDefaultPrinter()

            for printer in printer_enum:
                printer_name = printer[2]
                self.available_printers.append(printer_name)
                if printer_name == default_printer:
                    self.selected_printer.set(printer_name)

            # Combobox 업데이트
            if hasattr(self, 'printer_combo'):
                self.printer_combo['values'] = self.available_printers

            # 프린터가 없으면 경고
            if not self.available_printers:
                self.log_text.insert(tk.END, "경고: 설치된 프린터가 없습니다.\n")
                self.log_text.see(tk.END)
            else:
                count = len(self.available_printers)
                self.log_text.insert(tk.END, f"프린터 {count}개 감지: {', '.join(self.available_printers)}\n")
                self.log_text.see(tk.END)

        except Exception as e:
            self.log_text.insert(tk.END, f"프린터 목록 로드 실패: {str(e)}\n")
            self.log_text.see(tk.END)

    def refresh_printers(self):
        """프린터 목록 새로고침"""
        self.log_text.insert(tk.END, "\n프린터 목록을 새로고침합니다...\n")
        self.load_printers()

    def setup_ui(self):
        # 상태 표시 프레임
        status_frame = tk.Frame(self.root, bg='white', height=80)
        status_frame.pack(fill='x', padx=10, pady=10)

        # 상태 아이콘과 텍스트
        self.status_indicator = tk.Label(status_frame, text="●", font=("Arial", 30), fg="red", bg="white")
        self.status_indicator.pack(side='left', padx=10)

        self.status_label = tk.Label(status_frame, text="서버 중지됨", font=("맑은 고딕", 14, "bold"), bg="white")
        self.status_label.pack(side='left', padx=10)

        # 서버 정보
        info_frame = tk.Frame(self.root)
        info_frame.pack(fill='x', padx=10, pady=5)

        tk.Label(info_frame, text="서버 주소:", font=("맑은 고딕", 10)).pack(side='left', padx=5)
        self.url_label = tk.Label(info_frame, text="http://localhost:8000", font=("맑은 고딕", 10, "bold"), fg="blue")
        self.url_label.pack(side='left')

        # 프린터 선택 프레임
        printer_frame = tk.LabelFrame(self.root, text="프린터 설정", font=("맑은 고딕", 10, "bold"))
        printer_frame.pack(fill='x', padx=10, pady=5)

        # 프린터 선택 드롭다운
        printer_select_frame = tk.Frame(printer_frame)
        printer_select_frame.pack(fill='x', padx=10, pady=8)

        tk.Label(printer_select_frame, text="선택된 프린터:", font=("맑은 고딕", 9)).pack(side='left', padx=5)

        self.printer_combo = ttk.Combobox(
            printer_select_frame,
            textvariable=self.selected_printer,
            state='readonly',
            font=("맑은 고딕", 9),
            width=35
        )
        self.printer_combo.pack(side='left', padx=5)

        refresh_button = tk.Button(
            printer_select_frame,
            text="🔄 새로고침",
            command=self.refresh_printers,
            font=("맑은 고딕", 9),
            bg="#FFC107",
            fg="black",
            relief=tk.RAISED,
            cursor="hand2"
        )
        refresh_button.pack(side='left', padx=5)

        # 안내 메시지
        tk.Label(
            printer_frame,
            text="※ API 요청 시 프린터를 지정하지 않으면 위에서 선택된 프린터가 기본값으로 사용됩니다.",
            font=("맑은 고딕", 8),
            fg="gray"
        ).pack(padx=10, pady=(0, 8))

        # 제어 버튼
        button_frame = tk.Frame(self.root)
        button_frame.pack(fill='x', padx=10, pady=10)

        self.start_button = tk.Button(
            button_frame,
            text="▶ 시작",
            command=self.start_server,
            bg="#4CAF50",
            fg="white",
            font=("맑은 고딕", 12, "bold"),
            width=15,
            height=2
        )
        self.start_button.pack(side='left', padx=5)

        self.stop_button = tk.Button(
            button_frame,
            text="■ 중지",
            command=self.stop_server,
            bg="#f44336",
            fg="white",
            font=("맑은 고딕", 12, "bold"),
            width=15,
            height=2,
            state='disabled'
        )
        self.stop_button.pack(side='left', padx=5)

        self.restart_button = tk.Button(
            button_frame,
            text="↻ 재시작",
            command=self.restart_server,
            bg="#2196F3",
            fg="white",
            font=("맑은 고딕", 12, "bold"),
            width=15,
            height=2,
            state='disabled'
        )
        self.restart_button.pack(side='left', padx=5)

        # 로그 출력 창
        log_frame = tk.LabelFrame(self.root, text="서버 로그", font=("맑은 고딕", 10, "bold"))
        log_frame.pack(fill='both', expand=True, padx=10, pady=10)

        self.log_text = scrolledtext.ScrolledText(
            log_frame,
            wrap=tk.WORD,
            height=15,
            font=("Consolas", 9),
            bg="black",
            fg="white"
        )
        self.log_text.pack(fill='both', expand=True, padx=5, pady=5)

        # 하단 정보
        bottom_frame = tk.Frame(self.root)
        bottom_frame.pack(fill='x', padx=10, pady=5)

        self.info_label = tk.Label(bottom_frame, text="준비됨", font=("맑은 고딕", 9), fg="gray")
        self.info_label.pack(side='left')

        # 로그 업데이트 타이머
        self.update_log()

    def start_server(self):
        if self.is_running:
            return

        self.log_text.insert(tk.END, f"\n{'='*50}\n")
        self.log_text.insert(tk.END, f"서버를 시작합니다...\n")
        self.log_text.see(tk.END)

        # 현재 디렉토리로 이동
        script_dir = os.path.dirname(os.path.abspath(__file__))
        os.chdir(script_dir)

        # Python 실행 파일 찾기
        # PyInstaller로 빌드된 경우 sys.executable이 .exe를 가리키므로 python.exe를 찾아야 함
        python_exe = sys.executable
        if getattr(sys, 'frozen', False):
            # 빌드된 실행 파일인 경우
            # 여러 방법으로 Python을 찾음
            python_candidates = [
                shutil.which("python3"),
                shutil.which("python"),
                shutil.which("py"),
                r"C:\Python\python.exe",
                r"C:\Python39\python.exe",
                r"C:\Python310\python.exe",
                r"C:\Python311\python.exe",
                r"C:\Python312\python.exe",
                r"C:\Python313\python.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python39\python.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python310\python.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python311\python.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python312\python.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Programs\Python\Python313\python.exe"),
            ]

            # Anaconda 경로 추가
            conda_paths = [
                os.path.expandvars(r"%USERPROFILE%\anaconda3\python.exe"),
                os.path.expandvars(r"%USERPROFILE%\miniconda3\python.exe"),
                r"C:\ProgramData\Anaconda3\python.exe",
                r"C:\ProgramData\Miniconda3\python.exe",
            ]
            python_candidates.extend(conda_paths)

            # 유효한 Python 찾기
            python_path = None
            for candidate in python_candidates:
                if candidate and os.path.exists(candidate):
                    # Microsoft Store alias가 아닌지 확인
                    if "WindowsApps" not in candidate:
                        python_path = candidate
                        break

            if python_path:
                python_exe = python_path
                self.log_text.insert(tk.END, f"Python 찾음: {python_exe}\n")
            else:
                self.log_text.insert(tk.END, "오류: Python을 찾을 수 없습니다.\n")
                self.log_text.insert(tk.END, "시스템에 Python이 설치되어 있는지 확인하세요.\n")
                self.log_text.insert(tk.END, "\n해결 방법:\n")
                self.log_text.insert(tk.END, "1. Python 공식 사이트에서 설치: python.org\n")
                self.log_text.insert(tk.END, "2. 설치 시 'Add Python to PATH' 옵션 체크\n")
                self.log_text.insert(tk.END, "3. 또는 Anaconda 설치: anaconda.com\n")
                self.log_text.see(tk.END)
                return

        # uvicorn 실행 (main2:app 사용)
        cmd = [python_exe, "-m", "uvicorn", "main2:app", "--host", "0.0.0.0", "--port", "8000"]

        try:
            # CREATE_NO_WINDOW 플래그로 콘솔 창 숨기기
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE

            self.process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                bufsize=1,
                startupinfo=startupinfo,
                creationflags=subprocess.CREATE_NO_WINDOW
            )

            self.is_running = True

            # 출력 읽기 스레드 시작
            threading.Thread(target=self.read_output, daemon=True).start()

            # UI 상태 업데이트
            self.update_ui_state(running=True)

        except Exception as e:
            self.log_text.insert(tk.END, f"오류: {str(e)}\n")
            self.log_text.see(tk.END)

    def stop_server(self):
        if not self.is_running or not self.process:
            return

        self.log_text.insert(tk.END, f"\n서버를 중지합니다...\n")
        self.log_text.see(tk.END)

        try:
            # Windows에서 프로세스 트리 전체 종료
            subprocess.call(['taskkill', '/F', '/T', '/PID', str(self.process.pid)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except:
                self.process.kill()

        self.process = None
        self.is_running = False

        self.log_text.insert(tk.END, f"서버가 중지되었습니다.\n")
        self.log_text.insert(tk.END, f"{'='*50}\n")
        self.log_text.see(tk.END)

        # UI 상태 업데이트
        self.update_ui_state(running=False)

    def restart_server(self):
        self.log_text.insert(tk.END, f"\n서버를 재시작합니다...\n")
        self.stop_server()
        time.sleep(1)  # 잠시 대기
        self.start_server()

    def read_output(self):
        """서버 출력을 읽어서 큐에 저장"""
        while self.is_running and self.process:
            try:
                line = self.process.stdout.readline()
                if line:
                    self.output_queue.put(line)
                elif self.process.poll() is not None:
                    break
            except:
                break

    def update_log(self):
        """큐에서 로그를 가져와 UI 업데이트"""
        try:
            while True:
                line = self.output_queue.get_nowait()
                self.log_text.insert(tk.END, line)
                self.log_text.see(tk.END)

                # 서버 시작 감지
                if "Uvicorn running on" in line:
                    self.log_text.insert(tk.END, "\n✓ 서버가 성공적으로 시작되었습니다!\n", "success")
                    self.log_text.tag_config("success", foreground="lime")

        except queue.Empty:
            pass

        # 100ms 후 다시 확인
        self.root.after(100, self.update_log)

    def update_ui_state(self, running):
        """UI 상태 업데이트"""
        if running:
            self.status_indicator.config(fg="lime")
            self.status_label.config(text="서버 실행 중")
            self.start_button.config(state='disabled')
            self.stop_button.config(state='normal')
            self.restart_button.config(state='normal')
            self.info_label.config(text="서버가 실행 중입니다 - http://localhost:8000")
        else:
            self.status_indicator.config(fg="red")
            self.status_label.config(text="서버 중지됨")
            self.start_button.config(state='normal')
            self.stop_button.config(state='disabled')
            self.restart_button.config(state='disabled')
            self.info_label.config(text="준비됨")

    def on_closing(self):
        """프로그램 종료 시 처리"""
        if self.is_running:
            result = tk.messagebox.askyesno("종료", "서버가 실행 중입니다. 서버를 중지하고 종료하시겠습니까?")
            if result:
                self.stop_server()
                self.root.destroy()
        else:
            self.root.destroy()

    def run(self):
        self.root.mainloop()

if __name__ == "__main__":
    # 중복 실행 방지
    import psutil
    current_pid = os.getpid()
    for proc in psutil.process_iter(['pid', 'name']):
        if proc.info['name'] == 'python.exe' or proc.info['name'] == 'pythonw.exe':
            if proc.info['pid'] != current_pid:
                try:
                    cmdline = proc.cmdline()
                    if 'printer_launcher.py' in ' '.join(cmdline):
                        tk.messagebox.showwarning("경고", "프린터 API 서버가 이미 실행 중입니다.")
                        sys.exit(0)
                except:
                    pass

    app = PrinterAPILauncher()
    app.run()