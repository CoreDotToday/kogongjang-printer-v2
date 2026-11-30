# -*- coding: utf-8 -*-
"""이 PC 에서 받은 인쇄의 열쇠(job_key) 기록 — 프로그램을 다시 켜도 같은 열쇠를 두 번 뽑지 않게.

키오스크 사이트는 인쇄마다 열쇠(job_key)를 붙이고, 답을 못 받으면 같은 열쇠로 다시 보내거나 열쇠로 상태를 묻는다
(`/print-jobs/by-key/<열쇠>`). 같은 실행 안에서는 Once(메모리, 10분)가 막지만, 프로그램이 다시 켜지면 잊는다.
그래서 받은 열쇠를 디스크에 하루 남긴다 — 열쇠마다 작은 JSON 한 개 (그림은 남기지 않는다).

중앙제어를 뺀 판(2026-11-27)에서 예전 보낼 줄(app/outbox.py) · 기록 폴더(app/ledger.py)가 하던 일 가운데 이 PC 에서 뽑은
장의 기록만 남긴 것이다. 예전 판이 남긴 기록은 옮겨 오지 않는다.
"""
import hashlib
import json
import logging
import os
import tempfile
import threading
import time

from . import APP_DIR_NAME, safefile

logger = logging.getLogger(__name__)

KEEP_SECONDS = 24 * 3600
FOLDER_NAME = "printed"


def _name(key):
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


def _probe_write(folder):
    """정말 쓸 수 있는지 — 폴더는 있는데 쓰기만 막힌 경우(OneDrive 잠금 · 제어된 폴더 액세스)를 가린다."""
    os.makedirs(folder, exist_ok=True)
    fd, tmp = safefile.new_temp(folder, "probe.")
    os.close(fd)
    os.remove(tmp)


def candidates(config_path):
    """기록 폴더 후보 — 설정 옆 → LOCALAPPDATA → 임시 폴더."""
    places = [os.path.dirname(config_path)] if isinstance(config_path, str) and config_path else []
    if os.environ.get("LOCALAPPDATA"):
        places.append(os.path.join(os.environ["LOCALAPPDATA"], APP_DIR_NAME))
    places.append(tempfile.gettempdir())
    folders = []
    for base in places:
        folder = os.path.join(base, FOLDER_NAME)
        if all(os.path.normcase(os.path.abspath(folder)) != os.path.normcase(os.path.abspath(f)) for f in folders):
            folders.append(folder)
    return folders


def folder_for(config):
    """설정 → 기록 폴더 (처음 쓸 수 있는 후보). 시험의 가짜 설정(경로 없음)이면 임시 폴더."""
    file = getattr(config, "file", None) or getattr(config, "path", None)
    folders = candidates(file if isinstance(file, str) else None)
    for i, folder in enumerate(folders):
        try:
            _probe_write(folder)
            return folder
        except OSError as exc:
            if i == len(folders) - 1:
                raise
            logger.warning("인쇄 기록 폴더를 쓸 수 없습니다 (%s: %s) — 다른 곳에 둡니다", folder, exc)
    raise OSError("인쇄 기록 폴더를 쓸 수 없습니다")


class Printed:
    """열쇠 → 기록 {key, state, local_job, filename, created}. state 는 지금은 늘 'local' (이 PC 에서 뽑음)."""

    def __init__(self, folder, clock=time.time):
        self.folder = folder
        self.clock = clock
        self._lock = threading.Lock()
        self._items = {}
        os.makedirs(folder, exist_ok=True)
        for fname in os.listdir(folder):
            if not fname.endswith(".json"):
                continue
            try:
                with open(os.path.join(folder, fname), "r", encoding="utf-8-sig") as f:
                    meta = json.load(f)
                if isinstance(meta, dict) and meta.get("key"):
                    self._items[meta["key"]] = meta
            except (OSError, ValueError):
                continue
        self._forget_old()

    def _path(self, key):
        return os.path.join(self.folder, _name(key) + ".json")

    def _forget_old(self):
        now = self.clock()
        for key, meta in list(self._items.items()):
            created = meta.get("created")
            if now - (float(created) if isinstance(created, (int, float)) else now) > KEEP_SECONDS:
                try:
                    os.remove(self._path(key))
                except OSError:
                    pass
                del self._items[key]

    def _save(self, meta):
        fd, tmp = safefile.new_temp(self.folder, "item.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._path(meta["key"]))
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def note(self, key, meta):
        """기록을 남긴다 (이미 있으면 그대로). 디스크에 못 써도 이번 실행 동안은 기억한다."""
        with self._lock:
            self._forget_old()
            if key in self._items:
                return dict(self._items[key])
            meta = {**meta, "key": key, "created": self.clock()}
            try:
                self._save(meta)
            except OSError as e:
                logger.warning("[인쇄 기록] 기록을 남기지 못했습니다: %s", e)
            self._items[key] = meta
            return dict(meta)

    def get(self, key):
        with self._lock:
            meta = self._items.get(key)
            return dict(meta) if meta else None
