# -*- coding: utf-8 -*-
"""프린터 드라이버 인쇄 설정(DEVMODE) 보관·적용.

Windows는 용지·방향·품질과 제조사 전용 설정(여백 없음, 라벨 감지 등)을 DEVMODE라는 한 덩어리로 다룬다.
제조사 전용 부분은 드라이버만 해석할 수 있으므로, 항목을 직접 고치지 않고
"드라이버 설정 창에서 고른 결과를 통째로 저장했다가 인쇄할 때만 적용"한다 —
Windows의 인쇄 기본 설정이나 다른 프로그램의 인쇄에는 영향이 없다.

pywin32의 PyDEVMODE는 덩어리 전체를 바이트로 주고받기 번거로워 winspool/gdi32를 ctypes로 직접 부른다.
헤더 해석·일관성 검사·base64 변환은 순수 로직이라 어디서든 테스트할 수 있다.
"""
import base64
import binascii
import ctypes
import logging
import os
import struct

logger = logging.getLogger(__name__)

DM_OUT_BUFFER = 2
DM_IN_PROMPT = 4
DM_IN_BUFFER = 8
IDOK = 1

_HEADER_MIN = 102            # dmCollate까지 — 여기까지 있어야 헤더를 읽을 수 있다
_LOGPIXELSX, _LOGPIXELSY = 88, 90
_PHYSICALWIDTH, _PHYSICALHEIGHT = 110, 111
_MM_PER_INCH = 25.4


# ── 순수 로직 ──────────────────────────────────

def header(blob):
    """DEVMODEW 앞부분의 공통 필드. 너무 짧으면 None."""
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < _HEADER_MIN:
        return None
    _spec, driver_version, size, driver_extra = struct.unpack_from("<4H", blob, 64)
    orientation, paper_size, paper_length, paper_width = struct.unpack_from("<4h", blob, 76)
    (quality,) = struct.unpack_from("<h", blob, 90)
    return {
        "device": bytes(blob[:64]).decode("utf-16-le", errors="replace").split("\0")[0],
        "driver_version": driver_version,
        "size": size,
        "driver_extra": driver_extra,
        "orientation": orientation,
        "paper_size": paper_size,
        "paper_length": paper_length,     # 0.1mm 단위 (드라이버가 안 채우면 0)
        "paper_width": paper_width,
        "quality": quality,
    }


def is_consistent(blob):
    """헤더가 말하는 길이만큼 실제 데이터가 있는지 — 모자란 덩어리를 드라이버에 넘기면 메모리 밖을 읽는다."""
    info = header(blob)
    return bool(info) and info["size"] >= _HEADER_MIN and info["size"] + info["driver_extra"] <= len(blob)


def same_driver(blob, reference):
    """저장해 둔 설정이 지금 드라이버와 같은 형식인지 (드라이버 교체·업데이트 감지)."""
    a, b = header(blob), header(reference)
    return bool(a and b) and all(a[k] == b[k] for k in ("driver_version", "size", "driver_extra"))


_DM_PAPERSIZE, _DM_PAPERLENGTH, _DM_PAPERWIDTH, _DM_FORMNAME = 0x2, 0x4, 0x8, 0x10000
_FORMNAME_OFFSET, _FORMNAME_BYTES = 102, 64     # dmFormName: WCHAR[32]


def with_paper(blob, paper_id, paper_name=""):
    """설정 덩어리의 용지만 바꾼 사본 (중앙제어가 지정한 용지로 그 인쇄만). 순수 로직.

    dmPaperSize 를 바꾸고 길이·너비는 0 으로 비워 드라이버가 그 용지의 치수를 쓰게 한다.
    dmFormName 이 들어갈 자리가 있으면 이름도 맞춰 둔다 (일부 드라이버는 이름을 본다).
    """
    out = bytearray(blob)
    if len(out) < _HEADER_MIN:
        raise ValueError("프린터 설정 덩어리가 너무 짧습니다")
    (fields,) = struct.unpack_from("<I", out, 72)
    fields = (fields | _DM_PAPERSIZE) & ~(_DM_PAPERLENGTH | _DM_PAPERWIDTH)
    struct.pack_into("<h", out, 78, int(paper_id))
    struct.pack_into("<hh", out, 80, 0, 0)
    if paper_name and len(out) >= _FORMNAME_OFFSET + _FORMNAME_BYTES:
        name = paper_name.encode("utf-16-le")[:_FORMNAME_BYTES - 2]
        out[_FORMNAME_OFFSET:_FORMNAME_OFFSET + _FORMNAME_BYTES] = name.ljust(_FORMNAME_BYTES, b"\0")
        fields |= _DM_FORMNAME
    struct.pack_into("<I", out, 72, fields)
    return bytes(out)


_DM_DUPLEX = 0x1000
_DUPLEX_OFFSET = 94                       # dmDuplex: short — dmColor(92) 다음
DMDUP_SIMPLEX, DMDUP_VERTICAL, DMDUP_HORIZONTAL = 1, 2, 3   # 단면 · 긴 변 넘김 · 짧은 변 넘김


def duplex_of(blob):
    """설정 덩어리가 고른 양면 값 (DMDUP_*). 양면 칸을 쓰지 않는 설정이거나 읽을 수 없으면 None. 순수 로직."""
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < _HEADER_MIN:
        return None
    (fields,) = struct.unpack_from("<I", blob, 72)
    if not fields & _DM_DUPLEX:
        return None
    (value,) = struct.unpack_from("<h", blob, _DUPLEX_OFFSET)
    return value


def with_duplex(blob, mode=DMDUP_VERTICAL):
    """설정 덩어리의 양면만 바꾼 사본 (앞·뒤 두 쪽짜리 카드를 한 장에). 순수 로직.

    양면은 윈도우 공통 칸(dmDuplex)이라 제조사 전용 부분을 건드리지 않고 바꿀 수 있다. 실제로 양면을 하는지는 드라이버가
    정한다 — 카드 프린터 중에는 이 칸 대신 자기 설정 창의 '양면' 을 보는 것도 있어, 그때는 줄의 [인쇄 설정]에서 양면을 골라
    저장해 두면 그대로 쓴다 (`duplex_of` 가 이미 양면이면 손대지 않는다)."""
    out = bytearray(blob)
    if len(out) < _HEADER_MIN:
        raise ValueError("프린터 설정 덩어리가 너무 짧습니다")
    (fields,) = struct.unpack_from("<I", out, 72)
    struct.pack_into("<I", out, 72, fields | _DM_DUPLEX)
    struct.pack_into("<h", out, _DUPLEX_OFFSET, int(mode))
    return bytes(out)


def encode(blob):
    return base64.b64encode(blob).decode("ascii")


def decode(text):
    """config에 저장한 base64 → bytes. 형식이 틀리면 None."""
    if not isinstance(text, str) or not text:
        return None
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None


def describe(paper):
    """용지 요약 한 줄 ('10 x 15 cm · 101.6×152.4mm · 세로'). paper는 paper_info() 결과."""
    if not paper:
        return ""
    parts = []
    if paper.get("name"):
        parts.append(paper["name"])
    parts.append(f"{paper['width_mm']:g}×{paper['height_mm']:g}mm")
    parts.append("가로" if paper.get("landscape") else "세로")
    return " · ".join(parts)


# ── Windows 호출 ───────────────────────────────

def _libs():
    winspool = ctypes.WinDLL("winspool.drv", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    winspool.OpenPrinterW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    winspool.OpenPrinterW.restype = ctypes.c_int
    winspool.ClosePrinter.argtypes = [ctypes.c_void_p]
    winspool.DocumentPropertiesW.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
    winspool.DocumentPropertiesW.restype = ctypes.c_long
    for create in (gdi32.CreateDCW, gdi32.CreateICW):
        create.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
        create.restype = ctypes.c_void_p
    gdi32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.GetDeviceCaps.restype = ctypes.c_int
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    return winspool, gdi32


def _document_properties(printer, mode, blob=None, hwnd=None):
    """DocumentProperties 호출. 결과 DEVMODE bytes, 사용자가 취소하면 None. 실패 시 OSError."""
    winspool, _gdi32 = _libs()
    handle = ctypes.c_void_p()
    if not winspool.OpenPrinterW(printer, ctypes.byref(handle), None):
        raise OSError(f"프린터를 열 수 없습니다: {printer} (오류 {ctypes.get_last_error()})")
    try:
        needed = winspool.DocumentPropertiesW(None, handle, printer, None, None, 0)
        if needed <= 0:
            raise OSError(f"프린터 설정 크기를 알 수 없습니다: {printer}")
        out = ctypes.create_string_buffer(needed + 1024)      # 일부 드라이버가 알려준 크기보다 더 쓴다
        source = ctypes.create_string_buffer(blob, max(len(blob), needed)) if blob else None
        result = winspool.DocumentPropertiesW(hwnd, handle, printer, out, source, mode)
        if result < 0:
            raise OSError(f"프린터 설정을 읽을 수 없습니다: {printer}")
        if result != IDOK:
            return None
        info = header(out.raw)
        return out.raw[:info["size"] + info["driver_extra"]]
    finally:
        winspool.ClosePrinter(handle)


def default_devmode(printer):
    """Windows에 지정된 이 프린터의 현재 기본 설정."""
    return _document_properties(printer, DM_OUT_BUFFER)


def validated(printer, blob):
    """저장해 둔 설정을 지금 드라이버에 맞춰 검증. 쓸 수 없으면 None (호출자는 기본 설정으로 인쇄).

    드라이버가 바뀌었거나(다른 PC에서 복사한 config.json 등) 덩어리가 손상됐으면 쓰지 않는다.
    """
    if os.name != "nt" or not is_consistent(blob):
        return None
    try:
        if not same_driver(blob, default_devmode(printer)):
            return None
        return _document_properties(printer, DM_IN_BUFFER | DM_OUT_BUFFER, blob)
    except OSError as e:
        logger.warning("프린터 설정 검증 실패 (%s): %s", printer, e)
        return None


def prompt(printer, hwnd=None, current=None):
    """드라이버의 인쇄 설정 창을 띄운다. 확인을 누르면 고른 설정(bytes), 취소하면 None.

    current: 창에 미리 채워 둘 설정 (없거나 쓸 수 없으면 Windows 기본 설정에서 시작).
    """
    start = validated(printer, current) if current else None
    mode = DM_IN_PROMPT | DM_OUT_BUFFER | (DM_IN_BUFFER if start else 0)
    return _document_properties(printer, mode, start, hwnd)


def close_dialogs_of(owner_hwnd):
    """그 창이 주인인 대화상자(드라이버 설정 창)를 닫는다 — WM_CLOSE (취소와 같다). 닫으라고 한 창 수.

    DocumentProperties 의 창은 GUI 스레드를 붙잡고 떠 있어 다른 스레드에서 닫는다 — 중앙의 '드라이버 창 열기' 가 아무도 안
    누르면 영원히 열려 있지 않게 (개편 C-7)."""
    if os.name != "nt" or not owner_hwnd:
        return 0
    owner = int(owner_hwnd) & 0xFFFFFFFFFFFFFFFF   # GetParent 의 기본 restype(c_int)은 음수가 될 수 있다 — 부호 없이 맞춘다
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindow.restype = ctypes.c_void_p
    owners = {}
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def visit(hwnd, _lparam):
        if user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            owners[int(hwnd)] = int(user32.GetWindow(ctypes.c_void_p(hwnd), 4) or 0)   # GW_OWNER
        return True
    user32.EnumWindows(proc(visit), None)
    # 그 창이 주인인 창과, 그 창들이 주인인 창(드라이버의 '고급' 창 등) — 아래 것부터 닫는다
    levels, frontier = [], {owner}
    while frontier:
        nxt = {h for h, o in owners.items() if o in frontier and h not in frontier}
        if not nxt:
            break
        levels.append(nxt)
        frontier = nxt
        if len(levels) > 5:
            break
    found = [h for level in reversed(levels) for h in level]
    for hwnd in found:
        user32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, None, None)   # WM_CLOSE
    return len(found)


def create_dc(printer, blob):
    """이 설정을 적용한 프린터 DC 핸들. 호출자가 DeleteDC 해야 한다."""
    _winspool, gdi32 = _libs()
    hdc = gdi32.CreateDCW("WINSPOOL", printer, None, ctypes.create_string_buffer(blob, len(blob)))
    if not hdc:
        raise OSError(f"프린터 DC를 만들 수 없습니다: {printer}")
    return hdc


def paper_info(printer, blob=None):
    """이 설정으로 인쇄할 때의 용지 {name, width_mm, height_mm, width_px, height_px, landscape, dpi}. 실패 시 None.

    드라이버에 직접 물어본 실제 값이다 (헤더의 용지 번호만으로는 사용자 정의 용지 크기를 알 수 없다).
    """
    if os.name != "nt":
        return None
    try:
        blob = blob or default_devmode(printer)
        _winspool, gdi32 = _libs()
        ic = gdi32.CreateICW("WINSPOOL", printer, None, ctypes.create_string_buffer(blob, len(blob)))
        if not ic:
            return None
        try:
            dpi_x, dpi_y = gdi32.GetDeviceCaps(ic, _LOGPIXELSX), gdi32.GetDeviceCaps(ic, _LOGPIXELSY)
            width, height = gdi32.GetDeviceCaps(ic, _PHYSICALWIDTH), gdi32.GetDeviceCaps(ic, _PHYSICALHEIGHT)
        finally:
            gdi32.DeleteDC(ic)
        if min(dpi_x, dpi_y, width, height) <= 0:
            return None
        info = header(blob)
        return {
            "name": _paper_name(printer, info["paper_size"]),
            "width_mm": round(width / dpi_x * _MM_PER_INCH, 1),
            "height_mm": round(height / dpi_y * _MM_PER_INCH, 1),
            "width_px": width,
            "height_px": height,
            # 드라이버의 방향 값은 기종마다 기준이 달라(라벨 프린터 등) 실제 치수로 판단한다
            "landscape": width > height,
            "dpi": [dpi_x, dpi_y],
        }
    except OSError as e:
        logger.warning("용지 정보 조회 실패 (%s): %s", printer, e)
        return None


def _paper_name(printer, paper_size):
    """용지 번호 → 드라이버가 붙인 용지 이름. 모르면 빈 문자열."""
    try:
        import win32print
        handle = win32print.OpenPrinter(printer)
        try:
            port = win32print.GetPrinter(handle, 2)["pPortName"]
        finally:
            win32print.ClosePrinter(handle)
        ids = win32print.DeviceCapabilities(printer, port, 2)        # DC_PAPERS
        names = win32print.DeviceCapabilities(printer, port, 16)     # DC_PAPERNAMES
        return dict(zip(ids, (n.strip() for n in names))).get(paper_size, "")
    except Exception:
        return ""
