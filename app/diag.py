# -*- coding: utf-8 -*-
"""기동 진단 — "더블클릭했는데 아무것도 안 뜸"을 추적 가능하게 만드는 보조 모듈.

표준 라이브러리만 사용한다 (진입점이 다른 어떤 것보다 먼저 import하므로).

- startup.log : 기동 단계(stage)를 시각과 함께 기록. 어느 단계에서 죽었는지 바로 보인다.
- 로그 폴더   : exe 옆이 원칙. 쓰기 불가(Program Files·네트워크 드라이브 등)면 %LOCALAPPDATA%\\CoreDotPrinter.
- Tee        : cmd에서 실행했을 때(콘솔 attach) stderr를 콘솔과 error.log 양쪽에 쓴다.
- 스플래시    : Nuitka onefile 스플래시를 창 생성 직후 내린다.
"""
import os
import sys
import tempfile
import time

APP_DIR_NAME = "CoreDotPrinter"
STARTUP_LOG_NAME = "startup.log"
ERROR_LOG_NAME = "error.log"
STARTUP_LOG_MAX_BYTES = 256 * 1024

_log_dir_cache = None


def base_dir():
    """exe(또는 스크립트)가 있는 폴더."""
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def fallback_dir():
    """exe 옆에 쓸 수 없을 때 쓰는 사용자 폴더."""
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, APP_DIR_NAME)


def is_writable_dir(path):
    """폴더를 만들고 작은 파일을 써봐서 실제 쓰기 가능 여부를 판정."""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, f".write_probe_{os.getpid()}")
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def log_dir():
    """로그 폴더 (1회 판정 후 캐시). exe 옆 → %LOCALAPPDATA%\\CoreDotPrinter → exe 옆(쓰기 실패는 무시)."""
    global _log_dir_cache
    if _log_dir_cache is None:
        base = base_dir()
        if is_writable_dir(base):
            _log_dir_cache = base
        else:
            fb = fallback_dir()
            _log_dir_cache = fb if is_writable_dir(fb) else base
    return _log_dir_cache


def reset_log_dir_cache():
    """테스트용."""
    global _log_dir_cache
    _log_dir_cache = None


def rotate(path, keep_if_smaller_than=None):
    """path를 path.1로 보존. 비어 있으면 그대로 둔다. keep_if_smaller_than(바이트)보다 작아도 그대로 둔다."""
    try:
        if not os.path.exists(path):
            return False
        size = os.path.getsize(path)
        if size == 0:
            return False
        if keep_if_smaller_than is not None and size < keep_if_smaller_than:
            return False
        os.replace(path, path + ".1")
        return True
    except OSError:
        return False


def startup_log_path():
    return os.path.join(log_dir(), STARTUP_LOG_NAME)


def mark(stage, detail=""):
    """startup.log에 기동 단계를 한 줄 기록. 어떤 실패도 삼킨다 (진단이 본 기능을 죽이면 안 됨)."""
    try:
        path = startup_log_path()
        rotate(path, keep_if_smaller_than=STARTUP_LOG_MAX_BYTES)
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [pid {os.getpid()}] {stage}"
        if detail:
            line += f" — {detail}"
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def environment_summary():
    """원격 진단에 필요한 환경 정보 목록 (문자열)."""
    info = [
        f"exe={os.path.abspath(sys.argv[0])}",
        f"argv={sys.argv[1:]}",
        f"cwd={os.getcwd()}",
        f"python={sys.version.split()[0]} compiled={'__compiled__' in globals() or hasattr(sys, 'frozen')}",
        f"onefile_parent={os.environ.get('NUITKA_ONEFILE_PARENT', '-')}",
        f"temp={tempfile.gettempdir()}",
        f"localappdata={os.environ.get('LOCALAPPDATA', '-')}",
        f"user={os.environ.get('USERNAME') or os.environ.get('USER', '-')}",
        f"tcl_library={os.environ.get('TCL_LIBRARY', '-')} tk_library={os.environ.get('TK_LIBRARY', '-')}",
        f"log_dir={log_dir()}",
    ]
    getwin = getattr(sys, "getwindowsversion", None)
    if getwin:
        try:
            v = getwin()
            info.append(f"windows={v.major}.{v.minor}.{v.build}")
        except Exception:
            pass
    return info


def has_console():
    """Windows에서 콘솔 창이 붙어 있는지 (cmd에서 실행 → True, 더블클릭 → False)."""
    if os.name != "nt":
        return sys.stderr is not None and hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except Exception:
        return False


class Tee:
    """여러 스트림에 동시에 쓰는 텍스트 스트림 (stderr → 콘솔 + error.log)."""

    def __init__(self, *streams):
        self._streams = [s for s in streams if s is not None]

    def write(self, text):
        for s in self._streams:
            try:
                s.write(text)
            except Exception:
                pass
        return len(text)

    def flush(self):
        for s in self._streams:
            try:
                s.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return "utf-8"


def redirect_output():
    """stdout/stderr 정리.

    - 콘솔 없음(더블클릭): stdout → devnull, stderr → error.log
    - 콘솔 있음(cmd 실행, attach 모드): stdout 유지, stderr → 콘솔 + error.log
    이전 error.log는 error.log.1로 보존. 라인 버퍼링으로 크래시 직전 줄까지 남긴다.
    """
    path = os.path.join(log_dir(), ERROR_LOG_NAME)
    rotate(path)
    try:
        log_file = open(path, "w", encoding="utf-8", buffering=1)
    except OSError:
        return False
    if has_console():
        sys.stderr = Tee(sys.__stderr__, log_file)
    else:
        try:
            sys.stdout = open(os.devnull, "w")
        except OSError:
            pass
        sys.stderr = log_file
    return True


def dismiss_onefile_splash():
    """Nuitka onefile 스플래시 화면 내리기 (Nuitka 문서의 공식 방식: 피드백 파일 삭제)."""
    parent = os.environ.get("NUITKA_ONEFILE_PARENT")
    if not parent:
        return False
    try:
        path = os.path.join(tempfile.gettempdir(), f"onefile_{int(parent)}_splash_feedback.tmp")
        if os.path.exists(path):
            os.unlink(path)
            return True
    except Exception:
        pass
    return False
