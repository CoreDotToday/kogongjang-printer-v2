# -*- coding: utf-8 -*-
"""자동 업데이트 — 공개 릴리스 저장소에 새 판 exe 를 올리면 키오스크 PC 가 손님이 없을 때 저절로 바꾼다 (2026-11-27).

코어닷 관리센터(CoreDotToday/coredot-setup)의 코어닷프린터 업데이트를 이 프로그램 안으로 옮긴 것이다:

1. 확인: 켜고 FIRST_CHECK 뒤, 그 뒤로 CHECK_EVERY 마다 `GET api.github.com/repos/<저장소>/releases/latest`.
   이름이 'CoreDotPrinter' 로 시작하는 .exe 자산 하나를 고른다. 판 번호(태그)가 지금(VERSION)보다 높을 때만.
2. 받기: 실행 중인 exe 옆에 `.download` 로 받고 크기 · SHA256 이 GitHub 이 준 값(digest)과 같은지 본다. 다르면 버린다.
   지문이 없는 자산은 받지 않는다 (무엇이 왔는지 확인할 수 없다).
3. 기다리기: 이 프로그램의 인쇄 큐가 비어 있고 마지막 인쇄 뒤 IDLE_SECONDS 가 지났을 때만 바꾼다 — 손님 중간에 꺼지지 않게.
4. 바꾸기: 작은 교체 스크립트(.cmd)를 띄우고 이 프로그램을 끈다. 스크립트는 이 프로그램(과 onefile 바깥 exe)이 끝나기를
   기다렸다가 exe → .bak, .download → exe 로 바꾸고 `--after-update` 로 다시 켠다. 못 바꾸면 .bak 을 되돌리고 옛 판을 켠다.
   같은 자리 · 같은 이름이라 윈도우 자동 실행 등록이 그대로다.

바꾸지 않는 것: 설정(%LOCALAPPDATA%\\CoreDotPrinter\\config.json — 프린터 줄 · 지점 이름 · 기기 ID 등)과 인쇄 기록 · 장수
(같은 폴더의 printed\\) 는 exe 와 따로 있어 그대로다. 그래서 관리자 화면에서도 같은 지점 · 같은 통계로 이어진다.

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

from . import VERSION

logger = logging.getLogger(__name__)

#: 새 판 exe 를 올리는 공개 릴리스 저장소 ("소유자/이름"). 설정 update_repo 가 있으면 그쪽이 먼저.
UPDATE_REPO = "CoreDotToday/kogongjang-printer-v2"
KEY_REPO = "update_repo"
KEY_ENABLED = "auto_update"
ASSET_PREFIX = "CoreDotPrinter"
FIRST_CHECK = 120.0
CHECK_EVERY = 3 * 3600.0
IDLE_SECONDS = 600.0
IDLE_POLL = 60.0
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


def pick_asset(release):
    """릴리스 JSON → {tag, url, size, sha256, name, notes} 또는 None (쓸 exe 가 없거나 지문이 없음)."""
    tag = release.get("tag_name") or ""
    for a in release.get("assets") or []:
        name = a.get("name") or ""
        if not (name.lower().startswith(ASSET_PREFIX.lower()) and name.lower().endswith(".exe")):
            continue
        digest = a.get("digest") or ""
        if not digest.lower().startswith("sha256:"):
            logger.warning("[업데이트] %s 의 %s 에 지문(SHA256)이 없어 받지 않습니다", tag, name)
            return None
        return {"tag": tag, "url": a.get("browser_download_url") or "", "size": int(a.get("size") or 0),
                "sha256": digest[7:].lower(), "name": name, "notes": release.get("body") or ""}
    return None


def fetch_latest(repo, opener=urllib.request.urlopen):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"User-Agent": "CoreDotPrinter-updater", "Accept": "application/vnd.github+json"})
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
    req = urllib.request.Request(asset["url"], headers={"User-Agent": "CoreDotPrinter-updater"})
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
    (apply_if_idle — 예전 DETACHED_PROCESS 는 tasklist · find 마다 새 콘솔 창을 띄웠다)."""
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


class Updater:
    """뒤에서 새 판을 확인 · 받고, 손님이 없을 때 바꾼다. 윈도우 · exe 실행일 때만 실제로 바꾼다."""

    def __init__(self, config, is_idle, quit_app, opener=urllib.request.urlopen, clock=time.monotonic,
                 exe=None, enabled=None):
        """is_idle() → 지금 바꿔도 되는가. quit_app() → 이 프로그램을 끈다 (GUI 스레드에서 정리하고 닫기)."""
        self.config = config
        self.is_idle = is_idle
        self.quit_app = quit_app
        self.opener = opener
        self.clock = clock
        self.exe = exe or exe_path()
        self._enabled = enabled
        self.ready = None          # 받아서 확인을 마친 새 판 {tag, path, ...}
        self.status = ""           # 화면 · /status 에 보일 한 줄
        self._stop = threading.Event()
        self._thread = None

    def repo(self):
        value = self.config.get(KEY_REPO, "") if self.config else ""
        return (value if isinstance(value, str) and value.strip() else UPDATE_REPO).strip()

    def enabled(self):
        if self._enabled is not None:
            return self._enabled
        return os.name == "nt" and frozen() and bool(self.repo()) and self.config.get(KEY_ENABLED, True) is not False

    def check_once(self):
        """새 판을 확인하고 있으면 받아 둔다. 받아 둔 판(dict) 또는 None."""
        if not self.enabled():
            return None
        try:
            asset = pick_asset(fetch_latest(self.repo(), self.opener))
        except Exception as e:
            self.status = f"업데이트 확인 실패: {e}"
            logger.warning("[업데이트] 새 판을 확인하지 못했습니다: %s", e)
            return None
        if asset is None or not is_newer(asset["tag"]):
            self.status = f"최신 판입니다 (v{VERSION})"
            return None
        dest = self.exe + ".download"
        try:
            download(asset, dest, self.opener)
        except Exception as e:
            self.status = f"새 판({asset['tag']})을 받지 못했습니다: {e}"
            logger.warning("[업데이트] %s", self.status)
            return None
        self.ready = {**asset, "path": dest}
        self.status = f"새 판 {asset['tag']} 을 받았습니다 — 손님이 없을 때 바꿉니다"
        logger.warning("[업데이트] %s", self.status)
        return self.ready

    def apply_if_idle(self):
        """받아 둔 판이 있고 지금 한가하면 교체 스크립트를 띄우고 프로그램을 끈다. 띄웠으면 True."""
        if not self.ready or not self.is_idle():
            return False
        pids = [os.getpid()]
        parent = os.environ.get("NUITKA_ONEFILE_PARENT")
        if parent and parent.isdigit():
            pids.append(int(parent))   # onefile 바깥 exe 도 끝나야 exe 를 바꿀 수 있다
        log_path = os.path.join(tempfile.gettempdir(), "CoreDotPrinter-update.log")
        script = os.path.join(tempfile.gettempdir(), f"CoreDotPrinter-update-{os.getpid()}.cmd")
        with open(script, "w", encoding="utf-8", newline="") as f:
            f.write(swap_script(self.exe, self.ready["path"], pids, log_path))
        # 숨긴 콘솔 하나에서 돈다 — DETACHED_PROCESS 를 같이 주면 CREATE_NO_WINDOW 가 무시되어 콘솔이 없고,
        # 스크립트가 부르는 tasklist · findstr · ping 이 저마다 새 창을 띄운다(2026-11-30 현장).
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(["cmd.exe", "/c", script], creationflags=flags, close_fds=True)
        logger.warning("[업데이트] %s 로 바꾸려고 프로그램을 다시 켭니다", self.ready["tag"])
        self.quit_app()
        return True

    def start(self):
        if not self.enabled() or (self._thread and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="updater")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        if self._stop.wait(FIRST_CHECK):
            return
        next_check = self.clock()
        while not self._stop.is_set():
            if self.clock() >= next_check:
                self.check_once()
                next_check = self.clock() + CHECK_EVERY
            try:
                if self.apply_if_idle():
                    return
            except Exception:
                logger.exception("[업데이트] 바꾸지 못했습니다")
            self._stop.wait(IDLE_POLL)
