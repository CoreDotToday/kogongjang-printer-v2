# -*- coding: utf-8 -*-
"""Chrome 키오스크(풀스크린) 모드 실행/종료.

Chrome은 같은 --user-data-dir로 두 번째 실행되면 기존 인스턴스에 URL을 넘기고 즉시 종료한다.
그래서 Popen 핸들만 믿으면 (1) 재실행 시 첫 인스턴스 핸들이 유실되고 (2) 죽은 핸들을
terminate해도 실제 창은 남는다. 실행 전 기존 인스턴스를 먼저 닫고, 종료 시에는 핸들과
무관하게 전용 프로필 디렉토리를 명령줄에 가진 프로세스를 전부 정리한다.
"""
import json
import logging
import os
import signal
import subprocess
import tempfile

logger = logging.getLogger(__name__)

PROFILE_DIR_NAME = "KogongjangKiosk"   # %LOCALAPPDATA%\KogongjangKiosk\ChromeData — 종료 시 식별자로도 쓴다 (1.0.2)
#: 1.0.1 까지의 키오스크 크롬 전용 프로필 — 원래 코어닷프린터도 같은 이름을 쓴다. 업데이트로 다시 켜졌을 때만 그 창을 닫는다
LEGACY_PROFILE_DIR_NAME = "CoreDotKiosk"
PROCESS_WAIT_SEC = 3.0
# 앱이 직접 관리하는 옵션 — 사용자 시작 옵션으로 덮어쓰면 창 종료(프로필 기준 정리)·확대율 설정이 깨진다
RESERVED_SWITCHES = ("--user-data-dir", "--force-device-scale-factor")
# '저장된 옵션' 목록에 처음부터 들어 있는 옵션 — 저장하지 않아도, 처음 설치해도 늘 보이고 지워지지 않는다.
# --disable-direct-composition: 그래픽 드라이버에 따라 크롬 키오스크 화면이 초록색(그린스크린)으로 뜨는 PC 가 있다
BUILTIN_SAVED_ARGS = ("--disable-direct-composition",)
# 크롬 142 부터 공개 사이트가 이 PC(localhost)의 이 프로그램을 부르면 '로컬 네트워크' 허용을 묻는다. 키오스크 창에서는 묻는 창이
# 안 뜨거나 한 번 막히면 조용히 실패해 그 키오스크의 인쇄가 끊겼다 (현장 2026-10-26) — 이 프로그램이 여는 키오스크 크롬(전용 프로필)은
# 그 검사를 끄고 연다. 크롬 설정 · 정책(레지스트리)은 건드리지 않는다, 그 창의 시작 옵션일 뿐 (크롬 152 에서 확인: 묻지 않고 통과)
# TranslateUI: 손님 화면에 '이 페이지를 번역할까요?' 창이 뜨지 않게 (2026-11-27, 아이마음 설치본 start-kiosk.cmd 에서 옮김)
DISABLED_FEATURES = ("LocalNetworkAccessChecks", "TranslateUI")
# 키오스크 크롬에 늘 붙이는 옵션 (2026-11-27) — 예전엔 키오스크마다 설치본의 실행 파일(start-kiosk.cmd)에 적었다. 이 프로그램이 크롬을
# 열면서 현장에서 빠뜨리지 않게 기본으로 넣는다. 사용자가 시작 옵션에 같은 옵션을 다른 값으로 넣으면 그 값을 쓴다.
KIOSK_DEFAULT_ARGS = (
    "--autoplay-policy=no-user-gesture-required",   # 소리 있는 안내 영상 · 효과음이 손님이 누르기 전에도 나오게
    "--disable-pinch",                               # 두 손가락으로 화면을 키우지 못하게
    "--overscroll-history-navigation=0",             # 옆으로 쓸어 '뒤로 가기' 가 되지 않게
    "--noerrdialogs",                                # 오류 대화상자를 띄우지 않게
    "--disable-session-crashed-bubble",              # 비정상 종료 뒤 '복원할까요?' 말풍선 끄기
    "--hide-crash-restore-bubble",
    # 손님 화면에 크롬 인쇄 창이 뜨지 않게 하는 안전장치. 아이마음 · 장난감 키오스크 사이트는 이제 이 프로그램(/print-image)으로만
    # 인쇄하고 크롬 인쇄(window.print)로 대신 뽑지 않는다 (2026-11-30). 그래도 어느 페이지가 window.print 를 부르면 손님 화면에
    # 인쇄 창이 떠 멈추지 않게, 창 없이 윈도우 기본 프린터로 바로 보낸다 (2026-11-29, 설치본에서 옮김)
    "--kiosk-printing",
)

_kiosk_process = None


def parse_extra_args(text):
    """시작 옵션 문자열을 인자 목록으로 분리.

    공백으로 구분하고, 큰따옴표로 묶은 부분은 공백을 포함한 채 한 인자로 둔다 (따옴표는 제거).
    역슬래시는 그대로 둔다 — Windows 경로를 값으로 쓸 수 있도록.
    문자열 목록(GUI 입력 칸마다 하나)을 주면 각각 분리해 이어 붙인다.
    """
    if isinstance(text, (list, tuple)):
        return [arg for item in text for arg in parse_extra_args(item)]
    if not isinstance(text, str):
        return []
    args, current, quoted = [], [], False
    for ch in text:
        if ch == '"':
            quoted = not quoted
        elif ch.isspace() and not quoted:
            if current:
                args.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        args.append("".join(current))
    return args


def saved_args_menu(saved):
    """'저장된 옵션' 목록 — 기본 옵션이 늘 맨 앞, 그 뒤에 사용자가 저장한 것 (중복 없이)."""
    out = list(BUILTIN_SAVED_ARGS)
    for text in saved or []:
        if isinstance(text, str) and text.strip() and text not in out:
            out.append(text)
    return out


def is_builtin_saved_arg(text):
    return text in BUILTIN_SAVED_ARGS


def rejected_extra_args(args):
    """시작 옵션 중 쓸 수 없는 것 목록.

    '-'로 시작하지 않는 값은 Chrome이 주소로 여겨 탭을 하나 더 열고, 앱이 관리하는 옵션은
    덮어쓰면 안 된다 (RESERVED_SWITCHES).
    """
    return [
        a for a in args
        if not a.startswith("-") or not a.strip("-")
        or a.split("=", 1)[0].lower() in RESERVED_SWITCHES
    ]


def merged_disable_features(extra):
    """사용자 시작 옵션의 --disable-features 값과 이 프로그램의 것(DISABLED_FEATURES)을 한 옵션으로 — 크롬은 같은 옵션이 여럿이면
    마지막 것만 쓴다 (따로 붙이면 사용자 것이나 우리 것 하나가 사라진다). (나머지 시작 옵션, 합친 옵션) 반환."""
    features, rest = [], []
    for arg in extra:
        name, _, value = arg.partition("=")
        if name.lower() == "--disable-features":
            features += [f.strip() for f in value.split(",")]
        else:
            rest.append(arg)
    merged = []
    for feature in [*features, *DISABLED_FEATURES]:
        if feature and feature not in merged:
            merged.append(feature)
    return rest, "--disable-features=" + ",".join(merged)


def with_default_args(extra):
    """사용자 시작 옵션 앞에 KIOSK_DEFAULT_ARGS 를 붙인다 — 사용자가 같은 옵션(이름이 같으면)을 넣었으면 그것만 쓴다."""
    names = {a.split("=", 1)[0].lower() for a in extra}
    return [a for a in KIOSK_DEFAULT_ARGS if a.split("=", 1)[0].lower() not in names] + list(extra)


def find_chrome():
    """Windows에서 Chrome 실행 파일 경로 탐색. 없으면 None."""
    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def profile_dir(name=None):
    return os.path.join(
        os.environ.get("LOCALAPPDATA", tempfile.gettempdir()), name or PROFILE_DIR_NAME, "ChromeData"
    )


def profile_in_use(marker=None):
    """크롬이 그 프로필(전용 · marker)을 지금 쓰고 있나 — True / False / None(모름). 윈도우 관리 정보(WMI)를 부르지 않는다 (1.0.4).

    크롬은 프로필 폴더의 lockfile 을 쓰는 동안 쥐고(다른 쓰기를 막는다) 끝나면 지운다(닫을 때 지움 — 크롬이 죽어도 윈도우가 지운다).
    그래서 없으면 아무도 안 쓰고, 있는데 쓰기로 열리면 지난번에 남은 것이다(아무도 안 씀), 열리지 않으면 쓰는 중이다.
    파일 내용은 바꾸지 않는다. 윈도우가 아니면 None."""
    if os.name != "nt":
        return None
    path = os.path.join(profile_dir(marker), "lockfile")
    try:
        if not os.path.exists(path):
            return False
        with open(path, "ab"):
            pass
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def _site_origin(url):
    """키오스크 주소 → 크롬 권한 표의 열쇠("https://host:443,*"). 쓸 수 없는 주소면 None."""
    from urllib.parse import urlsplit
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.scheme}://{u.hostname}:{port},*"


def allow_camera(url, profile=None):
    """키오스크 크롬 전용 프로필에 '이 키오스크 주소는 카메라를 묻지 않고 허용'을 적는다 (2026-11-30).

    예전엔 설치본이 크롬 정책(VideoCaptureAllowedUrls, 관리자 권한)으로 넣었다 — 이제 이 프로그램이 크롬을 여니
    설치본 없이 USB 의 exe 만으로 끝나게 여기서 넣는다. 정책 대신 이 프로그램만 쓰는 프로필의 설정 파일
    (ChromeData\\Default\\Preferences 의 카메라 허용 표)에 적는다: 관리자 권한이 필요 없고, 다른 크롬 · 다른 사이트에는
    아무 영향이 없다. 크롬이 꺼져 있을 때만 부른다(open_kiosk 가 먼저 닫는다) — 켜져 있으면 크롬이 덮어쓴다.
    바꿨으면 True. 실패해도 크롬은 열린다(처음 한 번 허용 창이 뜰 뿐).
    윈도우 크롬은 이것만으로는 여전히 물었다(현장 1.0.2) — 확실한 방법은 [고급 설정] 의 크롬 정책 버튼 (app/chromepolicy.py, 1.0.3)."""
    key = _site_origin(url)
    if not key:
        return False
    path = os.path.join(profile or profile_dir(), "Default", "Preferences")
    try:
        with open(path, encoding="utf-8") as f:
            prefs = json.load(f)
        if not isinstance(prefs, dict):
            prefs = {}
    except FileNotFoundError:
        prefs = {}
    except (OSError, ValueError) as e:
        logger.warning("키오스크 크롬 설정을 읽지 못해 카메라 허용을 넣지 않습니다: %s", e)
        return False
    table = (prefs.setdefault("profile", {}).setdefault("content_settings", {})
             .setdefault("exceptions", {}).setdefault("media_stream_camera", {}))
    if isinstance(table.get(key), dict) and table[key].get("setting") == 1:
        return False
    table[key] = {"setting": 1}   # 1 = 허용
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prefs, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        logger.warning("키오스크 크롬 카메라 허용을 적지 못했습니다: %s", e)
        return False
    logger.info("키오스크 크롬 카메라 허용: %s", key)
    return True


def _no_window_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _terminate_handle():
    """보유한 Popen 핸들이 살아 있으면 종료. (종료 시도 여부) 반환."""
    global _kiosk_process
    proc, _kiosk_process = _kiosk_process, None
    if proc is None or proc.poll() is not None:
        return False
    try:
        proc.terminate()
        try:
            proc.wait(PROCESS_WAIT_SEC)
        except Exception:
            proc.kill()
        return True
    except Exception as e:
        logger.warning("키오스크 핸들 종료 실패: %s", e)
        return False


def _kiosk_chrome_pids(marker=None):
    """전용 프로필 디렉토리를 명령줄에 가진 chrome.exe 의 프로세스 번호들 — 윈도우 관리 정보(WMI)를 이 프로그램 안에서 읽는다.

    예전엔 PowerShell 을 띄워 찾고 껐다 — 서명 없는 프로그램이 숨긴 PowerShell 을 띄우는 것은 디펜더가 의심하는 모양이라
    (현장 시험 2026-10-24, 관리자 설정 변경과 함께 걸림) 다른 프로그램을 띄우지 않는다."""
    import pythoncom
    import win32com.client

    marker = (marker or PROFILE_DIR_NAME).lower()
    pythoncom.CoInitialize()
    try:
        wmi = win32com.client.GetObject("winmgmts:")
        try:
            rows = wmi.ExecQuery("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name = 'chrome.exe'")
            return [int(row.ProcessId) for row in rows if marker in str(row.CommandLine or "").lower()]
        finally:
            del wmi   # COM 객체를 CoUninitialize 전에 놓는다
    finally:
        pythoncom.CoUninitialize()


def _kill_kiosk_chrome(marker=None, failed="키오스크 프로세스 정리 실패"):
    """그 프로필(marker, 기본 전용 프로필)을 명령줄에 가진 Chrome 프로세스를 모두 강제 종료 (Windows).
    (종료된 프로세스 수) — 비Windows 나 찾기 실패 시 0 (failed 로 경고)."""
    if os.name != "nt":
        return 0
    if profile_in_use(marker) is False:
        return 0   # 그 프로필을 쓰는 크롬이 없다 — 모든 프로세스 명령줄을 읽는 WMI 를 건너뛴다 (1.0.4, 크롬 열기 0.3~1.5초 빨라짐)
    try:
        pids = _kiosk_chrome_pids(marker)
    except Exception as e:
        logger.warning("%s: %s", failed, e)
        return 0
    killed = 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)   # 윈도우에서는 TerminateProcess
            killed += 1
        except OSError:
            pass   # 그 사이 스스로 끝났다
    return killed


def _kill_by_profile_dir():
    """전용 프로필 디렉토리를 명령줄에 가진 Chrome 프로세스를 모두 강제 종료 (Windows).

    핸들이 죽었거나(hand-off) 앱 재시작으로 핸들을 잃은 경우에도 창을 닫기 위한 보강 수단.
    (종료된 프로세스 수) 반환. 비Windows나 실패 시 0.
    """
    return _kill_kiosk_chrome()


def open_kiosk(url, zoom=100, extra_args=""):
    """Chrome을 키오스크 모드로 실행. (성공 여부, 오류 메시지) 반환.

    이미 떠 있는 키오스크 인스턴스는 먼저 닫는다 — 그래야 새 URL·확대율·시작 옵션이 적용되고
    Popen 핸들이 실제 창을 가리킨다.
    extra_args: 사용자가 설정한 추가 Chrome 옵션 — 문자열 또는 문자열 목록 (config의 kiosk_args).
    쓸 수 없는 것은 무시.
    """
    global _kiosk_process
    chrome = find_chrome()
    if not chrome:
        return False, "Chrome을 찾을 수 없습니다. Chrome이 설치되어 있는지 확인해주세요."
    extra = parse_extra_args(extra_args)
    rejected = rejected_extra_args(extra)
    if rejected:
        logger.warning("키오스크 시작 옵션 무시: %s", " ".join(rejected))
        extra = [a for a in extra if a not in rejected]
    extra, disabled = merged_disable_features(with_default_args(extra))
    _terminate_handle()
    _kill_by_profile_dir()
    allow_camera(url)   # 처음 켤 때 손님 화면에 "카메라 허용?" 이 뜨지 않게 (설치본 없이)
    try:
        _kiosk_process = subprocess.Popen([
            chrome,
            "--kiosk",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir()}",
            f"--force-device-scale-factor={zoom / 100.0}",
            disabled,   # 로컬 네트워크 허용을 묻지 않게 (DISABLED_FEATURES) + 사용자가 넣은 --disable-features
            *extra,
            url,
        ])
        return True, None
    except Exception as e:
        logger.warning("Chrome 키오스크 실행 실패: %s", e)
        return False, str(e)


def kiosk_running(marker=None):
    """이 프로그램이 연 키오스크 크롬(전용 프로필)이 떠 있는지. 윈도우가 아니면 False, WMI 를 못 읽으면 None (모름 — 거짓처럼 쓰인다).
    marker: 다른 프로필 이름으로 볼 때 (LEGACY_PROFILE_DIR_NAME — 1.0.1 까지의 창).
    None 을 따로 두는 까닭: 화면 지켜보기(gui._watch_kiosk)가 WMI 한 번 실패를 '닫혔습니다' 로 적지 않게."""
    if os.name != "nt":
        return False
    if profile_in_use(marker) is True:
        return True   # 평소(떠 있음)에는 WMI 를 부르지 않는다 (1.0.4) — 안 떠 보일 때만 아래 WMI 로 다시 본다
    try:
        return bool(_kiosk_chrome_pids(marker))
    except Exception as e:
        logger.debug("키오스크 크롬을 찾지 못했습니다: %s", e)
        return None


def close_legacy_kiosk():
    """1.0.1 까지의 프로필(CoreDotKiosk)로 열린 키오스크 크롬을 닫는다 — 1.0.1 → 1.0.2 업데이트로 다시 켜졌을 때만 부른다.
    그 창은 옛 판이 연 것인데 새 판은 새 프로필로 열므로, 그대로 두면 키오스크 창이 둘이 되고 [닫기] 로도 닫히지 않는다.
    (닫은 프로세스 수) — 윈도우가 아니거나 실패하면 0."""
    return _kill_kiosk_chrome(LEGACY_PROFILE_DIR_NAME, "예전 키오스크 창 확인 실패")


def close_kiosk():
    """키오스크 Chrome 종료. 상태 문자열("closed"/"no_process"/"error")과 오류 메시지 반환."""
    try:
        closed = _terminate_handle()
        killed = _kill_by_profile_dir()
        if closed or killed:
            return "closed", None
        return "no_process", None
    except Exception as e:
        logger.warning("키오스크 종료 실패: %s", e)
        return "error", str(e)
