"""시험 전체 — 이 PC 의 진짜 설정을 읽거나 쓰지 않게.

설정은 %LOCALAPPDATA%\\KogongjangPrinter\\config.json 에 있고(1.0.1 까지 CoreDotPrinter — app/migrate.py 가 복사해 온다), 처음 켤 때 자동 실행에 등록된 exe · 바탕 화면 ·
다운로드의 config.json 을 이어받는다 (app/config.py). 시험이 기본 설정(get_config)을 쓰면 그 자리들이 진짜 사용자의 것이라,
LOCALAPPDATA 를 임시 폴더로 돌리고 예전 설정 찾기는 끈다 (그 함수 자체의 시험은 config.REAL_EARLIER 로)."""
import os
import tempfile

_ROOT = tempfile.mkdtemp(prefix="cdp-tests-")
os.environ["LOCALAPPDATA"] = os.path.join(_ROOT, "localappdata")
os.makedirs(os.environ["LOCALAPPDATA"], exist_ok=True)

from app import config as _config  # noqa: E402

_config.REAL_EARLIER = _config.earlier_config_paths
_config.earlier_config_paths = lambda: []
