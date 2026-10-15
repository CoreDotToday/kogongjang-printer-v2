# -*- coding: utf-8 -*-
"""USB 프린터 포트의 실제 연결 여부 조회.

Windows 스풀러는 USB 프린터를 뽑아도 인쇄 큐를 남기고, 상태(Status)도 0(정상)으로 두는
드라이버가 많다 — 스풀러만 보면 꽂혀 있지 않은 프린터가 '준비됨'으로 보인다.
그래서 USB 포트 모니터(usbmon)가 포트(USB001…)를 만들 때 쓰는 USBPRINT 장치 인터페이스를
PnP 관리자(cfgmgr32)에 직접 물어 "지금 꽂혀 있는가"를 판정한다.

표준 라이브러리(ctypes·winreg)만 사용한다. 비Windows에서는 빈 결과를 돌려준다.
"""
import ctypes
import logging
import os
import uuid

logger = logging.getLogger(__name__)

USBPRINT_INTERFACE_GUID = "{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"   # GUID_DEVINTERFACE_USBPRINT

_CM_LIST_PRESENT = 0x0          # CM_GET_DEVICE_INTERFACE_LIST_PRESENT
_CM_LIST_ALL_DEVICES = 0x1      # CM_GET_DEVICE_INTERFACE_LIST_ALL_DEVICES — 뽑힌 장치 포함
_CR_SUCCESS = 0x0
_CR_BUFFER_SMALL = 0x1A
_KEY_QUERY_VALUE = 0x0001
_REG_DISPOSITION_OPEN_EXISTING = 0x1


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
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
