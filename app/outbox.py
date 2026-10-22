# -*- coding: utf-8 -*-
"""중앙제어로 받은 열쇠(job_key)마다 한 기록 — 보낼 줄, 그리고 중앙에 보낸 장 · 이 PC 에서 뽑은 장의 기록 (app/ledger.py).

중앙에 닿지 않거나 받았는지 모를 때 카드를 버리지 않고 디스크에 들고 있다가 다시 보낸다.

같은 열쇠(job_key)로 다시 보내므로 중앙이 이미 받아 두었으면 그 장을 돌려줄 뿐 두 장이 되지 않는다.
예전엔 받았는지 모를 때 이 PC 에서 바로 뽑고 '빼 달라' 를 보냈는데, 중앙이 이미 프린터로 넘겼으면 두 장이 됐고
(무선 시험에서 실제로 났다), 넘기기만 하는 PC 는 사이트에 오류를 돌려줘 아무도 다시 누르지 않으면 빠졌다.

카드마다 그림(.bin)과 상태(.json)를 남긴다 — 프로그램이 다시 켜져도 이어서 보낸다. 보낸 뒤엔 그림을 지우고
상태만 하루 남긴다 (사이트가 `pending-<열쇠>` 로 상태를 묻는다).
상태: waiting(보낼 차례) · sent(중앙이 받음, print_no · central_id — 바로 보낸 장도, D1-5) · local(이 PC 에서 뽑음, local_job) ·
failed(error) · unknown(끝을 모름)
돌려받기 (개편 C-5, app/giveback.py): back(돌려받을 그림을 받아 둠 — 중앙엔 아직 '가져감' 안 알림) · taking('가져감' 을 보냄,
답을 모름) · taken(중앙이 가져감을 받음 — 이 PC 에서 뽑을 차례) → local. 그 셋은 하루가 지나도 지우지 않는다 (끝을 봐야 한다).
맡긴 장 (개편 C-6, app/entrusted.py): 중앙에 보낸(sent) 장의 그림을 '나옴' 을 들을 때까지 남긴다 (kept) — 중앙 PC 가 통째로 죽으면
운영자가 이 PC 에서 뽑을 수 있게. 이 PC 에서 뽑으면 local + direct (중앙이 돌아오면 '빼 달라').
"""
import hashlib
import json
import logging
import os
import tempfile
import threading
import time

logger = logging.getLogger(__name__)

KEEP_DONE_SECONDS = 24 * 3600
#: 맡긴 장(중앙에 보낸 장)의 그림을 남기는 상한 — 넘으면 오래된 것부터 지운다 (안전망일 뿐이다 — 보낼 줄의 자리를 먹지 않게)
KEPT_MAX_BYTES = 512 * 1024 * 1024
#: 돌려받기 중인 상태 — 끝을 보기 전에는 지우지 않는다 (submitting: 이 PC 의 큐에 넣는 중 — 켤 때 남아 있으면 넣었는지 모른다)
RETURNING = ("back", "taking", "taken", "submitting")
MAX_BYTES = 1024 * 1024 * 1024   # 1GB — 스티커 한 장이 20MB 남짓


def _name(key):
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:20]


class Outbox:
    def __init__(self, folder, send, interval=2.0, clock=time.time):
        """send(meta, image_path) → 상태 갱신 dict (state 등) 또는 None(아직 — 다음에 다시)."""
        self.folder = folder
        self.send = send
        self.interval = interval
        self.clock = clock
        self._lock = threading.Lock()
        self._items = {}
        self._thread = None
        self._stop = threading.Event()
        self._mono = {}   # 이 프로세스에서 넣은 장 — 나이는 시계(벽시계)가 뛰어도 맞게 monotonic 으로
        os.makedirs(folder, exist_ok=True)
        for fname in os.listdir(folder):
            if fname.endswith(".json"):
                try:
                    with open(os.path.join(folder, fname), "r", encoding="utf-8-sig") as f:
                        meta = json.load(f)
                    if isinstance(meta, dict) and meta.get("key"):
                        self._items[meta["key"]] = meta
                except (OSError, ValueError):
                    continue
        self._clear_orphans()
        self._forget_old()

    def _clear_orphans(self):
        """다시 켤 때 — 상태(.json) 없이 남은 그림(.bin)과 쓰다 만 임시 파일을 지운다. put() 은 그림을 먼저 쓰고 상태를
        나중에 써서, 그 사이에 꺼지면 그림(스티커 20MB)만 남아 아무도 지우지 않았다. 켤 때는 쓰는 중인 장이 없다."""
        known = {os.path.basename(self._paths(key)[1]) for key in self._items}
        for fname in os.listdir(self.folder):
            orphan = (fname.endswith(".bin") and fname not in known) or (fname.startswith(("item.", "image.")) and fname.endswith(".tmp"))
            if orphan:
                try:
                    os.remove(os.path.join(self.folder, fname))
                except OSError:
                    pass

    # -- 파일 ------------------------------------------------------------------
    def _paths(self, key):
        base = os.path.join(self.folder, _name(key))
        return base + ".json", base + ".bin"

    def _write_image(self, key, data):
        """그림을 임시 파일에 적고 디스크까지 내린 뒤 바꿔 끼운다 — 정전에 반쯤 적힌 그림이 남지 않게 (C 재검증: 맡긴 그림을
        그 자리에 덮어써, 깨진 그림으로 '가져감' 까지 하면 중앙은 '완료' 인데 이 PC 의 큐에서 실패했다). 그림의 지문."""
        _, image = self._paths(key)
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix="image.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, image)
        except BaseException:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return hashlib.sha256(data).hexdigest()

    def read_image(self, key, sha=""):
        """남긴 그림 — 지문(sha)이 있으면 맞을 때만. 없거나 깨졌으면 None."""
        try:
            with open(self._paths(key)[1], "rb") as f:
                data = f.read()
        except OSError:
            return None
        if sha and hashlib.sha256(data).hexdigest() != sha:
            logger.warning("[중앙제어] 남겨 둔 그림이 깨졌습니다 (%s) — 다시 받습니다", key)
            return None
        return data

    def _save(self, meta):
        path, _ = self._paths(meta["key"])
        fd, tmp = tempfile.mkstemp(dir=self.folder, prefix="item.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    def _bytes(self):
        total = 0
        for meta in self._items.values():
            if meta.get("state") == "waiting":
                total += int(meta.get("size") or 0)
        return total

    def _forget_old(self):
        now = self.clock()
        for key, meta in list(self._items.items()):
            if meta.get("state") in ("waiting", *RETURNING):
                continue
            if now - float(meta.get("done_at") or now) > KEEP_DONE_SECONDS:
                for path in self._paths(key):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                del self._items[key]

    # -- 넣기 · 묻기 ----------------------------------------------------------------
    def put(self, key, data, meta):
        """카드를 줄에 넣는다 (이미 있으면 그대로). 디스크에 다 쓴 뒤에 돌아온다. 줄이 너무 크면 OSError."""
        with self._lock:
            if key in self._items:
                return dict(self._items[key])
            if self._bytes() + len(data) > MAX_BYTES:
                raise OSError("중앙으로 보낼 줄이 가득 찼습니다")
        # 그림(최대 수십 MB)은 잠금 밖에서 — 쓰는 동안 /health 의 '보낼 줄 수' 가 멈추지 않게. 같은 열쇠는 Once 가 한 번만 들여보낸다
        _, image = self._paths(key)
        with open(image, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        with self._lock:
            if key in self._items:
                return dict(self._items[key])
            meta = {**meta, "key": key, "state": "waiting", "created": self.clock(), "size": len(data), "attempts": 0}
            self._save(meta)
            self._items[key] = meta
            self._mono[key] = time.monotonic()
        self._wake()
        return dict(meta)

    def note(self, key, meta):
        """그림 없이 끝난 기록만 남긴다 (이미 있으면 그대로). 하루 뒤 지운다."""
        with self._lock:
            if key in self._items:
                return dict(self._items[key])
            meta = {**meta, "key": key, "created": self.clock(), "done_at": self.clock(), "size": 0, "attempts": 0}
            try:
                self._save(meta)
            except OSError as e:
                logger.warning("[보낼 줄] 기록을 남기지 못했습니다: %s", e)
            self._items[key] = meta
            return dict(meta)

    def get(self, key):
        with self._lock:
            meta = self._items.get(key)
            return dict(meta) if meta else None

    # -- 돌려받기 (개편 C-5) ------------------------------------------------------------
    def image_path(self, key):
        return self._paths(key)[1]

    def keep_returned(self, key, data, meta):
        """중앙이 돌려준 장의 그림을 디스크에 — 상태 back. 그 열쇠의 기록(sent)이 있으면 그 기록을 이어 쓴다.
        이미 돌려받는 중(back · taking · taken)이거나 이 PC 에서 뽑은(local) 기록이면 그대로 두고 None."""
        with self._lock:
            current = self._items.get(key)
            if current is not None and current.get("state") not in ("sent", "unknown", "failed"):
                return None
        sha = self._write_image(key, data)
        with self._lock:
            current = self._items.get(key) or {"key": key, "created": self.clock(), "attempts": 0}
            record = {**current, **meta, "key": key, "state": "back", "size": len(data), "returned": True,
                      "returned_at": self.clock(), "image_sha": sha}
            record.pop("done_at", None)
            self._save(record)
            self._items[key] = record
            return dict(record)

    def update(self, key, expect=None, **changes):
        """기록 하나를 고친다 (없으면 None). 끝난 상태가 되면 done_at 을 적는다 — 하루 뒤 지운다.
        expect(상태들)를 주면 지금 상태가 그중 하나일 때만 — 아니면 None (돌려받기 · 되찾기가 같은 장을 두 번 뽑지 않게)."""
        with self._lock:
            current = self._items.get(key)
            if current is None or (expect is not None and current.get("state") not in expect):
                return None
            record = {**current, **changes}
            if record.get("state") not in ("waiting", *RETURNING):
                record.setdefault("done_at", self.clock())
            self._save(record)
            self._items[key] = record
            return dict(record)

    def drop_image(self, key):
        """그림을 지운다 — 맡긴 그림(kept) 표시도 함께 지운다 (그림 없이 '맡긴 장' 으로 내놓지 않게)."""
        try:
            os.remove(self._paths(key)[1])
        except OSError:
            pass
        with self._lock:
            meta = self._items.get(key)
            if meta is not None and meta.get("kept"):
                meta["kept"] = False
                try:
                    self._save(meta)
                except OSError:
                    pass

    def claim_sent(self, key, print_no, central_id):
        """보낼 줄에서 기다리던(waiting — 중앙이 받았을 수도 있는) 장을 중앙이 받았다고 알았다 — sent 로 (그림은 맡긴 장으로
        남긴다). waiting 일 때만 True. 정리하고 끌 때: 그 장을 돌려받아 뽑으면 보낼 줄이 다시 뽑지 않게 (C 끝 검토)."""
        with self._lock:
            meta = self._items.get(key)
            if meta is None or meta.get("state") != "waiting":
                return False
            meta.update(state="sent", print_no=int(print_no), central_id=central_id, done_at=self.clock(),
                        kept=os.path.exists(self._paths(key)[1]), kept_at=self.clock())
            self._save(meta)
            return True

    # -- 맡긴 장 (개편 C-6) -----------------------------------------------------------------
    def keep_image(self, key, data):
        """중앙에 보낸(sent) 장의 그림을 남긴다 — 이미 있거나 sent 가 아니면 그대로(False). 맡긴 그림이 KEPT_MAX_BYTES 를
        넘으면 오래된 것부터 지운다."""
        with self._lock:
            current = self._items.get(key)
            if current is None or current.get("state") != "sent" or current.get("kept"):
                return False
        _, image = self._paths(key)
        sha = self._write_image(key, data)
        with self._lock:
            current = self._items.get(key)
            if current is None or current.get("state") != "sent":
                try:
                    os.remove(image)
                except OSError:
                    pass
                return False
            current.update(kept=True, kept_at=self.clock(), size=len(data), image_sha=sha)
            self._save(current)
            # 넘치면 '나옴' 을 들은 장부터, 그다음 오래된 것부터 — 아직 기다리는 장의 그림을 나온 장보다 먼저 지우지 않게 (C 끝 검토)
            kept = sorted((m for m in self._items.values() if m.get("kept") and m.get("state") == "sent"),
                          key=lambda m: (not m.get("final_at"), float(m.get("kept_at") or 0)))
            total = sum(int(m.get("size") or 0) for m in kept)
            for old in kept:
                if total <= KEPT_MAX_BYTES or old["key"] == key:
                    break
                total -= int(old.get("size") or 0)
                self._unkeep(old)
        return True

    def _unkeep(self, meta):
        """(잠금 안에서) 맡긴 그림을 지운다 — 기록은 그대로."""
        try:
            os.remove(self._paths(meta["key"])[1])
        except OSError:
            pass
        meta.update(kept=False)
        try:
            self._save(meta)
        except OSError:
            pass

    def unkeep(self, key, states=("sent", "local", "failed", "unknown")):
        """맡긴 그림을 지운다 — 지금 상태가 states 일 때만 (그 사이 돌려받기가 같은 그림을 쓰기 시작했으면 두지 않는다)."""
        with self._lock:
            meta = self._items.get(key)
            if meta is not None and meta.get("kept") and meta.get("state") in states:
                self._unkeep(meta)

    def kept(self):
        """그림을 남긴 기록 — 맡긴 차례대로."""
        with self._lock:
            return sorted((dict(m) for m in self._items.values() if m.get("kept")),
                          key=lambda m: float(m.get("kept_at") or 0))

    def records(self, *states):
        """그 상태의 기록들 (사본)."""
        with self._lock:
            return [dict(m) for m in self._items.values() if m.get("state") in states]

    def has_image(self, key):
        return os.path.exists(self._paths(key)[1])

    def returning(self, *states):
        """돌려받기 중인 기록 (states 를 주면 그 상태만) — 받은 차례대로."""
        want = states or RETURNING
        with self._lock:
            return sorted((dict(m) for m in self._items.values() if m.get("state") in want),
                          key=lambda m: float(m.get("returned_at") or 0))

    def by_print_no(self, print_no, central_id=""):
        """중앙 번호로 — 그 중앙에 보낸(sent) 장의 기록 (central_id 를 주면 그 중앙 것만). 없으면 None.
        중앙이 돌려준 장(돌려받기, 개편 C)이나 사이트가 central-N 으로 묻는 장을 열쇠 기록과 잇는다."""
        if int(print_no or 0) <= 0:
            return None   # 0 = 초기화 전에 받은 장 (번호를 모름)
        with self._lock:
            # 돌려받은 장(back · taking · taken · 뽑은 local)과 맡겼다가 이 PC 에서 뽑은 장(direct)도 — 사이트는 central-N 으로
            # 계속 묻는다 (개편 C-5 · C-6)
            hits = [meta for meta in self._items.values()
                    if (meta.get("state") == "sent" or meta.get("returned") or meta.get("direct"))
                    and int(meta.get("print_no") or 0) == int(print_no)
                    and (not central_id or meta.get("central_id") == central_id)]
        # 초기화 뒤엔 번호가 다시 쓰인다 — 같은 (중앙, 번호) 가 둘이면 새 것이 지금 그 번호다
        return dict(max(hits, key=lambda m: float(m.get("created") or 0))) if hits else None

    def from_this_run(self, key):
        """이 프로그램이 켜진 뒤에 넣은 장인가 (아니면 지난번 실행에서 남은 장)."""
        return key in self._mono

    def age(self, meta):
        """그 장을 들고 있은 시간(초). 이 프로세스에서 넣은 장은 monotonic — 시계가 앞으로 뛰어도 서둘러 뽑거나 버리지 않게.
        다시 켜진 뒤의 장은 저장된 시각으로 (0 아래 · 하루 넘는 값은 자른다)."""
        mono = self._mono.get(meta.get("key"))
        if mono is not None:
            return time.monotonic() - mono
        return min(max(0.0, self.clock() - float(meta.get("created") or self.clock())), 24 * 3600.0)

    def stats(self):
        waiting = self.waiting()
        return len(waiting), int(max((self.age(m) for m in waiting), default=0))

    def waiting(self):
        with self._lock:
            return sorted((dict(m) for m in self._items.values() if m.get("state") == "waiting"),
                          key=lambda m: m.get("created") or 0)

    # -- 보내기 ---------------------------------------------------------------------
    def run_once(self):
        """기다리는 장을 오래된 것부터 한 번씩 보내 본다 (시험이 직접 부른다). 다음 시도 시각(next_try)이 아직이면 건너뛴다."""
        for meta in self.waiting():
            if float(meta.get("next_try") or 0) > self.clock():
                continue
            _, image = self._paths(meta["key"])
            if not os.path.exists(image):
                # 그림이 없다 (지우는 사이 꺼졌던 옛 판) — 보낼 수 없다. 끝을 모르는 장으로 남긴다
                update = {"state": "unknown", "error": "보낼 그림이 없어졌습니다 — 나왔는지 직접 확인하세요"}
                with self._lock:
                    current = self._items.get(meta["key"])
                    if current is not None and current.get("state") == "waiting":
                        current.update(update, done_at=self.clock())
                        try:
                            self._save(current)
                        except OSError:
                            pass
                continue
            try:
                update = self.send(meta, image)
            except Exception:
                logger.exception("[보낼 줄] %s 를 보내다 예외", meta["key"])
                update = None
            with self._lock:
                current = self._items.get(meta["key"])
                if current is None or current.get("state") != "waiting":
                    continue
                current["attempts"] = int(current.get("attempts") or 0) + 1
                done = False
                if update:
                    current.update(update)
                    if current.get("state") != "waiting":
                        current["done_at"] = self.clock()
                        done = True
                        if current.get("state") == "sent" and int(current.get("print_no") or 0):
                            # 중앙이 받았다 — 그림은 '나옴' 을 들을 때까지 남긴다 (맡긴 장, 개편 C-6)
                            current.update(kept=True, kept_at=self.clock())
                            done = False
                try:
                    self._save(current)
                except OSError as e:
                    logger.warning("[보낼 줄] 상태를 저장하지 못했습니다: %s", e)
                    done = False   # 그림을 지우지 않는다 — 다시 켜졌을 때 '보낼 차례' 인데 그림이 없게 되지 않게
                if done:
                    try:
                        os.remove(image)
                    except OSError:
                        pass
        with self._lock:
            self._forget_old()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="central-outbox")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _wake(self):
        pass   # 다음 차례(interval)에 보낸다 — 넣자마자 같은 실패를 되풀이하지 않게

    def _loop(self):
        while not self._stop.is_set():
            if self.waiting():
                self.run_once()
            else:
                # 기다리는 장이 없어도 오래된 기록은 지운다 — 중앙에 바로 보낸 장마다 기록이 남아(D1-5), 연결이 좋은 날엔
                # 다시 켤 때까지 하나도 안 지워져 수천 개가 쌓였다
                with self._lock:
                    self._forget_old()
            self._stop.wait(self.interval)
