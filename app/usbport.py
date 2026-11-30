# -*- coding: utf-8 -*-
"""USB 프린터 포트의 실제 연결 여부 조회.

Windows 스풀러는 USB 프린터를 뽑아도 인쇄 큐를 남기고, 상태(Status)도 0(정상)으로 두는
드라이버가 많다 — 스풀러만 보면 꽂혀 있지 않은 프린터가 '준비됨'으로 보인다.
그래서 USB 포트 모니터(usbmon)가 포트(USB001…)를 만들 때 쓰는 USBPRINT 장치 인터페이스를
PnP 관리자(cfgmgr32)에 직접 물어 "지금 꽂혀 있는가"를 판정한다.

또 같은 인터페이스를 잠깐 열어 프린터에 IEEE 1284 상태 바이트(용지 없음 · 선택됨 · 오류 아님)를 직접 묻는다
(IOCTL_USBPRINT_GET_LPT_STATUS, 1.0.2). 엡손 등은 용지 없음을 윈도우에 알리지 않아 스풀러로는 모르기 때문이다.
기종에 따라 이 바이트가 늘 같은 값일 수 있어 판정은 app/printwatch.py 가 보수적으로 한다.

표준 라이브러리(ctypes·winreg)만 사용한다. 비Windows에서는 빈 결과를 돌려준다.
"""
import ctypes
import logging
import os
import threading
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

# IEEE 1284 상태 바이트 (USB 프린터 클래스 GET_PORT_STATUS 와 같다)
LPT_PAPER_EMPTY = 0x20
LPT_SELECT = 0x10
LPT_NOT_ERROR = 0x08        # 0 이면 오류

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x1
_FILE_SHARE_WRITE = 0x2
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value

LPT_READ_TIMEOUT = 3.0      # 장치가 답하지 않아도 인쇄 확인이 멈추지 않게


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
        logger.debug("USB 포트 연결 여부 조회 실패: %s", e)
        return {}


# -- IEEE 1284 상태 바이트 (1.0.2) --------------------------------------------------

def describe_lpt_status(byte):
    """상태 바이트를 사람이 읽는 글로 — '용지 없음 · 선택됨 · 오류 아님'."""
    return " · ".join((
        "용지 없음" if byte & LPT_PAPER_EMPTY else "용지 있음",
        "선택됨" if byte & LPT_SELECT else "선택 안 됨",
        "오류 아님" if byte & LPT_NOT_ERROR else "오류",
    ))


def _load_kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
                              ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    k.CreateFileW.restype = ctypes.c_void_p
    k.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                  ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
    k.DeviceIoControl.restype = ctypes.c_int
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    k.CloseHandle.restype = ctypes.c_int
    return k


def read_lpt_status(kernel32, path):
    """USBPRINT 인터페이스 경로를 잠깐 열어 상태 바이트(0~255)를 받는다. 못 받으면 None.

    먼저 접근 권한 0 으로(가장 덜 끼어든다), 안 되면 읽기 · 쓰기로 연다. 스풀러가 인쇄 중이라 열리지 않거나
    IOCTL 이 실패하면 None — 기다리거나 다시 시도하지 않는다. 연 핸들은 바로 닫는다.
    """
    for access in (0, _GENERIC_READ | _GENERIC_WRITE):
        try:
            handle = kernel32.CreateFileW(path, access, _FILE_SHARE_READ | _FILE_SHARE_WRITE, None,
                                          _OPEN_EXISTING, 0, None)
        except Exception:
            continue
        if not handle or handle == _INVALID_HANDLE:
            continue
        try:
            buf = (ctypes.c_ubyte * 1)()
            got = ctypes.c_ulong(0)
            if kernel32.DeviceIoControl(handle, IOCTL_USBPRINT_GET_LPT_STATUS, None, 0,
                                        buf, 1, ctypes.byref(got), None) and got.value >= 1:
                return int(buf[0])
        except Exception:
            pass
        finally:
            kernel32.CloseHandle(handle)
    return None


def _read_port_status(ports):
    cfgmgr = _load_cfgmgr()
    kernel32 = _load_kernel32()
    guid = _Guid.from_buffer_copy(uuid.UUID(USBPRINT_INTERFACE_GUID).bytes_le)
    present = _interface_paths(cfgmgr, guid, _CM_LIST_PRESENT)
    if present is None:
        return {}
    wanted = None if ports is None else {p.strip().upper() for p in ports if p and p.strip()}
    status = {}
    for path in present:
        port = _interface_port(cfgmgr, path)
        if not port or (wanted is not None and port not in wanted):
            continue
        if status.get(port) is None:
            status[port] = read_lpt_status(kernel32, path)
    return status


_lpt_reading = threading.Lock()


def usb_port_status(ports=None, timeout=LPT_READ_TIMEOUT):
    """{포트 이름: 상태 바이트 또는 None(못 읽음)} — 지금 꽂혀 있는 USB 인쇄 포트. ports 를 주면 그 포트만 연다.

    비Windows이거나 조회에 실패하면 {}. 장치가 timeout 안에 답하지 않으면 {} 로 돌아오고, 그 조회가 끝날 때까지
    다음 조회는 하지 않는다 (멈춘 장치를 여러 번 두드리지 않게).
    """
    if os.name != "nt":
        return {}
    if not _lpt_reading.acquire(blocking=False):
        return {}
    box = {}

    def work():
        try:
            box["status"] = _read_port_status(ports)
        except Exception as e:
            logger.debug("USB 프린터 상태 바이트 조회 실패: %s", e)
        finally:
            _lpt_reading.release()

    worker = threading.Thread(target=work, daemon=True, name="usb-lpt-status")
    try:
        worker.start()
    except RuntimeError as e:   # 스레드를 못 만들었다 — 잠금을 풀어 두지 않으면 다시는 묻지 못한다
        _lpt_reading.release()
        logger.debug("USB 프린터 상태 바이트 조회 스레드를 못 만들었습니다: %s", e)
        return {}
    worker.join(timeout)
    return box.get("status", {})
