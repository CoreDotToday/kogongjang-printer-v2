# -*- coding: utf-8 -*-
"""옛 판이 풀어 둔 프로그램 폴더 정리 — %LOCALAPPDATA%\\CoreDotPrinter\\<판> (예: 2.10.8.0).

exe 는 켤 때 그 판의 파일을 이 폴더에 풀어 두고 다음부터 다시 쓴다 (두 번째 실행이 빠른 까닭 — build_release.py 의
--onefile-tempdir-spec). 판을 바꿔도 옛 폴더는 남아 판마다 120~130MB 씩 쌓였다 (개발 PC 에 12개 1.5GB, 2026-10-27).
같은 CoreDotPrinter 폴더 안의 설정 · 보낼 줄 · 기록은 이름이 판 번호가 아니라 건드리지 않는다 — 판 번호 이름의 폴더만.

지우지 않는 것: 지금 켜진 판의 폴더, 그리고 이름이 바뀌지 않는 폴더(다른 프로그램이 그 안의 파일을 쥐고 있음). 이름을 먼저
바꾼 뒤 지우므로 지우다 멈춰도 그 판의 폴더는 이미 없다 — 그 판을 다시 켜면 처음처럼 새로 푼다 (반쯤 지운 폴더로 켜지지 않는다).
남은 '지우는 중' 폴더는 다음에 켤 때 마저 지운다. 개발(소스) 실행에서는 하지 않는다.
"""
import logging
import os
import re
import shutil
import sys
import threading
import uuid

from . import VERSION

logger = logging.getLogger(__name__)

#: 판 번호 이름 (Nuitka 의 {VERSION} — 2.10.9.0 처럼 넷, 옛 빌드는 셋일 수도)
VERSION_DIR = re.compile(r"^\d+(\.\d+){2,3}$")
#: 이름을 바꿔 둔 '지우는 중' 폴더
TRASH = ".deleting-"


def root():
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "CoreDotPrinter") if base else None


def current_names():
    """지금 켜진 판의 폴더 이름 — 판 번호로, 그리고 이 파일이 풀려 있는 곳으로 (둘 다 남긴다)."""
    names = {".".join((VERSION.split(".") + ["0", "0", "0"])[:4]), VERSION}
    base = root()
    if base:
        for here in (sys.executable, __file__):
            try:
                rel = os.path.relpath(os.path.abspath(here), base)
            except ValueError:   # 다른 드라이브
                continue
            if not rel.startswith(".."):
                names.add(rel.split(os.sep)[0])
    return names


def frozen():
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def size_of(folder):
    total = 0
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def clean(base=None, keep=None):
    """옛 판 폴더를 지운다. (지운 판 이름 목록, 지운 바이트) — 실패한 것은 조용히 다음 번으로."""
    base = base or root()
    keep = set(keep if keep is not None else current_names())
    removed, freed = [], 0
    if not base or not os.path.isdir(base):
        return removed, freed
    try:
        names = os.listdir(base)
    except OSError:
        return removed, freed
    for name in sorted(names):
        path = os.path.join(base, name)
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        if name.startswith(TRASH):
            shutil.rmtree(path, ignore_errors=True)   # 지난번에 지우다 남은 것
            continue
        if not VERSION_DIR.match(name) or name in keep:
            continue
        size = size_of(path)
        trash = os.path.join(base, f"{TRASH}{name}-{uuid.uuid4().hex[:6]}")
        try:
            os.rename(path, trash)   # 그 판이 켜져 있으면(파일을 쥐고 있으면) 바뀌지 않는다 — 건드리지 않는다
        except OSError as exc:
            logger.debug("옛 판 폴더 %s 를 지우지 않습니다 (쓰는 중): %s", name, exc)
            continue
        shutil.rmtree(trash, ignore_errors=True)
        removed.append(name)
        freed += size
    return removed, freed


def start(on_done=None):
    """켤 때 뒤에서 한 번 — 개발(소스) 실행이면 하지 않는다."""
    if not frozen():
        return None

    def work():
        try:
            removed, freed = clean()
        except Exception:
            logger.exception("옛 판 폴더 정리 실패")
            return
        if removed:
            logger.info("옛 판 폴더 %d개를 지웠습니다 (%s) — %.0fMB", len(removed), ", ".join(removed), freed / 1e6)
        if on_done:
            on_done(removed, freed)

    thread = threading.Thread(target=work, daemon=True, name="old-version-cleanup")
    thread.start()
    return thread
