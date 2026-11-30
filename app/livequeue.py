# -*- coding: utf-8 -*-
"""줄에 적힌 프린터 대기열 → 지금 실제로 쓸 대기열 (1.0.3).

Windows 는 USB 프린터가 다른 장치 인스턴스로 잡히면(다른 기기 · 다른 일련번호) 대기열과 포트를 새로 만든다 —
'EPSON L8050 Series (2 복사)' · USB006. 줄에는 옛 이름이 남아 '연결 안 됨' 이 되고 인쇄도 그리로 간다.
그래서 줄의 대기열이 뽑혀 있으면, 같은 기종으로 지금 꽂혀 있는 대기열이 딱 하나일 때 그쪽으로 보낸다.
config 는 바꾸지 않는다 — 원래 프린터를 다시 꽂으면 저절로 원래 이름으로 돌아간다.

판단(pick)은 순수 함수라 맥에서도 시험한다 (tests/test_livequeue.py). Windows 조회는 함수 안에서 import 한다.
"""
import logging
import os
import re
import threading

from . import usbport

logger = logging.getLogger(__name__)

# 윈도우가 붙이는 복사본 꼬리표 — 한국어 '(2 복사)' · '(복사 1)', 영어 '(Copy 2)'
_COPY_SUFFIX = re.compile(r"\s*\((?:\d+\s*복사|복사\s*\d+|copy\s*\d+)\)\s*$", re.IGNORECASE)

AS_IS, SWAPPED, AMBIGUOUS, NONE = "as-is", "swapped", "ambiguous", "none"


def base_name(name):
    """복사본 꼬리표를 뗀 이름 — 'EPSON L8050 Series (2 복사)' → 'EPSON L8050 Series'."""
    return _COPY_SUFFIX.sub("", str(name or "")).strip()


def _ports(port):
    return [p.strip().upper() for p in (port or "").split(",") if p.strip()]


def _plugged(queue, presence):
    return any(presence.get(p) is True for p in _ports(queue.get("port")))


def pick(name, queues, presence, taken=()):
    """(쓸 대기열 이름, 까닭). 까닭: AS_IS | SWAPPED | AMBIGUOUS | NONE.

    queues: [{name, port, driver}] — Windows 의 모든 대기열.
    presence: usbport.usb_port_presence() — {포트: 꽂힘 여부}. 비었으면(맥 · 조회 실패) 판단하지 않는다.
    taken: 다른 줄이 쓰는 대기열 이름들 — 남의 프린터를 가로채지 않게 후보에서 뺀다.
    """
    if not name or not presence:
        return name, AS_IS
    mine = next((q for q in queues if q.get("name") == name), None)
    if mine is not None:
        ports = _ports(mine.get("port"))
        if not any(p in presence for p in ports):
            return name, AS_IS                      # USB 가 아니다 (네트워크 · WSD · PDF)
        if _plugged(mine, presence):
            return name, AS_IS
        driver = mine.get("driver") or ""
        same = lambda q: bool(driver) and q.get("driver") == driver
    else:                                           # 대기열이 지워졌다 — 이름으로 같은 기종을 찾는다
        base = base_name(name).casefold()
        same = lambda q: bool(base) and base_name(q.get("name")).casefold() == base
    taken = set(taken or ())
    found = [q["name"] for q in queues
             if q.get("name") != name and q["name"] not in taken and same(q) and _plugged(q, presence)]
    if len(found) == 1:
        return found[0], SWAPPED
    return name, (AMBIGUOUS if found else NONE)


def port_of(name, queues):
    """그 대기열의 포트 이름 (USB006 등). 모르면 ''."""
    return next((q.get("port") or "" for q in queues or () if q.get("name") == name), "")


def list_queues():
    """Windows 의 모든 대기열 [{name, port, driver}]."""
    import win32print

    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    return [{"name": p["pPrinterName"], "port": p.get("pPortName") or "", "driver": p.get("pDriverName") or ""}
            for p in win32print.EnumPrinters(flags, None, 2)]


_said = {}
_said_lock = threading.Lock()


def live_queue(name, taken=(), presence=None, queues=None):
    """지금 쓸 대기열 이름. 판단할 수 없으면(비Windows · 조회 실패) name 그대로.

    presence · queues 는 여러 줄을 한 번에 볼 때 넘겨 재사용한다 (printwatch 10초마다).
    """
    if os.name != "nt" or not name:
        return name
    try:
        if presence is None:
            presence = usbport.usb_port_presence()
        if not presence:
            return name          # 꽂힘 조회 실패 — 판단하지 않는다 (기록도 바꾸지 않아 '원래대로' 를 잘못 찍지 않게)
        if queues is None:
            queues = list_queues()
        live, why = pick(name, queues, presence, taken)
    except Exception as e:
        logger.debug("대기열 해석 실패 (%s): %s", name, e)
        return name
    try:
        _note(name, live, why, port_of(live, queues))
    except Exception as e:   # 기록을 못 남겨도 인쇄 · 상태 확인은 해석한 이름으로
        logger.debug("[프린터 대신] 기록 실패 (%s): %s", name, e)
    return live


def _note(name, live, why, port=""):
    """바뀔 때만 한 줄 — 10초마다 같은 글을 찍지 않게."""
    with _said_lock:
        before = _said.get(name)
        if before == (live, why):
            return
        _said[name] = (live, why)
    if why == SWAPPED:
        where = f"{live} ({port})" if port else live
        logger.info("[프린터 대신] %s 이(가) 꽂혀 있지 않아 %s 로 보냅니다", name, where)
        try:
            from . import events
            events.note(events.printer_swapped(name, live))
        except Exception:
            pass
    elif why == AMBIGUOUS:
        logger.warning("[프린터 대신] %s 이(가) 꽂혀 있지 않은데 같은 기종이 여러 대 꽂혀 있어 고르지 않았습니다 — "
                       "프린터 줄에서 직접 고르세요", name)
    elif before and before[1] == SWAPPED:
        if why == AS_IS:
            logger.info("[프린터 대신] %s 이(가) 다시 꽂혀 있어 원래대로 보냅니다", name)
        else:
            logger.info("[프린터 대신] 대신 쓰던 %s 도 꽂혀 있지 않아 %s 로 되돌립니다 (연결 안 됨)", before[0], name)
