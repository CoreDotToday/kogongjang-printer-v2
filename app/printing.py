# -*- coding: utf-8 -*-
"""Windows 프린터 열거·연결 여부 조회·여백 없는 인쇄. Windows 전용."""
import ctypes
import logging
import os

import win32print
import win32ui
from PIL import Image, ImageWin

from . import devmode, usbport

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


_drivers = {}


def driver_name(name):
    """그 프린터의 윈도우 드라이버 이름 (못 읽으면 빈칸) — 비상용 줄이 '같은 프린터' 를 가린다. 5분 동안 기억한다."""
    import time as _time

    hit = _drivers.get(name)
    if hit and _time.monotonic() - hit[1] < 300:
        return hit[0]
    try:
        handle = win32print.OpenPrinter(name)
        try:
            value = str(win32print.GetPrinter(handle, 2).get("pDriverName") or "")
        finally:
            win32print.ClosePrinter(handle)
    except Exception:
        value = ""
    _drivers[name] = (value, _time.monotonic())
    return value


def printer_exists(name):
    """해당 이름의 프린터가 설치되어 있는지 확인. 가짜 프린터(부하 시험)를 켜 두었으면 그 이름도 — 인쇄 큐는 그리로 보낸다
    (C 재검증: 몰라서 가짜 프린터 줄로는 이 PC 에서 뽑지도 · 돌려받지도 못했다)."""
    from . import fake_printers

    if fake_printers.active() is not None and name in fake_printers.NAMES:
        return True
    return any(p["name"] == name for p in get_available_printers())


def is_printer_connected(name, usb_presence=None):
    """프린터가 지금 연결되어 있는지.

    연결 여부만 본다 — 용지 없음·잉크 부족 같은 세부 상태는 드라이버가 Windows에 올려줄 때만 알 수 있어
    (엡손 등은 자체 상태 창에만 보여 준다) 믿을 수 없다.
    USB 프린터는 실제 장치가 꽂혀 있는지로 판단한다 (스풀러는 뽑힌 프린터도 정상으로 보고한다).
    그 밖(가상·네트워크 프린터)은 판단할 방법이 없어 연결된 것으로 본다. Windows에 없는 프린터는 False.

    usb_presence: usbport.usb_port_presence() 결과. 여러 프린터를 한 번에 조회할 때 넘겨 재사용한다.
    """
    try:
        h = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(h, 2)
        finally:
            win32print.ClosePrinter(h)
    except Exception:
        return False
    if usb_presence is None:
        usb_presence = usbport.usb_port_presence()
    return not usbport.is_disconnected(info.get('pPortName'), usb_presence)


_DC_DUPLEX = 7


def supports_duplex(printer, devmode_blob=None):
    """이 프린터로 양면(앞·뒤 한 장)을 찍을 수 있나.

    줄의 [인쇄 설정]에 양면을 골라 저장해 두었으면 그것을 믿는다 (카드 프린터 중에는 윈도우에 양면 능력을 알리지 않고 자기
    설정 창에서만 양면을 받는 것이 있다). 아니면 드라이버에 묻는다 (DeviceCapabilities DC_DUPLEX). 못 물으면 False —
    양면을 못 하는 프린터에 두 쪽을 보내면 뒷면이 **다음 카드 한 장에** 찍혀 카드가 버려진다."""
    if devmode.duplex_of(devmode_blob) in (devmode.DMDUP_VERTICAL, devmode.DMDUP_HORIZONTAL):
        return True
    from . import fake_printers

    if fake_printers.active() is not None and printer in fake_printers.NAMES:
        return True   # 부하 시험의 가짜 프린터 — 윈도우에 물을 수 없다 (두 쪽짜리도 그대로 받아 준다)
    try:
        handle = win32print.OpenPrinter(printer)
        try:
            port = win32print.GetPrinter(handle, 2)["pPortName"]
        finally:
            win32print.ClosePrinter(handle)
        return win32print.DeviceCapabilities(printer, port, _DC_DUPLEX) == 1
    except Exception as e:
        logger.debug("양면 지원 조회 실패 (%s): %s", printer, e)
        return False


def _note_duplex(printer, devmode_blob):
    """두 쪽짜리 인쇄를 무슨 설정으로 넘기는지 남긴다 — 양면이 안 나올 때 로그만 보고 가리게 (2026-11-10).

    설정은 바꾸지 않는다. 예전엔 윈도우 공통 양면 칸(dmDuplex)이 양면이 아니면 '긴 변 넘김' 으로 덮어썼는데, 에볼리스
    아질리아는 양면을 드라이버 전용 부분에 두어 그 칸을 덮어쓰자 앞 · 뒤가 카드 두 장으로 따로 나왔다 (현장 11-10 — 같은
    PDF 를 PDF 뷰어로 찍으면 양면으로 나왔다. 뷰어는 드라이버 설정을 그대로 넘긴다). 이제 PDF 뷰어처럼 그대로 넘긴다 —
    양면은 줄의 [인쇄 설정](없으면 윈도우의 [인쇄 기본 설정], 중앙 지시면 대시보드의 드라이버 설정)에서 켜 둔 대로다."""
    source = "줄 · 중앙의 드라이버 설정" if devmode_blob else "윈도우 인쇄 기본 설정"
    try:
        value = devmode.duplex_of(devmode_blob or devmode.default_devmode(printer))
    except Exception as e:   # 기록일 뿐 — 인쇄를 막지 않는다
        value = f"읽지 못함 ({e})"
    shown = {None: "칸 안 씀(드라이버 전용 설정을 따름)", 1: "단면", devmode.DMDUP_VERTICAL: "긴 변",
             devmode.DMDUP_HORIZONTAL: "짧은 변"}.get(value, value)
    logger.info("양면 카드 두 쪽을 한 작업으로 넘깁니다 — %s · %s, 공통 양면 칸: %s. 두 장으로 따로 나오면 그 설정에서 "
                "양면을 켜세요", printer, source, shown)


def _create_printer_dc(printer, devmode_blob=None):
    """프린터 DC 생성. devmode_blob(용도별 프린터에 저장한 드라이버 설정)이 있으면 이 인쇄에만 적용한다.

    설정을 쓸 수 없으면(드라이버 교체 등) 경고를 남기고 Windows 기본 설정으로 인쇄한다 — 인쇄 자체를 막지 않는다.
    """
    if devmode_blob:
        usable = devmode.validated(printer, devmode_blob)
        if usable:
            return win32ui.CreateDCFromHandle(devmode.create_dc(printer, usable))
        logger.warning("저장된 프린터 설정을 쓸 수 없어 Windows 기본 설정으로 인쇄합니다: %s", printer)
    hdc = win32ui.CreateDC()
    hdc.CreatePrinterDC(printer)
    return hdc


class _DOCINFOW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_int), ("lpszDocName", ctypes.c_wchar_p), ("lpszOutput", ctypes.c_wchar_p),
                ("lpszDatatype", ctypes.c_wchar_p), ("fwType", ctypes.c_ulong)]


def _start_doc(hdc, doc_name, output=None):
    """문서 시작 — 윈도우가 준 인쇄 작업 ID 를 돌려준다. pywin32 의 PyCDC.StartDoc 은 ID 를 버리고 None 을 돌려줘
    (중앙 개편 D1-4 의 job-id 가 실제 프린터에서는 비어 있었다 — D1 끝 검토), 같은 GDI 의 StartDocW 를 직접 부른다.
    MFC 의 CDC::StartDoc 도 ::StartDoc(m_hDC, …) 그대로라 뒤의 StartPage · EndDoc 은 그대로 쓴다. output 은 시험용 (파일로)."""
    try:
        start = ctypes.windll.gdi32.StartDocW
        start.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DOCINFOW)]
        start.restype = ctypes.c_int
        handle = hdc.GetSafeHdc()
    except (AttributeError, OSError):
        hdc.StartDoc(doc_name)
        return None
    info = _DOCINFOW(ctypes.sizeof(_DOCINFOW), doc_name, output, None, 0)
    job = start(handle, ctypes.byref(info))
    if job <= 0:
        raise win32ui.error(f"StartDoc 실패 ({ctypes.GetLastError()})")
    return job


def print_without_margins(path, printer, doc_name=None, devmode_blob=None, offset=None):
    """여백 없이 이미지 인쇄. 실패 시 예외를 던지고 DC를 정리한다.

    doc_name: Windows 인쇄 대기열에 표시될 문서명 (기본: 파일명). 임시 경로가 그대로 보이지 않게.
    devmode_blob: 이 인쇄에만 적용할 드라이버 설정 (용지·방향 등). 없으면 Windows 기본 설정.
    offset: (x, y) px — 그림 전체를 그만큼 옮겨 찍는다 (중앙제어가 프린터마다 지정한 위치 보정).
    돌려주는 값: 윈도우 인쇄 작업 ID (StartDoc 이 준 것 — 중앙제어가 문서 이름 대신 이것으로 그 장을 따라간다). 모르면 None.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    doc_name = (doc_name or os.path.basename(path))[:200]
    dx, dy = (int(offset[0]), int(offset[1])) if offset else (0, 0)

    image = Image.open(path)
    # 두 쪽짜리 그림(앞·뒤 — /print-image 의 back · 두 쪽 PDF 로 받은 양면 카드)이면 한 작업에 두 쪽 (2026-11-09).
    # 양면으로 나오는지는 드라이버 설정이 정한다 — 바꾸지 않고 그대로 넘긴다 (_note_duplex, 2026-11-10)
    pages = max(1, int(getattr(image, "n_frames", 1) or 1))
    if pages > 1:
        _note_duplex(printer, devmode_blob)
    win_job = None
    try:
        # CreatePrinterDC 실패 시 hdc는 네이티브 핸들이 없는 상태이므로
        # DeleteDC를 호출하면 오히려 예외가 난다 — 정리 범위는 attach 성공 이후부터가 맞다.
        hdc = _create_printer_dc(printer, devmode_blob)
        doc_started = False
        try:
            printable_area = hdc.GetDeviceCaps(110), hdc.GetDeviceCaps(111)
            printer_margins = (hdc.GetDeviceCaps(112), hdc.GetDeviceCaps(113))

            win_job = _start_doc(hdc, doc_name)
            doc_started = True
            for page in range(pages):
                if pages > 1:
                    image.seek(page)
                hdc.StartPage()

                frame = image if pages == 1 else image.convert("RGB")
                dib = ImageWin.Dib(frame)
                dib.draw(hdc.GetHandleOutput(), (
                    -printer_margins[0] + dx,
                    -printer_margins[1] + dy,
                    printable_area[0] - printer_margins[0] + dx,
                    printable_area[1] - printer_margins[1] + dy,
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
    return win_job if isinstance(win_job, int) and win_job > 0 else None
