# -*- coding: utf-8 -*-
"""같은 인쇄를 한 번만 — 키오스크 사이트가 인쇄마다 붙이는 열쇠(job_key)로.

사이트는 20초 안에 답을 못 받으면 같은 열쇠로 한 번 더 보낸다. 첫 요청이 사실은 도착해 뽑히고 있었다면
두 장이 나온다. 같은 열쇠가 다시 오면 새로 뽑지 않고 첫 요청의 답을 돌려준다 — 첫 요청이 아직 처리 중이면
끝날 때까지 기다렸다가. [다시 인쇄]는 사이트가 새 열쇠를 만들므로 그대로 나간다.

외부 의존성이 없는 순수 로직이다 (기억은 메모리 — 프로그램을 다시 켜면 잊는다).
"""
import threading
import time

KEEP_SECONDS = 600.0     # 이만큼 지난 열쇠는 잊는다
WAIT_SECONDS = 60.0      # 같은 열쇠의 첫 요청이 끝나길 기다리는 상한


class StillWorking(Exception):
    """같은 열쇠의 첫 요청이 아직 끝나지 않았다 (기다리다 시간이 다 됐다)."""


class Once:
    def __init__(self, keep=KEEP_SECONDS, wait=WAIT_SECONDS, clock=time.monotonic):
        self.keep = keep
        self.wait = wait
        self.clock = clock
        self._lock = threading.Lock()
        self._items = {}   # key → {"at", "done": Event, "result", "ok"}

    def _forget_old(self):
        now = self.clock()
        for key in [k for k, v in self._items.items() if v["done"].is_set() and now - v["at"] > self.keep]:
            del self._items[key]

    def state(self, key):
        """'done' (끝난 답이 있다) · 'processing' (첫 요청이 아직 처리 중) · None (모른다 · 실패해 잊었다)."""
        with self._lock:
            item = self._items.get(key)
        if item is None:
            return None
        if not item["done"].is_set():
            return "processing"
        return "done" if item["ok"] else None

    def lookup(self, key):
        """그 열쇠의 끝난 답 (받은 적 없거나 아직 처리 중이거나 실패했으면 None)."""
        with self._lock:
            item = self._items.get(key)
        if item and item["done"].is_set() and item["ok"]:
            return item["result"]
        return None

    def run(self, key, work):
        """(결과, 다시 온 것인지). 열쇠가 없으면 늘 새로 한다. work 가 예외를 던지면 그 열쇠는 잊는다 — 다시 받는다."""
        if not key:
            return work(), False
        with self._lock:
            self._forget_old()
            item = self._items.get(key)
            mine = item is None
            if mine:
                item = {"at": self.clock(), "done": threading.Event(), "result": None, "ok": False}
                self._items[key] = item
        if not mine:
            if not item["done"].wait(self.wait):
                raise StillWorking(key)
            if item["ok"]:
                return item["result"], True
            return self.run(key, work)   # 첫 요청이 실패했다 — 이번 것을 새로 받는다
        try:
            result = work()
        except BaseException:
            with self._lock:
                self._items.pop(key, None)
            item["done"].set()
            raise
        item["result"], item["ok"] = result, True
        item["done"].set()
        return result, False
