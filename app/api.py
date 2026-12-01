# -*- coding: utf-8 -*-
"""FastAPI 앱 및 엔드포인트."""
import io
import logging
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from PIL import Image

# 압축 폭탄 — 경고(8950만 화소)만 하고 통과하면 인쇄 때 메모리가 모자라 그 장이 실패한다. A4 300dpi 가 870만 화소
Image.MAX_IMAGE_PIXELS = 60_000_000
__import__("warnings").simplefilter("error", Image.DecompressionBombWarning)
from starlette.concurrency import run_in_threadpool

from . import APP_ID, VERSION, aliases, compose, devmode, duplex, events, kiosk, livequeue, network, pdfpages, place, printcount, printed, printwatch
from . import safefile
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


def _taken(rows, own):
    """다른 줄이 쓰는 대기열 — 줄의 USB 프린터가 뽑혀 같은 기종을 찾을 때 남의 프린터를 가로채지 않게 (1.0.3)."""
    return {r["printer"] for r in rows if r.get("printer") and r["printer"] != own}


def _live(printer, rows):
    """줄에 적힌 대기열 → 지금 쓸 대기열 (app/livequeue.py). 꽂혀 있거나 USB 가 아니면 그대로."""
    return livequeue.live_queue(printer, _taken(rows, printer)) if printer else printer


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
    live = _live(target, rows)   # 줄의 USB 프린터가 뽑혀 있으면 같은 기종으로 꽂힌 대기열 (1.0.3) — 줄의 속성은 그대로
    if not printing.printer_exists(live):
        if alias:
            return None, None, f"프린터를 찾을 수 없습니다: {target} (별칭 '{alias}')"
        return None, None, f"프린터를 찾을 수 없습니다: {target}"
    return live, devmode.decode(row["devmode"]) if row else None, None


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
    rows = aliases.load_rows(get_config().get)
    requested = (printer or "").strip()
    requested_error = None
    if requested:
        target, row, alias = aliases.resolve(requested, rows)
        group = aliases.find_rows(requested, rows)
        if len(group) > 1:
            # 같은 별칭의 줄이 여럿 (프린터만 다름 — 'photo' 두 대) — 이 PC 에 있는 것끼리 번갈아
            here = [r for r in group if printing.printer_exists(_live(r["printer"], rows))]
            if here:
                row = _turns.pick(here)
                target = row["printer"]
        live = _live(target, rows)   # 줄의 USB 프린터가 뽑혀 있으면 같은 기종으로 꽂힌 대기열 (1.0.3)
        if live and printing.printer_exists(live):
            row = row or aliases.first_row_for(target, rows)
            if row and routing.row_paper(row) and routing._pair(width_mm, height_mm) \
                    and not routing._fits(row, width_mm, height_mm):
                logger.warning("사이트가 고른 줄 '%s' 의 용지와 보낸 용지 %s×%smm 가 다릅니다 — 고른 줄대로 보냅니다",
                               aliases.row_name(row), width_mm, height_mm)
            return live, devmode.decode(row["devmode"]) if row else None, "printer"
        requested_error = (f"프린터를 찾을 수 없습니다: {target} (별칭 '{alias}')" if alias
                           else f"프린터를 찾을 수 없습니다: {requested}")
    choice = routing.choose_rows(rows, kind, width_mm, height_mm, image_size)
    if choice.rows and choice.how != "default":
        row = _turns.pick(choice.rows)
        if choice.warning:
            logger.warning(choice.warning)
        live = _live(row["printer"], rows)
        if not printing.printer_exists(live):
            raise HTTPException(status_code=400,
                                detail=f"프린터를 찾을 수 없습니다: {row['printer']} (줄 '{aliases.row_name(row)}')")
        return live, devmode.decode(row["devmode"]) if row["devmode"] else None, choice.how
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

api = FastAPI(title="코끼리공장 프린터 API")


class CatchErrors:
    """처리 중 예외를 CORS 안쪽에서 500 JSON 으로 바꾼다 (1.0.2).

    Starlette 는 처리하지 못한 예외를 가장 바깥(ServerErrorMiddleware)에서 500 으로 바꾸는데, 그 답은 CORS 를 거치지 않아
    Access-Control-Allow-Origin 이 없다 — 다른 출처인 키오스크 사이트에는 '연결 못 함'(TypeError: Failed to fetch)으로만 보였다.
    이 미들웨어는 CORS 안쪽에 두어(먼저 add_middleware) 500 에도 CORS 헤더가 붙는다. 답을 보내기 시작한 뒤의 예외는 그대로 올린다."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def watch_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, watch_send)
        except Exception as e:
            if started:
                raise
            logger.exception("요청 처리 중 오류 — %s %s", scope.get("method"), scope.get("path"))
            response = JSONResponse(status_code=500,
                                    content={"detail": f"프린터 앱 안에서 오류가 났습니다 ({type(e).__name__}: {e})"})
            await response(scope, receive, send)


#: 같은 PC 의 웹 페이지가 부르면 안 되는 주소 — PC 끄기 · 키오스크 닫기 (원격 제어가 꺼져 있을 때)
GUARDED_PATHS = ("/shutdown", "/close-kiosk")
#: 원격 제어가 꺼져 있을 때 Origin 이 있는 요청은 이 헤더가 있어야 받는다. 이 두 주소의 CORS 사전 요청은 거절하므로(GuardPreflight)
#: 브라우저 페이지는 이 헤더를 붙여 보낼 수 없다 — curl · 스크립트 같은 프로그램만
CONTROL_HEADER = "X-Kogongjang"


class GuardPreflight:
    """원격 제어가 꺼져 있으면 /shutdown · /close-kiosk 의 CORS 사전 요청(OPTIONS)을 403 으로 — CORS(allow_headers *)보다 바깥.
    그래서 브라우저 페이지는 사용자 정의 헤더(X-Kogongjang)를 붙인 요청을 보낼 수 없다 (1.0.2)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] == "http" and scope.get("method") == "OPTIONS" and scope.get("path") in GUARDED_PATHS
                and not get_config().get("allow_remote_control", False)):
            response = JSONResponse(status_code=403, content={"detail": "브라우저 페이지에서는 부를 수 없습니다"})
            return await response(scope, receive, send)
        return await self.app(scope, receive, send)


# 미들웨어는 나중에 넣은 것이 바깥 — GuardPreflight → CORS → CatchErrors → 라우터 (가장 바깥은 Starlette 의 ServerErrorMiddleware)
api.add_middleware(CatchErrors)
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
api.add_middleware(GuardPreflight)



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

    {name, alias, connected, custom_settings, paper, using} — 프린터가 한 대뿐인 키오스크도 이것만 보면
    인쇄 전에 연결 여부를 확인하고 용지 비율에 맞춰 이미지를 만들 수 있다.
    paper·custom_settings의 뜻은 aliases 항목과 같다. using 은 실제로 보낼 대기열 (1.0.3 — 줄의 USB 프린터가 뽑혀
    같은 기종으로 꽂힌 다른 대기열로 보낼 때 name 과 다르다). connected 도 using 으로 판단한다.
    """
    name = get_selected_printer() or printing.get_default_printer()
    if not name:
        return None
    rows = aliases.load_rows(get_config().get)
    row = aliases.first_row_for(name, rows)   # _resolve_target_printer와 같은 기준
    live = _live(name, rows)
    custom = bool(row and row["devmode"])
    return {
        "name": name,
        "alias": aliases.primary_alias(row) if row else "",
        "connected": printing.is_printer_connected(live),
        "custom_settings": custom,
        "paper": (row["paper"] if custom else None) or devmode.paper_info(live),
        "using": live,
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
    이 PC 에서 찍을 때 그 프린터가 양면을 못 하면 400 + `X-Print-Reason: no-duplex` — 큐에 넣기 전이라 받지 않은 것이고,
    사이트는 뒷면 없이 다시 보내면 앞면만 찍힌다 (양면을 못 하는 프린터에 두 쪽을 보내면 뒷면이 다음 카드 한 장을 버린다).

    **PDF** (2026-11-10): `file` 에 PDF 를 보내도 된다 — 쪽마다 300dpi 그림으로 그려 찍는다. 두 쪽이면 1쪽 앞 · 2쪽 뒤의
    양면 카드로 (back 을 보낸 것과 같다). 세 쪽 이상이나 PDF 와 back 을 함께 보내면 400. 한 쪽 PDF 는 그림 한 장과 같다.

    프린터 고르기: 요청의 printer(줄 이름·프린터 이름) > 사이트가 보낸 **용지 크기**(width_mm·height_mm)와 같은 용지로
    정해 둔 줄 (겹치면 kind 이름으로) > GUI 첫 줄 > Windows 기본 — `_route_card`.
    `job_key` 가 같은 요청은 한 번만 받는다 (두 번째는 첫 요청의 답, `duplicate: true`) — 프로그램을 다시 켜도 하루 동안.
    """
    tag = {"width_mm": width_mm, "height_mm": height_mm, "paper": paper, "job_key": job_key, "code": code,
           "kiosk": kiosk, "replaces": replaces}
    tag = {k: v.strip() for k, v in tag.items() if isinstance(v, str) and v.strip()}
    if tag.get("job_key"):
        tag["job_key"] = _norm_key(tag["job_key"])   # 상태 묻기(by-key)의 열쇠와 같은 꼴로
    # 업로드된 파일일 때만 뒷면 — 함수로 바로 부르면(시험) 기본값 자리에 File(None) 의 설정 객체가 들어온다
    back = back if hasattr(back, "file") else None
    try:
        result, again = _once.run(tag.get("job_key", ""),
                                  lambda: _take_print(file, printer, kind, name, ref, tag, back))
    except StillWorking:
        raise HTTPException(status_code=409, detail="같은 인쇄(job_key)를 아직 처리하는 중입니다 — 다시 보내지 마세요",
                            headers={"X-Print-Reason": "still-working"})   # 사이트는 '받았을 수도' 로 열쇠 확인
    except HTTPException as e:
        if e.status_code == 400:
            _note_reject(e.detail)   # 받지 않은 장(용지 크기 · 프린터 없음 · 양면 불가 · 그림 아님)도 실패로 센다
        if e.status_code in (400, 413, 503):
            events.note(events.print_rejected(e.detail))   # 화면 [기록] — 쉬운 말로 (기술 글은 위 로그 · 답에)
        raise
    if again:
        logger.info("같은 인쇄를 다시 받음 (job_key %s) — 새로 뽑지 않고 처음 답(%s)을 돌려줍니다",
                    tag.get("job_key"), result.get("job_id"))
        events.note(events.print_duplicate())
        # status 는 처음 답 그대로(queued = 받았음), 지금 진행 상태는 progress 로 (1.0.2)
        return {**result, "progress": _progress(result.get("job_id"), result.get("status"))["status"], "duplicate": True}
    if result.get("duplicate"):   # 다시 켜기 전에 뽑은 열쇠 (인쇄 기록)
        events.note(events.print_duplicate())
    else:
        events.note(events.print_received(result.get("printer")))
    return result


# ---- 받지 않은 장 (400) — 날짜별 실패 장수(prints.failed)에 세고, 마지막 하나는 /status 의 last_reject 로 ----------------
_last_reject = None


def _note_reject(reason):
    global _last_reject
    reason = str(reason or "")
    _last_reject = {"at": _now_iso(), "reason": reason}
    try:
        _get_counter().add("failed")
    except Exception as e:
        logger.warning("받지 않은 장을 세지 못했습니다: %s", e)


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _progress(job_id, fallback=None):
    """작업 번호 → 지금 진행 상태 {status[, error]} (queued/printing/done/error/unknown).
    `pending-<열쇠>` 는 다시 켜지기 전에 받은 장. 큐가 잊은 장은 fallback (없으면 unknown)."""
    job = None
    if isinstance(job_id, str) and job_id.startswith("pending-"):
        try:
            job = _held_status(_norm_key(job_id[len("pending-"):]))
        except (HTTPException, OSError):
            job = None
    elif job_id:
        job = jobs.get_job(job_id)
    if job is None:
        return {"status": fallback or "unknown"}
    out = {"status": job.get("status") or fallback or "unknown"}
    if job.get("error"):
        out["error"] = job["error"]
    return out


# ---- 받은 열쇠의 기록 (다시 켜도 같은 열쇠를 두 번 뽑지 않게) ----------------------------------------
_printed = None
_printed_lock = __import__("threading").Lock()


def _get_printed():
    """이 PC 에서 뽑은 장의 열쇠 기록 (app/printed.py). 폴더를 쓸 수 없으면 OSError."""
    global _printed
    with _printed_lock:
        if _printed is None:
            _printed = printed.Printed(printed.folder_for(get_config()))
        return _printed


def _norm_key(key):
    """열쇠는 어디서나 같게 — 앞뒤 공백을 빼고 128자까지."""
    return (key or "").strip()[:128]


_counter = None


def _get_counter():
    """날짜별 인쇄 장수 (app/printcount.py) — 인쇄 기록과 같은 폴더."""
    global _counter
    with _printed_lock:
        if _counter is None:
            try:
                folder = printed.folder_for(get_config())
            except OSError:
                folder = tempfile.gettempdir()
            _counter = printcount.PrintCount(folder)
        return _counter


def _count_print(status):
    _get_counter().add("sent" if status == "done" else "failed")


def _finished(printer):
    """한 장이 끝났을 때 — 날짜별 장수에 세고, 화면 [기록] 에 '보냈습니다 / 보내지 못했습니다' 한 줄."""
    def on_done(status):
        events.note(events.print_sent(printer) if status == "done" else events.print_failed(printer))
        _count_print(status)
    return on_done


def print_idle():
    """지금 이 프로그램을 다시 켜도 되는가 — 인쇄 대기열(기다림 · 넘기는 중)이 비었다. 화면의 [지금 바꾸기] · 밤 업데이트가 본다 (app/updater.py)."""
    return not jobs.active()


def print_quiet_for():
    """마지막 인쇄(받거나 끝난 때) 뒤 지난 초, 켠 뒤 인쇄가 없었으면 None — 밤 업데이트는 10분 조용해야 바꾼다."""
    return jobs.quiet_for()


def _printed_get(key):
    """그 열쇠의 기록. 기록 폴더를 쓸 수 없으면 None (그렇다고 인쇄를 막지는 않는다)."""
    try:
        return _get_printed().get(key)
    except OSError as e:
        logger.warning("인쇄 기록 폴더를 열지 못했습니다: %s", e)
        return None


def _held_answer(meta):
    """기록에 남은 장의 답 — 다시 켜진 뒤 같은 열쇠가 오면 새로 뽑지 않고 이것을 돌려준다 (사이트는 pending-<열쇠> 로 상태를 묻는다).
    status 는 예전처럼 queued(받았음), duplicate: true 와 지금 진행 상태 progress(큐가 기억하면 그 상태 — done 등,
    다시 켜져 잊었으면 unknown)를 함께 준다 (1.0.2)."""
    job_id = f"pending-{meta['key']}"
    return {"status": "queued", "file": meta.get("filename"), "printer": "이 PC", "job_id": job_id,
            "progress": _progress(job_id)["status"], "duplicate": True}


def _held_status(key):
    meta = _get_printed().get(key)
    if meta is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    job = jobs.get_job(meta.get("local_job") or "")
    if job is not None:
        return job
    # 이 PC 의 큐는 다시 켜지면 잊는다 — 나왔는지 모른다 ('완료' 로 답하지 않는다)
    return {"id": f"pending-{key}", "file": meta.get("filename"), "printer": "이 PC", "status": "unknown",
            "error": "이 PC 에서 뽑았는데 프로그램이 다시 켜져 끝을 확인하지 못했습니다"}


def _take_print(file, printer, kind, name, ref, tag, back=None):
    key = (tag or {}).get("job_key", "")
    done = _printed_get(key) if key else None
    if done is not None:
        # 이 열쇠의 장은 이미 뽑았다 — Once(메모리, 10분)가 잊은 뒤에도, 프로그램을 다시 켠 뒤에도 다시 뽑지 않는다
        return _held_answer(done)
    suffix = os.path.splitext(file.filename or "")[1].lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".pdf"):
        suffix = ".png"   # 사용자 파일 이름의 확장자를 그대로 쓰면 ?*<>: 로 임시 파일을 못 만들거나 NTFS 대체 스트림이 생긴다
    # 큐 · 인쇄 기록에 남길 이름. PDF 는 그림으로 바꿔 찍으므로 바뀐 그림의 확장자로
    filename = file.filename or ""
    tmp_path = None
    try:
        tmp, tmp_path = _new_temp(suffix)
        with tmp:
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

            # 양면은 back 을 보냈거나 두 쪽 PDF 일 때뿐이다 — 그림 한 장(움직이는 GIF · 여러 쪽 TIFF 라도)은 늘 한 쪽 (2026-12-02)
            two_sided = back is not None
            if two_sided:
                # 앞·뒤를 두 쪽짜리 한 파일로 — 이 뒤로는 지금처럼 그림 파일 하나 (app/duplex.py)
                tmp_path = _join_back(tmp_path, back)
                filename = os.path.splitext(filename or "card")[0] + duplex.SUFFIX
            else:
                tmp_path, filename = _one_flat_page(tmp_path, filename)

        target_printer, devmode_blob, how = _route_card(printer, kind, tag.get("width_mm"), tag.get("height_mm"),
                                                        image_size)
        if two_sided and not printing.supports_duplex(target_printer, devmode_blob):
            raise HTTPException(status_code=400,
                                detail=f"이 프린터는 양면 인쇄를 할 수 없습니다 ({target_printer}) — 뒷면 없이 보내면 앞면만 찍습니다",
                                headers={"X-Print-Reason": "no-duplex"})
        job_id = jobs.submit(tmp_path, target_printer, filename=filename, devmode_blob=devmode_blob,
                             on_done=_finished(target_printer))
        if tag.get("job_key"):
            # 이 PC 에서 뽑았다 — 다시 켜져 Once(메모리, 10분)를 잊어도 열쇠로 찾게 (사이트는 60분까지 따라간다)
            try:
                _get_printed().note(tag["job_key"], {"state": "local", "local_job": job_id,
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


def _one_flat_page(path, filename):
    """back 없이 온 그림 한 장을 '한 쪽 · 투명 없음' 으로 맞춘다 (2026-12-02). 돌려주는 값: (찍을 파일, 큐에 남길 이름).

    - 여러 쪽(움직이는 GIF · APNG · 여러 쪽 TIFF): 인쇄(printing.print_without_margins)는 쪽 수만큼 한 작업에 찍는다 —
      양면 카드용으로 둔 길이다. 그대로 두면 프레임마다 카드 한 장씩 나가고, back 이 없어 양면 확인(supports_duplex)도
      건너뛴다. 사이트가 바란 건 그림 한 장이므로 첫 쪽만 남긴다. 양면은 back 을 보내거나 두 쪽 PDF 로만.
    - 투명한 곳(RGBA PNG 등): 인쇄 쪽은 알파를 버리고 그 아래 색을 그대로 찍어 드라이버에 따라 검게 나왔다 — 흰 바탕에 얹는다
      (back 으로 온 양면 카드가 이미 하던 것과 같다 — duplex._flat).
    둘 다 아니면(보통의 PNG · JPG) 손대지 않는다 — 다시 저장하면 큰 사진에서 시간만 든다."""
    try:
        with Image.open(path) as img:
            frames = max(1, int(getattr(img, "n_frames", 1) or 1))
            img.seek(0)
            if frames == 1 and not duplex.has_alpha(img):
                return path, filename
            flat = duplex._flat(img)
    except Exception as e:
        # 맞추지 못해도 예전처럼 그대로 넘긴다 — 확인(verify)은 이미 지난 그림이다
        logger.warning("그림을 한 쪽 · 흰 바탕으로 맞추지 못해 받은 그대로 찍습니다: %s", e)
        return path, filename
    if frames > 1:
        logger.warning("여러 쪽(%d쪽)짜리 그림을 받아 첫 쪽만 찍습니다 (%s) — 양면은 back 이나 두 쪽 PDF 로 보내세요",
                       frames, filename or "이름 없음")
    out = None
    try:
        tmp, out = _new_temp(".png")
        with tmp:
            flat.save(tmp, format="PNG")
    except Exception:
        if out:
            try:
                os.remove(out)
            except OSError:
                pass
        raise
    try:
        os.remove(path)
    except OSError as e:
        logger.warning("임시 파일 삭제 실패: %s", e)
    return out, os.path.splitext(filename or "card")[0] + ".png"


def _new_temp(suffix):
    """인쇄할 그림을 담을 임시 파일 (열린 파일, 경로) — 쓰기가 막힌 임시 폴더에서 멈추지 않는다 (1.0.4, app/safefile.py).
    tempfile.NamedTemporaryFile · mkstemp 는 윈도우에서 쓰기 거부(PermissionError)를 이름 겹침으로 보고 끝없이 다시 해 요청이 멈췄다."""
    fd, path = safefile.new_temp(tempfile.gettempdir(), "kogongjang-", suffix)
    return os.fdopen(fd, "wb"), path


def _join_back(front_path, back):
    """받은 뒷면을 앞면과 두 쪽짜리 한 파일로 묶는다. 돌려주는 값: 묶은 파일 (앞면 임시 파일은 지운다).
    뒷면이 그림이 아니면 400 — 앞면만 찍지 않는다 (사이트가 양면을 바랐다)."""
    back_path = joined = None
    try:
        tmp, back_path = _new_temp(".png")
        with tmp:
            _copy_upload_limited(back.file, tmp)
        try:
            with Image.open(back_path) as img:
                img.verify()
        except Exception:
            raise HTTPException(status_code=400, detail="뒷면이 유효한 이미지 파일이 아닙니다.")
        tmp, joined = _new_temp(duplex.SUFFIX)
        tmp.close()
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
    """사이트의 열쇠(job_key)로 — 보내는 중에 화면이 닫혀 작업 번호를 못 받은 장을 사이트가 찾는다. 모르면 404.
    {job_id, status[, error]} — status 는 지금 진행 상태 (queued/printing/done/error/unknown). 첫 요청이 처리 중이면 202 processing."""
    job_key = _norm_key(job_key)
    found = _once.lookup(job_key)
    if found:
        # 처음 답(queued)이 아니라 지금 진행 상태 — done · error 까지 (1.0.2)
        return {"job_id": found.get("job_id"), **_progress(found.get("job_id"), found.get("status"))}
    if _once.state(job_key) == "processing":
        # 첫 요청이 아직 처리 중 — 404 로 답하면 사이트가 '안 닿음' 으로 닫고 다시 인쇄를 연다
        return JSONResponse(status_code=202, content={"job_id": None, "status": "processing"})
    held = _printed_get(job_key)
    if held is not None:
        # 다시 켜져 Once 가 잊어도 — pending-열쇠 로. 이 실행의 큐가 기억하면 그 상태, 다시 켜진 뒤면 unknown
        job_id = f"pending-{job_key}"
        return {"job_id": job_id, **_progress(job_id)}
    raise HTTPException(status_code=404, detail="그 열쇠의 인쇄를 받은 적이 없습니다.")


@api.get("/print-jobs/{job_id}")
def get_print_job(job_id: str):
    """인쇄 작업 상태 조회 (queued/printing/done/error/unknown). `pending-<열쇠>` 는 다시 켜지기 전에 뽑은 장."""
    if job_id.startswith("pending-"):
        return _held_status(_norm_key(job_id[len("pending-"):]))
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return job


def _watched_printers():
    """지켜볼 프린터 — 프린터 줄의 프린터들과, 줄 없이 오는 인쇄가 가는 기본 프린터."""
    names = [r["printer"] for r in aliases.load_rows(get_config().get) if r.get("printer")]
    default = get_selected_printer() or printing.get_default_printer()
    return names + ([default] if default else [])


def _watched_taken(name):
    """상태 확인이 그 이름을 해석할 때 뺄 대기열 — 인쇄와 같은 규칙(다른 줄이 쓰는 것만). 기본 프린터(줄 밖)는 넣지 않는다."""
    return _taken(aliases.load_rows(get_config().get), name)


watch = printwatch.PrintWatch(_watched_printers, lambda: jobs.busy(), taken=_watched_taken)
_monitors_started = False


def start_monitors():
    """인쇄 막힘 확인과 네트워크 종류 읽기를 뒤에서 돌린다 (여러 번 불러도 한 번). /status 는 그 결과를 바로 돌려준다."""
    global _monitors_started
    if _monitors_started:
        return
    _monitors_started = True
    watch.start()

    def refresh_network():
        last = None
        last_probe, full_at = None, None
        while True:
            try:
                # 1.0.4 — 내 주소만 싸게 보고, 바뀌었거나 2분이 지났을 때만 WMI 를 읽는다 (예전 30초마다 WMI 넷)
                probe = network.route_probe()
                if network.network.need_full_read(probe, last_probe, full_at):
                    now = network.network.read(fresh=True)
                    full_at = time.monotonic()
                    change = events.network_changed(last, now)   # 화면 [기록] — Wi-Fi · 유선 · 끊김이 바뀔 때만
                    if change:
                        events.note(change)
                    if now.get("type") != "unknown":
                        last = now
                last_probe = probe
            except Exception:   # 이 스레드가 죽으면 /status · 화면의 연결 종류가 그때 값으로 굳는다
                logger.exception("네트워크 종류를 새로 읽지 못했습니다")
            time.sleep(network.PROBE_SECONDS)
    threading.Thread(target=refresh_network, daemon=True, name="network-type").start()


update_status_source = None   # GUI 가 그 Updater 를 넣는다 — /status 의 update 칸 (app/updater.py snapshot)


def _update_status():
    """{version, latest, ready, downloading, status, checked_at} — 키오스크 사이트 · 관리자 화면이 판을 보인다."""
    u = update_status_source
    if u is None:
        return {"version": VERSION, "latest": None, "ready": None, "downloading": False, "status": "",
                "checked_at": None}
    return u.snapshot()


@api.get("/status")
def status():
    """이 PC 의 상태 — 키오스크 사이트가 읽어 관리자 화면(지역별)으로 보낸다.

    - site: 지점 이름(설정 화면에서 적음) · 기기 ID(바뀌지 않는 열쇠) · PC 이름
    - network: 인터넷이 나가는 연결 — type: wifi / lan / other / offline / unknown, Wi-Fi 면 ssid
    - printers: 프린터마다 상태 · 윈도우 대기열 장 수 · 막힘(stuck) · 문제 글(problem). ok 는 문제가 없을 때 true
    - ok: 모든 프린터가 ok
    - prints: 날짜별 인쇄 장수 (최근 90일 — 프린터 앱이 들고 있는 만큼. 관리자 화면이 더 길게 모아 둔다) — sent(윈도우에 넘김) · failed(넘기지 못함 ·
      받지 않음(400 — 용지 크기 · 프린터 없음 등)). /print-image 로 온 장만
    - last_reject: 마지막으로 받지 않은(400) 장 {at, reason} — 다시 켜면 null
    - update: 판 · 새 판 · 받는 중 (app/updater.py snapshot)

    인쇄가 실제로 나왔는지는 알 수 없다 — 막힘은 대기열 맨 앞 장이 2분 넘게 넘어가지 않거나 프린터가 문제를 알릴 때다.
    """
    printers = watch.report()
    return {"app": APP_ID, "version": VERSION, "site": place.describe(get_config()),
            "network": network.network.peek() or network.unknown(), "printers": printers, "prints": _get_counter().days(90),
            "update": _update_status(), "last_reject": _last_reject,
            "ok": all(p["ok"] for p in printers), "checked_at": int(time.time())}


@api.get("/health")
async def health_check():
    """서버 상태 확인 — app 식별자·버전 포함 (중복 실행 감지, 키오스크 앱의 버전 확인용)"""
    return {"status": "ok", "app": APP_ID, "version": VERSION}   # "kogongjang-printer" (1.0.1 까지 "coredot-printer")


_LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def is_loopback_request(request):
    """요청이 같은 PC(루프백)에서 왔는지. client 정보가 없으면 False."""
    client = request.client
    return bool(client and client.host in _LOOPBACK_HOSTS)


def _require_remote_control(request):
    """파괴적 엔드포인트 보호 — allow_remote_control이 꺼져 있으면 같은 PC 요청만, 그것도 웹 페이지가 아닌 것만 허용.

    1.0.2 부터 기본 바인드는 127.0.0.1(외부 접속 끔)이지만, 외부 접속을 켠 PC(0.0.0.0 + CORS *)는 이 검사가 없으면
    같은 네트워크의 아무 기기나 PC 를 끌 수 있다. (토큰 인증은 스코프 제외 — 설정 토글로 대신)
    같은 PC 라도 크롬에 뜬 아무 웹 페이지가 간단한 POST(fetch · form)로 PC 를 끄거나 키오스크를 닫을 수 있었다 — 브라우저는
    POST 에 늘 Origin 을 붙이므로, Origin 이 있으면 X-Kogongjang: 1 헤더가 있어야 받는다. 이 두 주소의 사전 요청은 GuardPreflight 가
    거절하므로 웹 페이지는 그 헤더를 붙일 수 없다. 키오스크 사이트(아이마음 · 장난감)는 이 두 주소를 부르지 않는다.
    """
    if get_config().get("allow_remote_control", False):
        return
    if not is_loopback_request(request):
        raise HTTPException(
            status_code=403,
            detail="원격 제어가 허용되지 않았습니다 (같은 PC에서만 가능). "
                   "GUI의 '원격 제어 허용'을 켜면 같은 네트워크에서도 사용할 수 있습니다.")
    if request.headers.get("origin") is not None and request.headers.get(CONTROL_HEADER) != "1":
        raise HTTPException(
            status_code=403,
            detail="웹 페이지에서는 부를 수 없습니다 (원격 제어가 꺼져 있을 때). "
                   f"같은 PC 의 프로그램이면 Origin 없이 보내거나 {CONTROL_HEADER}: 1 헤더를 붙이세요.")


@api.post("/close-kiosk")
def close_kiosk(request: Request):
    """키오스크 Chrome 프로세스 종료 (allow_remote_control 꺼짐 시 같은 PC 요청만)"""
    _require_remote_control(request)
    status, message = kiosk.close_kiosk()
    if status == "closed":
        events.kiosk_state(False)   # 화면 [기록] — 키오스크 화면이 닫혔습니다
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
    tmp, tmp_path = _new_temp(".png")
    tmp.close()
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
    template(필수)·printer(선택, 프린터 이름 또는 용도별 별칭)·요소 파라미터(텍스트/QR=문자열, 이미지=파일 또는 data URI — http(s) URL 은 설정 template_remote_images 를 켰을 때만)"""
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
    텍스트/QR 파라미터는 문자열, 이미지 파라미터는 data URI (URL 은 설정 template_remote_images 를 켰을 때만)"""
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
