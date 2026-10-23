# -*- coding: utf-8 -*-
"""정리하고 끄기 · 돌려받기 (개편 C-5) — 중앙제어를 끌 때, 아직 프린터로 안 넘긴 이 PC 의 장을 돌려받아 이 PC 의 맞는 줄로 뽑는다.

예전엔 끄면 바로 끊었다. 중앙에 남은 이 PC 의 장은 중앙이 이 PC 가 돌아오기를 기다리다 실패로 접었고, '직접 뽑았으니 빼 달라' 를
못 보낸 장은 중앙도 뽑아 두 장이 됐다 (개편 계획 3장 · 보고 103 · 104).

1. leave — 중앙은 이 PC 의 프린터에 새 장을 보내지 않고(멈춤과 같다), 이 PC 가 보낸 아직 안 넘긴 장을 알려 준다. 이 뒤 새 장은
   이 PC 에서 (화면이 중앙제어 켜기를 먼저 끈다 — 사이트의 다음 장은 곧바로 이 PC 에서)
2. 이 PC 의 줄로 뽑을 수 있는 장만(용지 크기 · 이름 — 다른 용지에 찍지 않는다) hold — 그 사이 중앙이 다른 프린터로 넘기지 않는다
3. 그림을 받아 디스크에(보낼 줄 폴더, 상태 back) → taking → 중앙에 take → taken → 이 PC 에서 뽑음(local)
   - take 전에 이 PC 가 죽으면: 중앙은 2분 뒤 그 장을 공용 줄로 되돌리고, 이 PC 는 켤 때 back 을 sent 로 (뽑지 않는다)
   - take 를 보냈는데 답을 못 받았으면(taking): 다시 붙으면 다시 묻는다(같은 답) — 끝내 모르면 '모름' (사람에게; 뽑지도 버리지도 않는다)
   - taken 은 반드시 뽑는다 — 켤 때 남아 있으면 그때 (중앙은 이미 '완료 — 돌려받아 직접 인쇄' 로 뒀다)
4. 맞는 줄이 없는 장은 중앙에 남긴다 (kept — 중앙 운영 로그에 번호와 함께). 끈 뒤에도 그 장의 상태는 보기 전용으로 묻는다
5. 끝에 leave 를 한 번 더 — 그 사이 늦게 들어온 장
6. done — 남은 돌려받기 줄을 중앙이 공용 줄로. 이미 넘긴 장은 끝을 알린 뒤(DRAIN_SECONDS 상한) 끊는다
경고 · 결과는 이 PC 로그와 중앙 운영 로그 양쪽에.
"""
import logging
import os
import tempfile
import threading
import time
import urllib.error
import uuid

from . import aliases, printing, routing
from .config import get_config

logger = logging.getLogger(__name__)

#: 그림 한 장(스티커 20MB)을 받는 상한 — 중앙의 RETURN_HOLD(120초) 안에 (take · hold 마다 중앙의 시계가 다시 시작한다)
FETCH_TIMEOUT = 60.0
CALL_TIMEOUT = 10.0
#: 이미 넘긴 장의 끝을 알리기를 기다리는 상한 (윈도우 대기열에서 빠짐 · 결과 · '빼 달라')
DRAIN_SECONDS = 60.0
ROUNDS = 2
TAKE_TRIES = 3
#: '가져감' 의 답을 끝내 못 받은 장(taking)을 이만큼 지나면 '모름' 으로 — 사람이 중앙 대시보드에서 본다
TAKING_GIVE_UP = 30 * 60.0
RESOLVE_EVERY = 15.0
#: 이번 실행 — 이 PC 의 인쇄 큐는 메모리에만 있다. 지난 실행에 큐에 넣은 장은 켤 때 recover_local 이 본다 (C 재검증)
RUN_ID = uuid.uuid4().hex
#: 창을 닫는 중 X 를 한 번 더 — 정리(돌려받기)를 다음 장에서 멈춘다 (C 재검증: 멈출 길이 없어, 닫는 사이 돌려받은 장이 큐에서
#: 취소된 채 '이 PC 에서 뽑음' 으로 남았다)
EXIT_NOW = threading.Event()
_STARTED = time.monotonic()
_first_try = {}   # 열쇠 → 이번 실행에서 '가져감' 의 끝을 처음 물은 때 (TAKING_GIVE_UP 은 이번 실행에서 잰다)


def _say(message, level=logging.INFO):
    logger.log(level, "[중앙제어] %s", message)


def _size(card):
    """그 장의 용지 크기 (가로, 세로) mm — 사이트가 보낸 크기, 없으면 그 종류의 용지. 모르면 None."""
    raw = str(card.get("size_mm") or "")
    w, _, h = raw.partition("x")
    try:
        pair = (float(w), float(h))
        if pair[0] > 0 and pair[1] > 0:
            return pair
    except ValueError:
        pass
    paper = card.get("paper_mm")
    if isinstance(paper, (list, tuple)) and len(paper) == 2:
        try:
            pair = (float(paper[0]), float(paper[1]))
            if pair[0] > 0 and pair[1] > 0:
                return pair
        except (TypeError, ValueError):
            pass
    return None


def route_name(rows, card, exists=None):
    """이 PC 의 줄로 뽑을 수 있으면 줄을 고를 이름(빈칸 = 크기만으로), 없으면 None.

    단독 인쇄와 같은 규칙(routing.choose_rows)이되 더 엄격하다 — '기본 프린터(첫 줄)' 로 보내지 않고, 이름은 맞는데 그 줄의 용지가
    다르면 받지 않는다 (중앙에 남긴다 — 다른 용지에 찍히는 것보다 낫다)."""
    size = _size(card)
    w, h = size if size else (None, None)
    for name in [*(str(n) for n in card.get("names") or [] if n), ""]:
        if not name and not size:
            continue
        choice = routing.choose_rows(rows, name, w, h, None)
        if not choice.rows or choice.how not in ("name", "paper"):
            continue
        if size and not all(not routing.row_paper(r) or routing._fits(r, w, h) for r in choice.rows):
            continue
        if not any((exists or printing.printer_exists)(r["printer"]) for r in choice.rows):
            continue
        return name
    return None


def _key_of(card, central_id):
    key = str(card.get("job_key") or "").strip()[:128]
    return key or f"central:{central_id}:{int(card['print_no'])}"


def _submit(record, image_path, on_start=None):
    """돌려받은 장을 이 PC 의 줄로 — 사이트가 보낸 장과 같은 길(api._route_card · 이 PC 의 인쇄 큐).
    on_start: 윈도우에 넘기기 직전 (jobs.submit)."""
    from PIL import Image

    from . import api

    with Image.open(image_path) as img:
        size = img.size
    paper = _size(record)
    w, h = paper if paper else (None, None)
    target, devmode_blob, _how = api._route_card(None, record.get("route_name") or None, w, h, size)
    fd, copy = tempfile.mkstemp(suffix=".png")
    with os.fdopen(fd, "wb") as f, open(image_path, "rb") as src:
        f.write(src.read())
    from . import emergency

    return api.jobs.submit(copy, target, filename=record.get("filename") or "", devmode_blob=devmode_blob,
                           offset=emergency.offset_for(target), on_start=on_start)


def started_marker(box, key):
    """윈도우에 넘기기 직전 디스크에 '시작함' — 꺼졌다 켜진 뒤 그 장이 윈도우에 갔을 수 있나를 안다 (recover_local)."""
    return lambda _job_id: box.update(key, expect=("submitting", "local"), local_started=True)


def _what(record):
    return "되찾은" if record.get("direct") and not record.get("returned") else "돌려받은"


def print_taken(box, key):
    """중앙이 가져감을 받은(taken) 장을 뽑는다 — taken → submitting(넣는 중) → local, 한 번만 (돌려받기 · 되찾기 스레드가 같은
    장을 동시에 보면 하나만 넘어간다). local: 이 PC 의 큐에 넣음 · later: 큐가 가득 — taken 그대로, 곧 다시 (resolve_later) ·
    failed: 뽑을 수 없다 — 중앙은 이미 '완료' 로 뒀으니 로그에 크게 · "": taken 이 아니었다 (다른 스레드가 맡았다)."""
    from .jobs import QueueFull

    record = box.update(key, expect=("taken",), state="submitting", local_run=RUN_ID, local_started=False)
    if record is None:
        return ""
    no = int(record.get("print_no") or 0)
    what = _what(record)
    try:
        job_id = _submit(record, box.image_path(key), on_start=started_marker(box, key))
    except QueueFull:
        box.update(key, expect=("submitting",), state="taken")
        return "later"   # 이 PC 의 큐가 가득 — taken 으로 되돌려 곧 다시 (resolve_later)
    except Exception as e:
        detail = getattr(e, "detail", None) or f"{type(e).__name__}: {e}"
        box.update(key, state="failed", error=f"{what} 장인데 이 PC 에서 뽑지 못했습니다 — {detail}")
        _say(f"{what} #{no:04d} 을 이 PC 에서 뽑지 못했습니다 ({detail}) — 중앙은 '완료' 로 뒀습니다. 사이트에서 "
             "다시 인쇄하세요", logging.ERROR)
        return "failed"
    # 그림은 이 PC 의 큐가 그 장을 다 뽑을 때까지 남긴다 — 그 전에 프로그램을 닫으면 taken 으로 되돌려 다음에 켤 때 뽑는다
    # (before_exit; 지우기는 tidy). 예전엔 넣자마자 지워, 창을 닫으면 큐에서 취소된 장이 '완료' 로만 남았다
    box.update(key, state="local", local_job=job_id)
    _say(f"{what} #{no:04d} 을 이 PC 에서 뽑습니다")
    return "local"


def _queue_failed(box, m, error, link=None):
    """이 PC 의 큐가 그 장을 뽑지 못했다 (프린터 오류 · 취소) — 예전엔 그림만 말없이 지웠다 (C 재검증). 되찾은 장은 '빼 달라' 가
    아직 안 갔으면 중앙에 맡긴 장으로 되돌린다 (중앙이 뽑는다)."""
    key, no = m["key"], int(m.get("print_no") or 0)
    withdraws = getattr(link, "withdraw", None) if link is not None else None
    if m.get("direct") and not m.get("returned") and withdraws is not None and key in withdraws:
        link.journal.drop_withdraw(key)
        if box.update(key, expect=("local",), state="sent", direct=False, kept=True, kept_at=time.time()) is not None:
            _say(f"되찾은 #{no:04d} 을 이 PC 에서 뽑지 못해({error}) 중앙에 맡긴 장으로 되돌립니다", logging.WARNING)
        return True
    if box.update(key, expect=("local",), state="failed",
                  error=f"이 PC 에서 뽑지 못했습니다 — {error}. 중앙은 '완료' 로 뒀습니다 — 다시 인쇄하세요") is not None:
        _say(f"{_what(m)} #{no:04d} 을 이 PC 에서 뽑지 못했습니다 ({error}) — 중앙은 '완료' 로 뒀습니다. 사이트에서 다시 "
             "인쇄하세요", logging.ERROR)
    return False


def tidy(box, get_job, link=None):
    """이 PC 에서 뽑은(local) 돌려받은 장 · 되찾은 장의 그림을 — 이 PC 의 큐가 끝냈으면 지운다. 큐가 실패로 끝냈으면 드러낸다.
    지난 실행의 장은 보지 않는다 — 큐는 메모리에만 있어 모른다 (켤 때 recover_local)."""
    for m in box.records("local"):
        if not (m.get("returned") or m.get("direct")) or not box.has_image(m["key"]):
            continue
        if m.get("local_run") != RUN_ID:
            continue
        job = get_job(m.get("local_job") or "")
        if job is not None and job.get("status") in ("queued", "printing"):
            continue
        if job is not None and job.get("status") == "error" and _queue_failed(box, m, job.get("error") or "오류", link):
            continue   # 맡긴 장으로 되돌렸다 — 그림을 남긴다
        box.drop_image(m["key"])


def recover_local(box, link=None):
    """켤 때 — 지난 실행에서 이 PC 의 큐에 넣었던(넣던) 돌려받은 장 · 되찾은 장. 큐는 메모리에만 있어 꺼지면 사라진다 (C 재검증:
    예전엔 그림을 말없이 지워, 중앙은 '완료' 인데 아무도 뽑지 않았다).
    - 윈도우에 넘기기 전이었다(시작 표시 없음): 다시 뽑는다 — 되찾은 장은 '빼 달라' 가 아직 안 갔으면 중앙에 맡긴 장으로 되돌린다
    - 넘겼을 수 있다(시작 표시 · 이 표시를 모르던 판의 기록): '모름' — 사람이 본다 (다시 넣으면 두 장일 수 있다)"""
    withdraws = getattr(link, "withdraw", None) if link is not None else None
    for m in box.records("local", "submitting"):
        key, state = m["key"], m["state"]
        if not (m.get("returned") or m.get("direct")) or m.get("local_run") == RUN_ID:
            continue
        if state == "local" and not box.has_image(key):
            continue   # 다 뽑고 지운 장
        no, what = int(m.get("print_no") or 0), _what(m)
        if m.get("local_started") or "local_run" not in m:
            box.update(key, expect=(state,), state="unknown",
                       error=f"{what} 장을 이 PC 에서 뽑는 사이 프로그램이 꺼졌습니다 — 나왔는지 확인하고, 없을 때만 다시 인쇄하세요")
            _say(f"{what} #{no:04d} 을 이 PC 에서 뽑는 사이 꺼졌습니다 — 나왔는지 확인하세요", logging.ERROR)
            continue
        direct = m.get("direct") and not m.get("returned")
        if direct and (state == "submitting" or (withdraws is not None and key in withdraws)):
            # '빼 달라' 가 아직 안 갔다 — 중앙이 아직 그 장을 가지고 있다. 여기서 또 뽑으면 두 장
            if withdraws is not None and key in withdraws:
                link.journal.drop_withdraw(key)
            box.update(key, expect=(state,), state="sent", direct=False, kept=True, kept_at=time.time())
            _say(f"되찾은 #{no:04d} 은 이 PC 에서 뽑기 전에 꺼졌습니다 — 중앙에 맡긴 장으로 되돌립니다", logging.WARNING)
            continue
        if direct and withdraws is None:
            box.update(key, expect=(state,), state="unknown",
                       error="되찾은 장을 뽑기 전에 꺼졌습니다 — 중앙에서 뺐는지 몰라 뽑지 않았습니다. 나왔는지 확인하세요")
            _say(f"되찾은 #{no:04d} 을 뽑기 전에 꺼졌습니다 — 중앙 대시보드에서 확인하세요", logging.ERROR)
            continue
        box.update(key, expect=(state,), state="taken")
        _say(f"{what} #{no:04d} 은 지난번 이 PC 의 큐에서 나오기 전에 꺼졌습니다 — 다시 뽑습니다", logging.WARNING)


def pending_local(box, get_job):
    """이 PC 의 큐에서 아직 안 나온 돌려받은 장 · 되찾은 장 수 — 창을 닫기 전에 기다린다. 큐가 가득해 곧 넣을 장(taken)도 센다
    (C 재검증: 세지 않아 그 장 없이 닫혔다)."""
    n = len(box.returning("taken"))
    for m in box.records("local"):
        if m.get("returned") or m.get("direct"):
            job = get_job(m.get("local_job") or "")
            if job is not None and job.get("status") in ("queued", "printing"):
                n += 1
    return n


def before_exit(box, get_job, cancel, link=None):
    """프로그램을 닫기 직전 — 이 PC 의 큐에서 아직 시작하지 않은 돌려받은 장은 큐에서 빼고 taken 으로 (다음에 켤 때 뽑는다 —
    중앙은 이미 '완료' 로 뒀다). 되찾은 장(direct)은 '빼 달라' 가 아직 안 갔으면 sent 로 되돌리고, 이미 갔으면 실패로 드러낸다.
    뽑기 시작한 장(printing)은 그대로 — 나왔을 수 있다. 되돌린 수."""
    tidy(box, get_job, link)   # 다 뽑은 장의 그림을 먼저 지운다 — 다음에 켤 때 '나왔는지 모름' 으로 보지 않게
    back = 0
    for m in box.records("local"):
        key = m["key"]
        if not (m.get("returned") or m.get("direct")):
            continue
        job = get_job(m.get("local_job") or "")
        if job is None or job.get("status") != "queued" or not cancel(m.get("local_job")):
            continue
        no = int(m.get("print_no") or 0)
        if m.get("returned"):
            box.update(key, expect=("local",), state="taken")
            _say(f"돌려받은 #{no:04d} 이 아직 이 PC 에서 안 나와 다음에 켤 때 뽑습니다", logging.WARNING)
            back += 1
            continue
        withdraws = getattr(link, "withdraw", None) if link is not None else None
        if withdraws is not None and key in withdraws:
            link.journal.drop_withdraw(key)
            box.update(key, expect=("local",), state="sent", direct=False, kept=True, kept_at=time.time())
            _say(f"되찾은 #{no:04d} 이 아직 안 나와 중앙에 맡긴 장으로 되돌립니다", logging.WARNING)
        else:
            box.update(key, expect=("local",), state="failed",
                       error="이 PC 에서 뽑기 전에 프로그램을 닫았습니다 — 나오지 않았습니다. 다시 인쇄하세요")
            _say(f"되찾은 #{no:04d} 을 뽑기 전에 닫았습니다 — 다시 인쇄하세요", logging.ERROR)
        back += 1
    return back


def _take(link, no, job_key="", epoch=None):
    """중앙에 '가져감' — taken · gone · None(답을 못 받음 — 가져갔는지 모른다). 열쇠 · 초기화 세대를 실어 — 번호만 보내면
    초기화 뒤 같은 번호를 받은 새 손님의 장을 가져갔다 (C 끝 검토)."""
    body = {"print_no": int(no), "job_key": job_key or ""}
    if epoch is not None:
        body["epoch"] = int(epoch)
    for attempt in range(TAKE_TRIES):
        try:
            answer = link.client.post_json(f"/agents/{link._host_q}/return/take", body, timeout=CALL_TIMEOUT) or {}
            # reset: 중앙이 그 사이 초기화됐다 — 앞서 보낸 '가져감' 이 닿았는지 모른다 (예전엔 gone 으로 읽어 맡긴 장으로 되돌렸다)
            return answer.get("result") if answer.get("result") in ("taken", "reset") else "gone"
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return "gone"   # 중앙이 답했다 — 가져가지 않았다
        except Exception:
            pass
        if attempt + 1 < TAKE_TRIES:
            time.sleep(1.0)
    return None


def take_one(link, box, card, name, central_id, epoch=None):
    """한 장 — 그림 받기 → 디스크(back) → taking → take → taken → 뽑기. printed · here · gone · failed · unknown."""
    no = int(card["print_no"])
    key = _key_of(card, central_id)
    job_key = str(card.get("job_key") or "")
    current = box.get(key)
    if current is not None and current.get("state") == "local":
        # 이 열쇠는 이 PC 가 이미 뽑았다 (중앙에 닿지 않아 직접 뽑은 장) — 중앙에서 빼기만 한다. 다시 뽑으면 두 장
        return "here" if _take(link, no, job_key, epoch) == "taken" else "gone"
    data = None
    if current is not None and current.get("kept"):
        # 맡긴 장의 그림이 이 PC 에 남아 있다 (개편 C-6) — 스티커 20MB 를 다시 받지 않는다. 지문이 맞을 때만 (정전에 깨진 그림으로
        # '가져감' 까지 하면 중앙은 '완료' 인데 이 PC 의 큐에서 실패한다 — C 재검증)
        data = box.read_image(key, current.get("image_sha") or "")
    try:
        if data is None:
            data = link.client.download(f"/jobs/{no}/image?ret=true", timeout=FETCH_TIMEOUT)
    except urllib.error.HTTPError as e:
        return "gone" if e.code in (403, 404, 410) else "failed"
    except Exception:
        return "failed"
    meta = {"print_no": no, "central_id": central_id, "kind": card.get("kind") or "", "route_name": name,
            "size_mm": card.get("size_mm") or "", "paper_mm": card.get("paper_mm"), "filename": f"card_{no:04d}.png",
            "job_key": job_key, "epoch": epoch}
    try:
        if box.keep_returned(key, data, meta) is None:
            return "gone"   # 이미 돌려받는 중 · 뽑은 기록 — 같은 장을 두 번 뽑지 않는다
        if box.update(key, expect=("back",), state="taking", taking_at=time.time()) is None:
            return "gone"
    except OSError as e:
        _say(f"돌려받을 #{no:04d} 을 디스크에 적지 못했습니다 ({e}) — 중앙에 남깁니다", logging.WARNING)
        return "failed"
    result = _take(link, no, job_key, epoch)
    if result is None:
        _say(f"#{no:04d} 을 가져간다고 알렸는데 답을 못 받았습니다 — 다시 붙으면 다시 묻습니다 (그때까지 뽑지 않습니다)",
             logging.WARNING)
        return "unknown"
    if result == "reset":
        _reset_unknown(box, key, no)
        return "unknown"
    if result != "taken":
        # 중앙이 이미 넘겼다 — 중앙의 장이 나온다. 그림은 맡긴 장으로 남긴다 (중앙이 죽으면 이 PC 에서 되찾을 수 있게, C-6)
        box.update(key, expect=("taking",), state="sent", kept=True, kept_at=time.time())
        return "gone"
    if box.update(key, expect=("taking",), state="taken") is None:
        return "gone"   # 그 사이 되찾기가 이 장을 끝냈다 — 한 번만 뽑는다
    # failed 는 중앙이 이미 '완료' 로 둔 장 — 그림을 못 받은 장(중앙에 남음)과 따로 센다
    return {"local": "printed", "later": "later", "failed": "unprinted", "": "printed"}[print_taken(box, key)]


def _reset_unknown(box, key, no):
    box.update(key, expect=("taking",), state="unknown",
               error="돌려받는 사이 중앙이 초기화됐습니다 — 가져갔는지 몰라 뽑지 않았습니다. 나왔는지 확인하고, 없을 때만 다시 "
                     "인쇄하세요")
    _say(f"돌려받던 #{no:04d} — 그 사이 중앙이 초기화돼 가져갔는지 모릅니다. 확인하세요", logging.ERROR)


def leave(link, box, progress=None, stop_when=None):
    """중앙제어를 끄기 전에 — 돌려받아 뽑고, 넘긴 장의 끝을 알린다 (화면이 따로 스레드에서). 요약 dict.
    할 수 없으면(그 기능이 없는 중앙 · 넘기기만 하는 PC · 끊김) None — 부르는 쪽은 바로 끈다."""
    say = progress or (lambda text: None)
    # 멈출 때 — 다시 켰다 (화면의 끄기). 창을 닫으며 정리할 때는 켜짐 설정이 그대로라 부르는 쪽이 따로 준다
    stop_when = stop_when or (lambda: link.enabled)
    if not link.can_leave():
        return None
    link._leaving_sent.clear()
    link.leaving = True
    link._beat_now.set()
    # leaving 을 실은 신호가 닿은 뒤에 — 그 전에 만들어진 신호(leaving 없음)가 늦게 닿아 중앙의 '정리 중' 을 풀면 hold 가 409
    # (무선 시험 T 에서 찾음). 신호가 안 닿으면(끊김) 그대로 해 본다 — 막히면 아래에서 멈추고 중앙이 2분 뒤 다시 맡는다
    link._leaving_sent.wait(CALL_TIMEOUT)
    central_id = link.central_id
    summary = {"printed": 0, "here": 0, "kept": [], "failed": [], "gone": [], "unknown": [], "later": [], "unprinted": [],
               "error": ""}
    seen = set()
    try:
        for _ in range(ROUNDS):
            if stop_when():
                break   # 그 사이 다시 켰다 — 남은 장은 중앙이 그대로 (아래 done 이 돌려받기 줄을 푼다)
            answer = link.client.post_json(f"/agents/{link._host_q}/leave", {}, timeout=CALL_TIMEOUT) or {}
            cards = [c for c in answer.get("cards") or [] if isinstance(c, dict) and int(c.get("print_no") or 0) > 0
                     and int(c["print_no"]) not in seen]
            epoch = answer.get("epoch")
            for card in cards:
                # 보낼 줄에서 기다리던(중앙이 받았을 수도 있는) 장 — 중앙이 받았다. 보낼 줄이 끈 뒤 이 PC 에서 또 뽑지 않게 sent 로
                key = str(card.get("job_key") or "")
                if key and box.claim_sent(key, int(card["print_no"]), central_id):
                    _say(f"보낼 줄의 #{int(card['print_no']):04d} 은 중앙이 받아 두었습니다 — 돌려받아 뽑습니다")
            if not cards:
                break
            rows = aliases.load_rows(get_config().get)
            fit = {}
            for card in cards:
                no = int(card["print_no"])
                seen.add(no)
                name = route_name(rows, card)
                if name is None:
                    summary["kept"].append(no)
                else:
                    fit[no] = (card, name)
            if not fit:
                continue
            held = (link.client.post_json(f"/agents/{link._host_q}/return/hold", {"print_nos": sorted(fit)},
                                          timeout=CALL_TIMEOUT) or {}).get("held") or []
            summary["gone"] += [n for n in fit if n not in held]
            for i, no in enumerate(held, 1):
                if stop_when():
                    break   # 다시 켰다 — 아직 안 가져간 장은 done 이 공용 줄로 되돌린다 (중앙이 이 PC 의 프린터로 뽑는다)
                say(f"돌려받는 중 {i}/{len(held)} — #{int(no):04d}")
                card, name = fit[int(no)]
                result = take_one(link, box, card, name, central_id, epoch)
                if result in ("printed", "here"):
                    summary[result] += 1
                else:
                    summary[result].append(int(no))
        link.client.post_json(f"/agents/{link._host_q}/return/done",
                              {"printed": summary["printed"] + len(summary["later"]), "kept": summary["kept"][:500],
                               "failed": (summary["failed"] + summary["unknown"])[:500],
                               "unprinted": summary["unprinted"][:500]}, timeout=CALL_TIMEOUT)
    except Exception as e:
        summary["error"] = f"{type(e).__name__}: {e}"
        _say(f"정리하고 끄기를 끝까지 하지 못했습니다 ({summary['error']}) — 돌려받지 못한 장은 중앙이 2분 뒤 다시 맡습니다",
             logging.WARNING)
    say("넘긴 장의 끝을 알리는 중")
    left = drain(link, stop_when=stop_when)
    text = f"정리하고 끔 — 돌려받아 이 PC 에서 뽑은 장 {summary['printed']}장"
    if summary["later"]:
        text += f", 이 PC 의 큐가 가득해 곧 뽑을 장 {len(summary['later'])}장"
    if summary["unprinted"]:
        text += f", 돌려받았지만 이 PC 에서 뽑지 못한 장 {len(summary['unprinted'])}장 (사이트에서 다시 인쇄)"
    if summary["here"]:
        text += f", 이미 이 PC 에서 뽑은 장 {summary['here']}장은 중앙에서 뺌"
    if summary["kept"]:
        text += f", 이 PC 에 맞는 줄이 없어 중앙에 남긴 장 {len(summary['kept'])}장"
    if summary["failed"]:
        text += f", 받지 못해 중앙에 남긴 장 {len(summary['failed'])}장"
    if summary["unknown"]:
        text += f", 가져갔는지 모르는 장 {len(summary['unknown'])}장 (다시 켜면 묻습니다)"
    if left:
        text += f", 끝을 알리지 못한 일 {left}건 (넘긴 장은 그대로 나옵니다 — 중앙 대시보드에서 확인)"
    warn = summary["kept"] or summary["failed"] or summary["unknown"] or left or summary["error"] or summary["later"]
    _say(text, logging.ERROR if summary["unprinted"] else logging.WARNING if warn else logging.INFO)
    summary["text"] = text
    summary["left"] = left
    if summary["unknown"] or summary["later"]:
        from . import central

        resolve_later(box, central.get_link)
    return summary


_turning_off = threading.Lock()


def leave_for_exit(link, box, progress=None):
    """창을 닫을 때(X) — 중앙제어 켜짐 설정은 그대로 두고(다음에 켜면 이어서) 정리하고 끈다 (사용자 결정 2026-10-22, 16-3 #6).
    돌려받은 장은 이 PC 의 큐에 넣는다 — 부르는 쪽(화면)이 큐가 다 뽑을 때까지 기다린 뒤 닫는다 (pending_local · before_exit)."""
    with _turning_off:
        summary = None
        if link.can_leave():
            try:
                summary = leave(link, box, progress, stop_when=EXIT_NOW.is_set)
            except Exception:
                logger.exception("[중앙제어] 창을 닫으며 정리하다 예외")
        try:
            link.stop(timeout=3.0)
        except Exception:   # 끊기가 틀어져도 창은 닫힌다 (부르는 쪽이 닫기를 예약한다 — 예전엔 '정리 중' 에 머물렀다)
            logger.exception("[중앙제어] 창을 닫으며 연결을 끊다 예외")
        return summary


def turn_off(link, box, progress=None):
    """중앙제어 끄기 (화면 · 무선 시험 공용) — 설정의 '켜짐' 은 부르는 쪽이 먼저 끈다(새 장은 곧바로 이 PC 에서). 정리하고 끌 수
    있으면 돌려받고 넘긴 장의 끝을 알린 뒤 끊는다. 그 사이 다시 켜졌으면 끊지 않는다 (다음 신호가 중앙의 '정리 중' 을 푼다).
    한 번에 하나 — 정리 중에 껐다 켰다 껐다 하면 두 번째는 첫째가 끝날 때까지 기다린다 (둘이 같은 장을 돌려받아 두 번 뽑지 않게)."""
    with _turning_off:
        summary = None
        if link.can_leave() and not link.enabled:
            try:
                summary = leave(link, box, progress)
            except Exception:
                logger.exception("[중앙제어] 정리하고 끄기 중 예외")
        if link.enabled:
            link.leaving = False
        else:
            link.stop(timeout=1.0)
        return summary


def drain(link, limit=None, stop_when=None):
    """이미 넘긴 장의 끝(윈도우 대기열에서 빠짐 · 결과 · '빼 달라')을 중앙에 알릴 때까지 — 신호는 계속 간다. 남은 일 수."""
    deadline = time.monotonic() + (DRAIN_SECONDS if limit is None else limit)
    stop_when = stop_when or (lambda: link.enabled)
    while True:
        left = link.pending_work() + len(link.withdraw)
        # 다시 켰으면 기다리지 않는다 — 그동안 이 PC 의 프린터가 중앙에서 '멈춤' 으로 남는다 (무선 시험 T 에서 찾음)
        if not left or time.monotonic() >= deadline or not link.connected or stop_when():
            return left
        link._beat_now.set()
        time.sleep(0.5)


_resolving = threading.Lock()


def resolve_later(box, get_link):
    """답을 모르는 장(taking) · 뽑을 차례(taken) 가 있으면 따로 스레드에서 끝을 본다 (한 번에 하나)."""
    if box.returning("taking", "taken") and _resolving.acquire(blocking=False):
        def run():
            try:
                _resolve_loop(box, get_link)
            finally:
                _resolving.release()
        threading.Thread(target=run, daemon=True, name="central-giveback").start()


def resume(box, get_link=lambda: None):
    """켤 때 — 지난번 돌려받다 멈춘 장. back(가져감 전) 은 sent 로 (중앙이 맡는다, 뽑지 않는다), taken 은 뽑는다.
    taking(답을 모름) 은 다시 붙으면 묻는다 (RESOLVE_EVERY 마다, TAKING_GIVE_UP 뒤엔 '모름')."""
    for record in box.returning("back"):
        box.update(record["key"], expect=("back",), state="sent", kept=True, kept_at=time.time())   # 그림은 맡긴 장으로 남긴다
        _say(f"지난번 돌려받다 멈춘 #{int(record.get('print_no') or 0):04d} 은 중앙에 맡깁니다 (가져가기 전이었습니다)")
    # 이 PC 의 큐에 넣던(submitting) · 넣었던(local) 장 — 윈도우에 갔을 수 있으면 '모름', 아니면 다시 뽑는다
    recover_local(box, get_link())
    for record in box.returning("taken"):
        print_taken(box, record["key"])
    resolve_later(box, get_link)


def _taken_read_only(link, no, record):
    """중앙제어를 끈 뒤 — '가져감' 이 닿았는지 보기 전용으로 묻는다 (16-10 #1). taken · gone · None(못 물음).
    끈 뒤엔 다시 take 를 보낼 수 없다 — 예전엔 30분 뒤 '모름' 이 되어, take 가 닿았으면 아무도 뽑지 않았다 (C 끝 검토)."""
    job = link.job_status(no, key=record.get("job_key") or "")
    if not job:
        return None
    if job.get("central_status") == "completed" and job.get("printer") == f"{link.host} (돌려받아 직접 인쇄)":
        return "taken"
    if job.get("status") == "unknown":
        return None   # 중앙이 그 장을 모른다 (초기화) — 사람에게 (TAKING_GIVE_UP 뒤 '모름')
    return "gone"     # 아직 대기 · 넘김 · 다른 끝 — 중앙이 맡는다


def _resolve_loop(box, get_link):
    while True:
        open_ = box.returning("taking", "taken")
        if not open_:
            return
        link = get_link()
        for record in open_:
            key, no = record["key"], int(record.get("print_no") or 0)
            if record.get("state") == "taken":
                print_taken(box, key)
                continue
            first = _first_try.setdefault(key, time.monotonic())
            if link is not None and link.client and link.central_id == record.get("central_id"):
                if link.connected:
                    result = _take(link, no, record.get("job_key") or "", record.get("epoch"))
                else:
                    result = _taken_read_only(link, no, record)
                if result == "taken":
                    if box.update(key, expect=("taking",), state="taken") is not None:
                        print_taken(box, key)
                    continue
                if result == "reset":
                    _reset_unknown(box, key, no)
                    continue
                if result == "gone":
                    box.update(key, expect=("taking",), state="sent", kept=True, kept_at=time.time())
                    continue
            # 이번 실행에서 잰다 — 지난 실행의 시각으로 재면 밤새 꺼 둔 PC 가 켜자마자(아직 붙기 전에) '모름' 으로 접었다 (C 재검증)
            if time.monotonic() - first > TAKING_GIVE_UP:
                box.update(key, state="unknown", error="돌려받다 '가져감' 의 답을 받지 못했습니다 — 중앙 대시보드에서 나왔는지 "
                                                       "확인하고, 없을 때만 다시 인쇄하세요")
                _say(f"돌려받던 #{no:04d} 의 끝을 모릅니다 — 중앙 대시보드에서 확인하세요", logging.ERROR)
        time.sleep(RESOLVE_EVERY)
