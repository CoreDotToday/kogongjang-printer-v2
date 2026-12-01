# -*- coding: utf-8 -*-
"""
코끼리공장 프린터 (Kogongjang Printer) — 진입점
본체는 app/ 패키지에 있다. Nuitka onefile 빌드 대상.

기동 단계는 startup.log(app.diag.mark)에 기록되어, 어느 단계에서 멈췄는지 추적할 수 있다.
콘솔 모드는 attach — 더블클릭이면 콘솔 없음, cmd에서 실행하면 그 창에 출력이 붙는다.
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


def _emergency_log(message):
    """app.diag조차 import되지 않을 때(onefile 손상 등)의 최후 기록. 실패는 무시."""
    for folder in (os.path.join(os.environ.get("LOCALAPPDATA", ""), "KogongjangPrinter", "logs"), _base_dir()):
        try:
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, "startup.log"), "a", encoding="utf-8") as f:
                f.write(message + "\n")
            return
        except Exception:
            continue


def show_startup_error(title, message):
    """시작 시 에러를 사용자에게 보여주는 함수 (GUI 초기화 전에도 동작)"""
    try:
        sys.stderr.write(f"{title}\n{message}\n")
        sys.stderr.flush()
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import messagebox as mb
        try:
            from app import diag
            diag.fix_tcl_paths()
        except Exception:
            pass
        root = tk.Tk()
        root.withdraw()
        mb.showerror(title, message)
        root.destroy()
    except Exception:
        pass


_INSTANCE_MUTEX = None
#: 한 PC 에 하나만 — 1.0.1 까지는 Local\\CoreDotPrinter (원래 코어닷프린터와 같은 이름이라 둘이 서로를 막았다)
INSTANCE_MUTEX_NAME = "Local\\KogongjangPrinter"


def _single_instance():
    """이 PC 에서 한 번만 — 둘이 켜지면 같은 포트 · 같은 설정을 두고 다툰다.
    /health 로만 보면 서버를 꺼 둔 채나 켜는 중엔 못 가렸다. 윈도우가 아니면 늘 True."""
    global _INSTANCE_MUTEX
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        _INSTANCE_MUTEX = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
        return kernel32.GetLastError() != 183   # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _keep_awake():
    """행사 중 PC 가 잠들지 않게 — 잠들면 키오스크의 인쇄 요청을 받지 못한다 (화면 끄기는 막지 않는다)."""
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)   # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    except Exception:
        pass


def is_printer_app_health(body):
    """/health 답이 프린터 앱(이 프로그램 · 1.0.1 까지의 이름 · 원래 코어닷프린터)의 것인지 — app 칸의 이름으로 본다."""
    from app import APP_ID, LEGACY_APP_IDS
    return any(f'"{name}"' in (body or "") for name in (APP_ID, *LEGACY_APP_IDS))


LISTEN_PROBE_SEC = 0.3   # 이 PC 안에서 듣는 서버는 바로 받는다 — 이만큼 안에 안 받으면 아무도 안 듣는 것


def _listening_host(port, timeout=LISTEN_PROBE_SEC):
    """그 포트를 이 PC 에서 듣는 곳 '127.0.0.1' · '::1' 또는 None (1.0.4).
    예전엔 바로 localhost 로 /health 를 물어, 아무도 안 들을 때 윈도우가 ::1 · 127.0.0.1 에서 거절을 몇 번씩 되풀이해 켤 때마다 약 2초를 썼다."""
    import socket
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                if sock.connect_ex((host, port)) == 0:
                    return host
        except OSError:
            continue
    return None


def _direct_open(url, timeout):
    """프록시를 거치지 않고 연다 (2026-12-02) — 이 PC 자기 자신(localhost)에게 묻는 것이다.
    윈도우 시스템 프록시가 localhost 를 빼 두지 않은 매장 PC 면 그냥 urlopen 은 프록시로 가서 실패하고,
    이미 켜진 프린터 앱을 못 알아봐 하나 더 켜려 했다(포트 충돌). app/updater.py 의 _direct_open 과 같은 방식."""
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout)


def _already_running(port, probe=_listening_host):
    """중복 실행 감지 — /health 응답의 app 식별자로 '프린터 앱 서버'인지 판정 (새 이름 kogongjang-printer · 옛 이름 coredot-printer).

    포트를 쓰는 게 남의 프로세스면 False (GUI를 띄워 포트 변경 가능하게). 아무도 안 들으면 묻지 않고 바로 False (1.0.4).
    """
    host = probe(port)
    if host is None:
        return False
    url_host = f"[{host}]" if ":" in host else host
    try:
        with _direct_open(f"http://{url_host}:{port}/health", timeout=1) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        return is_printer_app_health(body)
    except Exception:
        return False


if __name__ == "__main__":
    _normalize_argv0()

    # 작업 디렉토리를 exe가 있는 디렉토리로 변경 (레지스트리 자동 실행 시 CWD가 System32일 수 있음)
    try:
        os.chdir(_base_dir())
    except OSError as e:
        _emergency_log(f"chdir 실패: {e}")

    try:
        from app import diag
    except Exception:
        _emergency_log("app.diag import 실패 (배포 파일 손상 가능):\n" + traceback.format_exc())
        raise

    gathered = diag.gather_old_logs()   # 예전 판이 exe 옆에 남긴 로그 → 로그 폴더 (첫 기록보다 먼저 — 옛 startup.log 를 잇게)
    diag.mark("start", " | ".join(diag.environment_summary()))
    if gathered:
        diag.mark("old logs moved", f"{gathered}개 — exe 옆 → {diag.log_dir()}")
    diag.redirect_output()          # stderr → error.log (+콘솔), 이전 로그는 error.log.1
    diag.mark("output redirected", f"console={diag.has_console()}")

    try:
        import logging
        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
        # error.log 에는 WARNING 이상만 — app.* 로거가 INFO 로 전파(propagate)해도 여기서 걸러진다.
        # 로거 레벨은 전파에 적용되지 않고 핸들러 레벨만 보므로, INFO 가 error.log 를 채웠다
        for handler in logging.getLogger().handlers:
            handler.setLevel(logging.WARNING)

        from tkinter import messagebox
        from app import APP_NAME, VERSION
        from app.config import get_config
        from app.gui import PrinterAPILauncher
        diag.fix_tcl_paths()   # '이미 실행 중' 알림 창도 Tk 를 쓴다
        diag.mark("imports ok", f"version={VERSION}")

        port = get_config().port
        diag.mark("config ok", f"port={port}")
        if get_config().migrated_from:
            diag.mark("settings copied", f"{get_config().migrated_from} → {os.path.dirname(get_config().file)}")
        if not _single_instance() or _already_running(port):
            diag.mark("already running → exit")
            diag.dismiss_onefile_splash()
            messagebox.showwarning(
                APP_NAME,
                f"프린터 앱이 이미 켜져 있습니다.\n(포트 {port})"
            )
            sys.exit(0)

        # 켤 때 교체 (1.0.2) — 지난번에 받아 둔 확인된 새 판이 있으면 키오스크 크롬을 열기 전에 바꾸고 끝낸다.
        # 교체 스크립트가 이 프로그램이 끝나길 기다렸다가 새 판을 --after-update 로 켠다.
        # 받아 둔 게 없으면 그 자리에서 확인해 받고 바꾼다 (1.0.4 — 인터넷 기다림 20초 · 받기 2분까지, 넘으면 지금 판으로)
        from app import updater
        try:
            swapped = updater.apply_on_boot(get_config())
        except Exception as e:
            swapped = None
            diag.mark("boot update failed", f"{type(e).__name__}: {e}")
        if swapped:
            diag.mark("boot update → exit", f"받아 둔 {swapped} 로 바꿉니다")
            diag.dismiss_onefile_splash()
            sys.exit(0)

        _keep_awake()
        PrinterAPILauncher().run()
        diag.mark("exit", "mainloop 종료")
    except SystemExit:
        raise
    except Exception as e:
        diag.mark("FATAL", f"{type(e).__name__}: {e}")
        diag.dismiss_onefile_splash()
        show_startup_error(
            "코끼리공장 프린터 실행 오류",
            f"오류: {type(e).__name__}: {e}\n\n"
            f"상세:\n{traceback.format_exc()}\n\n"
            f"로그 폴더: {diag.log_dir()}\n"
            f"이 오류가 계속되면 startup.log·error.log를 고객지원에 보내주세요."
        )
        sys.exit(1)
