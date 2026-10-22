# -*- coding: utf-8 -*-
"""가짜 프린터 (부하 시험) — 켜면 이 PC 는 아무것도 인쇄하지 않고, 프린터마다 한 장에 몇 초씩 걸리는 것처럼 흉내 낸다.

예전엔 중앙의 SIMULATE_PRINT · DRY_RUN 이었다 (B5 에서 없앴다). 프린터는 늘 그 프린터가 꽂힌 PC 의 이 프로그램이 다루므로
가짜도 여기서 — 중앙의 배분 · 장부 · '확인 필요' · 이 PC 의 큐와 윈도우 대기열 읽기는 진짜 길 그대로 돈다:

- 인쇄 큐(jobs.PrintJobQueue)가 윈도우로 넘기는 대신 이 가짜 대기열에 넣는다 (그림은 진짜처럼 열어 본다 — 깨졌으면 실패)
- 한 대에 여러 장이 오면 차례로 — 한 장에 seconds(기본 20~25초)
- fault_rate 비율의 장은 중간에 fault_seconds 동안 '용지 없음'(0x40)에 걸렸다가 이어서 나온다 — '실패' 가 아니라 '확인 필요'
- 이 PC 에 프린터가 없어도 시험할 수 있게 '가짜 프린터 1 · 2' 를 더 알린다 (프린터 줄로 본다)

신호의 mode 가 simulate 가 되어 중앙 대시보드에 빨간 띠가 뜬다 — **행사 중에는 켜 두지 말 것** ('완료' 인데 안 나온다).
"""
import os
import random
import threading
import time

NAMES = ("가짜 프린터 1", "가짜 프린터 2")
PAPERS = [{"name": "4x6", "id": 1001, "width_mm": 101.6, "height_mm": 152.4},
          {"name": "A4", "id": 9, "width_mm": 210.0, "height_mm": 297.0}]
PAPER = {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4}
PAPER_OUT = 0x40   # JOB_STATUS_PAPEROUT — 중앙이 '확인 필요' 로 읽는다

_active = None
_lock = threading.Lock()


def parse_seconds(text):
    """'20-25' → (20, 25), '22' → (22, 22). 틀리면 (20, 25)."""
    try:
        lo, _, hi = str(text).partition("-")
        low = float(lo.strip())
        return low, float(hi.strip()) if hi.strip() else low
    except ValueError:
        return 20.0, 25.0


class FakeSpool:
    """프린터별 가짜 윈도우 대기열."""

    def __init__(self, seconds=(20.0, 25.0), fault_rate=0.05, fault_seconds=45.0, clock=time.time, rng=None,
                 decode=True):
        self.seconds = seconds
        self.fault_rate = fault_rate
        self.fault_seconds = fault_seconds
        self.clock = clock
        self.rng = rng or random.Random()
        self.decode = decode
        self._lock = threading.Lock()
        self._jobs = {}          # printer → [{doc, finish, stall_from, stall_until}]
        self._busy_until = {}    # printer → 그 프린터가 비는 때
        self.sent = 0
        self._next_id = 1000     # 가짜 윈도우 작업 ID

    def print_file(self, path, printer, filename=None, **_extra):
        """인쇄 큐의 print_func 자리 — 윈도우 대신 가짜 대기열에 넣는다 (곧바로 돌아온다, 윈도우가 받아 주듯)."""
        if self.decode:
            from PIL import Image

            with Image.open(path) as img:
                img.load()
        doc = filename or os.path.basename(path)
        with self._lock:
            now = self.clock()
            start = max(now, self._busy_until.get(printer, 0.0))
            finish = start + self.rng.uniform(*self.seconds)
            self._next_id += 1
            job = {"doc": doc, "finish": finish, "stall_from": 0.0, "stall_until": 0.0, "id": self._next_id}
            if self.fault_rate > 0 and self.rng.random() < self.fault_rate:
                job["stall_from"] = start + (finish - start) * 0.3
                job["stall_until"] = job["stall_from"] + self.fault_seconds
                job["finish"] += self.fault_seconds
            self._busy_until[printer] = job["finish"]
            self._jobs.setdefault(printer, []).append(job)
            self.sent += 1
            return job["id"]

    def _live(self, printer, now):
        live = [j for j in self._jobs.get(printer, []) if j["finish"] > now]
        if live:
            self._jobs[printer] = live
        else:
            self._jobs.pop(printer, None)
        return live

    @staticmethod
    def _stalled(job, now):
        return bool(job["stall_until"]) and job["stall_from"] <= now < job["stall_until"]

    def jobs(self, printer):
        """윈도우 대기열과 같은 모양 `[{doc, status, id}]` — 아직 안 나온 장. 걸린 장은 용지 없음 비트."""
        with self._lock:
            now = self.clock()
            return [{"doc": j["doc"], "status": PAPER_OUT if self._stalled(j, now) else 0, "id": j["id"]}
                    for j in self._live(printer, now)]

    def status(self, printer):
        with self._lock:
            now = self.clock()
            live = self._live(printer, now)
            stalled = any(self._stalled(j, now) for j in live)
        state = "error" if stalled else ("busy" if live else "ready")
        detail = "가짜 프린터 — 용지 없음(흉내)" if stalled else "가짜 프린터 (부하 시험)"
        return {"state": state, "detail": detail, "queued": len(live)}

    def cancel(self, printer, doc):
        with self._lock:
            before = self._jobs.get(printer, [])
            left = [j for j in before if j["doc"] != doc]
            self._jobs[printer] = left
            return len(before) - len(left)


def active():
    """켜져 있으면 그 가짜 대기열, 아니면 None."""
    return _active


def enable(seconds="20-25", fault_rate=0.05, fault_seconds=45.0, **kw):
    global _active
    with _lock:
        if _active is None:
            _active = FakeSpool(parse_seconds(seconds), float(fault_rate), float(fault_seconds), **kw)
        return _active


def disable():
    global _active
    with _lock:
        _active = None
