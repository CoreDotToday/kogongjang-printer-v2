# -*- coding: utf-8 -*-
"""날짜별 인쇄 장수 — 키오스크 사이트가 `/print-image` 로 보낸 장을 센다 (2026-11-27, 지역별 인쇄 통계).

- sent: 윈도우 인쇄 대기열까지 넘긴 장 (종이가 실제로 나왔는지는 프린터가 알려 주지 않는다 — 막힘은 app/printwatch.py)
- failed: 넘기지 못한 장 (프린터 없음 · 드라이버 오류 · 양면 불가 등)

PC 의 날짜(한국)로 하루씩, 설정 옆 인쇄 기록 폴더(app/printed.py 와 같은 곳)의 print-count.json 하나에 남긴다.
KEEP_DAYS 가 지난 날짜는 지운다. 시험 인쇄([시험] 버튼 · 템플릿 시험)는 세지 않는다 — /print-image 로 온 것만.
"""
import json
import logging
import os
import threading
import time

from . import safefile

logger = logging.getLogger(__name__)

KEEP_DAYS = 90
FILE_NAME = "print-count.json"
KINDS = ("sent", "failed")


def _today(clock):
    return time.strftime("%Y-%m-%d", time.localtime(clock()))


class PrintCount:
    def __init__(self, folder, clock=time.time):
        self.path = os.path.join(folder, FILE_NAME)
        self.folder = folder
        self.clock = clock
        self._lock = threading.Lock()
        self._days = {}
        try:
            with open(self.path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for day, v in data.items():
                    if isinstance(v, dict):
                        self._days[day] = {k: int(v.get(k, 0) or 0) for k in KINDS}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            logger.warning("[인쇄 장수] 기록을 읽지 못했습니다 — 새로 셉니다: %s", e)

    def add(self, kind):
        if kind not in KINDS:
            return
        with self._lock:
            day = _today(self.clock)
            entry = self._days.setdefault(day, {k: 0 for k in KINDS})
            entry[kind] += 1
            self._forget_old()
            self._save()

    def _forget_old(self):
        cutoff = time.strftime("%Y-%m-%d", time.localtime(self.clock() - KEEP_DAYS * 86400))
        for day in [d for d in self._days if d < cutoff]:
            del self._days[day]

    def _save(self):
        try:
            os.makedirs(self.folder, exist_ok=True)
            fd, tmp = safefile.new_temp(self.folder, "count.")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._days, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError as e:
            logger.warning("[인쇄 장수] 기록을 남기지 못했습니다: %s", e)

    def days(self, n=31):
        """최근 n 일 [{date, sent, failed}] (오래된 날부터, 없는 날은 0)."""
        with self._lock:
            out = []
            now = self.clock()
            for i in range(n - 1, -1, -1):
                day = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
                v = self._days.get(day, {})
                out.append({"date": day, "sent": v.get("sent", 0), "failed": v.get("failed", 0)})
            return out
