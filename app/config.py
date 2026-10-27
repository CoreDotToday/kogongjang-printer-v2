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
from . import safefile

logger = logging.getLogger(__name__)

# 감추는 값 — 윈도우 DPAPI(이 PC 범위, app/secret.py). 다른 PC 로 옮긴 config.json 에서는 빈칸으로 읽힌다
SECRET_KEYS = ("central_join_key",)
SECRET_MAPS = {"central_tokens": "token"}   # 중앙마다 {id: {token, host, url}} — 그 안의 token
# 대신 자리(LOCALAPPDATA)의 설정에 적는 '어느 exe 의 설정인가' (exe 옆 config.json 경로) — 읽을 때 뗀다
HOME_KEY = "_config_home"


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


def fallback_config_path():
    """exe 옆에 쓸 수 없을 때 설정을 두는 곳 — %LOCALAPPDATA%\\CoreDotPrinter\\config.json (LOCALAPPDATA 가 없으면 None).

    exe 를 둔 폴더에 쓰기가 막힌 PC 가 있다 — 디펜더의 '제어된 폴더 액세스'(바탕 화면 · 문서 폴더), 쓰기 권한이 없는 폴더,
    압축 파일 안에서 바로 연 exe(윈도우가 임시 폴더에 풀었다가 지운다). 예전엔 저장이 로그 한 줄만 남기고 실패해, 껐다 켜면
    윈도우 시작 시 자동 실행 · 키오스크 주소 · 크롬 시작 옵션이 모두 풀려 있었다 (현장 2026-10-27)."""
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "CoreDotPrinter", "config.json") if base else None


def _writable(folder):
    """정말 쓸 수 있는지 — 폴더가 있고 읽히는데 쓰기만 막힌 경우(제어된 폴더 액세스)가 있어 파일을 만들어 본다 (ledger 와 같은 방식)."""
    try:
        os.makedirs(folder, exist_ok=True)
        fd, tmp = safefile.new_temp(folder, "probe.")
        os.close(fd)
        os.remove(tmp)
        return True
    except OSError:
        return False


def _volatile(path):
    """임시 폴더 안인지 — 압축 파일 안의 exe 를 바로 열면 윈도우가 임시 폴더에 풀어 연다. 거기 쓴 설정은 곧 지워진다."""
    try:
        tmp = os.path.normcase(os.path.realpath(tempfile.gettempdir()))
        here = os.path.normcase(os.path.realpath(os.path.dirname(os.path.abspath(path))))
        return os.path.commonpath([tmp, here]) == tmp
    except (ValueError, OSError):   # 다른 드라이브 등
        return False


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class Config:
    """설정 하나. `path` 는 이 프로그램의 자리(exe 옆 config.json) — 보낼 줄 폴더 · 중앙 데이터 폴더 · 방화벽 확인이 이 자리를
    기준으로 고른다. 실제로 읽고 쓰는 파일은 `file` — 보통 `path` 와 같고, exe 옆에 쓸 수 없으면 대신 자리(fallback)."""

    def __init__(self, path=None, fallback=None):
        if path is None:
            path, fallback = default_config_path(), fallback_config_path()
        self.path = path
        self._fallback = fallback
        self._lock = threading.Lock()
        self.file, source = self._choose()
        self._data = self._load(source)
        if not _same(source, self.file):
            # 다른 자리에 저장된 설정을 이어받았다 — 바로 이 자리에 써 둔다 (다음에 켤 때도 같은 것을 읽게)
            with self._lock:
                self._save_locked()
        if not _same(self.file, self.path):
            logger.warning("설정을 이 프로그램 폴더(%s)에 저장할 수 없어 %s 에 저장합니다",
                           os.path.dirname(self.path), self.file)
        self._conceal_plain()

    def _choose(self):
        """(쓸 파일, 읽을 파일). 쓸 파일은 exe 옆 — 거기 쓸 수 없거나 임시 폴더면 대신 자리."""
        home, alt = self.path, self._fallback
        if not alt or _same(alt, home):
            return home, home
        if _volatile(home) or not _writable(os.path.dirname(os.path.abspath(home))):
            # 처음 옮길 때는 exe 옆의 설정(읽히면)을 이어받는다
            return alt, (alt if os.path.isfile(alt) else home)
        # exe 옆에 쓸 수 있다 — 막혔던 동안 대신 자리에 쌓인 '이 exe 의' 설정이 더 새것이면 이어받는다.
        # 다른 폴더의 exe(시험용 사본 등)가 대신 자리에 남긴 설정은 읽지 않는다 — 대신 자리는 PC 에 하나다
        if os.path.isfile(alt) and _mtime(alt) > _mtime(home) and self._left_by_me(alt):
            return home, alt
        return home, home

    def _left_by_me(self, alt):
        try:
            with open(alt, "r", encoding="utf-8-sig") as f:
                owner = json.load(f).get(HOME_KEY)
        except Exception:
            return False
        return isinstance(owner, str) and _same(owner, self.path)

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

    def _load(self, path):
        try:
            # utf-8-sig — 메모장으로 고쳐 저장하면 BOM 이 붙는다. 예전엔 json 이 그걸 '깨진 파일' 로 보고 .bad 로 옮겨
            # 프린터 줄 · 용지 · 토큰 · 기기 ID 를 통째로 잃었다 (중앙은 새 PC '-2' 로 받아 프린터 지정이 풀림)
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.pop(HOME_KEY, None)
                return data
            logger.warning("config.json 최상위가 객체가 아니어서 무시합니다: %r", type(data).__name__)
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("config.json 로드 실패: %s — 깨진 파일은 .bad 로 옮깁니다", e)
            # 그대로 두면 곧 빈 설정으로 덮여 기기 ID 가 바뀐다 → 중앙이 이 PC 를 'PC-2' 로 받아 프린터 지정이 풀린다
            try:
                os.replace(path, path + ".bad")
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
        """임시 파일에 쓴 뒤 os.replace — 전원 차단 중에도 반쯤 쓰인 파일이 남지 않는다.
        켜 둔 사이에 exe 옆 쓰기가 막히면(제어된 폴더 액세스를 켬 등) 대신 자리로 옮겨 저장한다."""
        if self._write(self.file):
            return
        alt = self._fallback
        if alt and not _same(alt, self.file) and self._write(alt):
            logger.warning("설정을 %s 에 저장할 수 없어 %s 에 저장합니다", self.file, alt)
            self.file = alt

    def _write(self, target):
        tmp_path = None
        try:
            folder = os.path.dirname(target) or "."
            if not _same(target, self.path):
                os.makedirs(folder, exist_ok=True)   # 대신 자리(LOCALAPPDATA\CoreDotPrinter)는 처음엔 없다
            data = self._data if _same(target, self.path) else {**self._data, HOME_KEY: os.path.abspath(self.path)}
            fd, tmp_path = safefile.new_temp(folder, "config.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
            return True
        except Exception as e:
            logger.warning("config.json 저장 실패 (%s): %s", target, e)
            return False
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
