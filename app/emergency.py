# -*- coding: utf-8 -*-
"""비상용 줄 (개편 C — 계획 16-12, 사용자 결정 2026-10-22).

프린터가 모두 중앙 PC 에 꽂혀 있으면 키오스크 PC 는 넘기기만 한다(넘기기만 하는 PC). 중앙 PC 가 죽으면 프린터를 키오스크 PC 로 옮겨
꽂아야 하는데, 예전엔 그 PC 에 프린터 줄을 새로 만들고 속성(용지 · 품질)을 다시 고르고 '프린터 위치' 를 바꿔야 했다.

- 중앙은 넘기기만 하는 PC 에 중앙 PC 프린터들의 설정 사본(드라이버 이름 · 종류 · 용지 · 보정 · 드라이버 설정)을 신호의 답으로
  보낸다(바뀔 때만). 이 프로그램은 그것을 '비상용 줄' 로 들고 있다 — 평소엔 꺼져 있고, 혼자 쓸 때의 동작은 바뀌지 않는다
- 중앙에 OUTAGE(3분) 넘게 닿지 않는데 같은 드라이버 이름의 프린터가 이 PC 에 있으면(옮겨 꽂음) 그 설정으로 켠다 — 같은 프린터인지는
  드라이버 이름으로만 본다 (상표로 고르지 않는다). 그 드라이버의 종류가 하나면 저절로, 둘 이상이면 화면에서 한 번 고른다
- 켜져 있는 동안 이 PC 는 그 줄에 맞는 장에 한해 '넘기기만' 이 아니다 — 프린터를 가진 PC 처럼 이 PC 에서 뽑고(보낼 줄의 장도 30초
  규칙대로), 맞는 줄이 없는 장은 예전처럼 들고 있는다 (기본 프린터로 내보내지 않는다)
- 중앙에 다시 닿아도 중앙에 그 종류를 뽑을 프린터가 없는 동안(신호의 답 kinds_ready — 옮겨 꽂은 프린터는 중앙 PC 에 없다) 켜 둔다.
  그동안 중앙은 이 PC 의 그 종류 장을 503 no-printer 로 돌려보내 이 PC 가 뽑는다 (C 재검증: 닿기만 하면 꺼서, 장이 중앙의 끊긴
  프린터를 30분 기다렸다). 그 종류가 돌아오면 끄고, 이 PC 에서 뽑은 장은 '빼 달라' 로 중앙에 기록된다 (16-10 #6)
- 꽂혀 있는 프린터만 (USB 를 뽑아도 윈도우에 남는 큐 · 같은 모델의 '복사' 큐에는 켜지 않는다 — C 재검증)
- 조건: 그 프린터의 드라이버가 이 PC 에 깔려 있어야 한다 (현장 점검표)
"""
import logging
import threading
import time

from . import devmode, entrusted, printing, routing
from .config import get_config

logger = logging.getLogger(__name__)

KEY_BUNDLE = "central_emergency"         # 중앙이 보낸 묶음 {rev, kinds, printers}
KEY_CHOICE = "central_emergency_choice"  # 이 PC 의 프린터 → 고른 종류 (후보가 여럿일 때 화면에서)
#: 중앙에 이만큼(초) 닿지 않으면 켠다 — 맡긴 장 되찾기(C-6)와 같은 기준
EMERGENCY_AFTER = entrusted.OUTAGE
CHECK_EVERY = 5.0

_lock = threading.Lock()
_state = {"active": [], "pending": [], "seen": set(), "told": ""}
_checking = threading.Lock()


def _say(message, level=logging.INFO):
    logger.log(level, "[중앙제어] %s", message)


def bundle(config=None):
    value = (config or get_config()).get(KEY_BUNDLE, None)
    return value if isinstance(value, dict) else None


def rev(config=None):
    b = bundle(config)
    return str(b.get("rev") or "") if b else ""


def keep(config, value):
    """신호의 답에 실려 온 묶음을 들고 있는다 (중앙 PC 프린터가 바뀌면 다시 온다)."""
    if isinstance(value, dict) and isinstance(value.get("printers"), list):
        config.set(KEY_BUNDLE, value)
        _say(f"비상용 줄 사본을 받았습니다 — 중앙 PC 프린터 {len(value['printers'])}대 (중앙이 죽으면 같은 프린터를 이 PC 에 꽂아 "
             "바로 뽑을 수 있습니다)")


def active_rows():
    with _lock:
        return [dict(r) for r in _state["active"]]


def pending():
    with _lock:
        return [dict(p) for p in _state["pending"]]


def active_kinds():
    """지금 비상용 줄로 뽑는 종류 (신호에 실어 중앙에 알린다)."""
    return sorted({str(r.get("kind")) for r in active_rows() if r.get("kind")})


def offset_for(printer):
    """그 프린터가 비상용 줄이면 중앙 PC 에서 쓰던 위치 보정 (x, y) — 아니면 None."""
    for r in active_rows():
        off = r.get("offset")
        if r.get("printer") == printer and isinstance(off, (list, tuple)) and len(off) == 2 and any(off):
            return int(off[0]), int(off[1])
    return None


def covers(kind=None, width_mm=None, height_mm=None):
    """그 장을 비상용 줄로 뽑을 수 있나 — 크기(먼저) · 이름으로. 기본 프린터(첫 줄)로는 보지 않는다."""
    rows = active_rows()
    if not rows:
        return False
    choice = routing.choose_rows(rows, kind or None, width_mm, height_mm, None)
    return bool(choice.rows) and choice.how in ("name", "paper")


def forward_only(link, kind=None, width_mm=None, height_mm=None, card=None):
    """넘기기만 하는 PC 인가 — 비상용 줄이 켜져 있고 그 장이 그 줄에 맞으면 아니다 (이 PC 에서 뽑는다). 장을 주지 않으면 줄이
    하나라도 켜져 있는지로 (C 재검증: 맞는 줄이 없는 장도 '넘기기만 아님' 으로 보아 이 PC 의 기본 프린터로 나갔다)."""
    if link is None or not link.forward_only:
        return False
    if card is not None:
        kind, width_mm, height_mm = card
    if kind is None and width_mm is None and height_mm is None:
        return not active_rows()
    return not covers(kind, width_mm, height_mm)


def choose(printer, kind, config=None):
    """후보가 여럿인 프린터의 종류를 고른다 (화면). 다음 확인에서 켠다."""
    config = config or get_config()
    choices = dict(config.get(KEY_CHOICE, {}) or {})
    choices[printer] = kind
    config.set(KEY_CHOICE, choices)


def _paper_match(papers, paper_name, paper_mm):
    """이 PC 의 드라이버 용지 가운데 — 중앙 PC 에서 쓰던 이름, 없으면 그 종류의 크기(방향 무관, ±5mm)."""
    by_name = next((p for p in papers if paper_name and p.get("name") == paper_name), None)
    if by_name is not None or not (isinstance(paper_mm, (list, tuple)) and len(paper_mm) == 2):
        return by_name
    want = routing._pair(paper_mm[0], paper_mm[1])
    for p in papers:
        have = routing._pair(p.get("width_mm"), p.get("height_mm"))
        if want and have and abs(have[0] - want[0]) <= routing.PAPER_TOLERANCE_MM \
                and abs(have[1] - want[1]) <= routing.PAPER_TOLERANCE_MM:
            return p
    return None


def _row(name, entry, kinds, papers_of=None, rev=""):
    """비상용 줄 하나. 중앙 인쇄와 같은 차례 (2.10.11): 중앙 PC 에서 쓰던 드라이버 설정을 이 PC 의 드라이버에서 쓸 수 있으면
    **그것 그대로** (용지도 그 설정의 것). 없거나 판이 달라 못 쓰면 이 PC 드라이버의 기본 설정에 용지만 — 중앙 PC 에서 쓰던 이름,
    없으면 그 종류의 크기로 찾아 넣는다 (C 재검증: 판이 다르면 기본 용지로 뽑았고, 설정 없는 줄은 용지 크기로 고를 수도 없었다)."""
    info = kinds.get(entry.get("kind")) or {}
    names = [n for n in [info.get("label"), *(info.get("names") or [])] if n] or [str(entry.get("kind"))]
    names = list(dict.fromkeys(names))
    blob = entry.get("devmode") if isinstance(entry.get("devmode"), str) else None
    raw = None
    if blob:
        try:
            raw = devmode.validated(name, devmode.decode(blob))
        except Exception:
            raw = None
    paper_name = str(entry.get("paper") or "")
    paper_mm = info.get("paper_mm")
    if raw is None:
        try:
            match = _paper_match(list(papers_of(name) or []) if papers_of is not None else [], paper_name, paper_mm)
            if match is not None:
                raw = devmode.with_paper(devmode.default_devmode(name), match["id"], match.get("name") or "")
                paper_name = match.get("name") or paper_name
            else:
                raw = devmode.default_devmode(name)   # 이 PC 드라이버의 기본 설정 — 줄은 그 종류의 용지 크기로 고른다
        except Exception:
            logger.debug("비상용 줄 용지를 맞추지 못함 (%s)", name, exc_info=True)
    paper = ({"name": paper_name, "width_mm": paper_mm[0], "height_mm": paper_mm[1]}
             if isinstance(paper_mm, (list, tuple)) and len(paper_mm) == 2 else None)
    offset = entry.get("offset") if isinstance(entry.get("offset"), (list, tuple)) else None
    return {"alias": ", ".join(names), "printer": name, "devmode": devmode.encode(raw) if raw else None, "paper": paper,
            "emergency": True, "kind": entry.get("kind"), "kind_label": info.get("label") or entry.get("kind"),
            "offset": list(offset)[:2] if offset else None, "rev": rev}


def _off(config, why):
    with _lock:
        was = bool(_state["active"])
        _state["active"], _state["pending"], _state["seen"], _state["told"] = [], [], set(), ""
    if was:
        config.set(KEY_CHOICE, {})   # 고른 종류는 이번 일에만 — 다음엔 다른 프린터가 같은 큐 이름일 수 있다 (C 재검증)
        _say(f"{why} 비상용 줄을 껐습니다 — 이 PC 에서 뽑은 장은 중앙에 기록됩니다", logging.WARNING)


def _connected_check():
    """이 PC 에 지금 꽂혀 있나 — USB 는 장치가 있는지까지 (한 번 읽어 여럿에 쓴다)."""
    try:
        from . import usbport

        presence = usbport.usb_port_presence()
    except Exception:
        presence = None
    return lambda name: printing.is_printer_connected(name, presence)


def check(link, config=None, local=None, driver_of=None, connected=None, papers_of=None):
    """지금 켤 비상용 줄을 정한다 (몇 초마다). local: 이 PC 의 프린터 이름들, driver_of: 이름 → 드라이버 이름,
    connected: 이름 → 꽂혀 있나, papers_of: 이름 → 그 드라이버의 용지들 (시험이 준다)."""
    config = config or get_config()
    b = bundle(config)
    if link is None or not link.forward_only or not b or not b.get("printers"):
        _off(config, "넘기기만 하는 PC 가 아니거나 사본이 없어")
        return
    down = entrusted.outage_seconds(link) >= EMERGENCY_AFTER
    ready = getattr(link, "kinds_ready", None)
    keep_kinds = set()
    if not down:
        # 중앙에 닿는다(또는 잠깐 끊겼다) — 이미 켠 줄만, 중앙에 그 종류를 뽑을 프린터가 아직 없으면 켜 둔다 (옮겨 꽂은 프린터는
        # 중앙 PC 에 없다). 그 답을 아직 모르면(다시 닿은 뒤 첫 답 전) 끈다
        keep_kinds = set(active_kinds()) - set(ready) if ready is not None else set()
        if not keep_kinds:
            _off(config, "중앙에 다시 닿아" if ready is None else "중앙에 그 종류를 뽑을 프린터가 돌아와")
            return
    names = local if local is not None else [e["name"] for e in printing.get_available_printers()]
    driver_of = driver_of or printing.driver_name
    connected = connected or _connected_check()
    if papers_of is None:
        printers = getattr(link, "printers", None)
        papers_of = getattr(printers, "papers", None)
    kinds = {k.get("id"): k for k in b.get("kinds") or [] if isinstance(k, dict)}
    by_driver = {}
    for entry in b.get("printers") or []:
        if isinstance(entry, dict) and entry.get("driver"):
            by_driver.setdefault(str(entry["driver"]), []).append(entry)
    choices = config.get(KEY_CHOICE, {}) or {}
    active, waiting = [], []
    held = {r["printer"]: r for r in active_rows()}
    for name in names:
        driver = driver_of(name)
        entries = by_driver.get(driver) if driver else None
        if not entries or not connected(name):
            continue   # 같은 드라이버라도 꽂혀 있지 않은 큐(뽑힌 USB · '복사' 큐)에는 켜지 않는다 — 장이 실물 없는 큐로 갔다
        options = sorted({str(e.get("kind")) for e in entries})
        pick = choices.get(name)
        if pick in options or len(options) == 1:
            kind = pick if pick in options else options[0]
            if not down and (name not in held or kind not in keep_kinds):
                continue   # 닿는 동안엔 켜 둔 줄만 이어 간다
            prev = held.get(name)
            if prev is not None and prev.get("kind") == kind and prev.get("rev") == str(b.get("rev") or ""):
                active.append(prev)   # 그대로 — 드라이버를 5초마다 깨우지 않는다
                continue
            active.append(_row(name, next(e for e in entries if str(e.get("kind")) == kind), kinds, papers_of,
                               rev=str(b.get("rev") or "")))
        elif down:
            waiting.append({"printer": name, "kinds": [(k, (kinds.get(k) or {}).get("label") or k) for k in options]})
    if not active and not waiting:
        _off(config, "프린터가 빠져" if down else "중앙에 다시 닿아")
        return
    with _lock:
        before = _state["seen"]
        _state["active"], _state["pending"] = active, waiting
        _state["seen"] = {r["printer"] for r in active}
    for r in active:
        if r["printer"] not in before:
            _say(f"중앙에 {int(EMERGENCY_AFTER // 60)}분 넘게 닿지 않아 비상용 줄을 켰습니다 — '{r['printer']}' 를 {r['kind_label']} 로 "
                 "(중앙 PC 의 설정 그대로). 이 PC 에서 뽑습니다 — 중앙에 그 종류 프린터가 돌아오면 저절로 끕니다", logging.WARNING)
    told = ",".join(sorted(p["printer"] for p in waiting))
    with _lock:
        new_told, _state["told"] = told != _state["told"], told
    if waiting and new_told:
        _say("중앙 PC 와 같은 프린터가 이 PC 에 있는데 종류가 여럿입니다 — 중앙제어 탭에서 그 프린터의 종류를 고르세요 ("
             + ", ".join(p["printer"] for p in waiting) + ")", logging.WARNING)


def _loop(get_link):
    while True:
        try:
            check(get_link())
        except Exception:
            logger.exception("[중앙제어] 비상용 줄을 확인하다 예외")
        time.sleep(CHECK_EVERY)


def start(get_link):
    """몇 초마다 확인 — 한 번만 (이 PC 의 프린터 · 드라이버를 읽으므로 화면 스레드 밖에서)."""
    if _checking.acquire(blocking=False):
        threading.Thread(target=_loop, args=(get_link,), daemon=True, name="central-emergency").start()
