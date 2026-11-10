# -*- coding: utf-8 -*-
"""FastAPI 앱 및 엔드포인트."""
import io
import logging
import os
import subprocess
import tempfile
import time
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from PIL import Image

# 압축 폭탄 — 경고(8950만 화소)만 하고 통과하면 인쇄 때 메모리가 모자라 그 장이 실패한다. A4 300dpi 가 870만 화소
Image.MAX_IMAGE_PIXELS = 60_000_000
__import__("warnings").simplefilter("error", Image.DecompressionBombWarning)
from starlette.concurrency import run_in_threadpool

from . import VERSION, aliases, central, compose, devmode, duplex, emergency, entrusted, giveback, kiosk, ledger, outbox, pdfpages
from . import printing
from . import routing
from . import template as tpl
from .config import get_config
from .jobs import PrintJobQueue, QueueFull
from .once import Once, StillWorking

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024   # 업로드 1건 상한 — 초과 시 413
UPLOAD_CHUNK = 1024 * 1024


def _copy_upload_limited(src, dst, limit=MAX_UPLOAD_BYTES):
    """업로드 스트림을 청크로 복사하며 상한을 넘으면 413. (메모리에 통째로 올리지 않는다)"""
    total = 0
    while True:
        chunk = src.read(UPLOAD_CHUNK)
        if not chunk:
            return total
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413,
                                detail=f"업로드 파일이 너무 큽니다 (최대 {limit // (1024 * 1024)}MB)")
        dst.write(chunk)


async def _read_upload_limited(upload, limit=MAX_UPLOAD_BYTES):
    """UploadFile을 청크로 읽어 bytes 반환. 상한 초과 시 413."""
    parts, total = [], 0
    while True:
        chunk = await upload.read(UPLOAD_CHUNK)
        if not chunk:
            return b"".join(parts)
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413,
                                detail=f"업로드 파일이 너무 큽니다 (최대 {limit // (1024 * 1024)}MB)")
        parts.append(chunk)


def _submit_or_503(path, printer, filename, devmode_blob=None):
    """큐 제출. 대기열이 가득 차면 임시 파일을 지우고 503."""
    try:
        return jobs.submit(path, printer, filename=filename, devmode_blob=devmode_blob)
    except QueueFull as e:
        try:
            os.remove(path)
        except OSError:
            pass
        raise HTTPException(status_code=503, detail=str(e))

# GUI에서 선택된 프린터 (GUI 스레드가 설정, API가 참조)
_selected_printer: Optional[str] = None


def set_selected_printer(name):
    global _selected_printer
    _selected_printer = name or None


def get_selected_printer():
    return _selected_printer


def _resolve_target_printer(requested):
    """인쇄 대상 프린터 결정. (프린터 이름, 드라이버 설정 bytes 또는 None, 오류 메시지) 반환.

    우선순위: 요청 파라미터(별칭이면 그 줄의 프린터) > GUI 첫 줄(기본 프린터) > Windows 시스템 기본.
    GUI의 '속성'으로 지정한 드라이버 설정(용지·방향 등)이 있으면 함께 돌려준다 — 그 인쇄에만 적용된다.
    별칭으로 온 요청은 그 줄의 속성을, 그 밖(프린터 미지정·이름 직접 지정)은 그 프린터를 쓰는 맨 위 줄의 속성을 쓴다.
    프린터 줄은 요청마다 config에서 읽어 GUI에서 바꾼 즉시 반영된다.
    """
    rows = aliases.load_rows(get_config().get)
    target, row, alias = aliases.resolve(requested, rows)
    if not target:
        target = get_selected_printer() or printing.get_default_printer()
        row = aliases.first_row_for(target, rows)
    if not target:
        return None, None, "사용 가능한 프린터가 없습니다."
    if not printing.printer_exists(target):
        if alias:
            return None, None, f"프린터를 찾을 수 없습니다: {target} (별칭 '{alias}')"
        return None, None, f"프린터를 찾을 수 없습니다: {target}"
    return target, devmode.decode(row["devmode"]) if row else None, None


jobs = PrintJobQueue(print_func=printing.print_without_margins)
_once = Once()                     # 같은 열쇠(job_key)의 인쇄는 한 번만
_turns = routing.RoundRobin()      # 같은 용지 줄 여럿은 번갈아


def _route_card(printer, kind, width_mm, height_mm, image_size):
    """키오스크 카드를 이 PC 의 어느 프린터로 — (프린터 이름, 드라이버 설정 bytes 또는 None, 무엇으로 골랐나).

    1. 사이트가 printer(줄 이름 · 프린터 이름)를 보냈고 이 PC 에 있으면 그 줄 (같은 별칭의 줄이 여럿이면 번갈아)
    2. 아니면 routing 규칙 — 용지 크기가 먼저, 겹치면 이름(kind), 엇갈리면 이름 + 경고
    3. 못 정했어도 사이트가 크기를 안 보냈거나 용지를 정한 줄이 하나도 없으면 예전처럼 기본 프린터(첫 줄).
       거절(400)은 크기를 보냈는데 그 크기로 줄을 못 정할 때뿐이다 — 엉뚱한 용지에 찍지 않으려고
    """
    # 비상용 줄(16-12) — 중앙이 죽어 중앙 PC 의 프린터를 이 PC 에 옮겨 꽂았을 때만 켜진다 (그 설정 그대로)
    rows = aliases.load_rows(get_config().get) + emergency.active_rows()
    requested = (printer or "").strip()
    requested_error = None
    if requested:
        target, row, alias = aliases.resolve(requested, rows)
        group = aliases.find_rows(requested, rows)
        if len(group) > 1:
            # 같은 별칭의 줄이 여럿 (프린터만 다름 — 'photo' 두 대) — 이 PC 에 있는 것끼리 번갈아
            here = [r for r in group if printing.printer_exists(r["printer"])]
            if here:
                row = _turns.pick(here)
                target = row["printer"]
        if target and printing.printer_exists(target):
            row = row or aliases.first_row_for(target, rows)
            if row and routing.row_paper(row) and routing._pair(width_mm, height_mm) \
                    and not routing._fits(row, width_mm, height_mm):
                logger.warning("사이트가 고른 줄 '%s' 의 용지와 보낸 용지 %s×%smm 가 다릅니다 — 고른 줄대로 보냅니다",
                               aliases.row_name(row), width_mm, height_mm)
            return target, devmode.decode(row["devmode"]) if row else None, "printer"
        requested_error = (f"프린터를 찾을 수 없습니다: {target} (별칭 '{alias}')" if alias
                           else f"프린터를 찾을 수 없습니다: {requested}")
    choice = routing.choose_rows(rows, kind, width_mm, height_mm, image_size)
    if choice.rows and choice.how != "default":
        row = _turns.pick(choice.rows)
        if choice.warning:
            logger.warning(choice.warning)
        if not printing.printer_exists(row["printer"]):
            raise HTTPException(status_code=400,
                                detail=f"프린터를 찾을 수 없습니다: {row['printer']} (줄 '{aliases.row_name(row)}')")
        return row["printer"], devmode.decode(row["devmode"]) if row["devmode"] else None, choice.how
    sized = routing._pair(width_mm, height_mm) is not None
    if not sized or not routing.has_any_paper(rows):
        if requested_error:
            raise HTTPException(status_code=400, detail=requested_error)
        if choice.error and (kind or sized):
            logger.warning("%s — 예전처럼 기본 프린터로 보냅니다", choice.error)
        target, devmode_blob, error = _resolve_target_printer(None)
        if error:
            raise HTTPException(status_code=400, detail=error)
        return target, devmode_blob, "default"
    logger.warning("인쇄를 받지 않았습니다 — %s", choice.error)
    raise HTTPException(status_code=400, detail=choice.error)

api = FastAPI(title="프린터 API 서버")

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Print-Reason"],   # 사이트가 '같은 열쇠를 아직 처리 중'(409)을 가려 읽게 — 다른 출처라 열어 줘야 보인다
    # 배포된 HTTPS 키오스크 사이트가 이 PC(localhost)를 부를 때 크롬이 먼저 묻는 사전 요청에 '사설망 허용' 으로 답한다 (B6).
    # 예전엔 이 요청을 400 'Disallowed CORS private-network' 로 막았다.
    # 크롬 142 부터는 이 헤더 대신 '로컬 네트워크 기기 연결' 허용 창을 띄운다 (한 번 허용하면 그 크롬 프로필에 남는다)
    allow_private_network=True,
)



def _describe_aliases():
    """용도별 프린터 목록 {별칭: {printer, custom_settings, paper}}.

    paper는 그 별칭으로 인쇄될 용지(mm·px) — 이미지를 용지에 꽉 채워 늘려 찍으므로 사이트가 비율을 맞추는 데 쓴다.
    GUI에서 지정한 속성이 없으면(custom_settings=false) Windows 기본 설정의 용지를 조회해 돌려준다.
    """
    described = aliases.describe_all(aliases.load_rows(get_config().get))
    for entry in described.values():
        if entry["paper"] is None:
            entry["paper"] = devmode.paper_info(entry["printer"])
    return described


def _describe_default_printer():
    """요청에 printer가 없을 때 실제로 쓰이는 프린터 (GUI 첫 줄 > Windows 시스템 기본). 없으면 None.

    {name, alias, connected, custom_settings, paper} — 프린터가 한 대뿐인 키오스크도 이것만 보면
    인쇄 전에 연결 여부를 확인하고 용지 비율에 맞춰 이미지를 만들 수 있다.
    paper·custom_settings의 뜻은 aliases 항목과 같다.
    """
    name = get_selected_printer() or printing.get_default_printer()
    if not name:
        return None
    row = aliases.first_row_for(name, aliases.load_rows(get_config().get))   # _resolve_target_printer와 같은 기준
    custom = bool(row and row["devmode"])
    return {
        "name": name,
        "alias": aliases.primary_alias(row) if row else "",
        "connected": printing.is_printer_connected(name),
        "custom_settings": custom,
        "paper": (row["paper"] if custom else None) or devmode.paper_info(name),
    }


@api.get("/printers")
def list_printers():
    """설치된 프린터 목록 조회.

    default는 Windows 시스템 기본 프린터 이름(기존 항목), default_printer는 이 프로그램이
    printer 없는 요청에 실제로 쓰는 프린터의 상세 정보다 — 둘은 다를 수 있다.
    """
    printers = printing.get_available_printers()
    return {
        "printers": printers,
        "default": printing.get_default_printer(),
        "count": len(printers),
        "default_printer": _describe_default_printer(),
        "aliases": _describe_aliases(),
    }


def _forward_to_central(tmp_path, filename, printer, kind, name, ref, tag=None):
    """중앙제어가 켜져 연결돼 있으면 카드를 중앙 큐로 넘긴다. 넘겼으면 응답 dict, 아니면 None (이 PC 에서 인쇄).

    중앙에 닿지 않으면 로그만 남기고 None — 손님 앞에서 카드가 안 나오는 것보다 이 PC 에서라도 나오는 게 낫다.
    중앙이 거절(4xx)하면 그대로 오류 — 설정 문제(모르는 종류 등)는 숨기지 않는다.
    """
    link = central.get_link()
    if link is None or not link.enabled:
        return None
    # '프린터가 중앙 PC 에' — 이 PC 에는 뽑을 프린터가 없다. 중앙에 닿지 않으면 이 PC 의 기본 프린터(PDF 등)로
    # 잘못 나가지 않게 사이트에 그대로 알린다. 비상용 줄이 켜져 있고 그 장이 그 줄에 맞으면(중앙 PC 프린터를 옮겨 꽂음) 이 PC 에서
    # 뽑는다 (16-12) — 맞는 줄이 없는 장은 예전처럼 들고 있는다 (C 재검증: 이 PC 의 기본 프린터로 나갔다)
    forward_only = emergency.forward_only(link, kind, (tag or {}).get("width_mm"), (tag or {}).get("height_mm"))
    key = (tag or {}).get("job_key", "")
    held = _get_outbox().get(key) if key else None
    if held is not None:
        return _held_answer(held)   # 이미 보낼 줄에 있다 (다시 켜진 뒤 사이트가 같은 열쇠로 다시 보냄)
    if not link.connected:
        if forward_only:
            if key:
                # 넘기기만 하는 PC — 이 PC 에는 뽑을 프린터가 없다. 오류를 돌려주면 다시 누르지 않는 한 빠진다 — 들고 있다가 보낸다
                return _hold(tmp_path, filename, printer, kind, name, ref, tag, "중앙에 연결돼 있지 않음")
            logger.warning("인쇄를 받지 못했습니다 — 중앙 인쇄 PC 에 연결돼 있지 않습니다 (중앙 주소 · 네트워크 확인)")
            raise HTTPException(status_code=503, detail="중앙 인쇄 PC 에 연결돼 있지 않습니다 — 잠시 뒤 다시 보내세요")
        return None
    if not kind:
        kind = central.kind_for_request(printer, aliases.load_rows(get_config().get))
    with open(tmp_path, "rb") as f:
        data = f.read()
    try:
        job = link.forward_print(data, filename or "card.png", kind=kind, name=name, ref=ref,
                                 source=f"{printer or 'kiosk'}-{link.host}", content_type=_content_type(filename),
                                 tag=tag)
    except central.CentralRefused as e:
        if e.status == 409 and e.reason == "before-reset" and key:
            # 중앙이 초기화되기 전에 이미 받은 장 — 오류로 돌려주면 사이트가 다시 인쇄를 연다. '모름' 으로 운영자에게
            meta = _get_outbox().note(key, {"state": "unknown", "filename": filename or "card.png",
                                            "error": "중앙이 초기화되기 전에 받은 장입니다 — 나왔는지 직접 확인하세요"})
            return _held_answer(meta)
        raise HTTPException(status_code=e.status if e.status in (400, 409, 413) else 502,
                            detail=f"중앙이 거절했습니다: {e.detail}")
    except central.CentralUnavailable as e:
        if e.no_printer:
            if forward_only:
                logger.warning("인쇄를 넘기지 못했습니다 (중앙 인쇄 PC) — %s", e)
                raise HTTPException(status_code=503, detail=f"중앙이 이 인쇄를 받지 못했습니다 — {e}")
            logger.warning("[중앙제어] 중앙에 그 종류 프린터가 없어 이 PC 에서 인쇄합니다 — %s", e)
            return None
        if key and (forward_only or e.maybe_received):
            # 받았을 수도 있다(시간 초과 · 끊김 · 5xx) — 여기서 뽑으면 중앙도 뽑아 두 장이 될 수 있다. 같은 열쇠로 다시 보낸다.
            # 넘기기만 하는 PC 는 확실히 못 보냈어도 들고 있다 (뽑을 프린터가 없다)
            return _hold(tmp_path, filename, printer, kind, name, ref, tag, str(e), maybe=e.maybe_received)
        if forward_only:
            logger.warning("인쇄를 넘기지 못했습니다 (중앙 인쇄 PC) — %s", e)
            raise HTTPException(status_code=503, detail=f"중앙이 이 인쇄를 받지 못했습니다 — {e}")
        logger.warning("[중앙제어] 중앙에 넘기지 못해 이 PC 에서 인쇄합니다 — %s", e)
        return None
    print_no = int(job.get("print_no") or 0)
    if key:
        # 중앙이 받았다 — 디스크에 (D1-5). 예전엔 메모리(Once, 10분)에만 남아, 다시 켠 뒤 링크가 꺼진 채 같은 열쇠가 오면
        # 이 PC 에서 또 뽑았다 (중앙도 뽑았으면 두 장)
        try:
            _get_outbox().note(key, {"state": "sent", "print_no": print_no, "kind": job.get("kind") or kind or "",
                                     "site_kind": kind or "", "size_mm": entrusted.size_of(tag),
                                     "filename": filename or "card.png", "central_id": _central_id(link)})
            # 그림은 '나옴' 을 들을 때까지 디스크에 (맡긴 장 — 중앙 PC 가 죽으면 이 PC 에서 뽑을 수 있게, 개편 C-6). 답을 붙잡지 않게 따로
            entrusted.keep(_get_outbox(), key, data)
        except OSError as e:
            logger.warning("[중앙제어] 중앙에 보낸 기록을 남기지 못했습니다: %s", e)
    return {
        "status": "queued",
        "file": filename,
        "printer": "중앙",
        "job_id": f"central-{print_no}",
        "print_no": print_no,
        "kind": job.get("kind"),
        "central": True,
    }


def _content_type(filename):
    """중앙에 넘길 그림의 형식 — 이름의 확장자로. 중앙은 내용으로 열어 보므로 표시일 뿐이다 (양면 카드는 두 쪽짜리 TIFF)."""
    suffix = os.path.splitext(filename or "")[1].lower()
    if suffix in (".jpg", ".jpeg"):
        return "image/jpeg"
    if suffix in (".tif", ".tiff"):
        return "image/tiff"
    return "image/png"


@api.post("/print-image")
def print_image(
    file: UploadFile = File(...),
    printer: Optional[str] = Form(None),
    kind: Optional[str] = Form(None),
    name: Optional[str] = Form(None),
    ref: Optional[str] = Form(None),
    width_mm: Optional[str] = Form(None),
    height_mm: Optional[str] = Form(None),
    paper: Optional[str] = Form(None),
    job_key: Optional[str] = Form(None),
    code: Optional[str] = Form(None),
    kiosk: Optional[str] = Form(None),
    replaces: Optional[str] = Form(None),
    back: Optional[UploadFile] = File(None),
):
    """이미지를 지정된 프린터로 인쇄 (여백 없이).

    **양면 카드**: `back`(뒷면 그림)을 함께 보내면 앞·뒤를 한 작업 두 쪽으로 찍는다 (2026-11-09). 양면으로 나오는지는 그 프린터의 드라이버 설정대로다 — 바꾸지 않는다 (2.10.14).
    중앙제어를 쓰면 한 장짜리처럼 중앙으로 넘긴다 — 두 쪽짜리 TIFF 그대로 (2026-11-10, 현장: 넘기기만 하는 PC 에 온 양면
    카드가 그 PC 에 없는 카드 프린터를 찾다 못 나왔다). 중앙은 그림을 그대로 두었다 내려보내고, 받은 PC 가 한 작업 두 쪽으로 찍는다
    (그 프린터가 양면을 못 하면 찍지 않고 실패로 — `LocalPrinters.print_file`).
    이 PC 에서 찍을 때 그 프린터가 양면을 못 하면 400 + `X-Print-Reason: no-duplex` — 큐에 넣기 전이라 받지 않은 것이고,
    사이트는 뒷면 없이 다시 보내면 앞면만 찍힌다 (양면을 못 하는 프린터에 두 쪽을 보내면 뒷면이 다음 카드 한 장을 버린다).

    **PDF** (2026-11-10): `file` 에 PDF 를 보내도 된다 — 쪽마다 300dpi 그림으로 그려 찍는다. 두 쪽이면 1쪽 앞 · 2쪽 뒤의
    양면 카드로 (back 을 보낸 것과 같다). 세 쪽 이상이나 PDF 와 back 을 함께 보내면 400. 한 쪽 PDF 는 그림 한 장과 같다.

    프린터 고르기: 요청의 printer(줄 이름·프린터 이름) > 사이트가 보낸 **용지 크기**(width_mm·height_mm)와 같은 용지로
    정해 둔 줄 (겹치면 kind 이름으로) > GUI 첫 줄 > Windows 기본 — `_route_card`.
    `job_key` 가 같은 요청은 한 번만 받는다 (두 번째는 첫 요청의 답, `duplicate: true`).

    **중앙제어**가 켜져 연결돼 있으면 이 PC 에서 뽑지 않고 중앙 큐로 넘긴다 (응답에 `central: true`,
    `print_no`). 그때 kind·name·ref 와 사이트의 꼬리표(용지 크기·job_key·code·kiosk)가 중앙으로 함께 간다 — 중앙이 정한다.
    중앙에 닿지 않거나 중앙이 못 뽑는다고 하면(5xx — 그 종류 프린터 없음 등) 중앙을 끈 것처럼 이 PC 에서 뽑는다.
    """
    tag = {"width_mm": width_mm, "height_mm": height_mm, "paper": paper, "job_key": job_key, "code": code,
           "kiosk": kiosk, "replaces": replaces}
    tag = {k: v.strip() for k, v in tag.items() if isinstance(v, str) and v.strip()}
    if tag.get("job_key"):
        tag["job_key"] = _norm_key(tag["job_key"])   # 중앙이 받는 길이 — 넘기기에서만 자르면 빼기 · 상태 묻기의 열쇠와 어긋났다
    # 업로드된 파일일 때만 뒷면 — 함수로 바로 부르면(시험) 기본값 자리에 File(None) 의 설정 객체가 들어온다
    back = back if hasattr(back, "file") else None
    try:
        result, again = _once.run(tag.get("job_key", ""),
                                  lambda: _take_print(file, printer, kind, name, ref, tag, back))
    except StillWorking:
        raise HTTPException(status_code=409, detail="같은 인쇄(job_key)를 아직 처리하는 중입니다 — 다시 보내지 마세요",
                            headers={"X-Print-Reason": "still-working"})   # 사이트는 '받았을 수도' 로 열쇠 확인
    if again:
        logger.info("같은 인쇄를 다시 받음 (job_key %s) — 새로 뽑지 않고 처음 답(%s)을 돌려줍니다",
                    tag.get("job_key"), result.get("job_id"))
        return {**result, "duplicate": True}
    return result


# ---- 중앙으로 보낼 줄 ----------------------------------------------------------------
_outbox = None
_outbox_lock = __import__("threading").Lock()
#: 프린터가 이 PC 에 있는 PC — 받았을 수도 있어 줄에 넣은 장을, 중앙이 이만큼 안 되면 이 PC 에서 뽑는다 (그때는 '빼 달라' 도)
OUTBOX_LOCAL_AFTER = 30.0
#: 이만큼 지나도 못 보내면 버린다 (손님은 이미 떠났다) — 오류로 남는다
OUTBOX_MAX_AGE = 15 * 60.0
#: 이 프로그램이 켜진 때 — 지난 실행의 보낼 줄 장은 이번 실행이 중앙에 붙어 볼 틈을 준 뒤에 직접 뽑는다
_STARTED = time.monotonic()


def _get_outbox():
    """중앙제어 기록의 열쇠 쪽 (보낼 줄 · 보냄 · 직접 뽑음) — app/ledger.py 가 고른 폴더. exe 폴더에 쓸 수 없으면(권한 · OneDrive
    잠금) 다른 후보로 — 예전엔 여기서 OSError 가 나 열쇠가 있는 모든 /print-image 가 500 이었다."""
    global _outbox
    with _outbox_lock:
        if _outbox is None:
            key, legacy = ledger.paths_of(get_config())   # 설정과 같은 자리 (예전 exe 옆 보낼 줄은 옮겨 온다)
            _outbox = outbox.Outbox(ledger.folder_for(key, legacy), _send_held)
            central.outbox_stats = _outbox.stats   # 신호에 실어 중앙 대시보드가 '못 보낸 카드 N장' 을 알린다
            _outbox.start()
            try:
                giveback.resume(_outbox, central.get_link)   # 지난번 정리하고 끄다 멈춘 장 (개편 C-5)
            except Exception:
                logger.exception("[중앙제어] 지난번 돌려받던 장을 이어 보지 못했습니다")
            entrusted.start(_outbox, central.get_link)        # 중앙에 맡긴 장의 '나옴' 을 따라가기 (개편 C-6)
            emergency.start(central.get_link)                 # 비상용 줄 — 중앙이 죽고 같은 프린터가 꽂혔나 (16-12)
        return _outbox


def _hold(tmp_path, filename, printer, kind, name, ref, tag, why, maybe=False):
    with open(tmp_path, "rb") as f:
        data = f.read()
    link = central.get_link()
    try:
        # maybe: 중앙이 받았을 수도 있다 — 끝내 못 보내도 '실패' 가 아니라 '모름' (실패로 두면 다시 인쇄를 불러 두 장)
        meta = _get_outbox().put(tag["job_key"], data, {
            "filename": filename or "card.png", "printer": printer or "", "kind": kind or "", "name": name or "",
            "ref": ref or "", "tag": tag, "maybe": bool(maybe),
            "forward": bool(link and emergency.forward_only(link, kind, (tag or {}).get("width_mm"), (tag or {}).get("height_mm"))),
            "central_id": _central_id(link)})
    except OSError as e:
        raise HTTPException(status_code=503, detail=f"중앙에 닿지 않고 보낼 줄도 쓸 수 없습니다 — {e}")
    logger.warning("[중앙제어] 중앙에 넘기지 못해 보낼 줄에 넣었습니다 — 같은 열쇠로 다시 보냅니다 (%s)", why)
    return _held_answer(meta)


def _central_id(link):
    cid = getattr(link, "central_id", "") if link is not None else ""
    return cid if isinstance(cid, str) else ""


def _norm_key(key):
    """열쇠는 어디서나 같게 — 앞뒤 공백을 빼고 중앙이 받는 128자까지."""
    return (key or "").strip()[:128]


def _held_answer(meta):
    if meta.get("state") == "sent" and int(meta.get("print_no") or 0):
        # 중앙이 받은 장 — 처음 답과 같은 꼴 (사이트는 central-N 으로 상태를 묻는다)
        return {"status": "queued", "file": meta.get("filename"), "printer": "중앙",
                "job_id": f"central-{int(meta['print_no'])}", "print_no": int(meta["print_no"]), "kind": meta.get("kind"),
                "central": True}
    return {"status": "queued", "file": meta.get("filename"), "printer": "중앙(보낼 줄)",
            "job_id": f"pending-{meta['key']}", "central": True, "pending": meta.get("state") == "waiting"}


def _held_status(key):
    meta = _get_outbox().get(key)
    if meta is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    state = meta.get("state")
    base = {"id": f"pending-{key}", "file": meta.get("filename"), "printer": "중앙(보낼 줄)", "error": meta.get("error")}
    if state == "waiting":
        return {**base, "status": "queued", "detail": "중앙으로 보낼 줄에서 기다리는 중"}
    if state == "failed":
        return {**base, "status": "error"}
    if state == "unknown":
        return {**base, "status": "unknown"}
    if state == "sent":
        if not meta.get("print_no"):
            return {**base, "status": "unknown",
                    "error": "중앙이 초기화되기 전에 받은 장입니다 — 나왔는지 직접 확인하세요"}
        link = central.get_link()
        job = link.job_status(int(meta.get("print_no") or 0), key=key) if link else None
        return job if job is not None else {**base, "status": "queued", "print_no": meta.get("print_no")}
    if state in ("back", "taking", "taken"):
        return {**base, "status": "queued", "printer": "이 PC (중앙에서 돌려받음)", "print_no": meta.get("print_no"),
                "detail": "정리하고 끄며 중앙에서 돌려받아 이 PC 에서 뽑을 차례"}
    if state == "local":
        job = jobs.get_job(meta.get("local_job") or "")
        # 이 PC 의 큐는 다시 켜지면 잊는다 — 나왔는지 모른다 (예전엔 '완료' 로 답했다)
        return job if job is not None else {**base, "status": "unknown",
                                            "error": "이 PC 에서 뽑았는데 프로그램이 다시 켜져 끝을 확인하지 못했습니다"}
    return {**base, "status": "queued"}


#: 넘기기 PC 가 '중앙에 그 종류 프린터 없음' 으로 들고 있는 장을 다시 보내는 간격(초) — 예전엔 2초마다 그림 전체를 다시 올려
#: 행사장 와이파이를 채웠다 (다시 점검의 리뷰)
NO_PRINTER_RETRY = 20.0


def _send_held(meta, image_path):
    """보낼 줄의 한 장 — 중앙에 다시 보내 보고, 프린터가 이 PC 에 있으면 오래 안 될 때 이 PC 에서 뽑는다."""
    link = central.get_link()
    age = _get_outbox().age(meta)
    held_tag = meta.get("tag") or {}
    forward_only = (emergency.forward_only(link, meta.get("kind") or None, held_tag.get("width_mm"), held_tag.get("height_mm"))
                    if link else bool(meta.get("forward")))
    retry_later = None
    held_for = meta.get("central_id") or ""
    now_id = _central_id(link)
    if held_for and now_id and held_for != now_id:
        # 다른 중앙으로 바뀌었다 — 앞 중앙이 받았을 수 있는 장을 새 중앙에 보내면 두 장. 끝을 모르는 장으로
        return {"state": "unknown", "error": f"중앙이 바뀌어({held_for} → {now_id}) 보내지 않았습니다 — 앞 중앙에서 나왔는지 확인하세요"}
    if link is not None and link.enabled and link.connected:
        with open(image_path, "rb") as f:
            data = f.read()
        try:
            job = link.forward_print(data, meta.get("filename") or "card.png", kind=meta.get("kind") or "",
                                     name=meta.get("name") or "", ref=meta.get("ref") or "",
                                     source=f"{meta.get('printer') or 'kiosk'}-{link.host}",
                                     content_type=_content_type(meta.get("filename")), tag=meta.get("tag") or {})
            logger.warning("[중앙제어] 보낼 줄의 카드를 중앙으로 보냈습니다 — #%04d", int(job.get("print_no") or 0))
            # 사이트의 종류 이름 · 용지 크기는 남긴다 — 중앙이 죽어 이 PC 에서 되찾을 때 줄을 고를 근거 (C-6)
            return {"state": "sent", "print_no": int(job.get("print_no") or 0), "kind": job.get("kind"),
                    "site_kind": meta.get("site_kind") or meta.get("kind") or "",
                    "size_mm": entrusted.size_of(meta.get("tag") or {}), "central_id": now_id or held_for}
        except central.CentralRefused as e:
            if e.status == 409 and e.reason == "before-reset":
                # 중앙이 초기화되기 전에 이미 받은 장 — 다시 받지 않는다 (번호는 다시 쓰였다)
                logger.warning("[중앙제어] 보낼 줄의 카드는 중앙이 초기화 전에 이미 받은 장입니다 — %s", meta.get("key"))
                return {"state": "sent", "print_no": 0, "before_reset": True}
            logger.error("[중앙제어] 보낼 줄의 카드를 중앙이 거절했습니다 — %s", e)
            return {"state": "failed", "error": f"중앙이 거절: {e.detail}"}
        except central.CentralUnavailable as e:
            if e.no_printer and not forward_only:
                return _print_held_here(meta, image_path, link)
            if e.no_printer:
                # 넘기기만 하는 PC — 중앙에 그 종류 프린터가 (지금) 없다. 이 PC 에선 뽑을 수 없으니 들고 있다가 다시 보낸다.
                # 예전엔 '실패' 로 접었다 — 사이트는 이미 받았다는 답을 받았으므로 조용히 사라졌다 (무선 시험 구성 ④: 운영자가 하나뿐인
                # 프린터를 잠깐 '사용 안 함' 으로 둔 사이 31장). 그동안 중앙 대시보드엔 '보낼 줄 N장' 으로 보인다.
                # NO_PRINTER_RETRY 마다만 다시 보낸다 (그림 전체를 2초마다 올리지 않게), 알림은 그 장마다 한 번
                if not meta.get("no_printer"):
                    logger.warning("[중앙제어] 중앙에 그 종류 프린터가 없어 보낼 줄에서 기다립니다 — 중앙 대시보드에서 프린터를 "
                                   "지정하면 보냅니다 (%s)", e)
                retry_later = {"no_printer": True, "next_try": _get_outbox().clock() + NO_PRINTER_RETRY}
                maybe_now = None
            elif e.maybe_received and not meta.get("maybe"):
                meta = {**meta, "maybe": True}
                maybe_now = {"maybe": True}
            else:
                maybe_now = None
        else:
            maybe_now = None
    else:
        maybe_now = None
    if age >= OUTBOX_MAX_AGE:
        # 최대 나이를 먼저 본다 — 하루 지난 장을 다시 켜자마자 이 PC 에서 뽑던 것
        logger.error("[중앙제어] 보낼 줄의 카드를 %d분 동안 보내지 못해 그만 보냅니다 — %s", int(OUTBOX_MAX_AGE // 60), meta.get("key"))
        if meta.get("maybe"):
            # 중앙이 받았을 수도 있다 — '실패' 로 두면 사이트에서 다시 인쇄해 중앙이 받아 둔 장과 두 장이 된다
            return {"state": "unknown", "error": f"중앙에 {int(OUTBOX_MAX_AGE // 60)}분 넘게 닿지 않았습니다. 중앙이 이 장을 "
                                                 "받았을 수 있습니다 — 중앙 대시보드에서 확인하고, 없을 때만 다시 인쇄하세요"}
        if retry_later or meta.get("no_printer"):
            return {"state": "failed", "error": f"중앙에 이 종류의 프린터가 {int(OUTBOX_MAX_AGE // 60)}분 넘게 지정되지 않아 보내지 "
                                                "못했습니다 — 중앙 대시보드에서 프린터를 지정한 뒤 다시 인쇄하세요"}
        return {"state": "failed", "error": f"중앙에 {int(OUTBOX_MAX_AGE // 60)}분 넘게 닿지 않아 보내지 못했습니다"}
    # 지난 실행에서 남은 장은 이번 실행에서 중앙에 붙어 볼 틈(OUTBOX_LOCAL_AFTER)을 준 뒤에 — 다시 켜자마자 링크가 붙기 전에
    # 묻지도 않고 뽑으면 중앙이 이미 받아 넘긴 장과 두 장이 됐다
    settled = _get_outbox().from_this_run(meta.get("key")) or time.monotonic() - _STARTED >= OUTBOX_LOCAL_AFTER
    no_local = None
    if not forward_only and settled and age >= OUTBOX_LOCAL_AFTER and not meta.get("no_local"):
        if maybe_now:
            return maybe_now   # 방금 보낸 것이 닿았을 수도 있다 — 이번 차례엔 직접 뽑지 않는다 (중앙이 받는 중일 수 있다)
        if link is not None and link.enabled and link.connected:
            # 직접 뽑기 전에 중앙에 묻는다 — 받아 두었으면 직접 뽑지 않는다 (예전엔 묻지 않고 뽑아 'late' 두 장)
            state, job = central.lookup_by_key(link, meta.get("key") or "")
            if state == "found":
                return {"state": "sent", "print_no": int(job.get("print_no") or 0), "kind": job.get("kind")}
            if state == "before-reset":
                return {"state": "sent", "print_no": 0, "before_reset": True}
            if state != "unknown":
                return None   # 받는 중이거나 묻지 못했다 — 다음 차례에
        done = _print_held_here(meta, image_path, link)
        if done:
            return done
        no_local = {"no_local": True}   # 이 PC 엔 그 용지 프린터가 없다 — 다시 시도하지 않고 중앙이 돌아오길 기다린다
    if maybe_now and no_local:
        return {**maybe_now, **no_local}
    if retry_later:
        return {**(no_local or maybe_now or {}), **retry_later}
    return no_local or maybe_now


def _print_held_here(meta, image_path, link):
    """이 PC 에서 뽑는다 — 중앙이 사실 받아 두었을 수 있으니 뽑은 **뒤에** '빼 달라' 를 남긴다."""
    tag = meta.get("tag") or {}
    try:
        with Image.open(image_path) as img:
            size = img.size
        target, devmode_blob, _how = _route_card(meta.get("printer") or None, meta.get("kind") or None,
                                                 tag.get("width_mm"), tag.get("height_mm"), size)
        current = _get_outbox().get(meta.get("key") or "") if meta.get("key") else None
        if current is not None and current.get("state") != "waiting":
            return None   # 그 사이 정리하고 끄기가 이 장을 중앙에서 돌려받았다 — 그쪽이 뽑는다 (C 끝 검토)
        fd, copy = tempfile.mkstemp(suffix=os.path.splitext(meta.get("filename") or "")[1] or ".png")
        with os.fdopen(fd, "wb") as f, open(image_path, "rb") as src:
            f.write(src.read())
        job_id = jobs.submit(copy, target, filename=meta.get("filename") or "", devmode_blob=devmode_blob,
                             offset=emergency.offset_for(target))
    except HTTPException as e:
        logger.warning("[중앙제어] 보낼 줄의 카드를 이 PC 에서도 뽑을 수 없습니다 — %s (계속 중앙에 보내 봅니다)", e.detail)
        return None
    except QueueFull:
        return None
    if link is not None and meta.get("key"):
        link.note_direct_print(meta["key"])
    logger.warning("[중앙제어] 중앙에 닿지 않아 보낼 줄의 카드를 이 PC 에서 뽑았습니다 — %s", target)
    return {"state": "local", "local_job": job_id}


@api.on_event("startup")
def _resume_outbox():
    # 다시 켜졌을 때 보낼 줄에 남은 장을 이어서 보낸다
    try:
        _get_outbox()
    except OSError as e:
        logger.warning("보낼 줄을 열지 못했습니다: %s", e)


def _take_print(file, printer, kind, name, ref, tag, back=None):
    key = (tag or {}).get("job_key", "")
    done = _get_outbox().get(key) if key else None
    if done is not None:
        # 이 열쇠의 장은 이미 받았다(보낼 줄 · 직접 뽑은 기록) — 중앙제어가 꺼져 있어도, Once 가 잊은 뒤에도 다시 뽑지 않는다
        return _held_answer(done)
    suffix = os.path.splitext(file.filename or "")[1].lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".pdf"):
        suffix = ".png"   # 사용자 파일 이름의 확장자를 그대로 쓰면 ?*<>: 로 임시 파일을 못 만들거나 NTFS 대체 스트림이 생긴다
    # 큐 · 중앙 · 보낼 줄에 남길 이름. PDF 는 그림으로 바꿔 찍으므로 바뀐 그림의 확장자로 (중앙이 이름으로 형식을 짐작한다)
    filename = file.filename or ""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            _copy_upload_limited(file.file, tmp)

        if pdfpages.is_pdf(tmp_path):
            if back is not None:
                raise HTTPException(status_code=400,
                                    detail="PDF 는 back 없이 보내세요 — 양면이면 1쪽 앞면 · 2쪽 뒷면의 PDF 한 파일로")
            tmp_path, pages, image_size = _from_pdf(tmp_path)
            filename = os.path.splitext(filename or "card")[0] + os.path.splitext(tmp_path)[1]
            two_sided = pages > 1
        else:
            try:
                with Image.open(tmp_path) as img:
                    image_size = img.size
                    img.verify()
            except Exception:
                raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.")

            two_sided = back is not None
            if two_sided:
                # 앞·뒤를 두 쪽짜리 한 파일로 — 이 뒤로는 지금처럼 그림 파일 하나 (app/duplex.py)
                tmp_path = _join_back(tmp_path, back)
                filename = os.path.splitext(filename or "card")[0] + duplex.SUFFIX

        forwarded = _forward_to_central(tmp_path, filename, printer, kind, name, ref, tag)
        if forwarded is not None:
            os.remove(tmp_path)
            return forwarded
        try:
            target_printer, devmode_blob, how = _route_card(printer, kind, tag.get("width_mm"), tag.get("height_mm"),
                                                            image_size)
        except HTTPException as e:
            link = central.get_link()
            if (e.status_code == 400 and tag.get("job_key") and link is not None and link.enabled
                    and getattr(link, "central_id", "")):
                # 중앙에 닿지 않아 이 PC 에서 뽑으려 했는데 이 PC 엔 그 용지 프린터가 없다(예: A4 프린터는 다른 PC 에) —
                # 오류로 돌려주면 다시 누르지 않는 한 빠진다. 들고 있다가 중앙이 돌아오면 보낸다
                answer = _hold(tmp_path, filename, printer, kind, name, ref, tag,
                               f"이 PC 에서 뽑을 수 없음 ({e.detail})")
                os.remove(tmp_path)
                return answer
            raise
        if two_sided and not printing.supports_duplex(target_printer, devmode_blob):
            raise HTTPException(status_code=400,
                                detail=f"이 프린터는 양면 인쇄를 할 수 없습니다 ({target_printer}) — 뒷면 없이 보내면 앞면만 찍습니다",
                                headers={"X-Print-Reason": "no-duplex"})
        job_id = jobs.submit(tmp_path, target_printer, filename=filename, devmode_blob=devmode_blob,
                             offset=emergency.offset_for(target_printer))   # 비상용 줄이면 중앙 PC 에서 쓰던 위치 보정
        if tag.get("job_key"):
            # 이 PC 에서 뽑았다 — 다시 켜져 Once(메모리, 10분)를 잊어도 열쇠로 찾게 (사이트는 60분까지 따라간다).
            # 중앙제어가 꺼져 있을 때도 — 예전엔 켜져 있을 때만 남겨, 꺼진 채 뽑은 장을 사이트가 '못 보냄' 으로 닫았다
            try:
                _get_outbox().note(tag["job_key"], {"state": "local", "local_job": job_id,
                                                     "filename": filename or "card.png"})
            except OSError:
                pass
    except QueueFull as e:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise HTTPException(status_code=503, detail=str(e))
    except Exception:
        # submit 성공 전에 실패하면 임시 파일은 우리 소유 — 정리 후 재전파
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError as e:
                logger.warning("임시 파일 삭제 실패: %s", e)
        raise

    answer = {
        "status": "queued",
        "file": file.filename,
        "printer": target_printer,
        "job_id": job_id,
        "chosen_by": how,
    }
    if two_sided:
        answer["duplex"] = True
    return answer


def _from_pdf(pdf_path):
    """받은 PDF 를 그림 파일로 바꾼다 (app/pdfpages.py). 돌려주는 값: (그림 파일, 쪽 수, 첫 쪽 크기). PDF 임시 파일은 지운다.
    열 수 없거나 쪽 수가 맞지 않으면 400 — 아무것도 찍지 않는다."""
    try:
        out, pages, size = pdfpages.to_image(pdf_path, os.path.splitext(pdf_path)[0] + "-pages")
    except pdfpages.NotPrintable as e:
        raise HTTPException(status_code=400, detail=str(e))
    os.remove(pdf_path)
    return out, pages, size


def _join_back(front_path, back):
    """받은 뒷면을 앞면과 두 쪽짜리 한 파일로 묶는다. 돌려주는 값: 묶은 파일 (앞면 임시 파일은 지운다).
    뒷면이 그림이 아니면 400 — 앞면만 찍지 않는다 (사이트가 양면을 바랐다)."""
    back_path = joined = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
            back_path = tmp.name
            _copy_upload_limited(back.file, tmp)
        try:
            with Image.open(back_path) as img:
                img.verify()
        except Exception:
            raise HTTPException(status_code=400, detail="뒷면이 유효한 이미지 파일이 아닙니다.")
        with tempfile.NamedTemporaryFile(delete=False, suffix=duplex.SUFFIX) as tmp:
            joined = tmp.name
        duplex.two_sided(front_path, back_path, joined)
    except Exception:
        if joined:
            try:
                os.remove(joined)
            except OSError:
                pass
        raise
    finally:
        if back_path:
            try:
                os.remove(back_path)
            except OSError:
                pass
    os.remove(front_path)
    return joined


@api.get("/print-jobs/by-key/{job_key:path}")
def get_print_job_by_key(job_key: str):
    """사이트의 열쇠(job_key)로 — 보내는 중에 화면이 닫혀 작업 번호를 못 받은 장을 사이트가 찾는다. 모르면 404."""
    job_key = _norm_key(job_key)
    found = _once.lookup(job_key)
    if found:
        return {"job_id": found.get("job_id"), "status": found.get("status")}
    if _once.state(job_key) == "processing":
        # 첫 요청이 아직 처리 중 (중앙이 느림) — 404 로 답하면 사이트가 '안 닿음' 으로 닫고 다시 인쇄를 연다
        return JSONResponse(status_code=202, content={"job_id": None, "status": "processing"})
    held = _get_outbox().get(job_key)
    if held is not None:
        answer = _held_answer(held)   # 다시 켜져 Once 가 잊어도 — 중앙에 보낸 장은 central-N, 들고 있는 장은 pending-열쇠
        return {"job_id": answer["job_id"], "status": "queued"}
    # 이 프로그램이 다시 켜져 잊었을 수 있다 — 중앙이 받았는지 묻는다
    state, job = central.lookup_by_key(central.get_link(), job_key)
    if state == "found":
        return {"job_id": f"central-{int(job['print_no'])}", "status": central.central_job_status(job.get("status"))}
    if state == "processing":
        return JSONResponse(status_code=202, content={"job_id": None, "status": "processing"})
    if state == "before-reset":
        return {"job_id": None, "status": "unknown"}
    link = central.get_link()
    if state is None and link is not None and link.enabled:
        # 중앙에 아직 못 붙었거나 못 물었다 — '받은 적 없음' 이 아니다 (404 면 사이트가 다시 인쇄를 연다). 다시 물으라고
        raise HTTPException(status_code=503, detail="중앙에 물어보지 못했습니다 — 잠시 뒤 다시 물어 주세요")
    raise HTTPException(status_code=404, detail="그 열쇠의 인쇄를 받은 적이 없습니다.")


@api.get("/print-jobs/{job_id}")
def get_print_job(job_id: str, key: Optional[str] = None):
    """인쇄 작업 상태 조회 (queued/printing/done/error). `central-<번호>` 는 중앙 큐의 작업."""
    if job_id.startswith("pending-"):
        return _held_status(_norm_key(job_id[len("pending-"):]))
    if job_id.startswith("central-"):
        link = central.get_link()
        number = job_id[len("central-"):]
        if link is None or not (number.isascii() and number.isdigit()):
            raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
        if _outbox is not None:
            # 정리하고 끄며 돌려받은 장 — 이제 이 PC 의 것이다 (중앙은 '완료 — 돌려받아 직접 인쇄') (개편 C-5)
            mine = _outbox.by_print_no(int(number), _central_id(link))
            if mine is not None and (mine.get("returned") or mine.get("direct")) and mine.get("state") != "sent":
                return {**_held_status(mine["key"]), "id": job_id}
        job = link.job_status(int(number), key=_norm_key(key or ""))
        if job is None:
            raise HTTPException(status_code=502, detail="중앙에 닿지 않아 작업 상태를 알 수 없습니다.")
        return job
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return job


@api.get("/health")
async def health_check():
    """서버 상태 확인 — app 식별자·버전 포함 (중복 실행 감지, 키오스크 앱의 버전 확인용)"""
    link = central.get_link()
    waiting = len(_get_outbox().waiting()) if _outbox is not None else 0
    return {"status": "ok", "app": "coredot-printer", "version": VERSION, "outbox": waiting,
            # 사이트가 '지금 누가 정하나' 를 알게 — 중앙이 켜져 연결돼 있으면 중앙, 아니면 이 프로그램
            "central": {"enabled": bool(link and link.enabled), "connected": bool(link and link.connected),
                        "role": link.role if link else ""}}


_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def is_loopback_request(request):
    """요청이 같은 PC(루프백)에서 왔는지. client 정보가 없으면 False."""
    client = request.client
    return bool(client and client.host in _LOOPBACK_HOSTS)


def _require_remote_control(request):
    """파괴적 엔드포인트 보호 — allow_remote_control이 꺼져 있으면 같은 PC 요청만 허용.

    기본 바인드가 0.0.0.0 + CORS *라서, 이 검사가 없으면 같은 네트워크의 아무 기기나
    브라우저가 방문한 아무 페이지가 PC를 끌 수 있다. (토큰 인증은 스코프 제외 — 설정 토글로 대신)
    """
    if get_config().get("allow_remote_control", False):
        return
    if not is_loopback_request(request):
        raise HTTPException(
            status_code=403,
            detail="원격 제어가 허용되지 않았습니다 (같은 PC에서만 가능). "
                   "GUI의 '원격 제어 허용'을 켜면 같은 네트워크에서도 사용할 수 있습니다.")


@api.post("/close-kiosk")
def close_kiosk(request: Request):
    """키오스크 Chrome 프로세스 종료 (allow_remote_control 꺼짐 시 같은 PC 요청만)"""
    _require_remote_control(request)
    status, message = kiosk.close_kiosk()
    result = {"status": status}
    if message:
        result["message"] = message
    return result


@api.post("/shutdown")
def shutdown_windows(request: Request):
    """Windows 시스템 종료 (allow_remote_control 꺼짐 시 같은 PC 요청만)"""
    _require_remote_control(request)
    try:
        subprocess.Popen(["shutdown", "/s", "/t", "5"], creationflags=subprocess.CREATE_NO_WINDOW)
        return {"status": "ok", "message": "5초 후 시스템이 종료됩니다."}
    except Exception as e:
        logger.warning("시스템 종료 명령 실패: %s", e)
        return {"status": "error", "message": str(e)}


# ============================================================
# 템플릿 조판 인쇄 (v2.5.0)
# ============================================================

PREVIEW_DPI = 150
PREVIEW_DPI_MAX = 300   # A4 300dpi ≈ 26MB 캔버스. 600은 요청당 100MB라 GET 미리보기로는 과함


def _render_to_png_file(template, params):
    """조판 후 PNG 임시 파일 경로 반환 (스레드풀에서 실행)."""
    image = compose.render(template, params)
    fd, tmp_path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        image.save(tmp_path, "PNG", dpi=(template["dpi"], template["dpi"]))
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    return tmp_path


@api.get("/templates")
def list_templates():
    """사용 가능한 조판 템플릿 목록 + 파라미터 스키마"""
    templates = tpl.list_templates()
    return {
        "templates": [
            # id = 파일명 스템 — /print-template·/preview-template의 template 값으로 쓴다.
            # name은 표시용이며 파일명과 다를 수 있다.
            {"id": t["id"], "name": t["name"], "size": t["size"], "dpi": t["dpi"],
             "orientation": t["orientation"], "params": tpl.param_schema(t)}
            for t in templates
        ],
        "count": len(templates),
    }


def _load_template_or_http_error(name):
    try:
        return tpl.load_template(name)
    except tpl.TemplateNotFound as e:
        raise HTTPException(status_code=404, detail=str(e))
    except tpl.TemplateError as e:
        raise HTTPException(status_code=400, detail=f"템플릿 정의 오류: {e}")


@api.post("/print-template")
async def print_template(request: Request):
    """템플릿 조판 인쇄. multipart/form-data:
    template(필수)·printer(선택, 프린터 이름 또는 용도별 별칭)·요소 파라미터(텍스트/QR=문자열, 이미지=파일 또는 URL/base64)"""
    form = await request.form()

    template_name = form.get("template")
    if not isinstance(template_name, str) or not template_name.strip():
        raise HTTPException(status_code=400, detail="template 필드가 필요합니다.")
    template = _load_template_or_http_error(template_name.strip())

    target_printer, devmode_blob, printer_error = await run_in_threadpool(
        _resolve_target_printer, form.get("printer"))
    if printer_error:
        raise HTTPException(status_code=400, detail=printer_error)

    element_types = {el["param"]: el["type"] for el in template["elements"]}
    params = {}
    for key, value in form.multi_items():
        if key in ("template", "printer"):
            continue
        if isinstance(value, str):
            params[key] = value
            continue
        data = await _read_upload_limited(value)
        if element_types.get(key) in ("text", "qr"):
            try:
                data = data.decode("utf-8")
            except UnicodeDecodeError:
                raise HTTPException(status_code=400,
                                    detail=f"텍스트 파라미터를 UTF-8로 해석할 수 없습니다: {key}")
        params[key] = data

    try:
        tmp_path = await run_in_threadpool(_render_to_png_file, template, params)
    except tpl.TemplateParamError as e:
        raise HTTPException(status_code=400, detail=str(e))

    job_id = _submit_or_503(tmp_path, target_printer, f"{template['name']}.png", devmode_blob)
    return {
        "status": "queued",
        "template": template["id"],
        "printer": target_printer,
        "job_id": job_id,
    }


@api.get("/preview-template")
async def preview_template(request: Request):
    """조판 미리보기 PNG. 쿼리: template(필수), dpi(선택, 기본 150),
    텍스트/QR 파라미터는 문자열, 이미지 파라미터는 URL 또는 data URI"""
    query = dict(request.query_params)

    template_name = (query.pop("template", "") or "").strip()
    if not template_name:
        raise HTTPException(status_code=400, detail="template 파라미터가 필요합니다.")
    template = _load_template_or_http_error(template_name)

    dpi_raw = query.pop("dpi", None)
    dpi = PREVIEW_DPI
    if dpi_raw is not None:
        try:
            dpi = max(72, min(PREVIEW_DPI_MAX, int(dpi_raw)))
        except ValueError:
            raise HTTPException(status_code=400, detail="dpi는 정수여야 합니다.")
    template = {**template, "dpi": dpi}

    def _render_bytes():
        image = compose.render(template, query)
        buf = io.BytesIO()
        image.save(buf, "PNG")
        return buf.getvalue()

    try:
        png = await run_in_threadpool(_render_bytes)
    except tpl.TemplateParamError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return Response(content=png, media_type="image/png")
