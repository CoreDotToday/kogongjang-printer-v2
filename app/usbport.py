# -*- coding: utf-8 -*-
"""USB 프린터 포트의 실제 연결 여부 조회.

Windows 스풀러는 USB 프린터를 뽑아도 인쇄 큐를 남기고, 상태(Status)도 0(정상)으로 두는
드라이버가 많다 — 스풀러만 보면 꽂혀 있지 않은 프린터가 '준비됨'으로 보인다.
그래서 USB 포트 모니터(usbmon)가 포트(USB001…)를 만들 때 쓰는 USBPRINT 장치 인터페이스를
PnP 관리자(cfgmgr32)에 직접 물어 "지금 꽂혀 있는가"를 판정한다.

또 같은 인터페이스를 잠깐 열어 프린터에 IEEE 1284 상태 바이트(용지 없음 · 선택됨 · 오류 아님)를 직접 묻는다
(IOCTL_USBPRINT_GET_LPT_STATUS, 1.0.2). 엡손 등은 용지 없음을 윈도우에 알리지 않아 스풀러로는 모르기 때문이다.
기종에 따라 이 바이트가 늘 같은 값일 수 있어 판정은 app/printwatch.py 가 보수적으로 한다.
(엡손 L8050 실측: 평소 0x18, 용지를 뺀 채 인쇄를 보내면 약 13초 뒤 0x30 — 용지 없음 + 오류. 용지만 빼면 그대로 0x18)

1.0.3: 겹친 I/O(FILE_FLAG_OVERLAPPED) + 요청마다 시간 제한 · CancelIoEx, 오류 번호(GetLastError)를 [USB 진단] 줄에,
예외 · 시간 초과는 처음 한 번 WARNING (1.0.2 는 debug 로만 남겨 못 읽어도 현장 기록에는 아무 줄도 보이지 않았다).

표준 라이브러리(ctypes·winreg)만 사용한다. 비Windows에서는 빈 결과를 돌려준다.
"""
import ctypes
import logging
import os
import threading
import time
import uuid

logger = logging.getLogger(__name__)

USBPRINT_INTERFACE_GUID = "{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"   # GUID_DEVINTERFACE_USBPRINT

_CM_LIST_PRESENT = 0x0          # CM_GET_DEVICE_INTERFACE_LIST_PRESENT
_CM_LIST_ALL_DEVICES = 0x1      # CM_GET_DEVICE_INTERFACE_LIST_ALL_DEVICES — 뽑힌 장치 포함
_CR_SUCCESS = 0x0
_CR_BUFFER_SMALL = 0x1A
_KEY_QUERY_VALUE = 0x0001
_REG_DISPOSITION_OPEN_EXISTING = 0x1


def _ctl_code(device_type, function, method, access):
    """winioctl.h CTL_CODE."""
    return (device_type << 16) | (access << 14) | (function << 2) | method


_FILE_DEVICE_UNKNOWN = 0x22
_METHOD_BUFFERED = 0
_FILE_ANY_ACCESS = 0
# usbprint.h: CTL_CODE(FILE_DEVICE_UNKNOWN, USBPRINT_IOCTL_INDEX(0) + 12, METHOD_BUFFERED, FILE_ANY_ACCESS)
IOCTL_USBPRINT_GET_LPT_STATUS = _ctl_code(_FILE_DEVICE_UNKNOWN, 12, _METHOD_BUFFERED, _FILE_ANY_ACCESS)   # 0x220030
# usbprint.h: USBPRINT_IOCTL_INDEX + 13 — IEEE 1284 DEVICE ID ('MFG:EPSON;…;MDL:L8050 Series;…'). [USB 진단] 의 기종 확인
IOCTL_USBPRINT_GET_1284_ID = _ctl_code(_FILE_DEVICE_UNKNOWN, 13, _METHOD_BUFFERED, _FILE_ANY_ACCESS)      # 0x220034
_DEVICE_ID_SIZE = 1024

# IEEE 1284 상태 바이트 (USB 프린터 클래스 GET_PORT_STATUS 와 같다)
LPT_PAPER_EMPTY = 0x20
LPT_SELECT = 0x10
LPT_NOT_ERROR = 0x08        # 0 이면 오류

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x1
_FILE_SHARE_WRITE = 0x2
_OPEN_EXISTING = 3
_FILE_FLAG_OVERLAPPED = 0x40000000   # 1.0.3 — 답하지 않는 요청을 시간이 지나면 거둘 수 있게 (CancelIoEx)
_INVALID_HANDLE = ctypes.c_void_p(-1).value   # INVALID_HANDLE_VALUE — 64비트에서 0xFFFFFFFFFFFFFFFF (c_void_p 반환과 같은 모양)
_ERROR_IO_PENDING = 997
_WAIT_OBJECT_0 = 0

LPT_IOCTL_WAIT = 2.5        # 상태 요청 하나를 기다리는 시간 — 넘으면 취소한다 (1.0.3)
_CANCEL_WAIT = 0.5          # 취소한 요청이 끝나기를 기다리는 시간
#: 조회 전체 — 장치가 답하지 않아도 인쇄 확인이 멈추지 않게. 1.0.3: 3 → 8초 — 1.0.2 는 3초를 넘긴 조회의 답을 버려, 늘 3초보다
#: 조금 늦게 답하는 장치면 한 번도 읽지 못한 채 기록도 남지 않았다. 요청마다 시간 제한(LPT_IOCTL_WAIT)이 있어 여기까지 가는 일은 드물다
LPT_READ_TIMEOUT = 8.0


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),     # Windows ULONG (32비트) — 맥 시험에서도 16바이트
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def port_name(base_name, port_number):
    """usbmon 포트 이름 규칙: 기본 이름 + 3자리 번호 (USB005)."""
    return f"{base_name or 'USB'}{int(port_number):03d}".upper()


def is_disconnected(printer_ports, presence):
    """프린터의 포트가 'USB 인쇄 포트인데 지금 꽂혀 있지 않음'으로 확인되면 True.

    printer_ports: 스풀러의 pPortName (프린터 풀링이면 쉼표로 여러 개).
    presence: usb_port_presence() 결과.
    USB 포트가 아니거나(가상·네트워크 프린터) 조회에 실패해 판단할 수 없으면 False —
    그때는 호출자가 스풀러 상태를 그대로 쓴다.
    """
    ports = [p.strip().upper() for p in (printer_ports or "").split(",") if p.strip()]
    if not ports:
        return False
    return all(presence.get(p) is False for p in ports)


def _load_cfgmgr():
    cfgmgr = ctypes.WinDLL("cfgmgr32")
    cfgmgr.CM_Get_Device_Interface_List_SizeW.argtypes = [
        ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(_Guid), ctypes.c_wchar_p, ctypes.c_ulong]
    cfgmgr.CM_Get_Device_Interface_List_SizeW.restype = ctypes.c_ulong
    cfgmgr.CM_Get_Device_Interface_ListW.argtypes = [
        ctypes.POINTER(_Guid), ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
    cfgmgr.CM_Get_Device_Interface_ListW.restype = ctypes.c_ulong
    cfgmgr.CM_Open_Device_Interface_KeyW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.c_ulong]
    cfgmgr.CM_Open_Device_Interface_KeyW.restype = ctypes.c_ulong
    return cfgmgr


def _interface_paths(cfgmgr, guid, flags):
    """USBPRINT 장치 인터페이스 경로 목록. 조회 실패 시 None."""
    for _ in range(3):      # 크기 조회와 목록 조회 사이에 장치가 꽂히면 버퍼가 모자랄 수 있다
        size = ctypes.c_ulong(0)
        if cfgmgr.CM_Get_Device_Interface_List_SizeW(
                ctypes.byref(size), ctypes.byref(guid), None, flags) != _CR_SUCCESS:
            return None
        buf = ctypes.create_unicode_buffer(size.value)
        ret = cfgmgr.CM_Get_Device_Interface_ListW(ctypes.byref(guid), None, buf, size, flags)
        if ret == _CR_SUCCESS:
            return [p for p in buf[:size.value].split("\0") if p]
        if ret != _CR_BUFFER_SMALL:
            return None
    return None


def _interface_port(cfgmgr, path):
    """장치 인터페이스에 usbmon이 기록해 둔 포트 이름 (USB005). 없으면 None."""
    import winreg
    hkey = ctypes.c_void_p()
    if cfgmgr.CM_Open_Device_Interface_KeyW(
            path, _KEY_QUERY_VALUE, _REG_DISPOSITION_OPEN_EXISTING,
            ctypes.byref(hkey), 0) != _CR_SUCCESS or not hkey.value:
        return None
    try:
        number, _ = winreg.QueryValueEx(hkey.value, "Port Number")
        try:
            base, _ = winreg.QueryValueEx(hkey.value, "Base Name")
        except OSError:
            base = "USB"
        return port_name(base, number)
    except (OSError, TypeError, ValueError):
        return None
    finally:
        winreg.CloseKey(hkey.value)


def warn_once(log, key, message, *args):
    """같은 일(key)은 처음 한 번만 WARNING — [자세히 보기] · server.log 에 보이게. 되풀이되면 debug 로만 (10초마다 같은 줄이 쌓이지 않게).
    처음이면 True."""
    with _warned_lock:
        first = key not in _warned
        _warned.add(key)
    (log.warning if first else log.debug)(message, *args)
    return first


_warned = set()
_warned_lock = threading.Lock()


def _exc_text(e):
    return f"{type(e).__name__}: {e}"


def usb_port_presence():
    """{포트 이름: 지금 꽂혀 있는지} — USB 인쇄 장치가 만든 포트 전부 (뽑힌 것 포함).

    비Windows이거나 조회에 실패하면 {} — is_disconnected가 '판단 불가'로 취급한다.
    """
    if os.name != "nt":
        return {}
    try:
        cfgmgr = _load_cfgmgr()
        guid = _Guid.from_buffer_copy(uuid.UUID(USBPRINT_INTERFACE_GUID).bytes_le)
        known = _interface_paths(cfgmgr, guid, _CM_LIST_ALL_DEVICES)
        present = _interface_paths(cfgmgr, guid, _CM_LIST_PRESENT)
        if known is None or present is None:
            return {}
        presence = {}
        for paths, plugged in ((known, False), (present, True)):
            for path in paths:
                port = _interface_port(cfgmgr, path)
                if port:
                    presence[port] = presence.get(port, False) or plugged
        return presence
    except Exception as e:
        warn_once(logger, ("presence", _exc_text(e)), "USB 포트 연결 여부 조회 실패: %s", _exc_text(e))
        return {}


# -- IEEE 1284 상태 바이트 (1.0.2) --------------------------------------------------

def describe_lpt_status(byte):
    """상태 바이트를 사람이 읽는 글로 — '용지 없음 · 선택됨 · 오류 아님'."""
    return " · ".join((
        "용지 없음" if byte & LPT_PAPER_EMPTY else "용지 있음",
        "선택됨" if byte & LPT_SELECT else "선택 안 됨",
        "오류 아님" if byte & LPT_NOT_ERROR else "오류",
    ))


#: 윈도우 오류 번호 → 쉬운 말 ([USB 진단] 줄). 없는 번호는 윈도우 글(FormatError)이나 번호만
_ERROR_TEXTS = {
    1: "지원하지 않는 기능", 2: "장치 경로 없음", 3: "경로 없음", 5: "액세스 거부", 6: "잘못된 핸들",
    21: "장치 준비 안 됨", 22: "장치가 명령을 모름", 23: "데이터 오류", 31: "장치가 작동하지 않음",
    32: "다른 프로그램이 쓰는 중", 50: "지원하지 않는 요청", 87: "잘못된 매개변수", 121: "장치 시간 초과",
    122: "받을 칸이 작음", 123: "경로 형식이 틀림", 170: "사용 중", 995: "취소됨", 1167: "장치가 연결되지 않음",
}


def error_text(code):
    """예: '오류 5(액세스 거부)'."""
    code = int(code or 0)
    text = _ERROR_TEXTS.get(code)
    if text is None and os.name == "nt":
        try:
            text = ctypes.FormatError(code).strip().rstrip(".")
        except Exception:
            text = None
    return f"오류 {code}({text})" if text else f"오류 {code}"


def device_path(path):
    r"""CreateFileW 에 넘길 장치 경로. cfgmgr32 는 '\\?\USB#VID_…#{GUID}' 처럼 \\?\ 를 붙여 주지만, 커널 모양(\??\)이나
    맨 이름이 오면 \\?\ 로 맞춘다."""
    p = str(path or "").strip()
    if p.startswith("\\\\?\\") or p.startswith("\\\\.\\"):
        return p
    if p.startswith("\\??\\"):
        return "\\\\?\\" + p[4:]
    return "\\\\?\\" + p.lstrip("\\")


def short_path(path):
    r"""기록에 보일 짧은 경로 — '\\?\USB#VID_04B8&PID_1186#…' (뒤의 일련번호 · GUID 는 줄인다)."""
    parts = str(path or "").split("#")
    return "#".join(parts[:2]) + ("#…" if len(parts) > 2 else "")


class _Overlapped(ctypes.Structure):
    """minwinbase.h OVERLAPPED — 64비트 32바이트 (ULONG_PTR 둘 · DWORD 둘(포인터와 겹침) · HANDLE)."""
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


class _Kernel32:
    """kernel32 함수들 — 인자 · 반환 형을 64비트에 맞게 정해 둔다 (HANDLE · 포인터 = c_void_p, DWORD = 32비트).
    last_error: 바로 앞 호출의 GetLastError (use_last_error — 파이썬 자신의 호출이 덮어쓰지 않는 사본)."""

    def __init__(self):
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, dword, ptr, bool_ = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int
        self.CreateFileW = k.CreateFileW
        self.CreateFileW.argtypes = [ctypes.c_wchar_p, dword, dword, ptr, dword, dword, handle]
        self.CreateFileW.restype = handle
        self.DeviceIoControl = k.DeviceIoControl
        self.DeviceIoControl.argtypes = [handle, dword, ptr, dword, ptr, dword, ctypes.POINTER(dword), ptr]
        self.DeviceIoControl.restype = bool_
        self.GetOverlappedResult = k.GetOverlappedResult
        self.GetOverlappedResult.argtypes = [handle, ptr, ctypes.POINTER(dword), bool_]
        self.GetOverlappedResult.restype = bool_
        self.CancelIoEx = k.CancelIoEx
        self.CancelIoEx.argtypes = [handle, ptr]
        self.CancelIoEx.restype = bool_
        self.CreateEventW = k.CreateEventW
        self.CreateEventW.argtypes = [ptr, bool_, bool_, ctypes.c_wchar_p]
        self.CreateEventW.restype = handle
        self.WaitForSingleObject = k.WaitForSingleObject
        self.WaitForSingleObject.argtypes = [handle, dword]
        self.WaitForSingleObject.restype = dword
        self.CloseHandle = k.CloseHandle
        self.CloseHandle.argtypes = [handle]
        self.CloseHandle.restype = bool_
        self.last_error = ctypes.get_last_error


def _load_kernel32():
    return _Kernel32()


def _last_error(kernel32):
    try:
        return int(kernel32.last_error())
    except Exception:
        return 0


#: 취소해도 드라이버가 끝내지 않은 요청 [(장치 경로, OVERLAPPED, 받을 칸, 받은 길이, 이벤트)] — 드라이버가 나중에 끝내며 써도
#: 풀린 메모리가 아니게 끝날 때까지 잡아 둔다(개수로 잘라 버리지 않는다). 그 장치에는 끝날 때까지 다시 묻지 않는다 —
#: 멈춘 장치에 10초마다 새 요청 · 이벤트를 쌓지 않게 (그래서 장치 수만큼만 남는다)
_abandoned = []
_abandoned_lock = threading.Lock()


def _sweep_abandoned(kernel32):
    """끝난 버린 요청을 놓아 준다(이벤트를 닫는다). 아직 끝나지 않은 장치 경로들을 돌려준다."""
    with _abandoned_lock:
        keep = []
        for entry in _abandoned:
            try:
                done = kernel32.WaitForSingleObject(entry[4], 0) == _WAIT_OBJECT_0
            except Exception:
                done = False
            if not done:
                keep.append(entry)
                continue
            try:
                kernel32.CloseHandle(entry[4])
            except Exception:
                pass
        _abandoned[:] = keep
        return {entry[0] for entry in keep}


def _ioctl(kernel32, handle, code, outsize, wait, owner=""):
    """연 핸들(겹친 I/O)에 출력만 있는 IOCTL 을 보내고 wait 초까지만 기다린다. (받은 bytes 또는 None, 못 받은 까닭 글).

    1.0.2 는 동기 핸들로 보냈다 — 장치가 늦게 답하면 그 스레드가 핸들을 쥔 채 멈추고, 3초 시간 제한에 걸린 조회는 결과를 버린 채
    소리 없이 {} 였다. 이제 시간이 지나면 CancelIoEx 로 거두고 핸들을 닫는다. (제때 답하는 장치는 그대로 — 현장 1.0.2 의 엡손
    L8050 은 용지 없이 인쇄하자 18초 뒤 0x30 을 읽어 경고했다. usbprint 가 요청을 안에서 동기로 끝내면 DeviceIoControl 이 바로 끝난다)"""
    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        return None, f"요청 준비 실패 — {error_text(_last_error(kernel32))}"
    ov = _Overlapped()
    ov.hEvent = event
    buf = (ctypes.c_ubyte * outsize)()
    got = ctypes.c_uint32(0)
    keep_event = False
    try:
        ok = kernel32.DeviceIoControl(handle, code, None, 0, buf, outsize, ctypes.byref(got), ctypes.byref(ov))
        if not ok:
            err = _last_error(kernel32)
            if err != _ERROR_IO_PENDING:
                return None, f"요청 {error_text(err)}"
            if kernel32.WaitForSingleObject(event, int(wait * 1000)) != _WAIT_OBJECT_0:
                kernel32.CancelIoEx(handle, ctypes.byref(ov))
                if kernel32.WaitForSingleObject(event, int(_CANCEL_WAIT * 1000)) != _WAIT_OBJECT_0:
                    keep_event = True   # 드라이버가 아직 쥐고 있다 — 메모리 · 이벤트를 풀지 않는다 (_sweep_abandoned 가 나중에)
                    with _abandoned_lock:
                        _abandoned.append((owner, ov, buf, got, event))
                return None, f"{wait:g}초 안에 답 없음"
        if not kernel32.GetOverlappedResult(handle, ctypes.byref(ov), ctypes.byref(got), False):
            return None, f"요청 {error_text(_last_error(kernel32))}"
        if got.value < 1:
            return None, "답이 비어 있음"
        return bytes(buf[:min(got.value, outsize)]), ""
    finally:
        if not keep_event:
            kernel32.CloseHandle(event)


def parse_device_id(raw):
    """IEEE 1284 DEVICE ID → {"MFG": "EPSON", "MDL": "L8050 Series", …}. 앞 두 바이트가 길이(빅엔디언)면 뗀다
    (usbprint 는 USB 클래스 요청의 답을 그대로 줄 때가 있다)."""
    if not raw:
        return {}
    if len(raw) >= 2 and int.from_bytes(raw[:2], "big") in range(2, len(raw) + 3) and not chr(raw[0]).isalpha():
        raw = raw[2:]
    out = {}
    for item in raw.decode("ascii", "replace").replace("\x00", "").split(";"):
        key, sep, value = item.partition(":")
        if sep and key.strip():
            out[key.strip().upper()] = value.strip()
    return out


def describe_device_id(fields):
    """'EPSON L8050 Series' — 진단 줄의 기종 확인. 없으면 ""."""
    mfg = fields.get("MFG") or fields.get("MANUFACTURER") or ""
    mdl = fields.get("MDL") or fields.get("MODEL") or ""
    return " ".join(x for x in (mfg, mdl) if x)


def read_lpt_detail(kernel32, path, wait=None, with_id=False):
    """USBPRINT 인터페이스 경로를 잠깐 열어 상태 바이트를 받는다. (바이트 0~255 또는 None, 못 읽은 까닭 글 또는 "", 기종 글).

    먼저 접근 권한 0 으로(가장 덜 끼어든다), 안 되면 읽기 · 쓰기로 연다. 스풀러가 인쇄 중이라 열리지 않거나 IOCTL 이 실패하면
    None — 다시 시도하지 않는다. 장치가 답하지 않으면(시간 초과) 다른 권한으로 다시 열지 않는다. 연 핸들은 바로 닫는다.
    with_id: 같은 핸들로 IEEE 1284 DEVICE ID 도 묻는다 ([USB 진단] 의 기종 — 'EPSON L8050 Series'). 못 받으면 "".
    까닭 예: '상태 읽기 실패 — 열기 오류 5(액세스 거부)', '상태 읽기 실패 — 요청 오류 1(지원하지 않는 기능)'.
    """
    wait = LPT_IOCTL_WAIT if wait is None else wait
    path = device_path(path)
    if path in _sweep_abandoned(kernel32):
        return None, "상태 읽기 실패 — 앞선 요청이 아직 끝나지 않음 (장치가 답하지 않음, 끝나면 다시 묻습니다)", ""
    open_errors, ioctl_errors = [], []
    model = ""
    for access in (0, _GENERIC_READ | _GENERIC_WRITE):
        try:
            handle = kernel32.CreateFileW(path, access, _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                                          _OPEN_EXISTING, _FILE_FLAG_OVERLAPPED, None)
            code = _last_error(kernel32)
        except Exception as e:
            open_errors.append(_exc_text(e))
            continue
        if not handle or handle == _INVALID_HANDLE:
            open_errors.append(error_text(code))
            continue
        try:
            data, why = _ioctl(kernel32, handle, IOCTL_USBPRINT_GET_LPT_STATUS, 1, wait, path)
            if with_id and not model and "답 없음" not in why:
                raw, _ = _ioctl(kernel32, handle, IOCTL_USBPRINT_GET_1284_ID, _DEVICE_ID_SIZE, wait, path)
                model = describe_device_id(parse_device_id(raw))
        except Exception as e:
            data, why = None, f"요청 중 {_exc_text(e)}"
        finally:
            kernel32.CloseHandle(handle)
        if data:
            return data[0], "", model
        ioctl_errors.append(why)
        if "답 없음" in why:
            break
    if ioctl_errors:
        return None, "상태 읽기 실패 — " + " / ".join(dict.fromkeys(ioctl_errors)), model
    return None, "상태 읽기 실패 — 열기 " + " / ".join(dict.fromkeys(open_errors or ["못 함"])), model


def read_lpt_status(kernel32, path):
    """read_lpt_detail 의 바이트만 — 못 받으면 None."""
    return read_lpt_detail(kernel32, path)[0]


def _read_port_details(ports, with_id=False):
    """{포트: {"path": 인터페이스 경로, "byte": 상태 바이트 또는 None, "error": 못 읽은 까닭, "model": 기종}} — 지금 꽂혀 있는
    USB 인쇄 장치 중 ports(None 이면 전부)의 것. 장치 목록을 못 읽으면 None."""
    cfgmgr = _load_cfgmgr()
    kernel32 = _load_kernel32()
    guid = _Guid.from_buffer_copy(uuid.UUID(USBPRINT_INTERFACE_GUID).bytes_le)
    present = _interface_paths(cfgmgr, guid, _CM_LIST_PRESENT)
    if present is None:
        return None
    wanted = None if ports is None else {p.strip().upper() for p in ports if p and p.strip()}
    out = {}
    for path in present:
        port = _interface_port(cfgmgr, path)
        if not port or (wanted is not None and port not in wanted):
            continue
        if out.get(port, {}).get("byte") is not None:
            continue
        try:
            byte, why, model = read_lpt_detail(kernel32, path, with_id=with_id)
        except Exception as e:
            warn_once(logger, ("lpt", _exc_text(e)), "USB 프린터 상태 바이트를 읽다 오류: %s", _exc_text(e))
            byte, why, model = None, f"상태 읽기 실패 — {_exc_text(e)}", ""
        out[port] = {"path": path, "byte": byte, "error": why, "model": model}
    return out


def _read_port_status(ports):
    details = _read_port_details(ports)
    if details is None:
        return {}
    return {port: d["byte"] for port, d in details.items()}


_lpt_reading = threading.Lock()


def _run_limited(read, ports, timeout):
    """read(ports) 를 뒤 스레드에서 timeout 초까지만 기다린다. (결과 또는 None, 못 한 까닭 글).

    장치가 답하지 않아 그 조회가 끝나지 않으면, 끝날 때까지 다음 조회는 하지 않는다 (멈춘 장치를 여러 번 두드리지 않게).
    예외 · 시간 초과는 처음 한 번 WARNING (1.0.2 는 debug 로만 남겨 현장 기록에 아무것도 보이지 않았다)."""
    if not _lpt_reading.acquire(blocking=False):
        logger.debug("USB 프린터 상태 — 앞선 조회가 아직 끝나지 않아 묻지 않습니다")
        return None, "앞선 조회가 아직 끝나지 않음 (장치가 답하지 않는 듯)"
    box = {}
    began = time.monotonic()

    def work():
        try:
            box["result"] = read(ports)
        except Exception as e:
            box["error"] = _exc_text(e)
            warn_once(logger, ("read", box["error"]), "USB 프린터 상태 조회 중 오류: %s", box["error"])
        finally:
            took = time.monotonic() - began
            if took > timeout:   # 기다리다 버린 조회 — 얼마나 걸렸는지 한 번은 보이게
                warn_once(logger, ("slow",), "USB 프린터 상태 조회가 %.1f초 걸려 기다리는 시간(%g초)을 넘겼습니다 — 그 답은 쓰지 "
                          "못했습니다", took, timeout)
            _lpt_reading.release()

    worker = threading.Thread(target=work, daemon=True, name="usb-lpt-status")
    try:
        worker.start()
    except RuntimeError as e:   # 스레드를 못 만들었다 — 잠금을 풀어 두지 않으면 다시는 묻지 못한다
        _lpt_reading.release()
        warn_once(logger, ("thread", str(e)), "USB 프린터 상태 조회 스레드를 못 만들었습니다: %s", e)
        return None, "조회 스레드를 못 만듦"
    worker.join(timeout)
    if "result" in box:
        return box["result"], ""
    if "error" in box:
        return None, f"조회 중 오류 — {box['error']}"
    warn_once(logger, ("timeout",), "USB 프린터 상태 조회가 %g초 안에 끝나지 않았습니다 — 끝날 때까지 다시 묻지 않습니다 "
              "(인쇄와는 상관없음)", timeout)
    return None, f"{timeout:g}초 안에 끝나지 않음"


def usb_port_status(ports=None, timeout=LPT_READ_TIMEOUT):
    """{포트 이름: 상태 바이트 또는 None(못 읽음)} — 지금 꽂혀 있는 USB 인쇄 포트. ports 를 주면 그 포트만 연다.

    비Windows이거나 조회에 실패하면 {}. 장치가 timeout 안에 답하지 않으면 {} 로 돌아오고, 그 조회가 끝날 때까지
    다음 조회는 하지 않는다 (멈춘 장치를 여러 번 두드리지 않게).
    """
    if os.name != "nt":
        return {}
    result, _ = _run_limited(_read_port_status, ports, timeout)
    return result or {}


def usb_port_diagnose(ports=None, timeout=LPT_READ_TIMEOUT):
    """[USB 진단] 용 — {"ports": {포트: {"path", "byte", "error"}}, "error": 조회 자체를 못 한 까닭 또는 ""}.
    꽂힌 USB 인쇄 장치 가운데 그 포트가 없으면 ports 에 그 포트가 없다 ('USB 장치 못 찾음'). usb_port_status 와 같은 잠금 · 시간 제한."""
    if os.name != "nt":
        return {"ports": {}, "error": "윈도우가 아님"}
    result, why = _run_limited(lambda p: _read_port_details(p, with_id=True), ports, timeout)
    if result is None and not why:
        why = "USB 인쇄 장치 목록을 읽지 못함 (cfgmgr32)"
    return {"ports": result or {}, "error": why}
