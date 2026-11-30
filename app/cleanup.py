# -*- coding: utf-8 -*-
"""옛 판이 풀어 둔 프로그램 폴더 정리 — %LOCALAPPDATA%\\KogongjangPrinter\\<판> (예: 1.0.2.0).

exe 는 켤 때 그 판의 파일을 이 폴더에 풀어 두고 다음부터 다시 쓴다 (두 번째 실행이 빠른 까닭 — build_release.py 의
--onefile-tempdir-spec). 판을 바꿔도 옛 폴더는 남아 판마다 120~130MB 씩 쌓였다 (개발 PC 에 12개 1.5GB, 2026-10-27).
같은 KogongjangPrinter 폴더 안의 설정 · 인쇄 기록 · 로그는 이름이 판 번호가 아니라 건드리지 않는다 — 판 번호 이름의 폴더만.

1.0.1 까지는 원래 코어닷프린터와 같은 %LOCALAPPDATA%\\CoreDotPrinter 에 풀었다. 그 폴더는 남의 것(원래 코어닷프린터 2.x)이기도
해서 판 번호 폴더를 다 지우지 않는다 — 이 프로그램이 풀어 둔 판(LEGACY_OWN_VERSIONS: 0.0.9 · 1.0.0 · 1.0.1)의 폴더만 지운다.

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

from . import APP_DIR_NAME, LEGACY_APP_DIR_NAME, VERSION

logger = logging.getLogger(__name__)

#: 판 번호 이름 (Nuitka 의 {VERSION} — 2.10.9.0 처럼 넷, 옛 빌드는 셋일 수도)
VERSION_DIR = re.compile(r"^\d+(\.\d+){2,3}$")
#: 이름을 바꿔 둔 '지우는 중' 폴더
TRASH = ".deleting-"
#: 이 프로그램(코끼리공장 프린터)이 1.0.1 까지 %LOCALAPPDATA%\\CoreDotPrinter 에 풀어 둔 판 — 거기서는 이것만 지운다
LEGACY_OWN_VERSIONS = ("0.0.9", "1.0.0", "1.0.1")


def root():
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, APP_DIR_NAME) if base else None


def legacy_root():
    """1.0.1 까지 풀던 폴더 (원래 코어닷프린터와 같이 쓴다)."""
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, LEGACY_APP_DIR_NAME) if base else None


def legacy_own_names():
    """옛 폴더에서 지워도 되는 이름 — 이 프로그램의 옛 판 (2.10.x 처럼 원래 코어닷프린터의 판은 들지 않는다)."""
    names = set(LEGACY_OWN_VERSIONS)
    names.update(".".join((v.split(".") + ["0", "0", "0"])[:4]) for v in LEGACY_OWN_VERSIONS)
    return names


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


def clean(base=None, keep=None, only=None):
    """옛 판 폴더를 지운다. (지운 판 이름 목록, 지운 바이트) — 실패한 것은 조용히 다음 번으로.
    only: 주면 이 이름들만 지운다 (옛 폴더 CoreDotPrinter — 남의 판은 두고 이 프로그램의 옛 판만)."""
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
            if only is None or name[len(TRASH):].rsplit("-", 1)[0] in only:
                shutil.rmtree(path, ignore_errors=True)   # 지난번에 지우다 남은 것
            continue
        if not VERSION_DIR.match(name) or name in keep or (only is not None and name not in only):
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
            legacy = legacy_root()
            if legacy and os.path.isdir(legacy):   # 1.0.1 까지 풀어 둔 이 프로그램의 판 — 남의 판(원래 코어닷프린터)은 그대로
                more, more_freed = clean(legacy, keep=set(), only=legacy_own_names())
                removed, freed = removed + more, freed + more_freed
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
