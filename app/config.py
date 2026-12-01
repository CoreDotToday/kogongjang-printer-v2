# -*- coding: utf-8 -*-
"""config.json 로드/저장 일원화. 스레드 안전(Lock)."""
import json
import logging
import os
import re
import sys
import threading

from . import APP_DIR_NAME, DEFAULT_PORT, PORT_MIN, PORT_MAX
from . import safefile

logger = logging.getLogger(__name__)

KEY_ALLOW_EXTERNAL = "allow_external"
#: 외부 접속(같은 망의 다른 기기) 기본값 — 1.0.2 부터 끔. 예전엔 켬(0.0.0.0 + CORS *)이라 같은 망의 아무 기기나 /print-image 를
#: 보낼 수 있었다. 키오스크 사이트는 같은 PC 의 크롬에서 localhost 로 부르니 꺼도 그대로 된다 (CORS 는 출처 검사라 이것과 따로다).
#: 설정에 사용자가 [외부 접속 허용] 으로 적어 둔 값이 있으면 그 값을 쓴다.
ALLOW_EXTERNAL_DEFAULT = False


def allow_external(config):
    """외부 접속을 받을지 — 설정에 적힌 값(사용자가 고른 것)이 있으면 그것, 없으면 ALLOW_EXTERNAL_DEFAULT."""
    value = config.get(KEY_ALLOW_EXTERNAL, None)
    return value if isinstance(value, bool) else ALLOW_EXTERNAL_DEFAULT


def bind_host(config):
    """서버가 받을 주소 — 외부 접속이면 0.0.0.0, 아니면 같은 PC 만(127.0.0.1)."""
    return "0.0.0.0" if allow_external(config) else "127.0.0.1"


# 2.10.9 가 대신 자리(LOCALAPPDATA)의 설정에 적던 '어느 exe 의 설정인가' — 이제 쓰지 않고, 읽을 때 뗀다
HOME_KEY = "_config_home"
#: 1.0.4 — 고정 자리에 쓸 수 없어 exe 옆에 둔 설정이라는 표시. 다음에 켤 때 고정 자리의 것보다 나중이면 이것을 읽는다
#: (표시가 없는 exe 옆 설정은 2.10.9 까지의 옛 것이라, 고정 자리에 설정이 있으면 읽지 않는다)
FALLBACK_KEY = "_saved_beside_exe"


def default_config_path():
    """exe 또는 스크립트와 같은 디렉토리의 config.json 경로."""
    return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "config.json")


def fixed_config_path():
    """설정을 두는 고정 자리 — %LOCALAPPDATA%\\KogongjangPrinter\\config.json (LOCALAPPDATA 가 없으면 None).
    1.0.1 까지는 %LOCALAPPDATA%\\CoreDotPrinter — 처음 켤 때 app/migrate.py 가 그 설정을 여기로 복사해 온다.

    2.10.10 부터 설정은 exe 가 어디 있든 여기에 둔다. 예전(≤2.10.9)엔 exe 옆 config.json 이라, 다운로드 폴더에서 켠 exe 를
    바탕 화면으로 옮기거나 새 판을 다른 폴더에서 켜면 빈 설정으로 시작했다 — 주소 · 자동 실행 · 프린터 줄이 풀렸다
    (현장 2026-10-27). 사용자 폴더라 관리자 권한도, 디펜더의 '제어된 폴더
    액세스'(바탕 화면 · 문서) 보호도 걸리지 않는다 — exe 를 푼 폴더(…\\KogongjangPrinter\\<판>)와 같은 곳이다."""
    base = os.environ.get("LOCALAPPDATA")
    return os.path.join(base, APP_DIR_NAME, "config.json") if base else None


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


def _has_fallback_mark(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return isinstance(data, dict) and data.get(FALLBACK_KEY) is True
    except Exception:
        return False


def _same(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class Config:
    """설정 하나. 실제로 읽고 쓰는 파일은 `file` — 보통은 고정 자리(%LOCALAPPDATA%\\KogongjangPrinter\\config.json),
    경로를 정해 준 시험 · 고정 자리에 쓸 수 없는 PC 는 exe 옆. `path` 는 exe 옆 config.json 자리 그대로 — 옛 판(≤2.10.9)의
    설정이 여기 남아 있다."""

    def __init__(self, path=None, fixed=None, earlier=None):
        #: 1.0.1 까지의 폴더(%LOCALAPPDATA%\\CoreDotPrinter)에서 이번에 설정을 복사해 왔으면 그 폴더 (화면 로그에 한 줄)
        self.migrated_from = None
        if path is None:
            from . import migrate

            self.migrated_from = migrate.run()   # 처음 한 번 — 새 폴더에 설정이 없고 옛 폴더에 있으면 복사 (옛 폴더는 그대로)
            path, fixed = default_config_path(), fixed_config_path()
            earlier = earlier_config_paths if earlier is None else earlier
        self.path = path
        self._fixed = fixed
        self._earlier = earlier or (lambda: [])
        self._lock = threading.Lock()
        self.file, source = self._choose()
        #: 이번에 다른 자리에서 이어받은 설정 파일 (화면 로그에 한 줄) — 없으면 None
        self.imported = None
        #: 마지막 저장이 디스크에 닿았는지 — 기기 ID 를 못 남기면 켤 때마다 새로 생긴다 (app/place.py 가 경고)
        self.last_save_ok = True
        self._data = self._load(source)
        if not _same(source, self.file):
            if os.path.isfile(source):
                self.imported = source
                logger.info("예전 설정 %s 을 이어받아 %s 에 둡니다", source, self.file)
            with self._lock:
                self._save_locked()   # 바로 이 자리에 써 둔다 — 다음에 켤 때는 여기서 읽는다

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
            # 1.0.4 — 읽기는 원래 자리에서. 예전엔 고정 자리에 멀쩡한 설정이 있어도 exe 옆(보통 없음)을 읽어 프린터 줄 · 키오스크
            # 주소 · 자동 실행이 빈 채로 켜지고 기기 ID 가 새로 생겼다 (관리자 현황에 새 지점). 쓰기만 exe 옆으로
            if os.path.isfile(fixed) and not self._fallback_newer(fixed, home):
                return home, fixed
            return home, home
        if os.path.isfile(fixed):
            if self._fallback_newer(fixed, home):
                return fixed, home   # 막혔던 동안 exe 옆에 저장한 것이 더 나중 — 그것을 고정 자리로 되가져온다
            return fixed, fixed
        if os.path.isfile(home):
            return fixed, home
        others = [p for p in self._earlier_paths() if os.path.isfile(p) and not _same(p, fixed)]
        return fixed, (max(others, key=_mtime) if others else fixed)

    @staticmethod
    def _fallback_newer(fixed, home):
        """exe 옆 설정이 고정 자리에 못 써서 둔 것(표시 있음)이고 고정 자리의 것보다 나중인가."""
        if not os.path.isfile(home) or not _has_fallback_mark(home):
            return False
        return not os.path.isfile(fixed) or _mtime(home) > _mtime(fixed)

    def _earlier_paths(self):
        try:
            return list(self._earlier())
        except Exception:
            logger.exception("예전 설정 자리를 찾지 못했습니다")
            return []

    def _load(self, path):
        try:
            # utf-8-sig — 메모장으로 고쳐 저장하면 BOM 이 붙는다. 예전엔 json 이 그걸 '깨진 파일' 로 보고 .bad 로 옮겨
            # 프린터 줄 · 용지 설정을 통째로 잃었다
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.pop(HOME_KEY, None)
                data.pop(FALLBACK_KEY, None)
                return data
            logger.warning("config.json 최상위가 객체가 아니어서 무시합니다: %r", type(data).__name__)
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning("config.json 로드 실패: %s — 깨진 파일은 .bad 로 옮깁니다", e)
            # 그대로 두면 곧 빈 설정으로 덮인다 — 깨진 파일은 남겨 둔다
            try:
                os.replace(path, path + ".bad")
            except OSError:
                pass
        return {}

    def get(self, key, default=None):
        with self._lock:
            if key not in self._data:
                return default
            return self._data[key]

    def set(self, key, value):
        """값을 설정하고 즉시 디스크에 저장한다."""
        with self._lock:
            self._data[key] = value
            self._save_locked()

    def _save_locked(self):
        """임시 파일에 쓴 뒤 os.replace — 전원 차단 중에도 반쯤 쓰인 파일이 남지 않는다.
        켜 둔 사이에 이 자리에 쓸 수 없게 되면 다른 자리(고정 자리 ↔ exe 옆)로 옮겨 저장한다 — 껐다 켜도 남게."""
        if self._write(self.file):
            self.last_save_ok = True
            return
        for other in (self._fixed, self.path):
            if other and not _same(other, self.file) and self._write(other):
                logger.warning("설정을 %s 에 저장할 수 없어 %s 에 저장합니다", self.file, other)
                self.file = other
                self.last_save_ok = True
                return
        self.last_save_ok = False

    def _write(self, target):
        tmp_path = None
        try:
            folder = os.path.dirname(target) or "."
            if not _same(target, self.path):
                os.makedirs(folder, exist_ok=True)   # 고정 자리(LOCALAPPDATA\KogongjangPrinter)는 처음엔 없을 수 있다
            fd, tmp_path = safefile.new_temp(folder, "config.")
            data = self._data
            if self._fixed and _same(target, self.path) and not _same(self._fixed, self.path):
                data = {**data, FALLBACK_KEY: True}   # 고정 자리 대신 exe 옆에 둔 것 — 다음에 켤 때 견주게 (1.0.4)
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
