# -*- coding: utf-8 -*-
"""usbport 모듈 — USB 프린터 포트의 연결 여부 판정 (판정 로직은 순수 함수라 어디서든 테스트 가능)."""
import os
import re
import unittest
from unittest import mock

from app import usbport


class PortNameTest(unittest.TestCase):
    def test_zero_padded_three_digits(self):
        self.assertEqual(usbport.port_name("USB", 5), "USB005")
        self.assertEqual(usbport.port_name("USB", 12), "USB012")

    def test_missing_base_name_defaults_to_usb(self):
        self.assertEqual(usbport.port_name(None, 1), "USB001")


class IsDisconnectedTest(unittest.TestCase):
    PRESENCE = {"USB001": False, "USB005": True}

    def test_unplugged_usb_port(self):
        self.assertTrue(usbport.is_disconnected("USB001", self.PRESENCE))

    def test_plugged_usb_port(self):
        self.assertFalse(usbport.is_disconnected("USB005", self.PRESENCE))

    def test_port_name_is_case_insensitive(self):
        self.assertTrue(usbport.is_disconnected("usb001", self.PRESENCE))

    def test_non_usb_ports_are_not_judged(self):
        """가상·네트워크 프린터는 판단하지 않는다 — 스풀러 상태를 그대로 쓴다."""
        for port in ("PORTPROMPT:", "nul:", "IP_192.168.0.10", "WSD-1234", "USB009"):
            self.assertFalse(usbport.is_disconnected(port, self.PRESENCE), port)

    def test_empty_port(self):
        self.assertFalse(usbport.is_disconnected("", self.PRESENCE))
        self.assertFalse(usbport.is_disconnected(None, self.PRESENCE))

    def test_pooled_ports_need_all_unplugged(self):
        """프린터 풀링(쉼표로 여러 포트) — 하나라도 꽂혀 있으면 미연결이 아니다."""
        self.assertFalse(usbport.is_disconnected("USB001, USB005", self.PRESENCE))
        self.assertTrue(usbport.is_disconnected("USB001,USB001", self.PRESENCE))

    def test_lookup_failure_means_not_judged(self):
        """조회 실패({})면 꽂혀 있는 프린터를 미연결로 오판하지 않는다."""
        self.assertFalse(usbport.is_disconnected("USB001", {}))


class UsbPortPresenceTest(unittest.TestCase):
    def test_non_windows_returns_empty(self):
        with mock.patch.object(usbport.os, "name", "posix"):
            self.assertEqual(usbport.usb_port_presence(), {})

    @unittest.skipUnless(os.name == "nt", "Windows 전용 — cfgmgr32")
    def test_list_failure_returns_empty(self):
        """목록 조회가 한쪽이라도 실패하면 전부 '미연결'로 만들지 않고 판단을 포기한다."""
        with mock.patch.object(usbport, "_interface_paths", side_effect=[["x"], None]):
            self.assertEqual(usbport.usb_port_presence(), {})

    @unittest.skipUnless(os.name == "nt", "Windows 전용 — cfgmgr32")
    def test_present_overrides_known(self):
        with mock.patch.object(usbport, "_interface_paths", side_effect=[["a", "b"], ["b"]]), \
             mock.patch.object(usbport, "_interface_port",
                               side_effect=lambda cfgmgr, path: {"a": "USB001", "b": "USB005"}[path]):
            self.assertEqual(usbport.usb_port_presence(), {"USB001": False, "USB005": True})

    @unittest.skipUnless(os.name == "nt", "Windows 전용 — cfgmgr32")
    def test_real_query_shape(self):
        """실제 PnP 조회 — 프린터가 없어도 예외 없이 {포트 이름: bool} 형태여야 한다."""
        presence = usbport.usb_port_presence()
        self.assertIsInstance(presence, dict)
        for port, plugged in presence.items():
            self.assertRegex(port, re.compile(r"^[A-Z]+\d{3,}$"))
            self.assertIsInstance(plugged, bool)


class FakeKernel32:
    """CreateFileW · DeviceIoControl · CloseHandle 흉내. opens: 접근 권한 → 핸들(None 이면 열기 실패)."""

    def __init__(self, opens, byte=0x18, ioctl_ok=True, returned=1):
        self.opens = opens
        self.byte = byte
        self.ioctl_ok = ioctl_ok
        self.returned = returned
        self.calls = []
        self.closed = []

    def CreateFileW(self, path, access, share, security, disposition, flags, template):
        self.calls.append(("open", path, access, share, disposition))
        return self.opens.get(access)

    def DeviceIoControl(self, handle, code, inbuf, insize, outbuf, outsize, returned, overlapped):
        self.calls.append(("ioctl", handle, code, outsize))
        if not self.ioctl_ok:
            return 0
        outbuf[0] = self.byte
        returned._obj.value = self.returned
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1


RW = 0x80000000 | 0x40000000


class LptStatusTest(unittest.TestCase):
    def test_ioctl_code(self):
        """CTL_CODE(FILE_DEVICE_UNKNOWN, 12, METHOD_BUFFERED, FILE_ANY_ACCESS)."""
        self.assertEqual(usbport.IOCTL_USBPRINT_GET_LPT_STATUS, 0x220030)
        self.assertEqual((usbport.LPT_PAPER_EMPTY, usbport.LPT_SELECT, usbport.LPT_NOT_ERROR), (0x20, 0x10, 0x08))

    def test_describe(self):
        self.assertEqual(usbport.describe_lpt_status(0x18), "용지 있음 · 선택됨 · 오류 아님")
        self.assertEqual(usbport.describe_lpt_status(0x38), "용지 없음 · 선택됨 · 오류 아님")
        self.assertEqual(usbport.describe_lpt_status(0x20), "용지 없음 · 선택 안 됨 · 오류")

    def test_reads_one_byte_and_closes_at_once(self):
        k = FakeKernel32({0: 11}, byte=0x38)
        self.assertEqual(usbport.read_lpt_status(k, r"\\?\usb#vid_04b8"), 0x38)
        self.assertEqual(k.calls[0], ("open", r"\\?\usb#vid_04b8", 0, 0x3, 3))   # 공유 읽기|쓰기 · OPEN_EXISTING
        self.assertEqual(k.calls[1], ("ioctl", 11, 0x220030, 1))
        self.assertEqual(k.closed, [11])

    def test_falls_back_to_read_write_access(self):
        k = FakeKernel32({0: usbport._INVALID_HANDLE, RW: 12}, byte=0x18)
        self.assertEqual(usbport.read_lpt_status(k, "p"), 0x18)
        self.assertEqual([c[2] for c in k.calls if c[0] == "open"], [0, RW])
        self.assertEqual(k.closed, [12])

    def test_open_failure_is_none(self):
        """스풀러가 쓰는 중이라 열리지 않으면 None — 기다리지 않는다."""
        for handle in (None, usbport._INVALID_HANDLE):
            k = FakeKernel32({0: handle, RW: handle})
            self.assertIsNone(usbport.read_lpt_status(k, "p"))
            self.assertEqual(k.closed, [])
            self.assertFalse([c for c in k.calls if c[0] == "ioctl"])

    def test_ioctl_failure_is_none_and_handles_are_closed(self):
        k = FakeKernel32({0: 11, RW: 12}, ioctl_ok=False)
        self.assertIsNone(usbport.read_lpt_status(k, "p"))
        self.assertEqual(k.closed, [11, 12])
        k = FakeKernel32({0: 11, RW: 12}, returned=0)      # 성공이라면서 한 바이트도 안 줌
        self.assertIsNone(usbport.read_lpt_status(k, "p"))

    def test_read_port_status_maps_ports_and_opens_only_wanted(self):
        k = FakeKernel32({0: 11}, byte=0x38)
        ports = {"a": "USB001", "b": "USB002", "c": None}
        with mock.patch.object(usbport, "_load_cfgmgr", return_value=object()), \
             mock.patch.object(usbport, "_load_kernel32", return_value=k), \
             mock.patch.object(usbport, "_interface_paths", return_value=["a", "b", "c"]), \
             mock.patch.object(usbport, "_interface_port", side_effect=lambda cfgmgr, path: ports[path]):
            self.assertEqual(usbport._read_port_status(["usb001"]), {"USB001": 0x38})
            self.assertEqual([c[1] for c in k.calls if c[0] == "open"], ["a"])       # USB002 는 열지 않았다
            self.assertEqual(usbport._read_port_status(None), {"USB001": 0x38, "USB002": 0x38})

    def test_list_failure_is_empty(self):
        with mock.patch.object(usbport, "_load_cfgmgr", return_value=object()), \
             mock.patch.object(usbport, "_load_kernel32", return_value=FakeKernel32({})), \
             mock.patch.object(usbport, "_interface_paths", return_value=None):
            self.assertEqual(usbport._read_port_status(None), {})

    def test_non_windows_returns_empty(self):
        with mock.patch.object(usbport.os, "name", "posix"), \
             mock.patch.object(usbport, "_read_port_status", side_effect=AssertionError("부르면 안 된다")):
            self.assertEqual(usbport.usb_port_status(["USB001"]), {})

    def test_windows_path_returns_reader_result(self):
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport, "_read_port_status", return_value={"USB001": 0x18}) as read:
            self.assertEqual(usbport.usb_port_status(["USB001"]), {"USB001": 0x18})
            read.assert_called_once_with(["USB001"])
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport, "_read_port_status", side_effect=OSError("cfgmgr32 없음")):
            self.assertEqual(usbport.usb_port_status(), {})

    def test_a_device_that_does_not_answer_does_not_block(self):
        """장치가 답하지 않으면 timeout 뒤 {} — 그 조회가 끝날 때까지 다음 조회는 하지 않는다."""
        import threading
        release = threading.Event()
        calls = []

        def slow(ports):
            calls.append(ports)
            release.wait(5)
            return {"USB001": 0x18}
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport, "_read_port_status", side_effect=slow):
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=0.05), {})
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=0.05), {})
            self.assertEqual(len(calls), 1)
            release.set()
            for _ in range(100):
                if usbport._lpt_reading.acquire(timeout=0.05):
                    usbport._lpt_reading.release()
                    break
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=1), {"USB001": 0x18})

    def test_a_thread_that_cannot_start_releases_the_lock(self):
        """조회 스레드를 못 만들면 {} — 잠금이 묶여 그 뒤로 영영 묻지 못하는 일이 없게."""
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            self.assertEqual(usbport.usb_port_status(["USB001"]), {})
        self.assertTrue(usbport._lpt_reading.acquire(blocking=False))
        usbport._lpt_reading.release()


if __name__ == "__main__":
    unittest.main()
