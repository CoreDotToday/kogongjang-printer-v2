# -*- coding: utf-8 -*-
"""자동 업데이트 — 공개 릴리스 저장소에 새 판 exe 를 올리면 키오스크 PC 가 받아 두었다가 켤 때 바꾼다 (2026-11-27, 1.0.2 에서 바뀜).

1.0.2 부터 낮에는 저절로 바꾸지 않는다 — 손님이 있을 때 프로그램이 꺼졌다 켜지면 안 된다 (2026-11-30).
PC 를 끄지 않고 계속 켜 두는 매장도 있어, 밤 시간대(기본 22:00~05:00, PC 시계)에 인쇄가 없으면 그때 바꾼다 (night_swap).

1. 확인: 켜고 FIRST_CHECK 뒤 한 번, 그 뒤로 CHECK_EVERY(1시간) 마다 `GET api.github.com/repos/<저장소>/releases/latest`.
   이름이 'KogongjangPrinter' 로 시작하는 .exe 자산을 고르고, 없으면 'CoreDotPrinter' 로 시작하는 것 (1.0.1 까지의 이름).
   판 번호(태그)가 지금(VERSION)보다 높을 때만. 1.0.6 까지는 1.0.1 이하를 위해 같은 exe 를 옛 이름으로도 붙였는데,
   1.0.1 이하가 이제 없어 KogongjangPrinter 이름 하나만 붙인다 (.github/workflows/ci.yml, 2026-12-01).
   앱 화면의 [업데이트 확인] 은 기다리지 않고 바로 확인한다 (check_now).
2. 받기: 실행 중인 exe 옆에 `.download` 로 받고 크기 · SHA256 이 GitHub 이 준 값(digest)과 같은지 본다. 다르면 버린다.
   지문이 없는 자산은 받지 않는다. 확인을 마친 판은 옆의 `.download.json`(태그 · 지문 · 크기)에 적어 두고 `ready` 로 든다.
3. 바꾸는 때 — 셋뿐이다:
   - 켤 때(apply_on_boot): 프로그램이 켜질 때 받아 둔 확인된 판이 있으면 키오스크 크롬을 열기 전에 바꾼다.
     지문을 다시 보고, 판 번호가 지금보다 높을 때만. `--after-update` 로 켜진 직후에는 하지 않는다(되풀이 방지).
     같은 판으로 BOOT_TRIES 번 바꾸지 못했으면 더 하지 않는다.
     받아 둔 게 없으면 그 자리에서 새 판을 확인해 받고 바로 바꾼다 (fetch_at_boot, 1.0.4 — 인터넷을 BOOT_CHECK_FOR(20초)까지 기다리고,
     받기는 BOOT_DOWNLOAD_FOR(2분)까지. 넘으면 지금 판으로 켜고 뒤에서 받는다). 그래서 PC 를 한 번 켜면 최신 판이 된다.
   - 밤 시간대(try_night_swap): 설정 `update_window`(기본 "22:00-05:00", 빈 값이면 끔 — 앱 화면 [고급 설정]) 안이고,
     받아 둔 확인된 판이 있고, 인쇄 대기열이 비었고, 마지막 인쇄(받거나 끝난 때) 뒤 QUIET_AFTER_PRINT(10분)가 지났을 때.
     뒤 스레드가 NIGHT_POLL(5분)마다 본다 — 새 판 확인은 그대로 1시간마다. 자정을 넘는 시간대도 된다.
   - 앱 화면의 [지금 v… 로 바꾸기] (apply_now): 인쇄 대기열이 비어 있을 때만.
4. 바꾸기: 작은 교체 스크립트(.cmd, 1.0.1 의 것 그대로)를 숨긴 콘솔로 띄우고 이 프로그램을 끈다. 스크립트는 이 프로그램(과
   onefile 바깥 exe)이 끝나기를 기다렸다가 exe → .bak, .download → exe 로 바꾸고 `--after-update` 로 다시 켠다.
   못 바꾸면 .bak 을 되돌리고 옛 판을 켠다. 같은 자리 · 같은 이름이라 윈도우 자동 실행 등록이 그대로다
   (옛 이름 CoreDotPrinter-1.0.1.exe 로 깔린 PC 는 파일 이름도 그대로 — 안은 새 판이다).
5. 새 판이 정말 켜졌나 (2026-12-02): 예전 스크립트는 새 판을 켜고 바로 끝나, 새 판이 켜자마자 죽어도 아무도 몰랐다 —
   키오스크 PC 가 인쇄 서버 없이 남는다. 이제 새 판은 자기 서버가 /health 에 답하면 설정 폴더에 `update-ok-<판>` 표시를
   남기고(confirm_after_update — app/gui.py 가 서버가 뜬 뒤 부른다), 스크립트는 그 표시를 HEALTH_WAIT(180초)까지 기다리고, 그때 새 판이 아직 떠 있으면 HEALTH_WAIT_MAX(600초)까지 더 기다린다.
   오면 .bak 을 지우고, 안 오면 새 판을 끄고 .bak 을 되돌려 옛 판을 켜고, 그 태그를 되돌린 판 목록(update-bad-versions.txt)에
   적는다. 이 PC 는 그 태그를 다시 받지 않는다 (hold_reason) — 더 높은 판이 나오면 그것은 받는다.
   ※ 교체 스크립트는 '옛(지금 돌고 있는) 판' 이 만든다. 그래서 이 보호는 이 코드가 들어간 판이 깔린 **다음** 업데이트부터
     걸린다 — 이 코드를 처음 싣는 릴리스로 바꿀 때는 그 앞 판의 스크립트(기다리지 않음)가 돈다.
6. 나눠 내보내기 (2026-12-02): 서버 없이 — 릴리스가 나온 지 STAGED_FOR(24시간)가 안 됐으면 기기 ID 로 정한 0~99 칸이
   STAGED_PERCENT(10) 보다 작은 PC 만 받는다. 나머지는 기다렸다가 24시간 뒤 받는다 (rollout_allows). 망가진 판이 나가도
   먼저 받은 10% 가 위 5 로 되돌리는 동안 나머지 90% 는 아직 받지 않았다 — 그 사이 릴리스를 내리거나 고친 판을 올린다.

바꾸지 않는 것: 설정(%LOCALAPPDATA%\\KogongjangPrinter\\config.json — 프린터 줄 · 지점 이름 · 기기 ID 등)과 인쇄 기록 · 장수
(같은 폴더의 printed\\) 는 exe 와 따로 있어 그대로다. 그래서 관리자 화면에서도 같은 지점 · 같은 통계로 이어진다.
1.0.1 까지의 폴더(CoreDotPrinter)에 있던 것은 1.0.2 가 처음 켤 때 복사해 온다 (app/migrate.py).

소스(.py)로 실행 중이면 아무것도 하지 않는다. 저장소는 설정 `update_repo` > UPDATE_REPO. 둘 다 비어 있으면 꺼짐.
설정 `auto_update` 가 false 면 꺼짐.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timezone

from . import APP_DIR_NAME, APP_ID, VERSION, events, frozen

logger = logging.getLogger(__name__)

#: 새 판 exe 를 올리는 공개 릴리스 저장소 ("소유자/이름"). 설정 update_repo 가 있으면 그쪽이 먼저.
UPDATE_REPO = "CoreDotToday/kogongjang-printer-v2"
KEY_REPO = "update_repo"
KEY_ENABLED = "auto_update"
#: 밤에 저절로 바꾸는 시간대 "HH:MM-HH:MM" (PC 시계). 빈 값이면 끔 — 그때는 켤 때 · [지금 바꾸기] 로만 바뀐다
KEY_WINDOW = "update_window"
DEFAULT_WINDOW = "22:00-05:00"
QUIET_AFTER_PRINT = 600.0  # 밤에 바꾸기 전, 마지막 인쇄 뒤 이만큼(10분) 조용해야 한다
NIGHT_POLL = 300.0         # 밤에 바꿀 판이 있으면 이만큼(5분)마다 조건을 본다
#: 릴리스 자산 이름 — 앞의 것부터 찾는다. 1.0.2 부터 KogongjangPrinter-<판>.exe, 1.0.1 까지 CoreDotPrinter-<판>.exe
ASSET_PREFIXES = ("KogongjangPrinter", "CoreDotPrinter")
ASSET_PREFIX = ASSET_PREFIXES[0]
USER_AGENT = "KogongjangPrinter-updater"
FIRST_CHECK = 120.0
CHECK_EVERY = 3600.0       # 1.0.2: 3시간 → 1시간 (받아만 둔다 — 바꾸는 건 켤 때 · 밤 시간대 · 화면 버튼)
#: 켤 때 바로 확인 · 받기 (1.0.4) — 받아 둔 판이 없으면 크롬을 열기 전에 새 판을 확인하고, 있으면 받아서 바로 바꾼다.
#: 윈도우가 막 켜져 인터넷이 아직 안 잡혔을 수 있어 BOOT_CHECK_FOR 동안 BOOT_CHECK_GAP 마다 다시 묻는다.
#: 받기가 BOOT_DOWNLOAD_FOR 를 넘으면 그만두고 지금 판으로 켠다 — 뒤에서 다시 받아 다음에 켤 때 · 밤에 바뀐다.
BOOT_CHECK_FOR = 20.0
BOOT_CHECK_GAP = 4.0
BOOT_HTTP_TIMEOUT = 8
BOOT_DOWNLOAD_FOR = 120.0
BOOT_TRIES = 2             # 켤 때 같은 판으로 바꾸기를 이만큼 하고도 옛 판이면 그만둔다
IDLE_WAIT = 30.0           # [지금 바꾸기] 뒤 인쇄 대기열이 비기를 기다리는 상한
HTTP_TIMEOUT = 30
AFTER_UPDATE_ARG = "--after-update"
#: 교체 스크립트가 새 판의 '켜졌음' 표시(update-ok-<판>)를 기다리는 상한(초)과 한 번 쉬는 간격(초, ping -n 3 ≈ 2초).
#: onefile 첫 실행은 프로그램 파일을 풀어야 해 저사양 PC 에서 수십 초가 걸린다 — 너무 줄이면 멀쩡한 새 판을 되돌린다.
#: 되돌린 판은 그 PC 에서 다시 받지 않으므로 잘못 되돌리는 쪽이 더 비싸다 — 백신 검사까지 겹칠 것을 보고 180초(2026-12-02 검토)
HEALTH_WAIT = 180
HEALTH_STEP = 2
#: HEALTH_WAIT 가 지났는데 새 판 프로그램이 **아직 살아 있으면** 이때까지 더 기다린다(초) — 부팅 직후 업데이트는 백신 검사 · 풀기 ·
#: 서버 시작이 겹쳐 느린 PC 에서 180초를 넘길 수 있다. 살아 있는 것을 죽이고 영영 막는 것보다 기다리는 게 싸다(2026-12-02 출시 전 점검).
#: 프로그램이 이미 끝났으면(켜자마자 죽음) 바로 되돌린다.
HEALTH_WAIT_MAX = 600
#: 새 판이 켜진 뒤 자기 /health 를 묻는 횟수 · 간격 (confirm_running) — 서버가 '떴다' 고 한 뒤라 보통 첫 번에 답한다
CONFIRM_TRIES = 30
CONFIRM_GAP = 1.0
OK_PREFIX = "update-ok-"
BAD_LIST_NAME = "update-bad-versions.txt"
#: onefile 이 풀어 켠 안쪽 exe 의 이름 (build_release.py 의 EXE_NAME) — 깔린 exe 이름(예: KogongjangPrinter-1.0.6.exe)과 다를 수 있어
#: 되돌릴 때 둘 다 끈다
CHILD_IMAGE = "KogongjangPrinter.exe"
#: 나눠 내보내기 — 릴리스가 나온 뒤 이 시간(초) 동안은 STAGED_PERCENT % 의 PC 만 받는다
STAGED_FOR = 24 * 3600
STAGED_PERCENT = 10


def parse_version(text):
    """'v2.10.16' · '2.10.16' → (2, 10, 16). 숫자가 없으면 ()."""
    return tuple(int(n) for n in re.findall(r"\d+", text or ""))


def is_newer(tag, current=VERSION):
    new, cur = parse_version(tag), parse_version(current)
    return bool(new) and new > cur


def exe_path():
    """지금 실행 중인 exe — onefile 이면 바깥 exe 자리가 argv[0] 이다 (app/autostart.py 와 같은 기준)."""
    return os.path.abspath(sys.argv[0])


def _asset_for(assets, prefix):
    for a in assets:
        name = (a.get("name") or "").lower()
        if name.startswith(prefix.lower()) and name.endswith(".exe"):
            return a
    return None


def pick_asset(release):
    """릴리스 JSON → {tag, url, size, sha256, name, notes} 또는 None (쓸 exe 가 없거나 지문이 없음).
    새 이름(KogongjangPrinter*.exe)을 먼저, 없으면 옛 이름(CoreDotPrinter*.exe)."""
    tag = release.get("tag_name") or ""
    assets = release.get("assets") or []
    for prefix in ASSET_PREFIXES:
        a = _asset_for(assets, prefix)
        if a is None:
            continue
        name = a.get("name") or ""
        digest = a.get("digest") or ""
        if not digest.lower().startswith("sha256:"):
            logger.warning("[업데이트] %s 의 %s 에 지문(SHA256)이 없어 받지 않습니다", tag, name)
            return None
        return {"tag": tag, "url": a.get("browser_download_url") or "", "size": int(a.get("size") or 0),
                "sha256": digest[7:].lower(), "name": name, "notes": release.get("body") or "",
                "published_at": release.get("published_at") or ""}   # 나눠 내보내기 (rollout_allows, 2026-12-02)
    return None


def fetch_latest(repo, opener=urllib.request.urlopen, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with opener(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def matches(path, size, sha256):
    return os.path.isfile(path) and (not size or os.path.getsize(path) == size) and sha256_of(path) == sha256


def download(asset, dest, opener=urllib.request.urlopen, deadline=None, clock=time.monotonic, verified=None):
    """받아서 크기 · 지문을 확인한다. 이미 같은 파일이 받아져 있으면 다시 받지 않는다. 틀리면 지우고 ValueError.
    deadline(clock 기준)을 넘기면 받던 것을 지우고 TimeoutError — 켤 때 받기가 키오스크를 오래 붙잡지 않게 (1.0.4).
    verified: 부른 쪽이 dest 를 방금 견줘 봤으면 그 결과 (False = 다름) — 50MB 지문을 또 계산하지 않는다."""
    if verified is None:
        verified = matches(dest, asset["size"], asset["sha256"])
    if verified:
        return dest
    part = dest + ".part"
    req = urllib.request.Request(asset["url"], headers={"User-Agent": USER_AGENT})
    late = False
    with opener(req, timeout=HTTP_TIMEOUT) as resp, open(part, "wb") as f:
        while True:
            if deadline is not None and clock() > deadline:
                late = True
                break
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
    if late:
        try:
            os.remove(part)
        except OSError:
            pass
        raise TimeoutError(f"받기가 시간 상한을 넘었습니다 — {asset['name']}")
    if not matches(part, asset["size"], asset["sha256"]):
        try:
            os.remove(part)
        except OSError:
            pass
        raise ValueError(f"받은 파일이 손상되었습니다 (크기 또는 SHA256 불일치) — {asset['name']}")
    os.replace(part, dest)
    return dest


# ---- 새 판이 켜졌다는 표시 · 되돌린 판 목록 · 나눠 내보내기 (2026-12-02) ------------------------------------------
def state_dir():
    """표시(update-ok-<판>)와 되돌린 판 목록을 두는 폴더 — 설정과 같은 %LOCALAPPDATA%\\KogongjangPrinter.
    쓸 수 없으면(백신 · 권한) 임시 폴더 아래 같은 이름. 교체 스크립트를 만드는 옛 판과 표시를 남기는 새 판이 같은 사용자로
    같은 순서로 고르므로 같은 폴더가 된다 — 다른 폴더를 보면 새 판이 멀쩡해도 되돌린다."""
    base = os.environ.get("LOCALAPPDATA")
    folders = ([os.path.join(base, APP_DIR_NAME)] if base else []) + [os.path.join(tempfile.gettempdir(), APP_DIR_NAME)]
    for folder in folders:
        probe = os.path.join(folder, f".probe-{os.getpid()}-{threading.get_ident()}")
        try:
            os.makedirs(folder, exist_ok=True)
            with open(probe, "w", encoding="utf-8"):
                pass
            os.remove(probe)
            return folder
        except OSError:
            continue
    return folders[-1]


def version_key(text):
    """'v1.0.7' · '1.0.7' → '1.0.7' — 표시 파일 이름과 되돌린 판 목록을 태그 · VERSION 어느 쪽에서도 같은 꼴로. 숫자가 없으면 ''."""
    return ".".join(str(n) for n in parse_version(text))


def ok_marker(version, folder=None):
    """새 판이 켜져 /health 에 답했다는 표시 파일 — update-ok-1.0.7."""
    return os.path.join(folder or state_dir(), OK_PREFIX + version_key(version))


def bad_list_path(folder=None):
    """되돌린 판 목록 — 교체 스크립트가 한 줄에 태그 하나씩 덧붙인다."""
    return os.path.join(folder or state_dir(), BAD_LIST_NAME)


def bad_versions(folder=None):
    """되돌린 판들 {'1.0.7', …}. 목록이 없으면 빈 것."""
    try:
        with open(bad_list_path(folder), "r", encoding="utf-8-sig", errors="replace") as f:
            return {key for key in (version_key(line) for line in f) if key}
    except OSError:
        return set()


def is_bad(tag, folder=None):
    """이 PC 에서 켜지지 않아 되돌린 판인가 — 그 태그는 다시 받지도 바꾸지도 않는다."""
    key = version_key(tag)
    return bool(key) and key in bad_versions(folder)


def mark_update_ok(version=VERSION, folder=None):
    """새 판이 제대로 켜졌다는 표시를 남긴다 (교체 스크립트가 기다린다). 남겼으면 그 경로, 못 남기면 None."""
    path = ok_marker(version, folder)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(_now_iso())
    except OSError as e:
        logger.warning("[업데이트] 새 판이 켜졌다는 표시를 남기지 못했습니다 — 교체 스크립트가 옛 판으로 되돌릴 수 있습니다: %s", e)
        return None
    logger.info("[업데이트] v%s 이 켜져 응답합니다 — 표시를 남겼습니다 (%s)", version_key(version), path)
    return path


#: 자기 /health 는 프록시를 거치지 않는다 — 윈도우 프록시 설정이 127.0.0.1 을 빼 두지 않으면 프록시로 가 답을 못 받는다
_direct_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open


def confirm_running(port, version=VERSION, opener=None, tries=CONFIRM_TRIES, gap=CONFIRM_GAP, sleep=time.sleep,
                    folder=None):
    """이 프로그램의 서버가 /health 에 이 앱 · 이 판으로 답하면 표시를 남긴다 (mark_update_ok). 남겼으면 그 경로, 아니면 None.
    '서버가 떴다'(uvicorn started)만이 아니라 실제로 요청을 받아 답하는지 본다 — 키오스크가 쓰는 것이 그 답이다."""
    opener = opener or _direct_open
    url = f"http://127.0.0.1:{int(port)}/health"
    last = None
    for attempt in range(max(1, tries)):
        if attempt:
            sleep(gap)
        try:
            with opener(url, timeout=2) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last = e
            continue
        if isinstance(body, dict) and body.get("app") == APP_ID and version_key(body.get("version")) == version_key(version):
            return mark_update_ok(version, folder)
        last = f"다른 답: {body!r}"
    logger.warning("[업데이트] 새 판 v%s 의 서버가 /health 에 답하지 않아 켜졌다는 표시를 남기지 않습니다 — 교체 스크립트가 "
                   "옛 판으로 되돌립니다: %s", version, last)
    return None


def confirm_after_update(port, **kw):
    """업데이트로 켜진 뒤 서버가 뜨면 부른다 (app/gui.py) — 뒤 스레드에서 confirm_running. 스레드 또는 None(포트 모름)."""
    if not port:
        return None
    thread = threading.Thread(target=confirm_running, args=(port,), kwargs=kw, daemon=True, name="update-confirm")
    thread.start()
    return thread


def rollout_bucket(device_id):
    """기기 ID → 0~99 칸. 같은 ID 는 늘 같은 칸 (sha256 — 파이썬 hash() 는 켤 때마다 바뀐다)."""
    digest = hashlib.sha256(str(device_id or "").encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


def _epoch(text):
    """GitHub 의 '2026-12-02T01:23:45Z' → 초. 모르면 None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        when = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def rollout_allows(published_at, device_id, now):
    """나눠 내보내기 — 이 PC 가 지금 이 릴리스를 받아도 되나. 순수 함수 (now 는 초).
    나온 지 STAGED_FOR(24시간)가 지났거나 나온 때를 모르면 모두. 그 안이면 칸(rollout_bucket)이 STAGED_PERCENT 보다 작은 PC 만.
    PC 시계가 늦어 '아직 안 나온' 것으로 보이면 24시간 안으로 친다."""
    published = _epoch(published_at)
    if published is None or now - published >= STAGED_FOR:
        return True
    return rollout_bucket(device_id) < STAGED_PERCENT


def _device_of(config):
    """이 PC 의 기기 ID (app/place.py) — 설정에 있으면 그것, 없으면 만들어 남긴다 (설정에 쓸 수 없는 가짜 설정이면 '')."""
    value = config.get("device_id", "") if config else ""
    if isinstance(value, str) and value:
        return value
    if config is None or not hasattr(config, "set"):
        return ""
    from . import place
    try:
        return place.device_id(config)
    except Exception:
        return ""


def hold_reason(asset, config, wall=time.time):
    """새 판이지만 이 PC 가 지금 받지 않는 까닭 (화면 · 로그 한 줄), 받아도 되면 None.
    되돌린 판이면 영영 받지 않고, 나온 지 24시간이 안 됐고 이 PC 가 먼저 받는 10% 가 아니면 기다린다."""
    tag = asset.get("tag") or ""
    if is_bad(tag):
        return f"새 판 {tag} 은 이 PC 에서 켜지지 않아 되돌린 판이라 받지 않습니다 (다음 판을 기다립니다)"
    if not rollout_allows(asset.get("published_at"), _device_of(config), wall()):
        return f"새 판 {tag} 은 나온 지 하루가 안 되어 일부 PC 만 먼저 받습니다 — 이 PC 는 하루 뒤 받습니다"
    return None


WAIT_LIMIT = 60   # 교체 스크립트가 옛 프로그램이 끝나길 기다리는 최대 횟수(약 1초씩) — 넘으면 강제로 끈다
UNSWAP_TRIES = 15  # 되돌릴 때 .bak 을 제자리로 옮기기를 이만큼(약 2초씩) — 막 끈 exe 는 잠깐 잠겨 있다


def _bat_safe(tag):
    """스크립트에 넣는 태그 — 글자 · 숫자 · . _ + - 만 (%, &, 따옴표 같은 cmd 의 특수 글자가 끼지 않게)."""
    return re.sub(r"[^0-9A-Za-z._+-]", "", tag or "")


def swap_script(exe, downloaded, pids, log_path, tag=None, state=None):
    """교체 스크립트(.cmd) 내용. pids 가 모두 끝나길 기다린 뒤 바꾸고 다시 켠다. 실패하면 .bak 을 되돌리고 옛 판을 켠다.

    2026-11-30 현장(0.0.9 → 1.0.0)에서 `tasklist | find` 가 끝나지 않아 교체가 멈췄다(빈 'find' 창만 떠 있음).
    그래서 ① 파이프 대신 파일로 받아 findstr 로 보고, ② 기다림에 상한(WAIT_LIMIT)을 두어 넘으면 강제로 끄고 넘어가며,
    ③ 1초 쉬기는 콘솔 입력이 필요 없는 ping 으로 한다(timeout 은 콘솔이 없으면 바로 실패한다). 스크립트는 숨긴 콘솔에서 돈다
    (launch_swap — 예전 DETACHED_PROCESS 는 tasklist · find 마다 새 콘솔 창을 띄웠다).

    tag 를 주면 (2026-12-02) 새 판을 켠 뒤 그 판의 표시(ok_marker — state 폴더)를 HEALTH_WAIT 초까지 기다린다. 오면 .bak 을
    지우고, 안 오면 새 판을 끄고(taskkill /IM — 깔린 exe 이름과 onefile 안쪽 이름) .bak 을 되돌려 옛 판을 켜고, 태그를 되돌린 판
    목록(bad_list_path)에 덧붙인다. 켜기 전에 남아 있던 표시는 지운다 (지난번 것을 보고 성공으로 알지 않게).
    경로는 모두 set "X=..." 로 따옴표 안에 넣는다 — 띄어쓰기 · 한글 경로(chcp 65001, UTF-8 로 쓴다) 그대로 된다.
    ※ 이 스크립트는 지금 돌고 있는(옛) 판이 만든다 — 기다리기 · 되돌리기는 이 코드가 깔린 다음 업데이트부터 걸린다."""
    bak = exe + ".bak"
    waits = "\r\n".join(
        f':wait{i}\r\n'
        f'tasklist /FI "PID eq {pid}" /NH /FO CSV > "%PIDS%" 2>nul\r\n'
        f'findstr /C:"\\"{pid}\\"" "%PIDS%" >nul 2>&1 || goto waited{i}\r\n'
        f'set /a W+=1\r\n'
        f'if %W% GEQ {WAIT_LIMIT} (\r\n'
        f'  echo [%date% %time%] {pid} 이 끝나지 않아 강제로 끕니다 >> "%LOG%"\r\n'
        f'  taskkill /F /PID {pid} >nul 2>&1\r\n'
        f'  ping -n 3 127.0.0.1 >nul\r\n'
        f'  goto waited{i}\r\n'
        f')\r\n'
        f'ping -n 2 127.0.0.1 >nul\r\n'
        f'goto wait{i}\r\n'
        f':waited{i}'
        for i, pid in enumerate(pids))
    tag = _bat_safe(tag)
    head = [
        "@echo off",
        "chcp 65001 >nul",
        f'set "EXE={exe}"',
        f'set "NEW={downloaded}"',
        f'set "BAK={bak}"',
        f'set "LOG={log_path}"',
        f'set "PIDS={log_path}.pids"',
    ]
    if tag:
        state = state or state_dir()
        head += [
            f'set "TAG={tag}"',
            f'set "OK={ok_marker(tag, state)}"',
            f'set "BADLIST={bad_list_path(state)}"',
            f'set "IMAGE={os.path.basename(exe)}"',
        ]
        # 새 판을 켜고 표시를 기다린다 — 오면 .bak 을 지우고, 안 오면 되돌린다 (2026-12-02)
        tries = max(1, HEALTH_WAIT // HEALTH_STEP)
        max_tries = max(tries, HEALTH_WAIT_MAX // HEALTH_STEP)
        started = [
            'if exist "%OK%" del /f /q "%OK%" >nul 2>&1',
            f'start "" "%EXE%" {AFTER_UPDATE_ARG}',
            f"echo [%date% %time%] 새 판 %TAG% 을 켰습니다 — {HEALTH_WAIT}초까지 응답을 기다립니다 >> \"%LOG%\"",
            "set /a H=0",
            ":health",
            'if exist "%OK%" goto healthy',
            "set /a H+=1",
            f"if %H% LSS {tries} goto healthwait",
            # 기본 시간이 지났다 — 새 판이 아직 떠 있으면(느린 PC) 더 기다리고, 끝나 버렸으면 되돌린다 (2026-12-02)
            # 파이프(| find) 대신 파일로 받아 findstr 로 본다 — 2026-11-30 현장에서 파이프가 끝나지 않아 멈췄다(위 waits 와 같은 방식)
            f"if %H% GEQ {max_tries} goto rollback",
            'tasklist /FI "IMAGENAME eq %IMAGE%" /NH /FO CSV > "%PIDS%" 2>nul',
            'findstr /I /C:"\\"%IMAGE%\\"" "%PIDS%" >nul 2>&1 && goto healthwait',
            f'tasklist /FI "IMAGENAME eq {CHILD_IMAGE}" /NH /FO CSV > "%PIDS%" 2>nul',
            f'findstr /I /C:"\\"{CHILD_IMAGE}\\"" "%PIDS%" >nul 2>&1 && goto healthwait',
            "echo [%date% %time%] 새 판 %TAG% 프로그램이 응답 없이 끝났습니다 >> \"%LOG%\"",
            "goto rollback",
            ":healthwait",
            f"ping -n {HEALTH_STEP + 1} 127.0.0.1 >nul",
            "goto health",
            ":healthy",
            "echo [%date% %time%] 새 판 %TAG% 이 응답합니다 — 옛 판 백업을 지웁니다 >> \"%LOG%\"",
            'del /f /q "%BAK%" >nul 2>&1',
            'del /f /q "%OK%" >nul 2>&1',
            "goto end",
            ":rollback",
            f"echo [%date% %time%] 새 판 %TAG% 이 응답하지 않아(끝났거나 {HEALTH_WAIT_MAX}초 넘음) 옛 판으로 되돌립니다 >> \"%LOG%\"",
            'taskkill /F /IM "%IMAGE%" >nul 2>&1',
            f'taskkill /F /IM "{CHILD_IMAGE}" >nul 2>&1',
            "set /a R=0",
            ":unswap",
            "ping -n 3 127.0.0.1 >nul",
            'move /y "%BAK%" "%EXE%" >nul 2>&1 && goto unswapped',
            "set /a R+=1",
            f"if %R% GEQ {UNSWAP_TRIES} goto unswapfail",
            'taskkill /F /IM "%IMAGE%" >nul 2>&1',
            f'taskkill /F /IM "{CHILD_IMAGE}" >nul 2>&1',
            "goto unswap",
            ":unswapfail",
            # 옛 판을 제자리로 못 옮겼다 — exe 자리는 새 판 그대로다. 아무것도 안 켜 두는 것보다는 새 판을 다시 켠다 (.bak 은 남긴다)
            # (echo 에 경로를 넣지 않는다 — 경로의 & 같은 글자가 명령으로 읽힌다)
            "echo [%date% %time%] 옛 판을 되돌리지 못했습니다 — 새 판을 다시 켭니다. 옛 판은 exe 옆 .bak 에 있습니다 >> \"%LOG%\"",
            'start "" "%EXE%"',
            "goto end",
            ":unswapped",
            '>>"%BADLIST%" echo %TAG%',
            "echo [%date% %time%] 옛 판으로 되돌렸습니다 — %TAG% 은 이 PC 에서 다시 받지 않습니다 >> \"%LOG%\"",
            'start "" "%EXE%"',
            "goto end",
        ]
    else:
        started = [
            f'start "" "%EXE%" {AFTER_UPDATE_ARG}',
            "goto end",
        ]
    return "\r\n".join(head + [
        "set /a W=0",
        "echo [%date% %time%] 업데이트 시작 >> \"%LOG%\"",
        waits,
        "echo [%date% %time%] 옛 프로그램이 끝났습니다 >> \"%LOG%\"",
        "set /a TRIES=0",
        ":swap",
        'if exist "%BAK%" del /f /q "%BAK%" >nul 2>&1',
        'move /y "%EXE%" "%BAK%" >nul 2>&1 || goto retry',
        'move /y "%NEW%" "%EXE%" >nul 2>&1 || goto restore',
        "echo [%date% %time%] 교체 완료 >> \"%LOG%\"",
    ] + started + [
        ":retry",
        "set /a TRIES+=1",
        "if %TRIES% GEQ 30 goto fail",
        "ping -n 2 127.0.0.1 >nul",
        "goto swap",
        ":restore",
        'move /y "%BAK%" "%EXE%" >nul 2>&1',
        ":fail",
        "echo [%date% %time%] 교체 실패 — 옛 판을 다시 켭니다 >> \"%LOG%\"",
        'start "" "%EXE%"',
        ":end",
        'del /f /q "%PIDS%" >nul 2>&1',
        '(goto) 2>nul & del "%~f0"',
        "",
    ])


def _now_iso(clock=time.time):
    """'2026-11-30T09:12:00+09:00' — /status 의 checked_at."""
    return datetime.fromtimestamp(clock()).astimezone().isoformat(timespec="seconds")


def repo_of(config):
    value = config.get(KEY_REPO, "") if config else ""
    return (value if isinstance(value, str) and value.strip() else UPDATE_REPO).strip()


def enabled_for(config):
    """윈도우 · exe 실행 · 저장소가 있고 설정 auto_update 가 false 가 아닐 때만."""
    turned_on = config.get(KEY_ENABLED, True) if config else True
    return os.name == "nt" and frozen() and bool(repo_of(config)) and turned_on is not False


# ---- 밤 시간대 (update_window) ------------------------------------------------------------------------
_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")
OFF_WORDS = ("", "off", "끔", "없음")


def _minutes(text):
    m = _TIME_RE.match(text or "")
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def parse_window(text):
    """'22:00-05:00' → (1320, 300) — 하루 안의 분. 끔(빈 값 · 'off' · '끔') → None. 틀린 글 → ValueError.
    시작과 끝이 같으면 틀린 것으로 본다 (하루 종일인지 끈 것인지 알 수 없다)."""
    if text is None:
        text = DEFAULT_WINDOW
    if not isinstance(text, str):
        raise ValueError("시간대는 글이어야 합니다 (예: 22:00-05:00)")
    if text.strip().lower() in OFF_WORDS:
        return None
    parts = re.split(r"\s*[-~]\s*", text.strip())
    if len(parts) != 2:
        raise ValueError(f"시간대를 알아볼 수 없습니다: {text!r} (예: 22:00-05:00)")
    start, end = _minutes(parts[0]), _minutes(parts[1])
    if start is None or end is None:
        raise ValueError(f"시각을 알아볼 수 없습니다: {text!r} (예: 22:00-05:00)")
    if start == end:
        raise ValueError(f"시작과 끝이 같습니다: {text!r}")
    return start, end


def format_window(window):
    """(1320, 300) → '22:00-05:00', None → ''."""
    if not window:
        return ""
    return "-".join(f"{m // 60:02d}:{m % 60:02d}" for m in window)


_warned_windows = set()   # 틀린 시간대 글은 한 번만 경고한다 (화면이 2초마다 읽는다)


def window_of(config):
    """설정의 밤 시간대 (start, end) 또는 None (끔). 설정에 없으면 DEFAULT_WINDOW, 틀린 글이면 끔(경고)."""
    value = config.get(KEY_WINDOW, None) if config else None
    try:
        return parse_window(value)
    except ValueError as e:
        if repr(value) not in _warned_windows:
            _warned_windows.add(repr(value))
            logger.warning("[업데이트] 설정 %s 가 틀려 밤에는 바꾸지 않습니다 — %s", KEY_WINDOW, e)
        return None


def in_window(window, now):
    """now(datetime) 가 시간대 안인가 — 자정을 넘는 시간대(22:00-05:00)도. 끝 시각은 들지 않는다."""
    if not window:
        return False
    start, end = window
    minute = now.hour * 60 + now.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def _clock_words(minute):
    hour, mins = divmod(minute, 60)
    part = "밤 " if hour >= 18 else ("새벽 " if hour < 6 else "")
    return f"{part}{hour}시" + (f" {mins}분" if mins else "")


def when_text(window, now):
    """받아 둔 판이 언제 바뀌는지 한마디 — 화면 업데이트 줄 · [기록] 에 쓴다."""
    if not window:
        return "다음에 켤 때 바뀝니다"
    if in_window(window, now):
        return "밤 시간이라 인쇄가 10분 없으면 바뀝니다 (또는 다음에 켤 때)"
    return f"{_next_start(window, now)} 이후나 다음에 켤 때 바뀝니다"


def _next_start(window, now):
    start = window[0]
    day = "오늘" if now.hour * 60 + now.minute < start else "내일"
    return f"{day} {_clock_words(start)}"


def when_short(window, now):
    """화면 정보 카드 둘째 줄의 짧은 말 — '오늘 밤 22시 이후 바뀜' (앞에 '새 판은')."""
    if not window:
        return "켤 때 바뀜"
    if in_window(window, now):
        return "인쇄가 멈추면 곧 바뀜"
    return f"{_next_start(window, now)} 이후 바뀜"


# ---- 받아 둔 판 — exe 옆 `.download`(새 exe) + `.download.json`(태그 · 지문 · 크기 · 켤 때 바꾸려 한 횟수) -------------
def download_path(exe):
    return exe + ".download"


def pending_path(exe):
    return exe + ".download.json"


def read_pending(exe):
    """받아 둔 판의 기록 {tag, sha256, size, name, boot_tries} 또는 None (없음 · 깨짐)."""
    try:
        with open(pending_path(exe), "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("tag") or not isinstance(data.get("sha256"), str):
        return None
    return data


def write_pending(exe, asset, boot_tries=0):
    """받아 둔 판의 기록을 남긴다. 남겼으면 True."""
    data = {"tag": asset["tag"], "sha256": asset["sha256"].lower(), "size": int(asset.get("size") or 0),
            "name": asset.get("name") or "", "boot_tries": int(boot_tries)}
    path = pending_path(exe)
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(path + ".tmp", path)
        return True
    except OSError as e:
        logger.warning("[업데이트] 받아 둔 판의 기록을 남기지 못했습니다 — 켤 때 바꾸지 못합니다: %s", e)
        return False


def discard_pending(exe):
    """받아 둔 판(.download)과 그 기록을 지운다."""
    for path in (download_path(exe), pending_path(exe), download_path(exe) + ".part"):
        try:
            os.remove(path)
        except OSError:
            pass


def verified_pending(exe, current=VERSION):
    """받아 둔 판이 지금보다 높고 지문이 다시 봐도 맞으면 {tag, sha256, size, name, boot_tries, path}.
    지금보다 낮거나 같으면(이미 바뀜) · 지문이 틀리면 지우고 None. 기록이 없으면 None (파일만 있으면 그대로 둔다 — 다음 확인 때 쓴다)."""
    meta = read_pending(exe)
    if meta is None:
        return None
    if not is_newer(meta["tag"], current):
        discard_pending(exe)
        return None
    if is_bad(meta["tag"]):
        # 이 PC 에서 켜지지 않아 되돌린 판 — 받아 둔 것이 남았어도 다시 바꾸지 않는다 (2026-12-02)
        logger.warning("[업데이트] 받아 둔 %s 은 이 PC 에서 되돌린 판이라 버립니다", meta["tag"])
        discard_pending(exe)
        return None
    path = download_path(exe)
    if not matches(path, int(meta.get("size") or 0), meta["sha256"].lower()):
        logger.warning("[업데이트] 받아 둔 %s 의 지문이 맞지 않아 버립니다", meta["tag"])
        discard_pending(exe)
        return None
    return {**meta, "path": path}


def launch_swap(exe, downloaded, tag=None):
    """교체 스크립트를 숨긴 콘솔로 띄운다 — 이 프로그램(과 onefile 바깥 exe)이 끝나면 바꾸고 다시 켠다. 부른 쪽은 곧 끝나야 한다.
    tag(바꿀 판)를 주면 스크립트가 새 판이 켜져 응답하는지 기다렸다가 안 되면 되돌린다 (swap_script, 2026-12-02)."""
    pids = [os.getpid()]
    parent = os.environ.get("NUITKA_ONEFILE_PARENT")
    if parent and parent.isdigit():
        pids.append(int(parent))   # onefile 바깥 exe 도 끝나야 exe 를 바꿀 수 있다
    log_path = os.path.join(tempfile.gettempdir(), "KogongjangPrinter-update.log")
    script = os.path.join(tempfile.gettempdir(), f"KogongjangPrinter-update-{os.getpid()}.cmd")
    with open(script, "w", encoding="utf-8", newline="") as f:
        f.write(swap_script(exe, downloaded, pids, log_path, tag=tag))
    # 숨긴 콘솔 하나에서 돈다 — DETACHED_PROCESS 를 같이 주면 CREATE_NO_WINDOW 가 무시되어 콘솔이 없고,
    # 스크립트가 부르는 tasklist · findstr · ping 이 저마다 새 창을 띄운다(2026-11-30 현장).
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(["cmd.exe", "/c", script], creationflags=flags, close_fds=True)
    return script


def fetch_at_boot(config, exe, opener=urllib.request.urlopen, clock=time.monotonic, sleep=time.sleep):
    """켤 때 바로 새 판을 확인하고, 있으면 받아서 확인을 마친 판 {tag, sha256, size, name, boot_tries, path} 을 돌려준다.
    새 판이 없거나 · 확인을 못 하거나(인터넷 없음) · 받기가 BOOT_DOWNLOAD_FOR 를 넘으면 None — 지금 판으로 켠다."""
    started = clock()
    while True:
        try:
            rel = fetch_latest(repo_of(config), opener, timeout=BOOT_HTTP_TIMEOUT)
            break
        except Exception as e:
            if clock() - started + BOOT_CHECK_GAP > BOOT_CHECK_FOR:
                logger.warning("[업데이트] 켤 때 새 판을 확인하지 못해 지금 판(v%s)으로 켭니다 — 뒤에서 다시 확인합니다: %s",
                               VERSION, e)
                return None
            sleep(BOOT_CHECK_GAP)
    asset = pick_asset(rel)
    if asset is None or not is_newer(asset["tag"]):
        return None
    held = hold_reason(asset, config)
    if held:
        logger.warning("[업데이트] %s", held)   # 되돌린 판 · 나눠 내보내기 (2026-12-02) — 지금 판으로 켠다
        return None
    dest = download_path(exe)
    logger.warning("[업데이트] 켤 때 새 판 %s 을 받습니다 (지금 v%s, 최대 %d초)", asset["tag"], VERSION, BOOT_DOWNLOAD_FOR)
    try:
        download(asset, dest, opener, deadline=clock() + BOOT_DOWNLOAD_FOR, clock=clock)
    except Exception as e:
        logger.warning("[업데이트] 켤 때 %s 을 받지 못해 지금 판으로 켭니다 — 뒤에서 다시 받습니다: %s", asset["tag"], e)
        return None
    if not write_pending(exe, asset):
        return None
    return {**read_pending(exe), "path": dest}


def apply_on_boot(config, exe=None, argv=None, enabled=None, opener=urllib.request.urlopen,
                  clock=time.monotonic, sleep=time.sleep):
    """켤 때 교체 — 키오스크 크롬을 열기 전에 부른다. 교체 스크립트를 띄웠으면 그 판의 태그(부른 쪽은 바로 끝나야 한다), 아니면 None.

    받아 둔 확인된 판이 없으면 그 자리에서 새 판을 확인하고(fetch_at_boot, 1.0.4), 있으면 받아서 바로 바꾼다 —
    예전(1.0.2 · 1.0.3)에는 켠 뒤 2분에 받아 두기만 해서, 릴리스 전부터 꺼져 있던 PC 는 두 번 켜야 바뀌었다.
    `--after-update` 로 켜진 직후에는 바꾸지 않는다 (다 바뀐 판의 기록만 치운다). 같은 판으로 BOOT_TRIES 번 바꾸려 했는데
    아직 옛 판이면(교체 스크립트가 못 바꾸고 옛 판을 켬) 더 하지 않는다 — 켤 때마다 되풀이하지 않게."""
    exe = exe or exe_path()
    argv = sys.argv if argv is None else argv
    if not (enabled_for(config) if enabled is None else enabled):
        return None
    if AFTER_UPDATE_ARG in argv:
        meta = read_pending(exe)
        if meta is not None and not is_newer(meta["tag"]):
            discard_pending(exe)
        return None
    try:
        ready = verified_pending(exe)
    except OSError as e:
        logger.warning("[업데이트] 받아 둔 판을 확인하지 못했습니다: %s", e)
        return None
    if ready is None:
        ready = fetch_at_boot(config, exe, opener, clock, sleep)
    if ready is None:
        return None
    tries = int(ready.get("boot_tries") or 0)
    if tries >= BOOT_TRIES:
        logger.warning("[업데이트] 켤 때 %s 로 %d번 바꾸지 못해 더 하지 않습니다 — 화면의 [지금 바꾸기] 로 다시 해 보세요",
                       ready["tag"], tries)
        return None
    if not write_pending(exe, ready, tries + 1):
        # 횟수를 못 남기면 바꾸다 실패할 때 켤 때마다 끝없이 되풀이한다 (교체 실패 → 옛 판 켬 → 또 교체) — 이번엔 하지 않는다
        logger.warning("[업데이트] 켤 때 바꾸려 한 횟수를 남기지 못해 %s 로 바꾸지 않습니다", ready["tag"])
        return None
    launch_swap(exe, ready["path"], ready["tag"])
    logger.warning("[업데이트] 켤 때 받아 둔 %s 로 바꿉니다", ready["tag"])
    return ready["tag"]


class Updater:
    """뒤에서 새 판을 확인 · 받아 둔다. 바꾸는 건 켤 때(apply_on_boot) · 밤 시간대(try_night_swap) · 화면 버튼(apply_now)뿐이다."""

    def __init__(self, config, is_idle, quit_app, opener=urllib.request.urlopen, clock=time.monotonic,
                 exe=None, enabled=None, wall=time.time, print_quiet_for=None, now=datetime.now):
        """is_idle() → 지금 바꿔도 되는가(인쇄 대기열이 비었나). quit_app() → 이 프로그램을 끈다 (GUI 스레드에서 정리하고 닫기).
        print_quiet_for() → 마지막 인쇄(받거나 끝난 때) 뒤 지난 초, 켠 뒤 인쇄가 없었으면 None. now() → PC 시계 (밤 시간대)."""
        self.config = config
        self.is_idle = is_idle
        self.quit_app = quit_app
        self.opener = opener
        self.clock = clock
        self.wall = wall
        self.print_quiet_for = print_quiet_for or (lambda: None)
        self.now = now
        self.night_poll = NIGHT_POLL
        self.exe = exe or exe_path()
        self._enabled = enabled
        self.first_check = FIRST_CHECK
        self.check_every = CHECK_EVERY
        self.ready = None          # 받아서 확인을 마친 새 판 {tag, path, sha256, size, ...}
        self.latest = None         # 마지막으로 본 공개 릴리스의 태그 (지금 판과 같을 수도)
        self.downloading = False
        self.checked_at = None     # 마지막으로 확인에 성공한 때 (ISO)
        self.status = ""           # 화면 · /status 에 보일 한 줄
        self._status_ready = False  # status 가 '받아 두었습니다 — 언제 바뀝니다' 인가 (보일 때마다 '언제' 를 새로 쓴다)
        self._applying = False
        self._held = None          # 지난 확인에서 받지 않은 까닭 (hold_reason) — 같은 줄을 매번 로그에 남기지 않게
        self._check_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._apply_thread = None

    def repo(self):
        return repo_of(self.config)

    def enabled(self):
        if self._enabled is not None:
            return self._enabled
        return enabled_for(self.config)

    def window(self):
        """밤에 바꾸는 시간대 (start, end) 또는 None — 설정을 그때그때 읽는다 ([고급 설정] 에서 바꾸면 바로)."""
        return window_of(self.config)

    def when(self):
        """받아 둔 판이 언제 바뀌는지 — '오늘 밤 22시 이후나 다음에 켤 때 바뀝니다'."""
        return when_text(self.window(), self.now())

    def when_short(self):
        return when_short(self.window(), self.now())

    def _set_ready_status(self, tag, verb="받았습니다"):
        self.status = f"새 판 {tag} 을 {verb} — {self.when()}"
        self._status_ready = True

    def _set_status(self, text):
        self.status = text
        self._status_ready = False

    # -- /status 의 update 칸 --------------------------------------------------------
    def snapshot(self):
        if self._status_ready and self.ready and not self._applying:
            self._set_ready_status(self.ready["tag"], "받아 두었습니다")   # 낮에 받은 판도 밤이 되면 '언제' 가 바뀐다
        status = self.status or ("" if self.enabled() else "자동 업데이트 꺼짐")
        return {"version": VERSION, "latest": self.latest, "ready": (self.ready or {}).get("tag"),
                "downloading": bool(self.downloading), "status": status, "checked_at": self.checked_at}

    # -- 확인 · 받기 -----------------------------------------------------------------
    def load_ready(self):
        """지난번에 받아 둔 확인된 판을 든다 (켤 때 바꾸지 않은 경우 — --after-update · 실패 상한)."""
        try:
            got = verified_pending(self.exe)
        except OSError:
            got = None
        if got:
            self.ready = got
            self._set_ready_status(got["tag"], "받아 두었습니다")
        return got

    def check_once(self):
        """새 판을 확인하고 있으면 받아 둔다. 받아 둔 판(dict) 또는 None. 이미 확인 중 · 바꾸는 중이면 그대로 둔다."""
        if not self.enabled() or self._applying:
            return self.ready
        if not self._check_lock.acquire(blocking=False):
            return self.ready
        try:
            return self._check()
        finally:
            self._check_lock.release()

    def _check(self):
        try:
            rel = fetch_latest(self.repo(), self.opener)
        except Exception as e:
            self._set_status(f"업데이트 확인 실패: {e}")
            logger.warning("[업데이트] 새 판을 확인하지 못했습니다: %s", e)
            return None
        self.checked_at = _now_iso(self.wall)
        self.latest = rel.get("tag_name") or None
        asset = pick_asset(rel)
        if asset is None or not is_newer(asset["tag"]):
            self._set_status(f"최신 판입니다 (v{VERSION})")
            return None
        held = hold_reason(asset, self.config, self.wall)
        if held:
            # 되돌린 판이거나 나눠 내보내는 중 (2026-12-02) — 받지 않는다. 이미 받아 둔 (그보다 낮은) 판은 그대로 쓴다
            if held != self._held:
                logger.warning("[업데이트] %s", held)   # 한 시간마다 같은 줄을 쌓지 않게 바뀔 때만
            self._held = held
            if self.ready:
                self._set_ready_status(self.ready["tag"], "받아 두었습니다")
            else:
                self._set_status(held)
            return None
        self._held = None
        dest = download_path(self.exe)
        fresh = not matches(dest, asset["size"], asset["sha256"])
        if fresh:
            # 다른 판을 받아 둔 게 있으면 그 자리에 새로 받는다 (.part 로 받아 다 맞으면 바꿔 놓는다). 받아 둔 판과 그 기록은
            # 바꿔 놓기 전까지 그대로 둔다 — 받다 실패해도 이미 확인한 판을 잃지 않게 (1.0.4). 받는 동안 바꾸기는 apply_problem 이 막는다
            self.downloading = True
            self._set_status(f"새 판 {asset['tag']} 을 받는 중입니다")
            logger.warning("[업데이트] %s", self.status)
            try:
                download(asset, dest, self.opener, verified=False)
            except Exception as e:
                self._set_status(f"새 판({asset['tag']})을 받지 못했습니다: {e}")
                logger.warning("[업데이트] %s", self.status)
                if self.ready:
                    self._set_ready_status(self.ready["tag"], "받아 두었습니다")
                return None
            finally:
                self.downloading = False
        # 이미 받아 둔 같은 판이면 다시 받지도, 지문을 또 계산하지도 않는다 (1.0.4 — 1시간마다 50MB 를 두 번 계산했다)
        prev = read_pending(self.exe)
        if not (prev and prev["tag"] == asset["tag"] and prev["sha256"].lower() == asset["sha256"]):
            write_pending(self.exe, asset)
        self.ready = {**asset, "path": dest}
        self._set_ready_status(asset["tag"])
        if fresh:
            logger.warning("[업데이트] %s (지금 바꾸려면 화면의 [지금 바꾸기])", self.status)
            events.note(events.update_downloaded(asset["tag"], self.when()))
        return self.ready

    def check_now(self):
        """[업데이트 확인] — 한 시간을 기다리지 않고 바로 (뒤 스레드가 한다). 꺼져 있으면 False."""
        if not self.enabled():
            self._set_status("자동 업데이트 꺼짐")
            return False
        self.start()
        self._wake.set()
        return True

    # -- 지금 바꾸기 (화면 버튼) -------------------------------------------------------
    def apply_problem(self):
        """지금 바꿀 수 없는 까닭 — 'applying' · 'downloading' · 'no_update' · 'busy'. 바꿀 수 있으면 None."""
        if self._applying:
            return "applying"
        if self.downloading:
            return "downloading"
        if not self.ready:
            return "no_update"
        if not self.is_idle():
            return "busy"
        return None

    def apply_now(self, wait=IDLE_WAIT):
        """받아 둔 판으로 지금 바꾼다. 못 하면 그 까닭(apply_problem), 시작했으면 None — 뒤 스레드가 지문을 다시 보고
        교체 스크립트를 띄운 뒤 quit_app() 을 부른다."""
        problem = self.apply_problem()
        if problem:
            return problem
        self._applying = True
        self._set_status(f"{self.ready['tag']} 로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다")
        self._apply_thread = threading.Thread(target=self._swap, args=(dict(self.ready), wait),
                                              daemon=True, name="update-apply")
        self._apply_thread.start()
        return None

    # -- 밤 시간대에 저절로 바꾸기 ------------------------------------------------------
    def night_problem(self):
        """밤에 지금 바꿀 수 없는 까닭 — 'off'(시간대 끔) · 'outside'(시간대 밖) · 'recent_print'(마지막 인쇄 뒤 10분이 안 됨) ·
        'gave_up'(이 판으로 BOOT_TRIES 번 바꾸려 했는데 아직 옛 판) 또는 apply_problem 의 것. 바꿀 수 있으면 None."""
        window = self.window()
        if not window:
            return "off"
        if not in_window(window, self.now()):
            return "outside"
        problem = self.apply_problem()
        if problem:
            return problem
        quiet = self.print_quiet_for()
        if quiet is not None and quiet < QUIET_AFTER_PRINT:
            return "recent_print"
        if self._tries() >= BOOT_TRIES:
            return "gave_up"
        return None

    def _tries(self):
        meta = read_pending(self.exe)
        return int(meta.get("boot_tries") or 0) if meta and meta["tag"] == self.ready["tag"] else 0

    def try_night_swap(self):
        """밤 시간대 · 받아 둔 판 · 빈 대기열 · 마지막 인쇄 뒤 10분 — 모두 맞으면 바꾼다 (이 스레드에서, 교체 스크립트를 띄우고
        quit_app). 바꾸기 시작했으면 그 판의 태그, 아니면 None."""
        if not self.enabled() or self.night_problem():
            return None
        ready = dict(self.ready)
        # 켤 때와 같은 횟수를 센다 — 교체 스크립트가 계속 못 바꾸면(옛 판을 다시 켬) 밤새 몇 분마다 껐다 켜지 않게
        if not write_pending(self.exe, ready, self._tries() + 1):
            logger.warning("[업데이트] 바꾸려 한 횟수를 남기지 못해 밤에 %s 로 바꾸지 않습니다", ready["tag"])
            return None
        self._applying = True
        self._set_status(f"밤 시간이라 {ready['tag']} 로 바꿉니다 — 프로그램이 잠깐 꺼졌다 켜집니다")
        logger.warning("[업데이트] 밤 시간(%s)이라 받아 둔 %s 로 바꿉니다", format_window(self.window()), ready["tag"])
        return ready["tag"] if self._swap(ready, 0, night=True) else None

    def _swap(self, ready, wait, night=False):
        """기다렸다가(wait 초까지) 지문을 다시 보고 교체 스크립트를 띄운 뒤 quit_app(). 띄웠으면 True."""
        launched = False
        try:
            deadline = self.clock() + wait
            while not self.is_idle() and self.clock() < deadline:
                time.sleep(0.5)
            if not self.is_idle():
                self._set_status("인쇄 중이라 바꾸지 않았습니다 — 인쇄가 끝난 뒤 다시 누르세요")
                return False
            if not matches(ready["path"], int(ready.get("size") or 0), ready["sha256"].lower()):
                self._set_status(f"받아 둔 {ready['tag']} 의 지문이 맞지 않아 버렸습니다 — 다시 받습니다")
                logger.warning("[업데이트] %s", self.status)
                discard_pending(self.exe)
                self.ready = None
                self._wake.set()
                return False
            launch_swap(self.exe, ready["path"], ready["tag"])
            launched = True
            logger.warning("[업데이트] %s 로 바꾸려고 프로그램을 다시 켭니다", ready["tag"])
            events.note(events.update_night(ready["tag"]) if night else events.update_swapping(ready["tag"]))
            self.quit_app()
            return True
        except Exception as e:
            self._set_status(f"바꾸지 못했습니다: {e}")
            logger.exception("[업데이트] 바꾸지 못했습니다")
            return launched
        finally:
            if not launched:
                self._applying = False

    # -- 뒤에서 돌기 -----------------------------------------------------------------
    def start(self):
        if not self.enabled() or (self._thread and self._thread.is_alive()):
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="updater")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()

    def _loop(self):
        """새 판 확인은 켜고 first_check 뒤 한 번, 그 뒤로 check_every 마다 (check_now 가 깨우면 바로).
        받아 둔 판이 있고 밤 시간대가 켜져 있으면 night_poll 마다 깨어 밤에 바꿀 수 있는지 본다 (try_night_swap)."""
        try:
            self.load_ready()
        except Exception:
            logger.exception("[업데이트] 받아 둔 판을 읽지 못했습니다")
        next_check = self.clock() + self.first_check
        while not self._stop.is_set():
            wait = max(0.0, next_check - self.clock())
            if self.ready and self.window():
                wait = min(wait, self.night_poll)
            woke = self._wake.wait(wait)
            if self._stop.is_set():
                return
            if woke:
                self._wake.clear()
            if woke or self.clock() >= next_check:
                try:
                    self.check_once()
                except Exception:
                    logger.exception("[업데이트] 새 판을 확인하지 못했습니다")
                next_check = self.clock() + self.check_every
            try:
                if self.try_night_swap():
                    return   # 이 프로그램은 곧 꺼진다
            except Exception:
                logger.exception("[업데이트] 밤에 바꾸지 못했습니다")


def summary(snap, enabled=True):
    """화면에 보일 한 줄 — 지금 판 · 새 판 · 받는 중. snap 은 Updater.snapshot()."""
    base = f"v{snap.get('version') or VERSION}"
    latest, ready = snap.get("latest"), snap.get("ready")
    if snap.get("downloading"):
        return f"{base} · 새 판 {latest or ''} 받는 중".replace("  ", " ")
    if ready:
        return f"{base} · 새 판 {ready} 받아 둠"
    if not enabled:
        return f"{base} · 자동 업데이트 꺼짐"
    if snap.get("checked_at"):
        return f"{base} · 새 판 {latest} 있음 (못 받음)" if latest and is_newer(latest) else f"{base} · 최신 판"
    return base
