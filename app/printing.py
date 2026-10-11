# -*- coding: utf-8 -*-
"""Windows 프린터 열거·상태 조회·여백 없는 인쇄. Windows 전용."""
import logging
import os

import win32print
import win32ui
from PIL import Image, ImageWin

logger = logging.getLogger(__name__)


def get_default_printer():
    """Windows 시스템 기본 프린터 이름. 없으면 None."""
    try:
        return win32print.GetDefaultPrinter()
    except Exception as e:
        logger.debug("기본 프린터 조회 실패: %s", e)
        return None


def get_available_printers():
    """설치된 모든 프린터 목록 [{name, is_default}]."""
    printers = []
    try:
        printer_enum = win32print.EnumPrinters(
            win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        )
        default_printer = get_default_printer()
        for printer in printer_enum:
            printers.append({
                "name": printer[2],
                "is_default": printer[2] == default_printer,
            })
    except Exception as e:
        logger.warning("프린터 목록 조회 실패: %s", e)
    return printers


def printer_exists(name):
    """해당 이름의 프린터가 설치되어 있는지 확인."""
    return any(p["name"] == name for p in get_available_printers())


# 프린터 상태 비트 → (한글 라벨, 색상 키). winspool.h PRINTER_STATUS_* 값
_PRINTER_STATUS_FLAGS = [
    (0x00000008, "용지 걸림", "red"),
    (0x00400000, "덮개 열림", "red"),
    (0x00000002, "오류", "red"),
    (0x00000080, "오프라인", "red"),
    (0x00001000, "사용 불가", "red"),
    (0x00200000, "메모리 부족", "red"),
    (0x00100000, "사용자 조치 필요", "red"),
    (0x00000040, "용지 문제", "orange"),
    (0x00000010, "용지 없음", "orange"),
    (0x00040000, "토너 없음", "orange"),
    (0x00000001, "일시중지", "orange"),
    (0x00020000, "토너 부족", "orange"),
    (0x00000800, "출력함 가득 참", "orange"),
    (0x00000400, "인쇄 중", "green"),
    (0x00004000, "처리 중", "green"),
    (0x00002000, "대기 중", "green"),
    (0x00000200, "사용 중", "green"),
    (0x00010000, "예열 중", "green"),
    (0x00008000, "초기화 중", "green"),
    (0x01000000, "절전 중", "green"),
    (0x00000100, "통신 중", "green"),
    (0x00000020, "수동 급지", "green"),
]
# "오프라인으로 사용" — 사용자가 명시적으로 끈 경우 (PRINTER_ATTRIBUTE_WORK_OFFLINE)
_PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x00000400


def get_printer_status(name):
    """프린터 상태를 (라벨, 색상키) 튜플로 반환. 색상 키: green/orange/red/gray"""
    try:
        h = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(h, 2)
        finally:
            win32print.ClosePrinter(h)
    except Exception:
        return ("조회 실패", "gray")

    if info.get('Attributes', 0) & _PRINTER_ATTRIBUTE_WORK_OFFLINE:
        return ("오프라인으로 사용", "red")

    status = info.get('Status', 0)
    if status == 0:
        return ("준비됨", "green")

    for bit, label, color in _PRINTER_STATUS_FLAGS:
        if status & bit:
            return (label, color)

    return ("알 수 없음", "gray")


def print_without_margins(path, printer, doc_name=None):
    """여백 없이 이미지 인쇄. 실패 시 예외를 던지고 DC를 정리한다.

    doc_name: Windows 인쇄 대기열에 표시될 문서명 (기본: 파일명). 임시 경로가 그대로 보이지 않게.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    doc_name = (doc_name or os.path.basename(path))[:200]

    image = Image.open(path)
    try:
        # CreatePrinterDC 실패 시 hdc는 네이티브 핸들이 없는 상태이므로
        # DeleteDC를 호출하면 오히려 예외가 난다 — 정리 범위는 attach 성공 이후부터가 맞다.
        hdc = win32ui.CreateDC()
        hdc.CreatePrinterDC(printer)
        doc_started = False
        try:
            printable_area = hdc.GetDeviceCaps(110), hdc.GetDeviceCaps(111)
            printer_margins = (hdc.GetDeviceCaps(112), hdc.GetDeviceCaps(113))

            hdc.StartDoc(doc_name)
            doc_started = True
            hdc.StartPage()

            dib = ImageWin.Dib(image)
            dib.draw(hdc.GetHandleOutput(), (
                -printer_margins[0],
                -printer_margins[1],
                printable_area[0] - printer_margins[0],
                printable_area[1] - printer_margins[1],
            ))

            hdc.EndPage()
            hdc.EndDoc()
            doc_started = False
        except Exception:
            if doc_started:
                try:
                    hdc.AbortDoc()
                except Exception as e:
                    logger.debug("AbortDoc 실패: %s", e)
            raise
        finally:
            hdc.DeleteDC()
    finally:
        image.close()   # 임시 파일 핸들 해제 (삭제가 실패하지 않도록)
