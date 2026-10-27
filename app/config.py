# -*- coding: utf-8 -*-
"""config.json 로드/저장 일원화. 스레드 안전(Lock)."""
import json
import logging
import os
import re
import sys
import threading

from . import DEFAULT_PORT, PORT_MIN, PORT_MAX
from . import secret
from . import safefile

logger = logging.getLogger(__name__)

# 감추는 값 — 윈도우 DPAPI(이 PC 범위, app/secret.py). 다른 PC 로 옮긴 config.json 에서는 빈칸으로 읽힌다
SECRET_KEYS = ("central_join_key",)
SECRET_MAPS = {"central_tokens": "token"}   # 중앙마다 {id: {token, host, url}} — 그 안의 token
# 2.10.9 가 대신 자리(LOCALAPPDATA)의 설정에 적던 '어느 exe 의 설정인가' — 이제 쓰지 않고, 읽을 때 뗀다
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


def fixed_config_path():
    """설정을 두는 고정 자리 — %LOCALAPPDATA%\\CoreDotPrinter\\config.json (LOCALAPPDATA 가 없으면 None).

    2.10.10 부터 설정은 exe 가 어디 있든 여기에 둔다. 예전(≤2.10.9)엔 exe 옆 config.json 이라, 다운로드 폴더에서 켠 exe 를
    바탕 화면으로 옮기거나 새 판을 다른 폴더에서 켜면 빈 설정으로 시작했다 — 주소 · 자동 실행 · 프린터 줄이 풀리고, 기기 ID 가
    새로 생겨 중앙은 같은 PC 를 'PC-2' 로 받았다 (현장 2026-10-27). 사용자 폴더라 관리자 권한도, 디펜더의 '제어된 폴더
    액세스'(바탕 화면 · 문서) 보호도 걸리지 않는다 — exe 를 푼 폴더(…\\CoreDotPrinter\\<판>)와 같은 곳이다."""
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, "CoreDotPrinter", "config.json") if base else None


def earlier_config_paths():
    """고정 자리에 설정이 아직 없을 때(이 PC 에서 2.10.10 이상을 처음 켤 때) 이어받을 예전 설정 후보 — exe 옆 다음으로.
    자동 실행에 등록된 exe 의 폴더(지난번에 쓰던 exe), 바탕 화면, 다운로드. 있는 것 가운데 가장 나중에 저장된 것을 쓴다."""
    paths = []
    try:
        from . import autostart

        command = autostart.registered_command() or ""
    except Exception:   # 윈도우가 아님 · 레지스트리를 못 읽음
        command = ""
    quoted = re.findall(r'"([^"]+)"', command)
    exe = quoted[-1] if quoted else command.strip()
    if exe:
        paths.append(os.path.join(os.path.dirname(exe), "config.json"))
    profile = os.environ.get("USERPROFILE")
    if profile:
        paths += [os.path.join(profile, "Desktop", "config.json"), os.path.join(profile, "Downloads", "config.json")]
    return paths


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


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class Config:
    """설정 하나. 실제로 읽고 쓰는 파일은 `file` — 보통은 고정 자리(%LOCALAPPDATA%\\CoreDotPrinter\\config.json),
    경로를 정해 준 시험 · 고정 자리에 쓸 수 없는 PC 는 exe 옆. `path` 는 exe 옆 config.json 자리 그대로 — 중앙 데이터 폴더 ·
    방화벽 확인이 이 자리를 기준으로 고르고, 옛 판(≤2.10.9)의 설정 · 보낼 줄이 여기 남아 있다."""

    def __init__(self, path=None, fixed=None, earlier=None):
        if path is None:
            path, fixed = default_config_path(), fixed_config_path()
            earlier = earlier_config_paths if earlier is None else earlier
        self.path = path
        self._fixed = fixed
        self._earlier = earlier or (lambda: [])
        self._lock = threading.Lock()
        self.file, source = self._choose()
        #: 이번에 다른 자리에서 이어받은 설정 파일 (화면 로그에 한 줄) — 없으면 None
        self.imported = None
        self._data = self._load(source)
        if not _same(source, self.file):
            if os.path.isfile(source):
                self.imported = source
                logger.info("예전 설정 %s 을 이어받아 %s 에 둡니다", source, self.file)
            with self._lock:
                self._save_locked()   # 바로 이 자리에 써 둔다 — 다음에 켤 때는 여기서 읽는다
        self._conceal_plain()

    @property
    def beside_exe(self):
        """설정을 exe 옆에 두고 있는지 — 고정 자리에 쓸 수 없는 PC (경로를 정해 준 시험은 아님)."""
        return bool(self._fixed) and _same(self.file, self.path) and not _same(self._fixed, self.path)

    def _choose(self):
        """(쓸 파일, 읽을 파일). 쓸 파일은 고정 자리 — 거기 쓸 수 없으면 exe 옆 (예전처럼).
        읽을 파일은 고정 자리에 이미 있으면 그것, 처음이면 exe 옆 설정, 그것도 없으면 예전에 쓰던 다른 자리의 설정."""
        home, fixed = self.path, self._fixed
        if not fixed or _same(fixed, home):
            return home, home
        if not _writable(os.path.dirname(os.path.abspath(fixed))):
            logger.warning("설정 자리(%s)에 쓸 수 없어 이 프로그램 폴더에 둡니다", os.path.dirname(fixed))
            return home, home
        if os.path.isfile(fixed):
            return fixed, fixed
        if os.path.isfile(home):
            return fixed, home
        others = [p for p in self._earlier_paths() if os.path.isfile(p) and not _same(p, fixed)]
        return fixed, (max(others, key=_mtime) if others else fixed)

    def _earlier_paths(self):
        try:
            return list(self._earlier())
        except Exception:
            logger.exception("예전 설정 자리를 찾지 못했습니다")
            return []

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
        켜 둔 사이에 이 자리에 쓸 수 없게 되면 다른 자리(고정 자리 ↔ exe 옆)로 옮겨 저장한다 — 껐다 켜도 남게."""
        if self._write(self.file):
            return
        for other in (self._fixed, self.path):
            if other and not _same(other, self.file) and self._write(other):
                logger.warning("설정을 %s 에 저장할 수 없어 %s 에 저장합니다", self.file, other)
                self.file = other
                return

    def _write(self, target):
        tmp_path = None
        try:
            folder = os.path.dirname(target) or "."
            if not _same(target, self.path):
                os.makedirs(folder, exist_ok=True)   # 고정 자리(LOCALAPPDATA\CoreDotPrinter)는 처음엔 없을 수 있다
            fd, tmp_path = safefile.new_temp(folder, "config.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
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
