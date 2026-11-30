# -*- coding: utf-8 -*-
"""인쇄가 막혔는지 — 대기열이 넘어가지 않는 것을 본다 (2026-11-27).

인쇄가 실제로 끝났는지는 프린터가 알려 주지 않는다 (/print-jobs 의 done 은 '윈도우에 넘겼다' 까지다). 대신 막힘은 알 수 있다:
장이 나오면 윈도우 인쇄 대기열에서 빠지고, 막히면 앞 장이 그대로 남아 뒤 장이 쌓인다. 그래서 프린터마다

1. 프린터 상태 — 윈도우가 아는 것: 오프라인 · 용지 걸림 · 용지 없음 · 덮개 열림 · 오류 · 일시 중지 · USB 뽑힘.
   (엡손 등은 용지 · 잉크를 자기 상태 창에만 보여 줘 윈도우가 모를 수 있다 — 그때는 2 · 3 으로 잡힌다)
2. 윈도우 대기열 — 맨 앞 장이 STUCK_SECONDS 동안 그대로면(빠지지도, 찍힌 쪽 수 · 상태가 바뀌지도 않으면) 막힘.
   장에 붙은 오류 표시(오류 · 오프라인 · 용지 없음 · 사용자 조치 필요 · 막힘)도 본다.
3. 이 프로그램의 큐 — 한 장을 윈도우로 넘기는 데 STUCK_SECONDS 를 넘기면 막힘 (스풀러가 멈춘 경우).

를 CHECK_SECONDS 마다 보고, 막히기 시작할 때 · 풀릴 때 로그에 한 줄씩 남긴다. 결과는 `GET /status` 의 printers 칸.
"""
import logging
import threading
import time

from . import usbport

logger = logging.getLogger(__name__)

CHECK_SECONDS = 10.0
STUCK_SECONDS = 120.0

# GetPrinter(2) 의 Status — 앞에 있을수록 먼저 알린다
PRINTER_FLAGS = (
    (0x00000080, "offline", "프린터가 오프라인입니다 (전원·케이블 확인)"),
    (0x00000008, "error", "용지 걸림"),
    (0x00000010, "error", "용지가 없습니다"),
    (0x00400000, "error", "덮개가 열려 있습니다"),
    (0x00040000, "error", "잉크(토너)가 없습니다"),
    (0x00100000, "error", "프린터 앞에서 조치가 필요합니다"),
    (0x00000002, "error", "프린터 오류"),
    (0x00000001, "paused", "프린터가 일시 중지 상태입니다"),
)
PRINTER_WORK_OFFLINE = 0x00000400   # Attributes — '오프라인으로 프린터 사용'

# EnumJobs 의 Status
JOB_FLAGS = (
    (0x00000040, "용지가 없습니다"),
    (0x00000020, "프린터가 오프라인입니다"),
    (0x00000400, "프린터 앞에서 조치가 필요합니다"),
    (0x00000200, "대기열이 막혔습니다"),
    (0x00000002, "인쇄 오류"),
    (0x00000001, "일시 중지된 장이 있습니다"),
)

STUCK_TEXT = "인쇄가 넘어가지 않습니다 (대기열 막힘)"

PROBLEM_STATES = ("offline", "error", "paused", "disconnected", "missing")


def printer_state(name, presence=None):
    """윈도우가 아는 그 프린터의 상태 {state, detail}. state: ready / offline / error / paused / disconnected / missing."""
    import win32print

    try:
        handle = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(handle, 2)
        finally:
            win32print.ClosePrinter(handle)
    except Exception as e:
        return {"state": "missing", "detail": f"프린터를 열 수 없습니다 ({e})"}
    if usbport.is_disconnected(info.get("pPortName"), presence if presence is not None else usbport.usb_port_presence()):
        return {"state": "disconnected", "detail": "연결 안 됨 (이 PC 에 꽂혀 있지 않습니다)"}
    if int(info.get("Attributes", 0) or 0) & PRINTER_WORK_OFFLINE:
        return {"state": "offline", "detail": "프린터가 오프라인입니다 (전원·케이블 확인)"}
    status = int(info.get("Status", 0) or 0)
    for bit, state, detail in PRINTER_FLAGS:
        if status & bit:
            return {"state": state, "detail": detail}
    return {"state": "ready", "detail": ""}


def windows_jobs(name):
    """윈도우 대기열의 장 [{id, doc, status, pages}] (앞 장부터). 못 읽으면 None."""
    import win32print

    try:
        handle = win32print.OpenPrinter(name)
        try:
            jobs = win32print.EnumJobs(handle, 0, 999, 1) or []
        finally:
            win32print.ClosePrinter(handle)
    except Exception:
        return None
    out = [{"id": int(j.get("JobId", 0) or 0), "doc": str(j.get("pDocument", "") or ""),
            "status": int(j.get("Status", 0) or 0), "pages": int(j.get("PagesPrinted", 0) or 0)} for j in jobs]
    return sorted(out, key=lambda j: j["id"])


class PrintWatch:
    """프린터마다 대기열이 넘어가는지 지켜본다. 윈도우 읽기는 주입받는다 (시험은 가짜로)."""

    def __init__(self, printers, local_busy, read_state=printer_state, read_jobs=windows_jobs,
                 presence=usbport.usb_port_presence, clock=time.monotonic, stuck_seconds=STUCK_SECONDS):
        """printers() → 지켜볼 프린터 이름들. local_busy() → [(프린터, 지금 상태로 지낸 초)] — 이 프로그램 큐에서 넘기는 중인 장."""
        self._printers = printers
        self._local_busy = local_busy
        self._read_state = read_state
        self._read_jobs = read_jobs
        self._presence = presence
        self._clock = clock
        self.stuck_seconds = stuck_seconds
        self._lock = threading.Lock()
        self._seen = {}        # (프린터, 윈도우 작업 ID) → (마지막 모양, 그 모양이 된 때)
        self._report = []      # 마지막으로 본 결과
        self._alerted = {}     # 프린터 → 알린 문제 글 (같은 글은 다시 남기지 않는다)
        self._thread = None
        self._stop = threading.Event()

    # -- 판단 (순수) --------------------------------------------------------------
    def assess(self, name, state, jobs, busy_seconds):
        """한 프린터의 결과 {printer, state, detail, queued, stalled_seconds, stuck, ok, problem}."""
        now = self._clock()
        jobs = jobs or []
        live = set()
        stalled = 0.0
        job_problem = ""
        for job in jobs:
            key = (name, job["id"])
            live.add(key)
            shape = (job["status"], job["pages"])
            last = self._seen.get(key)
            if last is None or last[0] != shape:
                self._seen[key] = (shape, now)
        for key in [k for k in self._seen if k[0] == name and k not in live]:
            del self._seen[key]   # 빠진 장 — 나왔거나 지워졌다
        if jobs:
            head = jobs[0]
            stalled = now - self._seen[(name, head["id"])][1]
            for bit, text in JOB_FLAGS:
                if head["status"] & bit:
                    job_problem = text
                    break
        stalled = max(stalled, busy_seconds or 0.0)
        stuck = bool(jobs or busy_seconds) and stalled >= self.stuck_seconds
        printer_problem = state.get("state") in PROBLEM_STATES
        if printer_problem:
            problem = state.get("detail") or state.get("state")
        elif job_problem:
            problem = job_problem
        elif stuck:
            # 글은 고정 — 분이 바뀔 때마다 글이 달라져 로그 · 관리자 화면이 같은 막힘을 새 문제로 보지 않게 (1.0.2). 얼마나는 stalled_seconds
            problem = STUCK_TEXT
        else:
            problem = ""
        return {"printer": name, "state": state.get("state", "unknown"), "detail": state.get("detail", ""),
                "queued": len(jobs), "stalled_seconds": int(stalled), "stuck": stuck,
                "ok": not problem, "problem": problem}

    def check_once(self):
        names = [n for n in dict.fromkeys(self._printers() or []) if n]
        busy = {}
        for printer, seconds in self._local_busy() or []:
            busy[printer] = max(busy.get(printer, 0.0), seconds)
        try:
            presence = self._presence()
        except Exception:
            presence = None
        report = []
        for name in names:
            try:
                state = self._read_state(name, presence)
            except Exception as e:
                state = {"state": "unknown", "detail": str(e)}
            jobs = self._read_jobs(name)
            with self._lock:
                result = self.assess(name, state, jobs, busy.get(name, 0.0))
            report.append(result)
            self._log_change(result)
        with self._lock:
            self._report = report
        return report

    def _log_change(self, result):
        name, problem = result["printer"], result["problem"]
        before = self._alerted.get(name, "")
        if problem and problem != before:
            logger.warning("[인쇄 확인] %s — %s (대기 %d장)", name, problem, result["queued"])
        elif not problem and before:
            logger.warning("[인쇄 확인] %s — 다시 정상입니다", name)
        self._alerted[name] = problem

    def report(self):
        with self._lock:
            return [dict(r) for r in self._report]

    # -- 뒤에서 돌기 -------------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="print-watch")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.check_once()
            except Exception:
                logger.exception("[인쇄 확인] 프린터 상태를 보지 못했습니다")
            self._stop.wait(CHECK_SECONDS)
