# -*- coding: utf-8 -*-
"""FastAPI 앱 및 엔드포인트."""
import io
import logging
import os
import subprocess
import tempfile
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from PIL import Image
from starlette.concurrency import run_in_threadpool

from . import VERSION, compose, kiosk, printing
from . import template as tpl
from .config import get_config
from .jobs import PrintJobQueue, QueueFull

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


def _submit_or_503(path, printer, filename):
    """큐 제출. 대기열이 가득 차면 임시 파일을 지우고 503."""
    try:
        return jobs.submit(path, printer, filename=filename)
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


jobs = PrintJobQueue(print_func=printing.print_without_margins)

api = FastAPI(title="프린터 API 서버")

api.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@api.get("/printers")
def list_printers():
    """설치된 프린터 목록 조회"""
    printers = printing.get_available_printers()
    return {
        "printers": printers,
        "default": printing.get_default_printer(),
        "count": len(printers),
    }


@api.post("/print-image")
def print_image(
    file: UploadFile = File(...),
    printer: Optional[str] = Form(None),
):
    """이미지를 지정된 프린터로 인쇄 (여백 없이).

    우선순위: 요청 파라미터 > GUI 선택 > Windows 시스템 기본.
    프린터 존재·이미지 유효성을 사전 검증하고, 실패는 즉시 4xx로 반환한다.
    """
    target_printer = printer or get_selected_printer() or printing.get_default_printer()
    if not target_printer:
        raise HTTPException(status_code=400, detail="사용 가능한 프린터가 없습니다.")
    if not printing.printer_exists(target_printer):
        raise HTTPException(status_code=400, detail=f"프린터를 찾을 수 없습니다: {target_printer}")

    suffix = os.path.splitext(file.filename or "")[1] or ".png"
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            _copy_upload_limited(file.file, tmp)

        try:
            with Image.open(tmp_path) as img:
                img.verify()
        except Exception:
            raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.")

        job_id = jobs.submit(tmp_path, target_printer, filename=file.filename or "")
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

    return {
        "status": "queued",
        "file": file.filename,
        "printer": target_printer,
        "job_id": job_id,
    }


@api.get("/print-jobs/{job_id}")
def get_print_job(job_id: str):
    """인쇄 작업 상태 조회 (queued/printing/done/error)"""
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return job


@api.get("/health")
async def health_check():
    """서버 상태 확인 — app 식별자·버전 포함 (중복 실행 감지, 키오스크 앱의 버전 확인용)"""
    return {"status": "ok", "app": "coredot-printer", "version": VERSION}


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
    template(필수)·printer(선택)·요소 파라미터(텍스트/QR=문자열, 이미지=파일 또는 URL/base64)"""
    form = await request.form()

    template_name = form.get("template")
    if not isinstance(template_name, str) or not template_name.strip():
        raise HTTPException(status_code=400, detail="template 필드가 필요합니다.")
    template = _load_template_or_http_error(template_name.strip())

    printer = form.get("printer")
    printer = printer.strip() if isinstance(printer, str) else ""

    def _resolve_printer():
        target = printer or get_selected_printer() or printing.get_default_printer()
        if not target:
            return None, "사용 가능한 프린터가 없습니다."
        if not printing.printer_exists(target):
            return None, f"프린터를 찾을 수 없습니다: {target}"
        return target, None

    target_printer, printer_error = await run_in_threadpool(_resolve_printer)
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

    job_id = _submit_or_503(tmp_path, target_printer, f"{template['name']}.png")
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
