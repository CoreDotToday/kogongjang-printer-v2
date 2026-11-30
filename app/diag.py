# -*- coding: utf-8 -*-
"""기동 진단 — "더블클릭했는데 아무것도 안 뜸"을 추적 가능하게 만드는 보조 모듈.

표준 라이브러리만 사용한다 (진입점이 다른 어떤 것보다 먼저 import하므로).

- startup.log : 기동 단계(stage)를 시각과 함께 기록. 어느 단계에서 죽었는지 바로 보인다.
- 로그 폴더   : %LOCALAPPDATA%\\KogongjangPrinter\\logs (1.0.1 까지 CoreDotPrinter) — 설정과 같은 자리라 exe 가 바탕 화면이든 다운로드든 그 옆에 아무것도 남기지
                않는다 (2.10.11 을 10-28 다시 낸 판, 사용자 결정 2026-10-28). 거기 쓸 수 없으면 exe 옆. 예전 판이 exe 옆에 남긴 로그는 처음 켤 때 옮긴다.
- Tee        : cmd에서 실행했을 때(콘솔 attach) stderr를 콘솔과 error.log 양쪽에 쓴다.
- 스플래시    : Nuitka onefile 스플래시를 창 생성 직후 내린다.
"""
import os
import sys
import tempfile
import time

from . import APP_DIR_NAME   # "KogongjangPrinter" (app/__init__ 은 표준 라이브러리만 — 여기서 먼저 읽어도 된다)

LOG_DIR_NAME = "logs"
STARTUP_LOG_NAME = "startup.log"
ERROR_LOG_NAME = "error.log"
STARTUP_LOG_MAX_BYTES = 256 * 1024
#: 10-28 전 판까지 exe 옆에 남던 로그 (server.log 는 app/server.py 가 1MB × 3 으로 돌린다)
OLD_LOG_NAMES = ("startup.log", "startup.log.1", "error.log", "error.log.1",
                 "server.log", "server.log.1", "server.log.2", "server.log.3")

_log_dir_cache = None


def base_dir():
    """exe(또는 스크립트)가 있는 폴더."""
    return os.path.dirname(os.path.abspath(sys.argv[0]))


def fallback_dir():
    """이 프로그램의 사용자 폴더 — %LOCALAPPDATA%\\KogongjangPrinter (설정 · 인쇄 기록도 여기)."""
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, APP_DIR_NAME)


def fixed_log_dir():
    """로그를 두는 자리 — %LOCALAPPDATA%\\KogongjangPrinter\\logs."""
    return os.path.join(fallback_dir(), LOG_DIR_NAME)


def _short_name(path):
    """그 파일 · 폴더의 짧은 이름(8.3) — 없거나 못 읽으면 긴 이름 그대로."""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf)):
            return os.path.basename(buf.value.rstrip("\\")) or os.path.basename(path)
    except Exception:
        pass
    return os.path.basename(path)


def _resolve(current, parts):
    if not parts:
        return current if os.path.exists(current) else None
    part, rest = parts[0], parts[1:]
    if "~" not in part:
        return _resolve(os.path.join(current, part), rest)
    try:
        names = os.listdir(current)
    except OSError:
        return None
    for name in names:
        full = os.path.join(current, name)
        if name.lower() == part.lower() or _short_name(full).lower() == part.lower():
            found = _resolve(full, rest)
            if found:
                return found   # 짧은 이름이 겹치면 그 아래에 나머지가 실제로 있는 쪽
    return None


def long_path(path):
    """짧은 이름(8.3) 경로를 긴 이름으로. 같은 폴더 안에서 짧은 이름이 겹쳐도 나머지 경로가 실제로 있는 쪽으로 푼다
    (윈도우의 GetLongPathName · Tcl 은 먼저 찾은 쪽으로 풀어 버린다). 못 풀면 그대로."""
    if "~" not in (path or ""):
        return path
    drive, rest = os.path.splitdrive(os.path.normpath(path))
    found = _resolve(drive + os.sep, [p for p in rest.split(os.sep) if p])
    return found or path


def fix_tcl_paths():
    """Nuitka 가 넣은 TCL_LIBRARY · TK_LIBRARY(짧은 이름 경로)를 긴 이름으로 — Tk 를 만들기 바로 전에 부른다.

    짧은 이름이 같은 폴더 안에서 겹치는 PC 가 있다 (B 전체 검증의 개발 PC: %LOCALAPPDATA% 의 CoreDotPrinter 와 중앙이 만드는
    CoreDotCentral 이 둘 다 COREDO~2). Tcl 은 그 경로를 먼저 찾은 CoreDotCentral 로 풀어 init.tcl 을 못 찾았고 창이 뜨지
    않았다. tkinter 관련 모듈을 import 할 때마다 Nuitka 가 다시 짧은 경로로 넣으므로 Tk 직전에 부른다."""
    for var in ("TCL_LIBRARY", "TK_LIBRARY"):
        value = os.environ.get(var, "")
        if "~" in value:
            fixed = long_path(value)
            if fixed != value:
                os.environ[var] = fixed
                mark("tcl path", f"{var}: {value} → {fixed}")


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
    """로그 폴더 (1회 판정 후 캐시). %LOCALAPPDATA%\\KogongjangPrinter\\logs → exe 옆 → (둘 다 못 쓰면) 그 logs (쓰기 실패는 무시)."""
    global _log_dir_cache
    if _log_dir_cache is None:
        fixed = fixed_log_dir()
        if is_writable_dir(fixed):
            _log_dir_cache = fixed
        else:
            base = base_dir()
            _log_dir_cache = base if is_writable_dir(base) else fixed
    return _log_dir_cache


def frozen():
    """exe 로 도는가 (소스 실행 · 시험이 아닌가)."""
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def gather_old_logs():
    """예전 판(10-28 전)이 exe 옆에 남긴 로그를 로그 폴더로 옮긴다 — 바탕 화면에 startup.log · error.log · server.log 가 남지 않게.
    exe 로 돌 때만 (소스 실행의 exe 옆은 저장소 · 파이썬 폴더다). 같은 이름이 이미 있으면 'exe옆-' 을 붙인다. 옮긴 개수, 실패는 넘긴다
    (예전 판이 아직 그 파일을 쥐고 있으면 다음에)."""
    if not frozen():
        return 0
    base, target = base_dir(), log_dir()
    if os.path.normcase(os.path.abspath(base)) == os.path.normcase(os.path.abspath(target)):
        return 0
    moved = 0
    for name in OLD_LOG_NAMES:
        old = os.path.join(base, name)
        if not os.path.isfile(old):
            continue
        new = os.path.join(target, name)
        if os.path.exists(new):
            new = os.path.join(target, "exe옆-" + name)
        try:
            os.replace(old, new)
            moved += 1
        except OSError:
            continue
    return moved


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
