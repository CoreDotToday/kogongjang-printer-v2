# -*- coding: utf-8 -*-
"""인쇄가 막혔는지 — 대기열이 넘어가지 않는 것을 본다 (2026-11-27).

인쇄가 실제로 끝났는지는 프린터가 알려 주지 않는다 (/print-jobs 의 done 은 '윈도우에 넘겼다' 까지다). 대신 막힘은 알 수 있다:
장이 나오면 윈도우 인쇄 대기열에서 빠지고, 막히면 앞 장이 그대로 남아 뒤 장이 쌓인다. 그래서 프린터마다

1. 프린터 상태 — 윈도우가 아는 것: 오프라인 · 용지 걸림 · 용지 없음 · 덮개 열림 · 오류 · 일시 중지 · USB 뽑힘.
   (엡손 등은 용지 · 잉크를 자기 상태 창에만 보여 줘 윈도우가 모를 수 있다 — 그때는 2 · 3 으로 잡힌다)
2. 윈도우 대기열 — 맨 앞 장이 STUCK_SECONDS 동안 그대로면(빠지지도, 찍힌 쪽 수 · 상태가 바뀌지도 않으면) 막힘.
   장에 붙은 오류 표시(오류 · 오프라인 · 용지 없음 · 사용자 조치 필요 · 막힘)도 본다.
3. 이 프로그램의 큐 — 한 장을 윈도우로 넘기는 데 STUCK_SECONDS 를 넘기면 막힘 (스풀러가 멈춘 경우).
4. USB 상태 바이트 (1.0.2) — USB 프린터에 직접 묻는 IEEE 1284 상태 (app/usbport.py). 장이 프린터 메모리로 다 넘어가
   윈도우 대기열에서 사라지고 윈도우 상태도 정상인데 용지가 없는 경우(엡손 L8050 현장 시험)를 잡는다. 1 · 2 · 3 이 정상일 때만 본다.
   기종마다 이 바이트를 제대로 주는지 몰라 보수적으로 판정한다 — usb_judgement.

를 CHECK_SECONDS 마다 보고, 막히기 시작할 때 · 풀릴 때 로그에 한 줄씩 남긴다. 결과는 `GET /status` 의 printers 칸.

줄의 USB 프린터가 뽑혀 같은 기종으로 꽂힌 다른 대기열로 보낼 때(app/livequeue.py, 1.0.3)는 그 대기열(live)의 상태 · 장 ·
USB 포트를 본다. 결과의 printer 는 줄 이름 그대로, using 칸에 live. 알림 글도 줄 이름으로 (괄호에 live).
"""
import logging
import os
import re
import threading
import time

from . import events, livequeue, usbport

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

USB_PAPER_TEXT = "용지가 없습니다 (프린터가 USB 로 알림)"
USB_HINT_TEXT = "용지 없음 신호(확인 필요)"
USB_UNREAD_TEXT = "읽지 못함"
USB_UNREAD_NOTE = "(스풀러가 쓰는 중이거나 이 기종이 답하지 않음)"
#: 읽던 프린터가 이만큼 잇달아(CHECK_SECONDS 마다) 답하지 않아야 '읽지 못함' 으로 바꾼다 — 한두 번 못 연 것(상태 창 · 스풀러가 잠깐
#: 포트를 씀)으로 '용지 없음 → 정상 → 용지 없음' 이 되풀이되어 기록 · 관리자 화면에 같은 문제가 거듭 찍히지 않게
USB_MISS_LIMIT = 3

#: usbmon 이 만드는 포트 이름 (USB001…) — cfgmgr32 목록을 못 읽었을 때 USB 포트인지 가르는 데 쓴다
_USB_PORT_RE = re.compile(r"^USB\d{3,}$")


def usb_judgement(byte, paper_seen):
    """USB 상태 바이트 → (문제 글, 힌트 글). 둘 다 없으면 ("", "").

    - 용지 없음(0x20) + 오류(Not Error 0x08 이 0) → 문제. 프린터가 오류까지 함께 올렸으니 믿는다.
    - 용지 없음만 켜지고 오류 아님 → 이 프린터에서 '용지 있음'(0x20 꺼짐)을 이미 본 적이 있으면(paper_seen) 문제,
      없으면 힌트만. 늘 0x20 을 켜 두는 기종은 꺼진 적이 없으니 문제로 올라가지 않고, 넣고 빼면 따라 바뀌는 기종은
      그 바뀜으로 신호를 믿을 수 있다 (엡손처럼 용지가 없어도 오류 비트를 올리지 않는 기종을 놓치지 않게).
    - 못 읽음(None) · 용지 있음 → 없음.
    """
    if byte is None or not byte & usbport.LPT_PAPER_EMPTY:
        return "", ""
    if not byte & usbport.LPT_NOT_ERROR or paper_seen:
        return USB_PAPER_TEXT, ""
    return "", USB_HINT_TEXT


def _ports(port_names):
    return [p.strip().upper() for p in (port_names or "").split(",") if p.strip()]


def _hex(byte):
    return USB_UNREAD_TEXT if byte is None else f"0x{byte:02X}"


def usb_diagnosis(name, ports, found, failure=""):
    r"""[USB 진단] 한 줄 (1.0.3) — 서버를 켠 뒤 프린터마다 한 번. 용지 감지를 쓸 수 있는지 이 줄로 판단한다.

    예: [USB 진단] EPSON L8050 Series (2 복사): 포트 USB006 · USB 장치 찾음(\\?\USB#VID_04B8&PID_1331#… · EPSON L8050 Series)
        · 상태 0x18 (용지 있음 · 선택됨 · 오류 아님)
    found: usbport.usb_port_diagnose 의 ports. failure: 조회 자체를 못 한 까닭."""
    parts = []
    for port in ports:
        d = found.get(port)
        if d is None:
            tail = f"조회 실패 — {failure}" if failure else "USB 장치 못 찾음 (꽂힌 USB 인쇄 장치 가운데 이 포트가 없음)"
            parts.append(f"포트 {port} · {tail}")
            continue
        where = usbport.short_path(d.get("path"))
        if d.get("model"):
            where += f" · {d['model']}"
        seg = f"포트 {port} · USB 장치 찾음({where})"
        byte = d.get("byte")
        if byte is not None:
            seg += f" · 상태 0x{byte:02X} ({usbport.describe_lpt_status(byte)})"
        else:
            seg += f" · {d.get('error') or '상태 읽기 실패'}"
        parts.append(seg)
    return f"[USB 진단] {name}: " + " / ".join(parts)


def printer_state(name, presence=None):
    """윈도우가 아는 그 프린터의 상태 {state, detail, port}. state: ready / offline / error / paused / disconnected / missing.

    port 는 스풀러의 포트 이름(USB001 등 — 풀링이면 쉼표로 여러 개). USB 상태 바이트를 물을 때 쓴다.
    """
    import win32print

    try:
        handle = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(handle, 2)
        finally:
            win32print.ClosePrinter(handle)
    except Exception as e:
        return {"state": "missing", "detail": f"프린터를 열 수 없습니다 ({e})"}
    port = str(info.get("pPortName") or "")
    if usbport.is_disconnected(port, presence if presence is not None else usbport.usb_port_presence()):
        return {"state": "disconnected", "detail": "연결 안 됨 (이 PC 에 꽂혀 있지 않습니다)", "port": port}
    if int(info.get("Attributes", 0) or 0) & PRINTER_WORK_OFFLINE:
        return {"state": "offline", "detail": "프린터가 오프라인입니다 (전원·케이블 확인)", "port": port}
    status = int(info.get("Status", 0) or 0)
    for bit, state, detail in PRINTER_FLAGS:
        if status & bit:
            return {"state": state, "detail": detail, "port": port}
    return {"state": "ready", "detail": "", "port": port}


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
                 presence=usbport.usb_port_presence, usb_status=usbport.usb_port_status,
                 clock=time.monotonic, stuck_seconds=STUCK_SECONDS, usb_diagnose="auto", resolve=None, taken=None):
        """printers() → 지켜볼 프린터 이름들. local_busy() → [(프린터, 지금 상태로 지낸 초)] — 이 프로그램 큐에서 넘기는 중인 장.
        usb_diagnose: [USB 진단] 에 쓸 조회 (usbport.usb_port_diagnose 모양). "auto" 면 진짜 usb_status 일 때만 진짜 진단,
        시험처럼 usb_status 를 바꿔 넣으면 진단하지 않는다 (None).
        resolve(name, taken, presence, queues) → 지금 쓸 대기열 (1.0.3). None 이면 livequeue.live_queue (시험은 가짜로).
        taken(name) → 그 줄이 가로채면 안 되는 대기열들 (다른 줄이 쓰는 것). None 이면 지켜보는 다른 이름 전부.
        인쇄 경로(api._taken — 프린터 줄만)와 같은 규칙을 넘겨야 한다: 지켜보는 이름에는 줄 밖의 기본 프린터도 들어 있어,
        규칙이 다르면 같은 줄을 인쇄는 '대신', 상태 확인은 '안 대신' 으로 번갈아 판단해 [프린터 대신] 줄이 10초마다 오간다."""
        self._printers = printers
        self._local_busy = local_busy
        self._read_state = read_state
        self._read_jobs = read_jobs
        self._presence = presence
        self._usb_status = usb_status
        self._clock = clock
        self.stuck_seconds = stuck_seconds
        self._lock = threading.Lock()
        self._seen = {}        # (프린터, 윈도우 작업 ID) → (마지막 모양, 그 모양이 된 때)
        self._report = []      # 마지막으로 본 결과
        self._alerted = {}     # 프린터 → 알린 문제 글 (같은 글은 다시 남기지 않는다)
        self._usb = {}         # 프린터 → 마지막으로 읽은 USB 상태 바이트 (None = 못 읽음. 없으면 아직 안 읽음 · USB 아님)
        self._usb_paper_seen = set()   # '용지 있음'(0x20 꺼짐)을 본 적이 있는 프린터 — usb_judgement
        self._usb_miss = {}    # 프린터 → 읽던 바이트를 잇달아 못 읽은 횟수 (USB_MISS_LIMIT)
        if usb_diagnose == "auto":
            usb_diagnose = usbport.usb_port_diagnose if usb_status is usbport.usb_port_status else None
        self._usb_diagnose = usb_diagnose
        self._resolve = resolve or livequeue.live_queue
        self._taken = taken
        self._diagnosed = set()   # [USB 진단] 을 남긴 프린터 (이 프로세스에서 한 번)
        self._diag_noted = {}     # 프린터 → 아직 묻지 못한 까닭으로 남긴 글 (같은 글은 다시 남기지 않는다)
        self._thread = None
        self._stop = threading.Event()

    # -- 판단 (순수) --------------------------------------------------------------
    def assess(self, name, state, jobs, busy_seconds, usb_byte=None):
        """한 프린터의 결과 {printer, state, detail, queued, stalled_seconds, stuck, ok, problem, usb_status, usb_hint}.

        우선순위: 프린터 상태 > 대기열 맨 앞 장의 오류 표시 > 막힘 > USB 상태 바이트. usb_hint 는 문제가 아닌 경고.
        """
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
        if usb_byte is not None and not usb_byte & usbport.LPT_PAPER_EMPTY:
            self._usb_paper_seen.add(name)
        usb_problem, usb_hint = usb_judgement(usb_byte, name in self._usb_paper_seen)
        if printer_problem:
            problem = state.get("detail") or state.get("state")
        elif job_problem:
            problem = job_problem
        elif stuck:
            # 글은 고정 — 분이 바뀔 때마다 글이 달라져 로그 · 관리자 화면이 같은 막힘을 새 문제로 보지 않게 (1.0.2). 얼마나는 stalled_seconds
            problem = STUCK_TEXT
        elif usb_problem:
            problem = usb_problem
        else:
            problem = ""
        return {"printer": name, "state": state.get("state", "unknown"), "detail": state.get("detail", ""),
                "queued": len(jobs), "stalled_seconds": int(stalled), "stuck": stuck,
                "ok": not problem, "problem": problem,
                "usb_status": usb_byte, "usb_hint": "" if usb_problem else usb_hint}

    def check_once(self):
        names = [n for n in dict.fromkeys(self._printers() or []) if n]
        busy = {}
        for printer, seconds in self._local_busy() or []:
            busy[printer] = max(busy.get(printer, 0.0), seconds)
        try:
            presence = self._presence()
        except Exception:
            presence = None
        queues = self._queues(presence)
        rows = []
        for name in names:
            # 줄의 USB 프린터가 뽑혀 있으면 같은 기종으로 꽂힌 대기열 (1.0.3) — 아래는 모두 그 이름(live)으로 본다
            try:
                taken = self._taken(name) if self._taken else set(names) - {name}
                live = self._resolve(name, taken, presence, queues) or name
            except Exception:
                live = name
            try:
                state = self._read_state(live, presence)
            except Exception as e:
                state = {"state": "unknown", "detail": str(e)}
            jobs = self._read_jobs(live)
            work = busy.get(live) or busy.get(name)
            # 대기열을 못 읽었으면(None) 쉬는지 모른다 — 포트를 열지 않는다
            idle = jobs is not None and not jobs and not work \
                and state.get("state") not in ("disconnected", "missing")
            rows.append((live, state, jobs, idle))
        # 한 프린터를 두 이름(드라이버)으로 쓰는 PC — 한쪽이 인쇄 중이면 같은 포트를 열지 않는다
        in_use = {p for name, state, jobs, idle in rows if not idle for p in _ports(state.get("port"))}
        asked = {p for name, state, jobs, idle in rows if idle for p in _ports(state.get("port"))} - in_use
        pending = self._diagnosis_pending(rows, asked, in_use, presence)
        if pending and asked:
            diag = self._read_diagnosis(asked)
            usb = {p: d.get("byte") for p, d in diag["ports"].items()}
            for name, ports in pending:
                logger.info("%s", usb_diagnosis(name, ports, diag["ports"], diag.get("error", "")))
                self._diagnosed.add(name)
        else:
            usb = self._read_usb(asked)
        report = []
        for (live, state, jobs, idle), name in zip(rows, names):
            usb_byte = self._update_usb(live, state, usb if idle else {}, asked if idle else ())
            with self._lock:
                result = self.assess(live, state, jobs, busy.get(live) or busy.get(name, 0.0), usb_byte)
            result["printer"] = name                 # 줄 이름 그대로 — 관리자 화면 · [기록] 은 이 이름으로 안다
            if live != name:
                result["using"] = live
            report.append(result)
            self._log_change(result)
        with self._lock:
            self._report = report
        return report

    def _queues(self, presence):
        """윈도우 대기열 목록 — 이번 확인에서 줄마다 대기열을 해석할 때 한 번만 읽어 같이 쓴다. 진짜 해석일 때만 (윈도우)."""
        if self._resolve is not livequeue.live_queue or os.name != "nt" or not presence:
            return None
        try:
            return livequeue.list_queues()
        except Exception as e:
            logger.debug("윈도우 대기열 목록을 읽지 못했습니다: %s", e)
            return None

    def _read_usb(self, ports):
        """쉬고 있는 프린터의 포트만 묻는다 — 인쇄 중(대기열에 장이 있거나 넘기는 중)이면 스풀러가 포트를 쓰니 열지 않는다.
        (장이 프린터 메모리로 다 넘어가 윈도우 대기열이 비면 '쉬는 중' 이다 — 용지가 없어 멈춘 엡손을 이때 읽는다)"""
        if not ports:
            return {}
        try:
            return self._usb_status(sorted(ports)) or {}
        except Exception as e:
            usbport.warn_once(logger, ("watch-read", usbport._exc_text(e)), "USB 상태 바이트 조회 실패: %s",
                              usbport._exc_text(e))
            return {}

    def _read_diagnosis(self, ports):
        try:
            diag = self._usb_diagnose(sorted(ports)) or {}
        except Exception as e:
            usbport.warn_once(logger, ("watch-diag", usbport._exc_text(e)), "USB 진단 조회 실패: %s", usbport._exc_text(e))
            diag = {"error": usbport._exc_text(e)}
        return {"ports": diag.get("ports") or {}, "error": diag.get("error") or ""}

    def _diagnosis_pending(self, rows, asked, in_use, presence):
        """이번에 [USB 진단] 을 남길 [(프린터, USB 포트들)] — 쉬고 있고 그 포트를 이번에 묻는 프린터. 진단을 끈 시험이면 [].

        USB 포트가 아니거나(네트워크 · 가상 프린터) 찾을 수 없는 프린터는 그 까닭을 한 번 남기고 끝낸다. 선이 빠졌거나 인쇄 중이면
        까닭을 한 번 남기고, 쉬게 되면 그때 진단한다."""
        if self._usb_diagnose is None:
            return []
        known = presence or {}
        pending = []
        for name, state, jobs, idle in rows:
            if name in self._diagnosed:
                continue
            ports = _ports(state.get("port"))
            usb_ports = [p for p in ports if p in known or _USB_PORT_RE.match(p)]
            kind = state.get("state")
            if kind == "unknown" and not ports:
                continue   # 상태를 못 읽었다 — 다음에 다시
            if kind == "missing":
                self._diag_note(name, f"프린터를 찾을 수 없어 묻지 않음 ({state.get('detail', '')})", done=True)
            elif not usb_ports:
                self._diag_note(name, f"포트 {state.get('port') or '없음'} · USB 포트가 아니라 묻지 않음", done=True)
            elif kind == "disconnected":
                self._diag_note(name, f"포트 {', '.join(usb_ports)} · USB 선이 빠져 있어 묻지 않음 — 꽂으면 다시 봅니다")
            elif idle and all(p in asked for p in usb_ports):
                pending.append((name, usb_ports))
            elif idle:
                others = [n for n, st, j, i in rows if not i and n != name and set(_ports(st.get("port"))) & set(usb_ports)]
                self._diag_note(name, f"포트 {', '.join(usb_ports)} · 같은 포트를 쓰는 '{', '.join(others) or '다른 프린터'}' 가 "
                                      "인쇄 중이라 묻지 않음 (대기열이 비면 다시 봅니다)")
            elif jobs is None:
                self._diag_note(name, f"포트 {', '.join(usb_ports)} · 윈도우 대기열을 읽지 못해 묻지 않음")
            else:
                self._diag_note(name, f"포트 {', '.join(usb_ports)} · 인쇄 중이라 묻지 않음 — 대기열이 비면 다시 봅니다")
        return pending

    def _diag_note(self, name, text, done=False):
        if self._diag_noted.get(name) != text:
            logger.info("[USB 진단] %s: %s", name, text)
            self._diag_noted[name] = text
        if done:
            self._diagnosed.add(name)

    def _update_usb(self, name, state, usb, asked=()):
        """이번에 읽은 바이트로 바꾸고(바뀌면 로그 한 줄) 지금 아는 값을 돌려준다. 이번에 묻지 않았으면(인쇄 중) 지난 값.

        asked: 이번에 물은 포트. 읽던 프린터의 포트를 물었는데 답이 없거나(멈춘 장치 · 조회 실패) 못 읽었으면(None),
        USB_MISS_LIMIT 번 잇달아 그럴 때까지는 지난 값을 그대로 쓴다 — 한 번 못 읽은 것으로 문제가 풀렸다 다시 생기지 않게."""
        if state.get("state") in ("disconnected", "missing"):
            self._usb.pop(name, None)
            self._usb_miss.pop(name, None)
            return None
        mine = _ports(state.get("port"))
        ports = [p for p in mine if p in usb]
        if ports:
            port = next((p for p in ports if usb[p] is not None), ports[0])
            byte = usb[port]
        elif name in self._usb and any(p in asked for p in mine):
            port, byte = next(p for p in mine if p in asked), None   # 물었는데 답이 오지 않았다
        else:
            return self._usb.get(name)
        if byte is None and self._usb.get(name) is not None:
            misses = self._usb_miss.get(name, 0) + 1
            self._usb_miss[name] = misses
            if misses < USB_MISS_LIMIT:
                return self._usb[name]
        else:
            self._usb_miss.pop(name, None)
        if name not in self._usb or self._usb[name] != byte:
            self._log_usb(name, port, self._usb.get(name, "never"), byte)
        self._usb[name] = byte
        return byte

    @staticmethod
    def _log_usb(name, port, before, after):
        """예: [USB 상태] EPSON L8050 Series (USB001): 0x18 → 0x38 (용지 없음 · 선택됨 · 오류 아님)"""
        shown = _hex(after) + (f" {USB_UNREAD_NOTE}" if after is None else f" ({usbport.describe_lpt_status(after)})")
        if before != "never":
            shown = f"{_hex(before)} → {shown}"
        logger.info("[USB 상태] %s (%s): %s", name, port, shown)

    def _log_change(self, result):
        name, problem = result["printer"], result["problem"]
        # 다른 대기열로 대신 보내는 중이면 괄호에 함께 — 'EPSON L8050 Series → EPSON L8050 Series (2 복사)'
        shown = f"{name} → {result['using']}" if result.get("using") else name
        before = self._alerted.get(name, "")
        if problem and problem != before:
            logger.warning("[인쇄 확인] %s — %s (대기 %d장)", shown, problem, result["queued"])
            events.note(events.printer_problem(shown, problem))   # 화면 [기록] — 쉬운 말로
        elif not problem and before:
            logger.warning("[인쇄 확인] %s — 다시 정상입니다", shown)
            events.note(events.printer_ok(shown))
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
