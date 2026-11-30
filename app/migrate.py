# -*- coding: utf-8 -*-
"""예전 폴더의 설정 옮겨 오기 (1.0.2) — %LOCALAPPDATA%\\CoreDotPrinter → %LOCALAPPDATA%\\KogongjangPrinter.

1.0.1 까지 이 프로그램은 원래 코어닷프린터와 같은 폴더(CoreDotPrinter)에 설정 · 인쇄 기록을 두었다. 그래서 한 PC 에 둘이
있으면 설정 파일을 같이 써 기기 ID 가 섞였다. 1.0.2 부터는 이 프로그램만의 폴더(KogongjangPrinter)를 쓴다.

처음 한 번만 — 새 폴더에 config.json 이 없고 옛 폴더에 있으면 복사해 온다. 기기 ID · 지점 이름 · 키오스크 주소 · 프린터 줄이
그대로 이어진다. 인쇄 기록 폴더(printed — 같은 열쇠를 두 번 뽑지 않게 · 날짜별 장수)도 함께. config.json 은 맨 나중에 놓는다
— 가운데서 멈추면 다음에 켤 때 다시 한다.

옛 폴더는 지우지도 고치지도 않는다 — 같은 PC 에 원래 코어닷프린터가 있으면 그 프로그램이 계속 쓴다. 복사한 뒤로는 새 폴더만 쓴다.
로그(logs)와 풀어 둔 프로그램 파일(<판> 폴더)은 옮기지 않는다. 새 PC 는 옛 폴더가 없으니 아무것도 하지 않는다.
"""
import logging
import os
import shutil

from . import APP_DIR_NAME, LEGACY_APP_DIR_NAME

logger = logging.getLogger(__name__)

CONFIG_NAME = "config.json"
#: config.json 과 함께 옮길 폴더 — 인쇄 열쇠 기록 · 날짜별 장수 (app/printed.py · app/printcount.py)
COPY_DIRS = ("printed",)


def folders(localappdata=None):
    """(새 폴더, 옛 폴더). LOCALAPPDATA 가 없으면 (None, None)."""
    base = localappdata if localappdata is not None else os.environ.get("LOCALAPPDATA")
    if not base:
        return None, None
    return os.path.join(base, APP_DIR_NAME), os.path.join(base, LEGACY_APP_DIR_NAME)


def _copy_file(src, dst):
    """임시 이름으로 복사한 뒤 바꾼다 — 반쯤 복사된 config.json 이 남지 않게."""
    tmp = dst + ".copying"
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def _copy_tree(src, dst):
    """폴더를 복사한다. 새 폴더에 이미 있는 파일은 덮지 않는다. 못 읽은 파일은 넘긴다 (복사한 개수)."""
    copied = 0
    for dirpath, _dirs, files in os.walk(src):
        target = os.path.join(dst, os.path.relpath(dirpath, src))
        os.makedirs(target, exist_ok=True)
        for name in files:
            to = os.path.join(target, name)
            if os.path.exists(to):
                continue
            try:
                shutil.copy2(os.path.join(dirpath, name), to)
                copied += 1
            except OSError as exc:
                logger.warning("예전 기록 %s 를 복사하지 못했습니다: %s", name, exc)
    return copied


def run(localappdata=None):
    """옮겨 올 것이 있으면 복사하고 옛 폴더 경로를 돌려준다. 할 것이 없거나 못 했으면 None (실패는 로그만 — 켜는 걸 막지 않는다)."""
    new, old = folders(localappdata)
    if not new:
        return None
    new_config, old_config = os.path.join(new, CONFIG_NAME), os.path.join(old, CONFIG_NAME)
    if os.path.exists(new_config) or not os.path.isfile(old_config):
        return None
    try:
        os.makedirs(new, exist_ok=True)
        for name in COPY_DIRS:
            if os.path.isdir(os.path.join(old, name)):
                _copy_tree(os.path.join(old, name), os.path.join(new, name))
        _copy_file(old_config, new_config)   # 맨 나중에 — 이게 있으면 '옮겨 옴' 으로 본다
    except OSError as exc:
        logger.warning("예전 설정(%s)을 %s 로 복사하지 못했습니다: %s", old, new, exc)
        return None
    logger.info("예전 설정 %s 을 %s 로 복사해 왔습니다 (옛 폴더는 그대로)", old, new)
    return old
