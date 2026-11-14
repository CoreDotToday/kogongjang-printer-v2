# -*- coding: utf-8 -*-
"""이 PC 를 중앙으로 — 중앙 프로그램(central.exe)을 옆의 '중앙제어' 폴더에 두고 띄우고, 지켜보고, 끈다.

**중앙을 띄우는 곳은 이 모듈 하나뿐이다** (개편 16-8). 나중에 코어닷프린트와 중앙을 한 exe 로 합치면 `command()` 만
`코어닷프린트.exe --central …` 으로 바꾼다 — 받기 · 감시 · 다시 띄우기 · 끄기 · 로그는 그대로.

- central.exe 가 옆에 없거나 판이 다르면 GitHub Releases 에서 **이 코어닷프린트와 함께 쓰는 판**(CENTRAL_VERSION)을 받는다.
  받은 파일은 크기와 SHA-256 을 확인한다 — 릴리스의 central.json(판 · 크기 · 해시), 없으면 GitHub 가 적어 둔 해시(digest).
  확인이 안 되면 쓰지 않는다. 인터넷이 없으면 "central.exe 를 이 폴더에 넣으세요".
- 자리: 코어닷프린트 옆의 **'중앙제어' 폴더 하나** — central.exe · central.exe.json · 데이터 가 다 그 안에 (2.10.11 을 10-28 다시 낸 판, 사용자 결정
  2026-10-28: 바탕 화면에 하나씩 흩어져 생겼다). 10-28 전 판까지 옆에 바로 두던 central.exe · central.exe.json · 중앙데이터 는
  중앙이 돌고 있지 않을 때 그 폴더로 옮긴다 (`_gather_old`). 못 옮긴 동안은 예전 자리를 그대로 쓴다 — 데이터가 둘로 갈리지 않게.
- 띄우기: `central.exe --data <중앙제어>\\데이터 --port 8100 --no-browser`. 코어닷프린트는 8000 을 그대로 쓴다 — 키오스크 PC 들은
  중앙의 방송으로 포트까지 알아낸다.
- 이미 그 포트에서 중앙이 돌고 있으면(코어닷프린트만 다시 켠 경우) 새로 띄우지 않고 그것을 지켜본다.
- 중앙이 죽으면 다시 띄운다 (2초 → 30초까지 늘려 가며). 켜자마자 죽기를 5번 되풀이하면 멈추고 알린다.
- 끄기: `POST /admin/shutdown?force=true` (바꾸기 전 점검은 화면이 먼저 보여 준다) → 기다렸다가 안 꺼지면 프로세스 나무째 끝낸다
  (central.exe 는 한 파일 exe 라 바깥만 끝내면 안쪽 서버 · Redis 가 포트를 쥔 채 남는다).
- 코어닷프린트가 죽어도 중앙은 살아 있다 (키오스크 PC 들의 큐다) — 다시 켜면 위처럼 이어서 지켜본다.
"""
import hashlib
import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

#: 이 코어닷프린트가 함께 쓰는 중앙의 판 — 둘을 함께 올린다 (판이 섞여도 기능 목록으로 맞춰 돌지만, 받는 판은 이것)
CENTRAL_VERSION = "2.2.9"
RELEASE_REPO = "CoreDotToday/coredot-printer-central"
EXE_NAME = "central.exe"
MANIFEST_NAME = "central.json"     # 릴리스에 central.exe 와 함께 올리는 {version, size, sha256}
MARKER_NAME = "central.exe.json"   # 이 폴더에 받아 확인한 central.exe 의 {version, size, sha256}
FOLDER_NAME = "중앙제어"            # 코어닷프린트 옆 — 중앙의 것은 다 이 안에
DATA_DIR_NAME = "데이터"
OLD_DATA_DIR_NAME = "중앙데이터"     # 10-28 전 판까지 코어닷프린트 옆에 바로 두던 데이터 폴더
CENTRAL_PORT = 8100

START_WAIT = 90.0          # 띄운 뒤 중앙이 답할 때까지 (처음엔 Redis 를 풀고 대시보드를 싣느라 느리다)
WATCH_EVERY = 5.0
ADOPTED_MISSES = 3         # 지켜보기만 하는 중앙이 이만큼 연달아 답이 없으면 죽은 것으로
QUICK_DEATH = 60.0         # 이보다 빨리 죽으면 '켜자마자 죽음'
MAX_QUICK_DEATHS = 5
STOP_WAIT = 25.0           # 끄기를 부탁한 뒤 기다리는 시간 (Redis 저장 포함)
GONE_WAIT = 10.0           # 프로세스 나무째 끝낸 뒤 정말 꺼졌는지 기다리는 시간
BUSY_GRACE = 60.0          # 포트는 쥐었는데 /central/info 가 답하지 않을 때 기다리는 시간 (느린 중앙) — 넘으면 '다른 프로그램'
#: 중앙이 사람이 껐을 때 데이터 폴더에 남기는 표시 (central_app.STOPPED_MARK) — 이것을 보면 다시 켜지 않는다
STOPPED_MARK = "stopped.json"
CHUNK = 256 * 1024

STATE_TEXT = {
    "off": "꺼짐", "preparing": "준비 중", "downloading": "중앙 프로그램 받는 중", "starting": "켜는 중",
    "running": "켜짐", "restarting": "다시 켜는 중", "stopping": "끄는 중", "failed": "켜지 못함",
}


class CentralMissing(Exception):
    """central.exe 가 없고 받지도 못했다 — 사람에게 보일 말."""


class CentralBadFile(Exception):
    """받은 파일의 크기나 해시가 맞지 않는다."""


def release_url(version, name, repo=RELEASE_REPO):
    return f"https://github.com/{repo}/releases/download/{version}/{name}"


def api_url(version, repo=RELEASE_REPO):
    return f"https://api.github.com/repos/{repo}/releases/tags/{version}"


def http_fetch(url, timeout=30.0):
    """urlopen — 받는 쪽이 읽고 닫는다. 시험은 이것을 바꿔 끼운다."""
    req = urllib.request.Request(url, headers={"User-Agent": "coredot-printer central-host"})
    return urllib.request.urlopen(req, timeout=timeout)


def parse_digest(text):
    """GitHub 의 'sha256:abcd…' → 'abcd…'. 다른 모양이면 빈칸."""
    text = str(text or "")
    if text.startswith("sha256:") and len(text) == 7 + 64:
        return text[7:].lower()
    return ""


class CentralHost:
    """이 PC 의 중앙 하나. base = 코어닷프린트가 있는 폴더 (exe 옆), folder = 그 안의 '중앙제어'."""

    def __init__(self, base, version=CENTRAL_VERSION, port=CENTRAL_PORT, fetch=http_fetch,
                 popen=subprocess.Popen, on_state=None, base_url=None, api=None, kill_tree=None):
        self.base = base
        self.folder = os.path.join(base, FOLDER_NAME)
        self.version = version
        self.port = port
        self.fetch = fetch
        self.popen = popen
        self.on_state = on_state or (lambda state, message: None)
        self.base_url = base_url or (lambda name: release_url(self.version, name))   # 시험 · 다른 곳에서 받기
        self.api = api or (lambda: api_url(self.version))
        self.kill_tree = kill_tree or _kill_tree
        self.state = "off"
        self.message = ""
        self.proc = None
        self.adopted = False
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._spawn_lock = threading.Lock()   # stop() 이 proc 를 읽은 뒤로는 새로 띄우지 않게 (켜는 중에 끄면 주인 없는 central.exe)
        self._since = 0.0                     # 이번에 띄우거나 이어받은 때 (time.time) — 그 뒤의 '사람이 껐다' 표시만 본다
        self.progress = (0, 0)   # 받는 중 (받은 바이트, 전체)

    # -- 경로 ------------------------------------------------------------
    def _here_or_old(self, new, old):
        """'중앙제어' 안의 것. 그것이 없고 예전 자리(코어닷프린트 옆)에만 있으면 예전 것 — 아직 옮기지 못했다
        (그 자리의 중앙이 돌고 있거나 옮기기가 실패). 데이터를 새 빈 폴더로 시작하면 큐가 둘로 갈린다."""
        if not os.path.exists(new) and os.path.exists(old):
            return old
        return new

    @property
    def exe_path(self):
        return self._here_or_old(os.path.join(self.folder, EXE_NAME), os.path.join(self.base, EXE_NAME))

    @property
    def data_dir(self):
        return self._here_or_old(os.path.join(self.folder, DATA_DIR_NAME), os.path.join(self.base, OLD_DATA_DIR_NAME))

    def _gather_old(self):
        """10-28 전 판까지 코어닷프린트 옆에 바로 두던 central.exe · central.exe.json · 중앙데이터 를 '중앙제어' 로 옮긴다.
        중앙이 돌고 있지 않을 때만 부른다 (도는 중앙의 Redis 가 데이터를 쥐고 있다). 새 자리에 이미 있으면 그대로 두고,
        못 옮기면 다음에 — 그동안은 `_here_or_old` 가 예전 자리를 쓴다. 옮긴 것의 이름 목록."""
        moved = []
        for old_name, new_name in ((OLD_DATA_DIR_NAME, DATA_DIR_NAME), (EXE_NAME, EXE_NAME), (MARKER_NAME, MARKER_NAME)):
            old = os.path.join(self.base, old_name)
            new = os.path.join(self.folder, new_name)
            if not os.path.exists(old) or os.path.exists(new):
                continue
            try:
                os.makedirs(self.folder, exist_ok=True)
                os.replace(old, new)
                moved.append(old_name)
            except OSError as e:
                logger.warning("[이 PC 를 중앙으로] %s 를 %s 폴더로 옮기지 못했습니다 — 이번엔 예전 자리를 씁니다: %s", old_name, FOLDER_NAME, e)
        if moved:
            logger.info("[이 PC 를 중앙으로] %s 를 %s 로 옮겼습니다", " · ".join(moved), self.folder)
        return moved

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def dashboard_url(self):
        return f"http://localhost:{self.port}"

    def command(self):
        """중앙을 띄우는 한 줄 — 합칠 때는 여기만 바꾼다."""
        # --behind-coredot: 키오스크 사이트는 이 프로그램(8000)으로 보내고 여기서 토큰으로 넘긴다 — 중앙은 토큰 없는 접수를 끈다
        return [self.exe_path, "--data", self.data_dir, "--port", str(self.port), "--no-browser", "--behind-coredot"]

    # -- 상태 ------------------------------------------------------------
    def _set(self, state, message=""):
        if state == self.state and message == self.message:
            return
        self.state, self.message = state, message
        level = logging.WARNING if state in ("failed", "restarting") else logging.INFO
        logger.log(level, "[이 PC 를 중앙으로] %s%s", STATE_TEXT.get(state, state), f" — {message}" if message else "")
        try:
            self.on_state(state, message)
        except Exception:
            logger.exception("[이 PC 를 중앙으로] 화면에 알리지 못함")

    @property
    def running(self):
        return self.state == "running"

    # -- 중앙에 묻기 (루프백) --------------------------------------------------
    def _get(self, path, timeout=3.0):
        try:
            with urllib.request.urlopen(self.url + path, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            e.close()   # 답(소켓)을 쥐고 있다 — 5초마다 묻는 동안 쌓이지 않게
            raise
        return json.loads(raw) if raw else None

    def info(self):
        """그 포트의 중앙 — /central/info (열린 길). 중앙이 아니거나 안 닿으면 None."""
        try:
            data = self._get("/central/info")
        except Exception:
            return None
        return data if isinstance(data, dict) and data.get("id") else None

    def join_key(self):
        """이 PC 의 코어닷프린트가 자기 중앙에 붙을 연결 키 — 이 PC 자신(루프백)이라 보인다."""
        try:
            data = self._get("/central/join-key")
        except Exception:
            return ""
        return str((data or {}).get("key") or "")

    def handover(self):
        """바꾸기 전 점검 — 남은 장 · 키오스크 PC 들의 보낼 줄. 못 물으면 None."""
        try:
            data = self._get("/admin/handover")
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    # -- 받기 ------------------------------------------------------------
    def _read_marker(self):
        """쓸 central.exe 옆의 표시 (예전 자리의 exe 면 예전 자리의 표시)."""
        try:
            with open(os.path.join(os.path.dirname(self.exe_path), MARKER_NAME), "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _expected(self):
        """받을 파일의 {size, sha256} — 릴리스의 central.json, 없으면 GitHub 가 적어 둔 해시."""
        try:
            with self.fetch(self.base_url(MANIFEST_NAME), 20) as r:
                data = json.loads(r.read().decode("utf-8-sig"))
            if str(data.get("version")) == self.version and len(str(data.get("sha256") or "")) == 64:
                return {"size": int(data["size"]), "sha256": str(data["sha256"]).lower()}
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        except (ValueError, KeyError, TypeError):
            pass
        with self.fetch(self.api(), 20) as r:
            release = json.loads(r.read().decode("utf-8"))
        asset = next((a for a in release.get("assets") or [] if a.get("name") == EXE_NAME), None)
        digest = parse_digest((asset or {}).get("digest"))
        if not asset or not digest:
            raise CentralBadFile(f"릴리스 {self.version} 에서 {EXE_NAME} 의 해시를 찾지 못했습니다 — 받은 파일을 확인할 수 없어 쓰지 않습니다")
        return {"size": int(asset.get("size") or 0), "sha256": digest}

    def download(self):
        """central.exe 를 받아 크기 · 해시를 확인하고 '중앙제어' 폴더에 둔다. 틀리면 지우고 CentralBadFile."""
        self._set("downloading", f"v{self.version}")
        expected = self._expected()
        os.makedirs(self.folder, exist_ok=True)
        target = os.path.join(self.folder, EXE_NAME)   # 예전 자리의 exe 가 있어도 받은 것은 늘 이 폴더에
        part = target + ".part"
        h = hashlib.sha256()
        got = 0
        try:
            with self.fetch(self.base_url(EXE_NAME), 60) as r, open(part, "wb") as out:
                while True:
                    block = r.read(CHUNK)
                    if not block:
                        break
                    out.write(block)
                    h.update(block)
                    got += len(block)
                    self.progress = (got, expected["size"])
                    if got > expected["size"] > 0:
                        raise CentralBadFile("받은 파일이 릴리스에 적힌 크기보다 큽니다")
            if expected["size"] and got != expected["size"]:
                raise CentralBadFile(f"받은 크기 {got} ≠ 릴리스의 {expected['size']} — 받다 끊겼을 수 있습니다")
            if h.hexdigest() != expected["sha256"]:
                raise CentralBadFile("받은 파일의 해시가 릴리스와 다릅니다 — 쓰지 않습니다")
            os.replace(part, target)
        finally:
            if os.path.exists(part):
                try:
                    os.remove(part)
                except OSError:
                    pass
        with open(os.path.join(self.folder, MARKER_NAME), "w", encoding="utf-8") as f:
            json.dump({"version": self.version, **expected}, f)
        logger.info("[이 PC 를 중앙으로] central.exe v%s 를 받았습니다 (%d바이트, 해시 확인)", self.version, got)

    def ensure_exe(self):
        """쓸 central.exe 의 경로. 없거나 판이 다르면 받는다. 못 받으면 — 있던 것이 있으면 그것, 없으면 CentralMissing."""
        have = os.path.exists(self.exe_path)
        marker = self._read_marker() if have else None
        if have and marker and marker.get("version") == self.version:
            return self.exe_path   # 받아서 확인한 그 판 (해시는 받을 때 봤다 — 켤 때마다 40MB 를 읽지 않는다)
        try:
            self.download()
            return self.exe_path
        except Exception as e:
            if have:
                why = f"판 {marker.get('version')}" if marker else "직접 넣은 파일"
                logger.warning("[이 PC 를 중앙으로] v%s 를 받지 못해 있던 central.exe(%s)로 켭니다 — %s", self.version, why, e)
                return self.exe_path
            if isinstance(e, CentralBadFile):
                raise
            try:
                os.makedirs(self.folder, exist_ok=True)   # 넣으라는 그 폴더가 있게
            except OSError:
                pass
            raise CentralMissing(f"central.exe 를 받지 못했습니다 ({e}).\n인터넷이 안 되면 central.exe(v{self.version})를 "
                                 f"이 폴더에 넣고 다시 켜세요:\n{self.folder}") from e

    # -- 켜고 끄기 ---------------------------------------------------------
    def start(self):
        """켠다 (뒤에서). 이미 돌고 있으면 그대로. 끄고 있던 줄이 아직 살아 있으면 끝나기를 기다린 뒤 새로 (예전엔 그냥 돌아가
        끈 뒤 다시 켜도 아무 일도 없었다 — 다시 점검의 리뷰)."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                if not self._stop.is_set():
                    return
                self._thread.join(10.0)
                if self._thread.is_alive():
                    logger.warning("[이 PC 를 중앙으로] 끄던 것이 아직 끝나지 않아 다시 켜지 못했습니다 — 잠시 뒤 다시 켜세요")
                    return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="central-host")
            self._thread.start()

    def _spawn(self):
        os.makedirs(self.folder, exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with self._spawn_lock:
            if self._stop.is_set():
                return False   # 받는 사이 꺼 달라고 했다 — 띄우지 않는다
            self._since = time.time()
            self.proc = self.popen(self.command(), cwd=self.folder, creationflags=flags,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.adopted = False
        return True

    def _stopped_by_person(self):
        """방금 꺼진 것이 사람이 끈 것인가 — 띄운 것은 종료 코드 0, 이어받은 것은 중앙이 남긴 표시(stopped.json, 이번 뒤의 것)."""
        if self.proc is not None and self.proc.poll() == 0:
            return True
        try:
            return os.path.getmtime(os.path.join(self.data_dir, STOPPED_MARK)) >= self._since - 1
        except OSError:
            return False

    def _wait_up(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._stop.is_set():
            if self.info():
                return True
            if self.proc is not None and self.proc.poll() is not None:
                return False   # 켜다 죽었다
            self._stop.wait(0.5)
        return False

    def _run(self):
        quick = 0
        delay = 2.0
        busy_since = None
        self._set("preparing")
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                if self.info():
                    busy_since = None
                    if not (self.adopted and self.proc is None):
                        self._since = time.time()
                    self.adopted, self.proc = True, None   # 이미 돌고 있다 — 코어닷프린트만 다시 켠 경우
                    logger.info("[이 PC 를 중앙으로] 포트 %d 에서 이미 도는 중앙을 이어서 지켜봅니다", self.port)
                else:
                    if _port_busy(self.port):
                        # 포트는 쥐었는데 답이 없다 — 지켜보던 중앙이 잠깐 느린 것일 수 있다. 예전엔 바로 '다른 프로그램' 으로
                        # 영영 멈췄다 (다시 점검의 리뷰). 한동안 기다리다 그래도면 그때
                        busy_since = busy_since or time.monotonic()
                        if time.monotonic() - busy_since > BUSY_GRACE:
                            self._set("failed", f"포트 {self.port} 을 다른 프로그램이 쓰고 있습니다")
                            return
                        self._set("restarting", "중앙이 답하지 않아 기다리는 중")
                        self._stop.wait(min(5.0, BUSY_GRACE / 10))
                        continue
                    busy_since = None
                    self._gather_old()   # 아무것도 안 돌 때만 — 예전 자리의 것을 '중앙제어' 로
                    self.ensure_exe()
                    if self._stop.is_set():
                        break
                    self._set("starting")
                    if not self._spawn():
                        break
                    if not self._wait_up(START_WAIT):
                        raise RuntimeError("중앙이 답하지 않습니다 — "
                                           f"{os.path.join(self.data_dir, 'logs')} 의 central 로그를 보세요")
                self._set("running")
                self._watch()
                if not self._stop.is_set() and self._stopped_by_person():
                    # 중앙 화면에서 '중앙 끄기' — 다시 켜지 않는다 (예전엔 2초 뒤 다시 켜, 다른 PC 로 옮기는 중인 옛 중앙이 되살아났다)
                    self.proc = None
                    self._set("off", "중앙 화면에서 껐습니다 — 다시 켜려면 '이 PC 를 중앙으로' 를 껐다 켜세요")
                    return
            except (CentralMissing, CentralBadFile) as e:
                self._set("failed", str(e))
                return
            except Exception as e:
                logger.warning("[이 PC 를 중앙으로] %s", e)
            if self._stop.is_set():
                break
            quick = quick + 1 if time.monotonic() - started < QUICK_DEATH else 0
            if quick >= MAX_QUICK_DEATHS:
                self._set("failed", f"켜자마자 {quick}번 꺼졌습니다 — {os.path.join(self.data_dir, 'logs')} 의 central 로그를 보세요")
                return
            delay = 2.0 if not quick else min(delay * 2, 30.0)
            self._set("restarting", f"중앙이 꺼져 {int(delay)}초 뒤 다시 켭니다")
            self._stop.wait(delay)
        if self.state != "stopping":   # 끄는 중이면 stop() 이 다 끈 뒤에 '꺼짐' 으로
            self._set("off")

    def _watch(self):
        """돌고 있는 동안 지켜본다 — 끝나면(죽음 · 끄기) 돌아온다."""
        misses = 0
        while not self._stop.is_set():
            if self.proc is not None:
                if self.proc.poll() is not None:
                    logger.warning("[이 PC 를 중앙으로] 중앙이 꺼졌습니다 (종료 코드 %s)", self.proc.returncode)
                    return
            else:
                misses = 0 if self.info() else misses + 1
                if misses >= ADOPTED_MISSES:
                    logger.warning("[이 PC 를 중앙으로] 지켜보던 중앙이 %d번 연달아 답하지 않습니다", misses)
                    return
            self._stop.wait(WATCH_EVERY)

    def stop(self, timeout=STOP_WAIT):
        """끈다 — 중앙에 끄기를 부탁하고(Redis 저장) 기다린다. 안 꺼지면 끝낸다. 꺼졌으면 True."""
        self._set("stopping")
        self._stop.set()
        with self._spawn_lock:
            pass   # 띄우는 중이었으면 끝날 때까지 — 이 뒤로는 새로 띄우지 않는다 (_spawn 이 _stop 을 본다)
        try:
            req = urllib.request.Request(self.url + "/admin/shutdown?force=true", data=b"", method="POST")
            urllib.request.urlopen(req, timeout=5).close()
        except Exception as e:
            logger.warning("[이 PC 를 중앙으로] 끄기 요청이 닿지 않았습니다 — %s", e)
        deadline = time.monotonic() + timeout
        done = False
        while time.monotonic() < deadline:
            if self.proc is not None:
                if self.proc.poll() is not None:
                    done = True
                    break
            elif not self.info():
                done = True
                break
            time.sleep(0.3)
        if not done and self.proc is not None:
            logger.warning("[이 PC 를 중앙으로] %d초 안에 꺼지지 않아 프로세스 나무째 끝냅니다", int(timeout))
            self.kill_tree(self.proc)
            deadline = time.monotonic() + GONE_WAIT
            while time.monotonic() < deadline and not done:
                done = self.proc.poll() is not None and not self.info()
                if not done:
                    time.sleep(0.3)
            if not done:
                logger.warning("[이 PC 를 중앙으로] 중앙을 끝내지 못했습니다 — 포트 %d 를 쥔 프로그램을 작업 관리자에서 "
                               "끝내세요", self.port)
        if self._thread:
            self._thread.join(2.0)
        self.proc = None
        self._set("off")
        return done


def _kill_tree(proc):
    """그 프로세스와 그 아래(안쪽 서버 · Redis)를 모두 끝낸다 — 윈도우 taskkill /T. 됐으면 True.

    central.exe 는 한 파일 exe 라 바깥(풀어 주는 쪽)만 끝내면 안쪽 서버가 살아남아 포트를 쥐었다 (B 전체 검증에서 실제 exe 로 찾음)."""
    try:
        done = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except Exception as e:
        logger.warning("[이 PC 를 중앙으로] taskkill 을 쓰지 못했습니다 — %s", e)
        done = False
    if not done:
        try:
            proc.kill()
        except Exception:
            pass
    return done


def _port_busy(port):
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0
