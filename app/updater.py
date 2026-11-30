# -*- coding: utf-8 -*-
"""자동 업데이트 — 공개 릴리스 저장소에 새 판 exe 를 올리면 키오스크 PC 가 받아 두었다가 켤 때 바꾼다 (2026-11-27, 1.0.2 에서 바뀜).

1.0.2 부터 낮에는 저절로 바꾸지 않는다 — 손님이 있을 때 프로그램이 꺼졌다 켜지면 안 된다 (2026-11-30).

1. 확인: 켜고 FIRST_CHECK 뒤 한 번, 그 뒤로 CHECK_EVERY(1시간) 마다 `GET api.github.com/repos/<저장소>/releases/latest`.
   이름이 'KogongjangPrinter' 로 시작하는 .exe 자산을 고르고, 없으면 'CoreDotPrinter' 로 시작하는 것 (1.0.1 까지의 이름).
   판 번호(태그)가 지금(VERSION)보다 높을 때만. 1.0.1 까지의 판은 'CoreDotPrinter' 만 찾으므로, 릴리스에는 같은 exe 를
   두 이름으로 붙인다 (.github/workflows/ci.yml).
   앱 화면의 [업데이트 확인] 은 기다리지 않고 바로 확인한다 (check_now).
2. 받기: 실행 중인 exe 옆에 `.download` 로 받고 크기 · SHA256 이 GitHub 이 준 값(digest)과 같은지 본다. 다르면 버린다.
   지문이 없는 자산은 받지 않는다. 확인을 마친 판은 옆의 `.download.json`(태그 · 지문 · 크기)에 적어 두고 `ready` 로 든다.
3. 바꾸는 때 — 둘뿐이다:
   - 켤 때(apply_on_boot): 프로그램이 켜질 때 받아 둔 확인된 판이 있으면 키오스크 크롬을 열기 전에 바꾼다.
     지문을 다시 보고, 판 번호가 지금보다 높을 때만. `--after-update` 로 켜진 직후에는 하지 않는다(되풀이 방지).
     같은 판으로 BOOT_TRIES 번 바꾸지 못했으면 더 하지 않는다. 받아 둔 게 없으면 아무것도 기다리지 않는다.
     그래서 낮에 받아 둔 새 판은 다음 날 아침 PC 를 켤 때 들어간다.
   - 앱 화면의 [지금 v… 로 바꾸기] (apply_now): 인쇄 대기열이 비어 있을 때만.
4. 바꾸기: 작은 교체 스크립트(.cmd, 1.0.1 의 것 그대로)를 숨긴 콘솔로 띄우고 이 프로그램을 끈다. 스크립트는 이 프로그램(과
   onefile 바깥 exe)이 끝나기를 기다렸다가 exe → .bak, .download → exe 로 바꾸고 `--after-update` 로 다시 켠다.
   못 바꾸면 .bak 을 되돌리고 옛 판을 켠다. 같은 자리 · 같은 이름이라 윈도우 자동 실행 등록이 그대로다
   (옛 이름 CoreDotPrinter-1.0.1.exe 로 깔린 PC 는 파일 이름도 그대로 — 안은 새 판이다).

바꾸지 않는 것: 설정(%LOCALAPPDATA%\\KogongjangPrinter\\config.json — 프린터 줄 · 지점 이름 · 기기 ID 등)과 인쇄 기록 · 장수
(같은 폴더의 printed\\) 는 exe 와 따로 있어 그대로다. 그래서 관리자 화면에서도 같은 지점 · 같은 통계로 이어진다.
1.0.1 까지의 폴더(CoreDotPrinter)에 있던 것은 1.0.2 가 처음 켤 때 복사해 온다 (app/migrate.py).

소스(.py)로 실행 중이면 아무것도 하지 않는다. 저장소는 설정 `update_repo` > UPDATE_REPO. 둘 다 비어 있으면 꺼짐.
설정 `auto_update` 가 false 면 꺼짐.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime

from . import VERSION, events

logger = logging.getLogger(__name__)

#: 새 판 exe 를 올리는 공개 릴리스 저장소 ("소유자/이름"). 설정 update_repo 가 있으면 그쪽이 먼저.
UPDATE_REPO = "CoreDotToday/kogongjang-printer-v2"
KEY_REPO = "update_repo"
KEY_ENABLED = "auto_update"
#: 릴리스 자산 이름 — 앞의 것부터 찾는다. 1.0.2 부터 KogongjangPrinter-<판>.exe, 1.0.1 까지 CoreDotPrinter-<판>.exe
ASSET_PREFIXES = ("KogongjangPrinter", "CoreDotPrinter")
ASSET_PREFIX = ASSET_PREFIXES[0]
USER_AGENT = "KogongjangPrinter-updater"
FIRST_CHECK = 120.0
CHECK_EVERY = 3600.0       # 1.0.2: 3시간 → 1시간 (받아만 둔다 — 바꾸는 건 켤 때 · 화면 버튼)
BOOT_TRIES = 2             # 켤 때 같은 판으로 바꾸기를 이만큼 하고도 옛 판이면 그만둔다
IDLE_WAIT = 30.0           # [지금 바꾸기] 뒤 인쇄 대기열이 비기를 기다리는 상한
HTTP_TIMEOUT = 30
AFTER_UPDATE_ARG = "--after-update"


def parse_version(text):
    """'v2.10.16' · '2.10.16' → (2, 10, 16). 숫자가 없으면 ()."""
    return tuple(int(n) for n in re.findall(r"\d+", text or ""))


def is_newer(tag, current=VERSION):
    new, cur = parse_version(tag), parse_version(current)
    return bool(new) and new > cur


def frozen():
    """exe(Nuitka onefile)로 실행 중인지 — 소스 실행이면 업데이트하지 않는다."""
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def exe_path():
    """지금 실행 중인 exe — onefile 이면 바깥 exe 자리가 argv[0] 이다 (app/autostart.py 와 같은 기준)."""
    return os.path.abspath(sys.argv[0])


def _asset_for(assets, prefix):
    for a in assets:
        name = (a.get("name") or "").lower()
        if name.startswith(prefix.lower()) and name.endswith(".exe"):
            return a
    return None


def pick_asset(release):
    """릴리스 JSON → {tag, url, size, sha256, name, notes} 또는 None (쓸 exe 가 없거나 지문이 없음).
    새 이름(KogongjangPrinter*.exe)을 먼저, 없으면 옛 이름(CoreDotPrinter*.exe)."""
    tag = release.get("tag_name") or ""
    assets = release.get("assets") or []
    for prefix in ASSET_PREFIXES:
        a = _asset_for(assets, prefix)
        if a is None:
            continue
        name = a.get("name") or ""
        digest = a.get("digest") or ""
        if not digest.lower().startswith("sha256:"):
            logger.warning("[업데이트] %s 의 %s 에 지문(SHA256)이 없어 받지 않습니다", tag, name)
            return None
        return {"tag": tag, "url": a.get("browser_download_url") or "", "size": int(a.get("size") or 0),
                "sha256": digest[7:].lower(), "name": name, "notes": release.get("body") or ""}
    return None


def fetch_latest(repo, opener=urllib.request.urlopen):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with opener(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def matches(path, size, sha256):
    return os.path.isfile(path) and (not size or os.path.getsize(path) == size) and sha256_of(path) == sha256


def download(asset, dest, opener=urllib.request.urlopen):
    """받아서 크기 · 지문을 확인한다. 이미 같은 파일이 받아져 있으면 다시 받지 않는다. 틀리면 지우고 ValueError."""
    if matches(dest, asset["size"], asset["sha256"]):
        return dest
    part = dest + ".part"
    req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=HTTP_TIMEOUT) as resp, open(part, "wb") as f:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    if not matches(part, asset["size"], asset["sha256"]):
        try:
            os.remove(part)
        except OSError:
            pass
        raise ValueError(f"받은 파일이 손상되었습니다 (크기 또는 SHA256 불일치) — {asset['name']}")
    os.replace(part, dest)
    return dest


WAIT_LIMIT = 60   # 교체 스크립트가 옛 프로그램이 끝나길 기다리는 최대 횟수(약 1초씩) — 넘으면 강제로 끈다


def swap_script(exe, downloaded, pids, log_path):
    """교체 스크립트(.cmd) 내용. pids 가 모두 끝나길 기다린 뒤 바꾸고 다시 켠다. 실패하면 .bak 을 되돌리고 옛 판을 켠다.

    2026-11-30 현장(0.0.9 → 1.0.0)에서 `tasklist | find` 가 끝나지 않아 교체가 멈췄다(빈 'find' 창만 떠 있음).
    그래서 ① 파이프 대신 파일로 받아 findstr 로 보고, ② 기다림에 상한(WAIT_LIMIT)을 두어 넘으면 강제로 끄고 넘어가며,
    ③ 1초 쉬기는 콘솔 입력이 필요 없는 ping 으로 한다(timeout 은 콘솔이 없으면 바로 실패한다). 스크립트는 숨긴 콘솔에서 돈다
    (launch_swap — 예전 DETACHED_PROCESS 는 tasklist · find 마다 새 콘솔 창을 띄웠다)."""
    bak = exe + ".bak"
    waits = "\r\n".join(
        f':wait{i}\r\n'
        f'tasklist /FI "PID eq {pid}" /NH /FO CSV > "%PIDS%" 2>nul\r\n'
        f'findstr /C:"\\"{pid}\\"" "%PIDS%" >nul 2>&1 || goto waited{i}\r\n'
        f'set /a W+=1\r\n'
        f'if %W% GEQ {WAIT_LIMIT} (\r\n'
        f'  echo [%date% %time%] {pid} 이 끝나지 않아 강제로 끕니다 >> "%LOG%"\r\n'
        f'  taskkill /F /PID {pid} >nul 2>&1\r\n'
        f'  ping -n 3 127.0.0.1 >nul\r\n'
        f'  goto waited{i}\r\n'
        f')\r\n'
        f'ping -n 2 127.0.0.1 >nul\r\n'
        f'goto wait{i}\r\n'
        f':waited{i}'
        for i, pid in enumerate(pids))
    return "\r\n".join([
        "@echo off",
        "chcp 65001 >nul",
        f'set "EXE={exe}"',
        f'set "NEW={downloaded}"',
        f'set "BAK={bak}"',
        f'set "LOG={log_path}"',
        f'set "PIDS={log_path}.pids"',
        "set /a W=0",
        "echo [%date% %time%] 업데이트 시작 >> \"%LOG%\"",
        waits,
        "echo [%date% %time%] 옛 프로그램이 끝났습니다 >> \"%LOG%\"",
        "set /a TRIES=0",
        ":swap",
        'if exist "%BAK%" del /f /q "%BAK%" >nul 2>&1',
        'move /y "%EXE%" "%BAK%" >nul 2>&1 || goto retry',
        'move /y "%NEW%" "%EXE%" >nul 2>&1 || goto restore',
        "echo [%date% %time%] 교체 완료 >> \"%LOG%\"",
        f'start "" "%EXE%" {AFTER_UPDATE_ARG}',
        "goto end",
        ":retry",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 30 goto fail",
        "ping -n 2 127.0.0.1 >nul",
        "goto swap",
        ":restore",
        'move /y "%BAK%" "%EXE%" >nul 2>&1',
        ":fail",
        "echo [%date% %time%] 교체 실패 — 옛 판을 다시 켭니다 >> \"%LOG%\"",
        'start "" "%EXE%"',
        ":end",
        'del /f /q "%PIDS%" >nul 2>&1',
        '(goto) 2>nul & del "%~f0"',
        "",
    ])


def _now_iso(clock=time.time):
    """'2026-11-30T09:12:00+09:00' — /status 의 checked_at."""
    return datetime.fromtimestamp(clock()).astimezone().isoformat(timespec="seconds")


def repo_of(config):
    value = config.get(KEY_REPO, "") if config else ""
    return (value if isinstance(value, str) and value.strip() else UPDATE_REPO).strip()


def enabled_for(config):
    """윈도우 · exe 실행 · 저장소가 있고 설정 auto_update 가 false 가 아닐 때만."""
    turned_on = config.get(KEY_ENABLED, True) if config else True
    return os.name == "nt" and frozen() and bool(repo_of(config)) and turned_on is not False


# ---- 받아 둔 판 — exe 옆 `.download`(새 exe) + `.download.json`(태그 · 지문 · 크기 · 켤 때 바꾸려 한 횟수) -------------
def download_path(exe):
    return exe + ".download"


def pending_path(exe):
    return exe + ".download.json"


def read_pending(exe):
    """받아 둔 판의 기록 {tag, sha256, size, name, boot_tries} 또는 None (없음 · 깨짐)."""
    try:
        with open(pending_path(exe), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("tag") or not isinstance(data.get("sha256"), str):
        return None
    return data


def write_pending(exe, asset, boot_tries=0):
    """받아 둔 판의 기록을 남긴다. 남겼으면 True."""
    data = {"tag": asset["tag"], "sha256": asset["sha256"].lower(), "size": int(asset.get("size") or 0),
            "name": asset.get("name") or "", "boot_tries": int(boot_tries)}
    path = pending_path(exe)
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
        return True
    except OSError as e:
        logger.warning("[업데이트] 받아 둔 판의 기록을 남기지 못했습니다 — 켤 때 바꾸지 못합니다: %s", e)
        return False


def discard_pending(exe):
    """받아 둔 판(.download)과 그 기록을 지운다."""
    for path in (download_path(exe), pending_path(exe), download_path(exe) + ".part"):
        try:
            os.remove(path)
        except OSError:
            pass


def verified_pending(exe, current=VERSION):
    """받아 둔 판이 지금보다 높고 지문이 다시 봐도 맞으면 {tag, sha256, size, name, boot_tries, path}.
    지금보다 낮거나 같으면(이미 바뀜) · 지문이 틀리면 지우고 None. 기록이 없으면 None (파일만 있으면 그대로 둔다 — 다음 확인 때 쓴다)."""
    meta = read_pending(exe)
    if meta is None:
        return None
    if not is_newer(meta["tag"], current):
        discard_pending(exe)
        return None
    path = download_path(exe)
    if not matches(path, int(meta.get("size") or 0), meta["sha256"].lower()):
        logger.warning("[업데이트] 받아 둔 %s 의 지문이 맞지 않아 버립니다", meta["tag"])
        discard_pending(exe)
        return None
    return {**meta, "path": path}


def launch_swap(exe, downloaded):
    """교체 스크립트를 숨긴 콘솔로 띄운다 — 이 프로그램(과 onefile 바깥 exe)이 끝나면 바꾸고 다시 켠다. 부른 쪽은 곧 끝나야 한다."""
    pids = [os.getpid()]
    parent = os.environ.get("NUITKA_ONEFILE_PARENT")
    if parent and parent.isdigit():
        pids.append(int(parent))   # onefile 바깥 exe 도 끝나야 exe 를 바꿀 수 있다
    log_path = os.path.join(tempfile.gettempdir(), "KogongjangPrinter-update.log")
    script = os.path.join(tempfile.gettempdir(), f"KogongjangPrinter-update-{os.getpid()}.cmd")
    with open(script, "w", encoding="utf-8", newline="") as f:
        f.write(swap_script(exe, downloaded, pids, log_path))
    # 숨긴 콘솔 하나에서 돈다 — DETACHED_PROCESS 를 같이 주면 CREATE_NO_WINDOW 가 무시되어 콘솔이 없고,
    # 스크립트가 부르는 tasklist · findstr · ping 이 저마다 새 창을 띄운다(2026-11-30 현장).
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["cmd.exe", "/c", script], creationflags=flags, close_fds=True)
    return script


def apply_on_boot(config, exe=None, argv=None, enabled=None):
    """켤 때 교체 — 키오스크 크롬을 열기 전에 부른다. 교체 스크립트를 띄웠으면 그 판의 태그(부른 쪽은 바로 끝나야 한다), 아니면 None.

    받아 둔 확인된 판이 없으면 아무것도 기다리지 않고 None — 새 판 확인 · 받기는 켠 뒤 뒤에서 한다.
    `--after-update` 로 켜진 직후에는 바꾸지 않는다 (다 바뀐 판의 기록만 치운다). 같은 판으로 BOOT_TRIES 번 바꾸려 했는데
    아직 옛 판이면(교체 스크립트가 못 바꾸고 옛 판을 켬) 더 하지 않는다 — 켤 때마다 되풀이하지 않게."""
    exe = exe or exe_path()
    argv = sys.argv if argv is None else argv
    if not (enabled_for(config) if enabled is None else enabled):
        return None
    if AFTER_UPDATE_ARG in argv:
        meta = read_pending(exe)
        if meta is not None and not is_newer(meta["tag"]):
            discard_pending(exe)
        return None
    try:
        ready = verified_pending(exe)
    except OSError as e:
        logger.warning("[업데이트] 받아 둔 판을 확인하지 못했습니다: %s", e)
        return None
    if ready is None:
        return None
    tries = int(ready.get("boot_tries") or 0)
    if tries >= BOOT_TRIES:
        logger.warning("[업데이트] 켤 때 %s 로 %d번 바꾸지 못해 더 하지 않습니다 — 화면의 [지금 바꾸기] 로 다시 해 보세요",
                       ready["tag"], tries)
        return None
    if not write_pending(exe, ready, tries + 1):
        # 횟수를 못 남기면 바꾸다 실패할 때 켤 때마다 끝없이 되풀이한다 (교체 실패 → 옛 판 켬 → 또 교체) — 이번엔 하지 않는다
        logger.warning("[업데이트] 켤 때 바꾸려 한 횟수를 남기지 못해 %s 로 바꾸지 않습니다", ready["tag"])
        return None
    launch_swap(exe, ready["path"])
    logger.warning("[업데이트] 켤 때 받아 둔 %s 로 바꿉니다", ready["tag"])
    return ready["tag"]


class Updater:
    """뒤에서 새 판을 확인 · 받아 둔다. 바꾸는 건 켤 때(apply_on_boot)와 화면 버튼(apply_now)뿐이다."""

    def __init__(self, config, is_idle, quit_app, opener=urllib.request.urlopen, clock=time.monotonic,
                 exe=None, enabled=None, wall=time.time):
        """is_idle() → 지금 바꿔도 되는가(인쇄 대기열이 비었나). quit_app() → 이 프로그램을 끈다 (GUI 스레드에서 정리하고 닫기)."""
        self.config = config
        self.is_idle = is_idle
        self.quit_app = quit_app
        self.opener = opener
        self.clock = clock
        self.wall = wall
        self.exe = exe or exe_path()
        self._enabled = enabled
        self.first_check = FIRST_CHECK
        self.check_every = CHECK_EVERY
        self.ready = None          # 받아서 확인을 마친 새 판 {tag, path, sha256, size, ...}
        self.latest = None         # 마지막으로 본 공개 릴리스의 태그 (지금 판과 같을 수도)
        self.downloading = False
        self.checked_at = None     # 마지막으로 확인에 성공한 때 (ISO)
        self.status = ""           # 화면 · /status 에 보일 한 줄
        self._applying = False
        self._check_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._apply_thread = None

    def repo(self):
        return repo_of(self.config)

    def enabled(self):
        if self._enabled is not None:
            return self._enabled
        return enabled_for(self.config)

    # -- /status 의 update 칸 --------------------------------------------------------
    def snapshot(self):
        status = self.status or ("" if self.enabled() else "자동 업데이트 꺼짐")
        return {"version": VERSION, "latest": self.latest, "ready": (self.ready or {}).get("tag"),
                "downloading": bool(self.downloading), "status": status, "checked_at": self.checked_at}

    # -- 확인 · 받기 -----------------------------------------------------------------
    def load_ready(self):
        """지난번에 받아 둔 확인된 판을 든다 (켤 때 바꾸지 않은 경우 — --after-update · 실패 상한)."""
        try:
            got = verified_pending(self.exe)
        except OSError:
            got = None
        if got:
            self.ready = got
            self.status = f"새 판 {got['tag']} 을 받아 두었습니다 — 다음에 켤 때 바꿉니다"
        return got

    def check_once(self):
        """새 판을 확인하고 있으면 받아 둔다. 받아 둔 판(dict) 또는 None. 이미 확인 중 · 바꾸는 중이면 그대로 둔다."""
        if not self.enabled() or self._applying:
            return self.ready
        if not self._check_lock.acquire(blocking=False):
            return self.ready
        try:
            return self._check()
        finally:
            self._check_lock.release()

    def _check(self):
        try:
            rel = fetch_latest(self.repo(), self.opener)
        except Exception as e:
            self.status = f"업데이트 확인 실패: {e}"
            logger.warning("[업데이트] 새 판을 확인하지 못했습니다: %s", e)
            return None
        self.checked_at = _now_iso(self.wall)
        self.latest = rel.get("tag_name") or None
        asset = pick_asset(rel)
        if asset is None or not is_newer(asset["tag"]):
            self.status = f"최신 판입니다 (v{VERSION})"
            return None
        dest = download_path(self.exe)
        fresh = not matches(dest, asset["size"], asset["sha256"])
        if fresh:
            # 다른 판을 받아 둔 게 있으면 그 자리에 새로 받는다 — 받는 동안은 바꿀 판이 없다
            self.ready = None
            try:
                os.remove(pending_path(self.exe))
            except OSError:
                pass
            self.downloading = True
            self.status = f"새 판 {asset['tag']} 을 받는 중입니다"
            logger.warning("[업데이트] %s", self.status)
        try:
            download(asset, dest, self.opener)
        except Exception as e:
            self.status = f"새 판({asset['tag']})을 받지 못했습니다: {e}"
            logger.warning("[업데이트] %s", self.status)
            return None
        finally:
            self.downloading = False
        prev = read_pending(self.exe)
        if not (prev and prev["tag"] == asset["tag"] and prev["sha256"].lower() == asset["sha256"]):
            write_pending(self.exe, asset)
        self.ready = {**asset, "path": dest}
        self.status = f"새 판 {asset['tag']} 을 받았습니다 — 다음에 켤 때 바꿉니다"
        if fresh:
            logger.warning("[업데이트] %s (지금 바꾸려면 화면의 [지금 바꾸기])", self.status)
            events.note(events.update_downloaded(asset["tag"]))
        return self.ready

    def check_now(self):
        """[업데이트 확인] — 한 시간을 기다리지 않고 바로 (뒤 스레드가 한다). 꺼져 있으면 False."""
        if not self.enabled():
            self.status = "자동 업데이트 꺼짐"
            return False
        self.start()
        self._wake.set()
        return True

    # -- 지금 바꾸기 (화면 버튼) -------------------------------------------------------
    def apply_problem(self):
        """지금 바꿀 수 없는 까닭 — 'applying' · 'downloading' · 'no_update' · 'busy'. 바꿀 수 있으면 None."""
        if self._applying:
            return "applying"
        if self.downloading:
            return "downloading"
        if not self.ready:
            return "no_update"
        if not self.is_idle():
            return "busy"
        return None

    def apply_now(self, wait=IDLE_WAIT):
        """받아 둔 판으로 지금 바꾼다. 못 하면 그 까닭(apply_problem), 시작했으면 None — 뒤 스레드가 지문을 다시 보고
        교체 스크립트를 띄운 뒤 quit_app() 을 부른다."""
        problem = self.apply_problem()
        if problem:
            return problem
        self._applying = True
        self.status = f"{self.ready['tag']} 로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다"
        self._apply_thread = threading.Thread(target=self._swap, args=(dict(self.ready), wait),
                                              daemon=True, name="update-apply")
        self._apply_thread.start()
        return None

    def _swap(self, ready, wait):
        launched = False
        try:
            deadline = self.clock() + wait
            while not self.is_idle() and self.clock() < deadline:
                time.sleep(0.5)
            if not self.is_idle():
                self.status = "인쇄 중이라 바꾸지 않았습니다 — 인쇄가 끝난 뒤 다시 누르세요"
                return
            if not matches(ready["path"], int(ready.get("size") or 0), ready["sha256"].lower()):
                self.status = f"받아 둔 {ready['tag']} 의 지문이 맞지 않아 버렸습니다 — 다시 받습니다"
                logger.warning("[업데이트] %s", self.status)
                discard_pending(self.exe)
                self.ready = None
                self._wake.set()
                return
            launch_swap(self.exe, ready["path"])
            launched = True
            logger.warning("[업데이트] %s 로 바꾸려고 프로그램을 다시 켭니다", ready["tag"])
            events.note(events.update_swapping(ready["tag"]))
            self.quit_app()
        except Exception as e:
            self.status = f"바꾸지 못했습니다: {e}"
            logger.exception("[업데이트] 바꾸지 못했습니다")
        finally:
            if not launched:
                self._applying = False

    # -- 뒤에서 돌기 -----------------------------------------------------------------
    def start(self):
        if not self.enabled() or (self._thread and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="updater")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _loop(self):
        """켜고 first_check 뒤 한 번, 그 뒤로 check_every 마다. check_now 가 깨우면 바로. 바꾸지는 않는다."""
        try:
            self.load_ready()
        except Exception:
            logger.exception("[업데이트] 받아 둔 판을 읽지 못했습니다")
        timeout = self.first_check
        while not self._stop.is_set():
            self._wake.wait(timeout)
            if self._stop.is_set():
                return
            self._wake.clear()
            try:
                self.check_once()
            except Exception:
                logger.exception("[업데이트] 새 판을 확인하지 못했습니다")
            timeout = self.check_every


def summary(snap, enabled=True):
    """화면에 보일 한 줄 — 지금 판 · 새 판 · 받는 중. snap 은 Updater.snapshot()."""
    base = f"v{snap.get('version') or VERSION}"
    latest, ready = snap.get("latest"), snap.get("ready")
    if snap.get("downloading"):
        return f"{base} · 새 판 {latest or ''} 받는 중".replace("  ", " ")
    if ready:
        return f"{base} · 새 판 {ready} 받아 둠"
    if not enabled:
        return f"{base} · 자동 업데이트 꺼짐"
    if snap.get("checked_at"):
        return f"{base} · 새 판 {latest} 있음 (못 받음)" if latest and is_newer(latest) else f"{base} · 최신 판"
    return base
