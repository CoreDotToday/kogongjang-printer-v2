# -*- coding: utf-8 -*-
"""비상용 줄 (개편 C — 계획 16-12, 사용자 결정 2026-10-22).

프린터가 모두 중앙 PC 에 꽂혀 있으면 키오스크 PC 는 넘기기만 한다(넘기기만 하는 PC). 중앙 PC 가 죽으면 프린터를 키오스크 PC 로 옮겨
꽂아야 하는데, 예전엔 그 PC 에 프린터 줄을 새로 만들고 속성(용지 · 품질)을 다시 고르고 '프린터 위치' 를 바꿔야 했다.

- 중앙은 넘기기만 하는 PC 에 중앙 PC 프린터들의 설정 사본(드라이버 이름 · 종류 · 용지 · 보정 · 드라이버 설정)을 신호의 답으로
  보낸다(바뀔 때만). 이 프로그램은 그것을 '비상용 줄' 로 들고 있다 — 평소엔 꺼져 있고, 혼자 쓸 때의 동작은 바뀌지 않는다
- 중앙에 OUTAGE(3분) 넘게 닿지 않는데 같은 드라이버 이름의 프린터가 이 PC 에 있으면(옮겨 꽂음) 그 설정으로 켠다 — 같은 프린터인지는
  드라이버 이름으로만 본다 (상표로 고르지 않는다). 그 드라이버의 종류가 하나면 저절로, 둘 이상이면 화면에서 한 번 고른다
- 켜져 있는 동안 이 PC 는 '넘기기만' 이 아니다 — 프린터를 가진 PC 처럼 사이트의 장을 이 PC 에서 뽑고(보낼 줄의 장도 30초 규칙대로),
  중앙이 돌아오면 끄고 이 PC 에서 뽑은 장은 '빼 달라' 로 중앙에 기록된다 (16-10 #6)
- 조건: 그 프린터의 드라이버가 이 PC 에 깔려 있어야 한다 (현장 점검표)
"""
import logging
import threading
import time

from . import devmode, entrusted, printing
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


def forward_only(link):
    """넘기기만 하는 PC 인가 — 비상용 줄이 켜져 있으면 아니다 (이 PC 에서 뽑는다)."""
    return bool(link is not None and link.forward_only and not active_rows())


def choose(printer, kind, config=None):
    """후보가 여럿인 프린터의 종류를 고른다 (화면). 다음 확인에서 켠다."""
    config = config or get_config()
    choices = dict(config.get(KEY_CHOICE, {}) or {})
    choices[printer] = kind
    config.set(KEY_CHOICE, choices)


def _row(name, entry, kinds):
    info = kinds.get(entry.get("kind")) or {}
    names = [n for n in [info.get("label"), *(info.get("names") or [])] if n] or [str(entry.get("kind"))]
    names = list(dict.fromkeys(names))
    blob = entry.get("devmode") if isinstance(entry.get("devmode"), str) else None
    if blob:
        try:
            # 드라이버가 같아도 판이 다르면 설정 덩어리를 못 쓴다 — 그때는 이 PC 드라이버의 기본 설정에 이름으로만
            blob = blob if devmode.validated(name, devmode.decode(blob)) else None
        except Exception:
            blob = None
    paper_mm = info.get("paper_mm")
    paper = ({"name": entry.get("paper") or "", "width_mm": paper_mm[0], "height_mm": paper_mm[1]}
             if isinstance(paper_mm, (list, tuple)) and len(paper_mm) == 2 else None)
    return {"alias": ", ".join(names), "printer": name, "devmode": blob, "paper": paper, "emergency": True,
            "kind": entry.get("kind"), "kind_label": info.get("label") or entry.get("kind")}


def check(link, config=None, local=None, driver_of=None):
    """지금 켤 비상용 줄을 정한다 (몇 초마다). local: 이 PC 의 프린터 이름들, driver_of: 이름 → 드라이버 이름 (시험이 준다)."""
    config = config or get_config()
    b = bundle(config)
    if link is None or not link.forward_only or not b or not b.get("printers") \
            or entrusted.outage_seconds(link) < EMERGENCY_AFTER:
        with _lock:
            was = bool(_state["active"])
            _state["active"], _state["pending"], _state["seen"], _state["told"] = [], [], set(), ""
        if was:
            _say("중앙에 다시 닿아 비상용 줄을 껐습니다 — 이 PC 에서 뽑은 장은 중앙에 기록됩니다", logging.WARNING)
        return
    names = local if local is not None else [e["name"] for e in printing.get_available_printers()]
    driver_of = driver_of or printing.driver_name
    kinds = {k.get("id"): k for k in b.get("kinds") or [] if isinstance(k, dict)}
    by_driver = {}
    for entry in b.get("printers") or []:
        if isinstance(entry, dict) and entry.get("driver"):
            by_driver.setdefault(str(entry["driver"]), []).append(entry)
    choices = config.get(KEY_CHOICE, {}) or {}
    active, waiting = [], []
    for name in names:
        driver = driver_of(name)
        entries = by_driver.get(driver) if driver else None
        if not entries:
            continue
        options = sorted({str(e.get("kind")) for e in entries})
        pick = choices.get(name)
        if pick in options or len(options) == 1:
            kind = pick if pick in options else options[0]
            active.append(_row(name, next(e for e in entries if str(e.get("kind")) == kind), kinds))
        else:
            waiting.append({"printer": name, "kinds": [(k, (kinds.get(k) or {}).get("label") or k) for k in options]})
    with _lock:
        before = _state["seen"]
        _state["active"], _state["pending"] = active, waiting
        _state["seen"] = {r["printer"] for r in active}
    for r in active:
        if r["printer"] not in before:
            _say(f"중앙에 {int(EMERGENCY_AFTER // 60)}분 넘게 닿지 않아 비상용 줄을 켰습니다 — '{r['printer']}' 를 {r['kind_label']} 로 "
                 "(중앙 PC 의 설정 그대로). 이 PC 에서 뽑습니다 — 중앙이 돌아오면 저절로 끕니다", logging.WARNING)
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
