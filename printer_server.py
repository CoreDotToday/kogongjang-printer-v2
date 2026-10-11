# -*- coding: utf-8 -*-
"""
프린터 API 서버 - 진입점
본체는 app/ 패키지에 있다. Nuitka onefile 빌드 대상.
"""
import os
import sys
import traceback


def _normalize_argv0():
    """sys.argv[0]을 절대 경로로 정규화.

    `python src/printer_server.py`처럼 상대 경로로 실행하면 os.chdir 이후
    dirname(abspath(sys.argv[0]))가 새 cwd 기준으로 재해석되어 경로가 중복된다
    (예: src\\src\\config.json). 반드시 어떤 경로 계산·chdir보다 먼저 호출한다.
    """
    sys.argv[0] = os.path.abspath(sys.argv[0])


def _base_dir():
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def show_startup_error(title, message):
    """시작 시 에러를 사용자에게 보여주는 함수 (GUI 초기화 전에도 동작)"""
    try:
        with open(os.path.join(_base_dir(), "error.log"), "w", encoding="utf-8") as f:
            f.write(f"{title}\n{message}\n")
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox as mb
        root = tk.Tk()
        root.withdraw()
        mb.showerror(title, message)
        root.destroy()
    except Exception:
        pass


def _hide_console():
    """콘솔 창 숨기기 + 작업표시줄 제거 (Nuitka onefile 호환)"""
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            GWL_EXSTYLE = -20
            WS_EX_APPWINDOW = 0x00040000
            WS_EX_TOOLWINDOW = 0x00000080
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style & ~WS_EX_APPWINDOW) | WS_EX_TOOLWINDOW
            ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _rotate_error_log(base_dir):
    """이전 실행의 error.log를 error.log.1로 보존 (비어 있으면 그대로 둠).

    자동 실행 환경에서 크래시 → 재기동 시 원인 로그가 지워지는 것을 막는다.
    """
    path = os.path.join(base_dir, "error.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            os.replace(path, path + ".1")
    except OSError:
        pass


def _already_running(port):
    """중복 실행 감지 — /health 응답의 app 식별자로 '우리 서버'인지 판정.

    포트를 쓰는 게 남의 프로세스면 False (GUI를 띄워 포트 변경 가능하게).
    """
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://localhost:{port}/health", timeout=1) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        return '"coredot-printer"' in body
    except Exception:
        return False


if __name__ == "__main__":
    _normalize_argv0()

    # 작업 디렉토리를 exe가 있는 디렉토리로 변경 (레지스트리 자동 실행 시 CWD가 System32일 수 있음)
    os.chdir(_base_dir())
    _hide_console()

    # stderr를 로그 파일로 리다이렉트 (에러 진단용). 이전 로그는 error.log.1로 보존,
    # 라인 버퍼링으로 하드 크래시 직전 줄까지 남긴다.
    try:
        _rotate_error_log(_base_dir())
        sys.stdout = open(os.devnull, "w")
        sys.stderr = open(os.path.join(_base_dir(), "error.log"), "w", encoding="utf-8", buffering=1)
    except Exception:
        pass

    try:
        import logging
        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)

        from tkinter import messagebox
        from app.config import get_config
        from app.gui import PrinterAPILauncher

        port = get_config().port
        if _already_running(port):
            messagebox.showwarning(
                "경고",
                f"프린터 API 서버가 이미 실행 중입니다.\n(포트 {port})"
            )
            sys.exit(0)

        PrinterAPILauncher().run()
    except Exception as e:
        show_startup_error(
            "프린터 서버 실행 오류",
            f"오류: {type(e).__name__}: {e}\n\n"
            f"상세:\n{traceback.format_exc()}\n\n"
            f"이 오류가 계속되면 고객지원에 문의해주세요."
        )
        sys.exit(1)
