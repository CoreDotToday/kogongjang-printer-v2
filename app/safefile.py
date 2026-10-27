# -*- coding: utf-8 -*-
"""쓰기가 막힌 폴더에서 멈추지 않는 임시 파일 만들기.

tempfile.mkstemp(dir=...) 는 윈도우에서 쓰기가 거부된 폴더(디펜더의 '제어된 폴더 액세스', 권한)를 만나면 PermissionError 를
'같은 이름의 폴더가 있음' 으로 보고 다시 시도한다 — os.access 가 읽기 전용 속성만 보아 늘 '쓸 수 있음' 이라 답하므로
사실상 끝없이(TMP_MAX 번) 돌아 그 자리에서 멈췄다 (파이썬 3.12, 2026-10-27 확인). 여기서는 이름이 겹칠 때만 몇 번 더 하고,
쓰기 거부는 곧바로 PermissionError 로 돌려준다.
"""
import os
import secrets

_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
_TRIES = 16


def new_temp(folder, prefix, suffix=".tmp"):
    """folder 에 새 파일 하나를 만들어 (fd, 경로) — tempfile.mkstemp 와 같은 모양."""
    for _ in range(_TRIES):
        path = os.path.join(folder, f"{prefix}{secrets.token_hex(6)}{suffix}")
        try:
            return os.open(path, _FLAGS, 0o600), path
        except FileExistsError:
            continue
    raise FileExistsError(f"임시 파일 이름을 {_TRIES}번 모두 쓰고 있습니다: {folder}")
