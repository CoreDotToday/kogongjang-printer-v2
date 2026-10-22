# -*- coding: utf-8 -*-
"""중앙에 넘긴 장의 그림을 잠시 들고 있는다 (중앙 개편 D1-8, 기능 image-cache).

중앙은 보통 그 장을 보낸 PC 의 프린터에 맡긴다 (가까운 프린터). 예전엔 그 PC 가 방금 보낸 그림을
`GET /jobs/{번호}/image` 로 다시 받았다 — 스티커는 20MB 가 넘어 와이파이에서 몇 초. 이제 넘길 때 그림을 들고 있다가,
지시에 같은 지문(sha256)이 오면 그것으로 뽑는다. 지금 그 지시인지는 그림 없이 중앙에 묻는다 (probe — 초기화 · 다시 보냄).

- 메모리만 — 다시 켜지면 비고, 그러면 예전처럼 내려받는다
- MAX_BYTES 를 넘으면 오래된 것부터, MAX_AGE 가 지나면 버린다
- 지문은 뒤에서 (스레드) — 사이트에 답하는 길을 늦추지 않는다. 지시가 그보다 먼저 오면 WAIT 초까지 기다린다
"""
import hashlib
import threading
import time
from collections import OrderedDict

#: 들고 있는 그림의 합 (바이트) — 스티커 20MB 여러 장 · 포토카드 수십 장
MAX_BYTES = 160 * 1024 * 1024
#: 이만큼(초) 지난 그림은 버린다 — 줄이 길어도 그 사이엔 뽑힌다
MAX_AGE = 15 * 60
#: 지문을 계산 중인 그림을 기다리는 시간(초)
WAIT = 2.0


class ImageCache:
    def __init__(self, max_bytes=MAX_BYTES, max_age=MAX_AGE, clock=time.monotonic):
        self.max_bytes = max_bytes
        self.max_age = max_age
        self.clock = clock
        self._items = OrderedDict()   # sha256 → (넣은 때, 바이트) — 넣은 차례
        self._size = 0
        self._pending = 0
        self._cond = threading.Condition()

    def add(self, data):
        """중앙에 넘긴 그림 — 지문은 뒤에서 계산해 넣는다."""
        if not data or len(data) > self.max_bytes:
            return
        with self._cond:
            self._pending += 1
        threading.Thread(target=self._put, args=(data,), name="image-cache", daemon=True).start()

    def _put(self, data):
        try:
            sha = hashlib.sha256(data).hexdigest()
            with self._cond:
                old = self._items.pop(sha, None)
                if old is not None:
                    self._size -= len(old[1])
                self._items[sha] = (self.clock(), data)
                self._size += len(data)
                self._trim()
        finally:
            with self._cond:
                self._pending -= 1
                self._cond.notify_all()

    def _trim(self):
        now = self.clock()
        while self._items:
            sha, (at, data) = next(iter(self._items.items()))
            if self._size <= self.max_bytes and now - at <= self.max_age:
                break
            del self._items[sha]
            self._size -= len(data)

    def get(self, sha, wait=WAIT):
        """그 지문의 그림 (없으면 None). 지문을 계산 중인 그림이 있으면 wait 초까지 기다린다."""
        if not sha:
            return None
        deadline = time.monotonic() + wait
        with self._cond:
            while True:
                self._trim()
                item = self._items.get(sha)
                if item is not None:
                    return item[1]
                left = deadline - time.monotonic()
                if self._pending <= 0 or left <= 0:
                    return None
                self._cond.wait(left)

    def __len__(self):
        with self._cond:
            return len(self._items)
