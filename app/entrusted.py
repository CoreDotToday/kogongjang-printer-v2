# -*- coding: utf-8 -*-
"""중앙 장애 때 맡긴 장 되찾기 (개편 C-6 — 계획 16-11 [제안] · 16-12).

예전엔 중앙에 보낸 장의 그림을 보낸 뒤 지웠다. 중앙 프로그램만 죽으면 다시 켜서 이어지지만, 중앙 PC 가 통째로 죽으면 그 PC 의
Redis 안에 있던 대기 장은 그림째 갇혔다 — 손님 앞에서 카드가 안 나온다.

- 중앙에 보낸 장의 그림은 '나옴' 을 들을 때까지 보낼 줄 폴더에 둔다 (kept). 나온 뒤에도 KEEP_AFTER_DONE 더 (걸림 대비), 길어도
  KEEP_MAX, 모두 합쳐 outbox.KEPT_MAX_BYTES — 넘으면 오래된 것부터 지운다 (안전망일 뿐이다)
- 중앙이 살아 있는 동안 그 장의 상태를 FOLLOW_EVERY 마다 물어 **마지막으로 들은 상태** 를 적어 둔다
- 중앙에 OUTAGE 넘게 닿지 않으면 화면 · 로그에 "중앙에 맡긴 장 N장 — [이 PC 에서 뽑기]". **운영자가 눌러야 뽑는다** — 저절로 뽑으면
  중앙이 잠깐 끊겼던 것일 때 돌아와 또 뽑아 두 장이 된다
- 마지막으로 들은 상태로 나눈다: 아직 프린터에 안 넘긴 장(대기 · 처리 중)은 확실히 안 나왔다 — 기본으로 고른다. 넘긴 장(인쇄 중 ·
  확인 필요)은 '나왔을 수 있음 — 중앙 PC 프린터 앞에서 확인하고 고르세요' — 기본으로 고르지 않는다. '나옴' 까지 들은 장은 없다
- 뽑은 장은 local + direct — 중앙이 돌아오면 '빼 달라'(withdraw; 이미 넘겼으면 중앙이 '두 장' 경고). 이 PC 의 줄로 뽑을 수
  있는 장만 (돌려받기와 같은 규칙 — app/giveback.route_name). 넘기기만 하는 PC 는 맞는 줄이 없으면 안내만 (16-10 #5)
"""
import logging
import threading
import time

from . import aliases, giveback, printing
from .config import get_config

logger = logging.getLogger(__name__)

#: 중앙에 이만큼(초) 닿지 않으면 맡긴 장을 내놓는다
OUTAGE = 180.0
#: '나옴' · '실패' 를 들은 뒤에도 그림을 이만큼 더 (걸림 — 나왔다고 했는데 종이가 먹힌 장)
KEEP_AFTER_DONE = 600.0
#: 맡긴 그림을 남기는 상한 — 끝을 끝내 못 들은 장
KEEP_MAX = 2 * 3600.0
FOLLOW_EVERY = 10.0
#: 중앙의 상태 — 아직 프린터에 넘기지 않음 · 넘김(나왔을 수 있음)
#: processing 은 '넘김' 으로 본다 — 중앙의 처리 중은 그 PC 가 지시를 가져가 윈도우에 넘기는 동안이다 (결과는 늦게 온다). 안 넘긴
#: 장으로 미리 골라 두면 정전 직전에 넘긴 장이 두 장이 됐다 (C 끝 검토)
NOT_HANDED = {"issued", "queued"}
HANDED = {"processing", "printing", "check"}
#: 중앙이 죽었다고 볼 상태 — 연결 번호 · 키 확인 · 막힘(중앙은 살아 있을 수 있다)에는 내놓지 않는다
DOWN_STATES = {"disconnected", "unreachable", "finding"}
FINAL = {"completed", "failed"}

_STARTED = time.monotonic()
_said_outage = [False]
_following = threading.Lock()


def _say(message, level=logging.INFO):
    logger.log(level, "[중앙제어] %s", message)


def size_of(tag):
    """사이트가 보낸 용지 크기 '가로x세로' (없으면 빈칸) — 이 PC 의 줄을 고를 때."""
    tag = tag or {}
    w, h = str(tag.get("width_mm") or "").strip(), str(tag.get("height_mm") or "").strip()
    return f"{w}x{h}" if w and h else ""


def keep(box, key, data):
    """중앙에 보낸 장의 그림을 남긴다 — 사이트에 답한 뒤 따로 스레드에서 (20MB 를 쓰는 동안 답을 붙잡지 않게)."""
    if not key or not data:
        return

    def run():
        try:
            box.keep_image(key, data)
        except OSError as e:
            _say(f"중앙에 보낸 장의 그림을 남기지 못했습니다 ({e}) — 중앙 PC 가 죽으면 이 장은 이 PC 에서 뽑을 수 없습니다",
                 logging.WARNING)
    threading.Thread(target=run, daemon=True, name="central-keep").start()


def follow_once(box, link, now=None):
    """맡긴 장마다 마지막으로 들은 중앙의 상태를 적고, 끝난 지 오래된 그림은 지운다."""
    now = time.time() if now is None else now
    for m in box.kept():
        key = m["key"]
        if m.get("state") != "sent":
            # 돌려받는 중 · 이 PC 에서 뽑는 중(local — 큐가 끝내면 giveback.tidy 가 지운다)이면 그 그림을 쓴다
            if m.get("state") not in ("back", "taking", "taken", "submitting", "local"):
                box.unkeep(key)
            continue
        done_at = float(m.get("final_at") or 0)
        if (done_at and now - done_at > KEEP_AFTER_DONE) or now - float(m.get("kept_at") or now) > KEEP_MAX:
            box.unkeep(key)
            continue
        if done_at or link is None or not link.connected or link.central_id != (m.get("central_id") or ""):
            continue
        job = link.job_status(int(m.get("print_no") or 0), key=key)
        if not job:
            continue
        status = job.get("central_status") or ("unknown" if job.get("status") == "unknown" else "")
        if not status:
            continue
        changes = {"last_status": status, "last_status_at": now}
        if status in FINAL or status == "unknown":
            changes["final_at"] = now
        box.update(key, **changes)


def _follow_loop(box, get_link):
    from . import api

    while True:
        try:
            link = get_link()
            follow_once(box, link)
            giveback.tidy(box, api.jobs.get_job, link)
        except Exception:
            logger.exception("[중앙제어] 맡긴 장을 따라가다 예외")
        time.sleep(FOLLOW_EVERY)


def start(box, get_link):
    """맡긴 장 따라가기 — 한 번만."""
    if _following.acquire(blocking=False):
        threading.Thread(target=_follow_loop, args=(box, get_link), daemon=True, name="central-entrusted").start()


def _card_of(m):
    tag = m.get("tag") or {}
    names = [n for n in (m.get("site_kind"), tag.get("kind") if isinstance(tag, dict) else None, m.get("kind")) if n]
    return {"print_no": int(m.get("print_no") or 0), "names": names,
            "size_mm": m.get("size_mm") or size_of(tag if isinstance(tag, dict) else {}), "paper_mm": None}


def outage_seconds(link):
    """중앙제어가 켜져 있는데 중앙에 닿지 않은 지 몇 초 — 닿아 있거나 꺼져 있으면 0."""
    if link is None or not link.enabled or link.connected or link.state not in DOWN_STATES or not link.central_id:
        return 0.0
    since = link._last_ok or _STARTED
    return max(0.0, time.monotonic() - since)


def offer(box, link):
    """중앙에 OUTAGE 넘게 닿지 않을 때 이 PC 에서 뽑을 수 있게 내놓을 맡긴 장 — [{key, print_no, status, handed, fits}].
    아니면 빈 목록. 처음 내놓을 때 로그에 한 번."""
    if outage_seconds(link) < OUTAGE:
        _said_outage[0] = False
        return []
    from . import emergency

    rows = aliases.load_rows(get_config().get) + emergency.active_rows()
    seen_printers = {}

    def exists(name):   # 이번 한 번만 묻는다 — 장마다 · 줄마다 EnumPrinters 를 부르면 끊긴 동안 화면이 멈췄다
        if name not in seen_printers:
            seen_printers[name] = printing.printer_exists(name)
        return seen_printers[name]
    mine = getattr(link, "handled_print_nos", set())
    out = []
    now = time.time()
    for m in box.kept():
        if m.get("state") != "sent" or m.get("final_at") or m.get("last_status") in FINAL:
            continue
        if (m.get("central_id") or "") != link.central_id:
            continue   # 다른 중앙에 맡긴 장 — 그 중앙의 일이다 (따라가지도 않아 상태가 옛것이다)
        status = m.get("last_status") or "queued"
        no = int(m.get("print_no") or 0)
        handed = status in HANDED or (link.central_id, no) in mine   # 이 PC 가 그 장의 지시를 받았다 — 넘긴 것
        out.append({"key": m["key"], "print_no": no, "status": status, "handed": handed,
                    "heard": int(now - float(m.get("last_status_at") or m.get("kept_at") or now)),
                    "fits": giveback.route_name(rows, _card_of(m), exists) is not None})
    if out and not _said_outage[0]:
        _said_outage[0] = True
        handed = sum(1 for c in out if c["handed"])
        _say(f"중앙에 {int(OUTAGE // 60)}분 넘게 닿지 않습니다 — 중앙에 맡긴 장 {len(out)}장 (아직 안 넘긴 장 {len(out) - handed} · "
             f"나왔을 수 있는 장 {handed}). 중앙제어 탭의 [이 PC 에서 뽑기] 로 뽑을 수 있습니다 (중앙이 돌아오면 중앙에서 뺍니다)",
             logging.WARNING)
        if not any(c["fits"] for c in out):
            _say("이 PC 에 맞는 프린터 줄이 없습니다 — 프린터를 이 PC 에 연결하고 줄을 만들면(프린터 위치는 '이 PC 에') 뽑을 수 "
                 "있습니다", logging.WARNING)
    return out


def print_here(box, link, keys):
    """운영자가 고른 맡긴 장을 이 PC 에서 뽑는다 — 뽑은 장 수. 뽑은 장은 중앙이 돌아오면 '빼 달라'."""
    if outage_seconds(link) < OUTAGE:
        # 창을 띄운 뒤 중앙이 돌아왔다 — 중앙이 그 장을 다시 넘겼을 수 있다. 이 PC 에서 뽑으면 두 장 (C 끝 검토)
        _say("중앙에 다시 닿아 맡긴 장을 이 PC 에서 뽑지 않았습니다 — 중앙이 뽑습니다", logging.WARNING)
        return 0
    from . import emergency

    rows = aliases.load_rows(get_config().get) + emergency.active_rows()
    done = 0
    for key in keys:
        m = box.get(key)
        if m is None or m.get("state") != "sent" or not m.get("kept"):
            continue
        no = int(m.get("print_no") or 0)
        name = giveback.route_name(rows, _card_of(m))
        if name is None:
            _say(f"맡긴 #{no:04d} 은 이 PC 에 맞는 프린터 줄이 없어 뽑지 않았습니다", logging.WARNING)
            continue
        record = {**m, "route_name": name}
        # 줄 이름 · 이번 실행을 적어 둔다 — 큐(메모리)에서 나오기 전에 꺼지면 켤 때 그 줄로 다시 뽑거나 '모름' 으로 (recover_local)
        if box.update(key, expect=("sent",), state="submitting", route_name=name, local_run=giveback.RUN_ID,
                      local_started=False, direct=True) is None:
            continue
        try:
            job_id = giveback._submit(record, box.image_path(key), on_start=giveback.started_marker(box, key))
        except Exception as e:
            box.update(key, expect=("submitting",), state="sent", direct=False)
            _say(f"맡긴 #{no:04d} 을 이 PC 에서 뽑지 못했습니다 — {getattr(e, 'detail', None) or e}", logging.WARNING)
            continue
        handed = m.get("last_status") in HANDED
        # 그림은 이 PC 의 큐가 다 뽑을 때까지 남긴다 (창을 닫으면 before_exit 이 되돌린다 — 지우기는 giveback.tidy)
        box.update(key, state="local", local_job=job_id, direct=True, kept=False)
        if link is not None:
            link.note_direct_print(key)   # 중앙이 돌아오면 '빼 달라' — 이미 넘겼으면 중앙이 '두 장' 경고
        _say(f"중앙에 맡긴 #{no:04d} 을 이 PC 에서 뽑았습니다" + (" — 나왔을 수 있는 장이었습니다 (두 장인지 확인하세요)" if handed
                                                             else " (중앙이 돌아오면 중앙에서 뺍니다)"),
             logging.WARNING)
        done += 1
    return done
