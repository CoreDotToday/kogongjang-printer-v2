# -*- coding: utf-8 -*-
"""config.json 로드/저장 일원화. 스레드 안전(Lock)."""
import json
import logging
import os
import sys
import tempfile
import threading

from . import DEFAULT_PORT, PORT_MIN, PORT_MAX
from . import secret

logger = logging.getLogger(__name__)

# 감추는 값 — 윈도우 DPAPI(이 PC 범위, app/secret.py). 다른 PC 로 옮긴 config.json 에서는 빈칸으로 읽힌다
SECRET_KEYS = ("central_join_key",)
SECRET_MAPS = {"central_tokens": "token"}   # 중앙마다 {id: {token, host, url}} — 그 안의 token


def _conceal(key, value, fn):
    if key in SECRET_KEYS:
        return fn(value)
    if key in SECRET_MAPS and isinstance(value, dict):
        field = SECRET_MAPS[key]
        return {k: ({**v, field: fn(v.get(field))} if isinstance(v, dict) and field in v else v)
                for k, v in value.items()}
    return value


def default_config_path():
    """exe 또는 스크립트와 같은 디렉토리의 config.json 경로."""
    return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "config.json")


class Config:
    def __init__(self, path=None):
        self.path = path or default_config_path()
        self._lock = threading.Lock()
        self._data = self._load()
        self._conceal_plain()

    def _conceal_plain(self):
        """평문 비밀(손으로 적어 넣은 연결 키 등)을 감춰 다시 저장한다 (한 번)."""
        if not secret.available():
            return
        with self._lock:
            changed = False
            for key in (*SECRET_KEYS, *SECRET_MAPS):
                if key in self._data:
                    hidden = _conceal(key, self._data[key], secret.protect)
                    if hidden != self._data[key]:
                        self._data[key] = hidden
                        changed = True
            if changed:
                self._save_locked()

    def _load(self):
        try:
            # utf-8-sig — 메모장으로 고쳐 저장하면 BOM 이 붙는다. 예전엔 json 이 그걸 '깨진 파일' 로 보고 .bad 로 옮겨
            # 프린터 줄 · 용지 · 토큰 · 기기 ID 를 통째로 잃었다 (중앙은 새 PC '-2' 로 받아 프린터 지정이 풀림)
            with open(self.path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
            logger.warning("config.json 최상위가 객체가 아니어서 무시합니다: %r", type(data).__name__)
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("config.json 로드 실패: %s — 깨진 파일은 .bad 로 옮깁니다", e)
            # 그대로 두면 곧 빈 설정으로 덮여 기기 ID 가 바뀐다 → 중앙이 이 PC 를 'PC-2' 로 받아 프린터 지정이 풀린다
            try:
                os.replace(self.path, self.path + ".bad")
            except OSError:
                pass
        return {}

    def get(self, key, default=None):
        with self._lock:
            if key not in self._data:
                return default
            return _conceal(key, self._data[key], secret.unprotect)

    def set(self, key, value):
        """값을 설정하고 즉시 디스크에 저장한다. 비밀(SECRET_KEYS · SECRET_MAPS)은 감춰서."""
        with self._lock:
            self._data[key] = _conceal(key, value, secret.protect)
            self._save_locked()

    def _save_locked(self):
        """임시 파일에 쓴 뒤 os.replace — 전원 차단 중에도 반쯤 쓰인 파일이 남지 않는다."""
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(
                dir=os.path.dirname(self.path) or ".", prefix="config.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        except Exception as e:
            logger.warning("config.json 저장 실패: %s", e)
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    @property
    def port(self):
        """검증된 포트 값. 범위 밖/비정수면 DEFAULT_PORT."""
        try:
            value = int(self.get("port", DEFAULT_PORT))
            if PORT_MIN <= value <= PORT_MAX:
                return value
        except (TypeError, ValueError):
            pass
        return DEFAULT_PORT


_instance = None
_instance_lock = threading.Lock()


def get_config():
    """공유 Config 싱글턴 (GUI·API가 동일 인스턴스 사용)."""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Config()
        return _instance
