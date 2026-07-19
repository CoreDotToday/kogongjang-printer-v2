# -*- coding: utf-8 -*-
"""FastAPI 앱 및 엔드포인트."""
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image

from . import kiosk, printing
from .jobs import PrintJobQueue

logger = logging.getLogger(__name__)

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
            shutil.copyfileobj(file.file, tmp)

        try:
            with Image.open(tmp_path) as img:
                img.verify()
        except Exception:
            raise HTTPException(status_code=400, detail="유효한 이미지 파일이 아닙니다.")

        job_id = jobs.submit(tmp_path, target_printer, filename=file.filename or "")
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
    """서버 상태 확인"""
    return {"status": "ok"}


@api.post("/close-kiosk")
def close_kiosk():
    """키오스크 Chrome 프로세스 종료"""
    status, message = kiosk.close_kiosk()
    result = {"status": status}
    if message:
        result["message"] = message
    return result


@api.post("/shutdown")
def shutdown_windows():
    """Windows 시스템 종료"""
    try:
        subprocess.Popen(["shutdown", "/s", "/t", "5"], creationflags=subprocess.CREATE_NO_WINDOW)
        return {"status": "ok", "message": "5초 후 시스템이 종료됩니다."}
    except Exception as e:
        logger.warning("시스템 종료 명령 실패: %s", e)
        return {"status": "error", "message": str(e)}
