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
    """kernel32 흉내 (겹친 I/O). opens: 접근 권한 → 핸들(None 이면 열기 실패, open_error 가 GetLastError).

    mode: "sync" (DeviceIoControl 이 바로 끝남) · "pending" (997 뒤 이벤트가 켜짐) · "hang" (997 뒤 끝나지 않음 — 취소해야 함)
          · "stuck" (취소해도 finished 를 켤 때까지 끝나지 않음) · "error" (ioctl_error 로 실패)."""

    EVENT = 99

    def __init__(self, opens, byte=0x18, ioctl_ok=True, returned=1, mode="sync", open_error=5, ioctl_error=1,
                 device_id=b"MFG:EPSON;CMD:ESCPL2,BDC,D4;MDL:L8050 Series;"):
        self.opens = opens
        self.byte = byte
        self.mode = mode if ioctl_ok else "error"
        self.returned = returned
        self.open_error = open_error
        self.ioctl_error = ioctl_error
        self.device_id = device_id
        self.error = 0
        self.calls = []
        self.closed = []
        self.cancelled = []

    def last_error(self):
        return self.error

    def CreateFileW(self, path, access, share, security, disposition, flags, template):
        self.calls.append(("open", path, access, share, disposition))
        self.flags = flags
        handle = self.opens.get(access)
        self.error = self.open_error if not handle or handle == usbport._INVALID_HANDLE else 0
        return handle

    def CreateEventW(self, security, manual, initial, name):
        return self.EVENT

    def _fill(self, code, outbuf, outsize):
        if code == usbport.IOCTL_USBPRINT_GET_1284_ID:
            data = self.device_id[:outsize]
            for i, b in enumerate(data):
                outbuf[i] = b
            return len(data)
        outbuf[0] = self.byte
        return self.returned

    def DeviceIoControl(self, handle, code, inbuf, insize, outbuf, outsize, returned, overlapped):
        self.calls.append(("ioctl", handle, code, outsize))
        self._last = (code, outbuf, outsize)
        if self.mode == "error":
            self.error = self.ioctl_error
            return 0
        if self.mode == "sync":
            self._got = self._fill(code, outbuf, outsize)
            return 1
        self.error = 997
        return 0

    def WaitForSingleObject(self, event, ms):
        self.calls.append(("wait", ms))
        if self.mode == "hang" and not self.cancelled:
            return 0x102   # WAIT_TIMEOUT
        if self.mode == "stuck" and not getattr(self, "finished", False):
            return 0x102   # 취소해도 끝나지 않는다 (드라이버가 쥐고 있음)
        if self.mode == "pending":
            self._got = self._fill(*self._last)
        return 0

    def CancelIoEx(self, handle, overlapped):
        self.cancelled.append(handle)
        return 1

    def GetOverlappedResult(self, handle, overlapped, returned, wait):
        returned._obj.value = getattr(self, "_got", 0)
        return 1

    def CloseHandle(self, handle):
        self.closed.append(handle)
        return 1

    def devices_closed(self):
        return [h for h in self.closed if h != self.EVENT]


RW = 0x80000000 | 0x40000000


class LptStatusTest(unittest.TestCase):
    def setUp(self):
        usbport._warned.clear()
        usbport._abandoned.clear()
        self.addCleanup(usbport._abandoned.clear)

    def test_ioctl_code(self):
        """CTL_CODE(FILE_DEVICE_UNKNOWN, 12 · 13, METHOD_BUFFERED, FILE_ANY_ACCESS)."""
        self.assertEqual(usbport.IOCTL_USBPRINT_GET_LPT_STATUS, 0x220030)
        self.assertEqual(usbport.IOCTL_USBPRINT_GET_1284_ID, 0x220034)
        self.assertEqual((usbport.LPT_PAPER_EMPTY, usbport.LPT_SELECT, usbport.LPT_NOT_ERROR), (0x20, 0x10, 0x08))

    def test_describe(self):
        self.assertEqual(usbport.describe_lpt_status(0x18), "용지 있음 · 선택됨 · 오류 아님")
        self.assertEqual(usbport.describe_lpt_status(0x38), "용지 없음 · 선택됨 · 오류 아님")
        self.assertEqual(usbport.describe_lpt_status(0x20), "용지 없음 · 선택 안 됨 · 오류")
        self.assertEqual(usbport.describe_lpt_status(0x30), "용지 없음 · 선택됨 · 오류")   # 엡손 L8050 실측 — 용지 없이 인쇄

    def test_windows_structures_are_64bit_shaped(self):
        """OVERLAPPED 는 64비트 윈도우에서 32바이트 · INVALID_HANDLE_VALUE 는 c_void_p 반환과 같은 모양."""
        import ctypes
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(usbport._Overlapped), 32)
            self.assertEqual(usbport._INVALID_HANDLE, 0xFFFFFFFFFFFFFFFF)
        self.assertEqual(ctypes.sizeof(usbport._Guid), 16)

    def test_device_path(self):
        r"""cfgmgr32 는 \\?\ 를 붙여 준다 — 그대로. 커널 모양(\??\) · 맨 이름은 맞춘다."""
        p = "\\\\?\\USB#VID_04B8&PID_1331#5&2b&0&3#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"
        self.assertEqual(usbport.device_path(p), p)
        self.assertEqual(usbport.device_path("\\\\.\\USB#a"), "\\\\.\\USB#a")
        self.assertEqual(usbport.device_path("\\??\\USB#a"), "\\\\?\\USB#a")
        self.assertEqual(usbport.device_path("USB#a"), "\\\\?\\USB#a")
        self.assertEqual(usbport.short_path(p), "\\\\?\\USB#VID_04B8&PID_1331#…")

    def test_error_text(self):
        self.assertEqual(usbport.error_text(5), "오류 5(액세스 거부)")
        self.assertEqual(usbport.error_text(1), "오류 1(지원하지 않는 기능)")

    def test_device_id(self):
        raw = b"MFG:EPSON;CMD:ESCPL2,BDC,D4,D4PX,ESCPR7,END4,GENEP;MDL:L8050 Series;CLS:PRINTER;"
        self.assertEqual(usbport.describe_device_id(usbport.parse_device_id(raw)), "EPSON L8050 Series")
        with_len = len(raw).to_bytes(2, "big") + raw + b"\0"
        self.assertEqual(usbport.parse_device_id(with_len)["MDL"], "L8050 Series")
        self.assertEqual(usbport.parse_device_id(b""), {})

    def test_reads_one_byte_and_closes_at_once(self):
        k = FakeKernel32({0: 11}, byte=0x38)
        self.assertEqual(usbport.read_lpt_status(k, r"\\?\usb#vid_04b8"), 0x38)
        self.assertEqual(k.calls[0], ("open", r"\\?\usb#vid_04b8", 0, 0x3, 3))   # 공유 읽기|쓰기 · OPEN_EXISTING
        self.assertEqual(k.flags, 0x40000000)                                       # 겹친 I/O — 시간이 지나면 거둔다
        self.assertEqual(k.calls[1], ("ioctl", 11, 0x220030, 1))
        self.assertEqual(k.devices_closed(), [11])
        self.assertEqual(k.closed.count(k.EVENT), 1)

    def test_pending_request_is_waited_for(self):
        k = FakeKernel32({0: 11}, byte=0x30, mode="pending")
        self.assertEqual(usbport.read_lpt_detail(k, "p"), (0x30, "", ""))
        self.assertEqual(k.cancelled, [])

    def test_hung_request_is_cancelled_and_not_retried(self):
        """장치가 답하지 않으면 시간 제한 뒤 CancelIoEx · 핸들을 닫고, 다른 권한으로 다시 열지 않는다 (1.0.2 는 영영 멈췄다)."""
        k = FakeKernel32({0: 11, RW: 12}, mode="hang")
        byte, why, _ = usbport.read_lpt_detail(k, "p", wait=0.2)
        self.assertIsNone(byte)
        self.assertEqual(why, "상태 읽기 실패 — 0.2초 안에 답 없음")
        self.assertEqual(k.cancelled, [11])
        self.assertEqual(k.devices_closed(), [11])
        self.assertIn(("wait", 200), k.calls)

    def test_a_request_the_driver_keeps_is_held_until_it_ends_and_not_asked_again(self):
        """취소해도 끝나지 않은 요청은 OVERLAPPED · 받을 칸 · 이벤트를 끝날 때까지 쥔다 (개수로 잘라 풀지 않는다 — 드라이버가 나중에 쓴다).
        그동안 그 장치는 다시 열지 않고(멈춘 장치에 요청 · 이벤트를 쌓지 않게), 끝나면 이벤트를 닫고 다시 묻는다."""
        k = FakeKernel32({0: 11, RW: 12}, mode="stuck")
        byte, why, _ = usbport.read_lpt_detail(k, "p", wait=0.1)
        self.assertIsNone(byte)
        self.assertIn("답 없음", why)
        self.assertEqual(k.closed, [11])                       # 장치 핸들은 닫고 이벤트는 쥔다
        self.assertEqual([e[0] for e in usbport._abandoned], [usbport.device_path("p")])
        opens = len([c for c in k.calls if c[0] == "open"])
        byte, why, _ = usbport.read_lpt_detail(k, "p", wait=0.1)
        self.assertIsNone(byte)
        self.assertIn("앞선 요청이 아직 끝나지 않음", why)
        self.assertEqual(len([c for c in k.calls if c[0] == "open"]), opens)   # 다시 열지 않았다
        self.assertEqual(len(usbport._abandoned), 1)
        k.finished, k.mode = True, "sync"                       # 드라이버가 끝냈다
        self.assertEqual(usbport.read_lpt_detail(k, "p")[0], 0x18)
        self.assertEqual(usbport._abandoned, [])
        self.assertEqual(k.closed.count(k.EVENT), 2)           # 버렸던 요청의 이벤트 + 이번 요청의 이벤트

    def test_falls_back_to_read_write_access(self):
        k = FakeKernel32({0: usbport._INVALID_HANDLE, RW: 12}, byte=0x18)
        self.assertEqual(usbport.read_lpt_status(k, "p"), 0x18)
        self.assertEqual([c[2] for c in k.calls if c[0] == "open"], [0, RW])
        self.assertEqual(k.devices_closed(), [12])

    def test_open_failure_is_none_with_reason(self):
        """스풀러가 쓰는 중이라 열리지 않으면 None — 기다리지 않는다. 까닭에 윈도우 오류 번호."""
        for handle in (None, usbport._INVALID_HANDLE):
            k = FakeKernel32({0: handle, RW: handle}, open_error=5)
            self.assertEqual(usbport.read_lpt_detail(k, "p"), (None, "상태 읽기 실패 — 열기 오류 5(액세스 거부)", ""))
            self.assertEqual(k.closed, [])
            self.assertFalse([c for c in k.calls if c[0] == "ioctl"])

    def test_ioctl_failure_is_none_and_handles_are_closed(self):
        k = FakeKernel32({0: 11, RW: 12}, ioctl_ok=False, ioctl_error=1)
        self.assertEqual(usbport.read_lpt_detail(k, "p")[:2], (None, "상태 읽기 실패 — 요청 오류 1(지원하지 않는 기능)"))
        self.assertEqual(k.devices_closed(), [11, 12])
        k = FakeKernel32({0: 11, RW: 12}, returned=0)      # 성공이라면서 한 바이트도 안 줌
        self.assertIsNone(usbport.read_lpt_status(k, "p"))

    def test_device_id_is_read_on_the_same_handle_for_diagnosis(self):
        k = FakeKernel32({0: 11}, byte=0x18)
        self.assertEqual(usbport.read_lpt_detail(k, "p", with_id=True), (0x18, "", "EPSON L8050 Series"))
        self.assertEqual([c[2] for c in k.calls if c[0] == "ioctl"], [0x220030, 0x220034])
        self.assertEqual(k.devices_closed(), [11])

    def test_read_port_status_maps_ports_and_opens_only_wanted(self):
        k = FakeKernel32({0: 11}, byte=0x38)
        ports = {"a": "USB001", "b": "USB002", "c": None}
        with mock.patch.object(usbport, "_load_cfgmgr", return_value=object()), \
             mock.patch.object(usbport, "_load_kernel32", return_value=k), \
             mock.patch.object(usbport, "_interface_paths", return_value=["a", "b", "c"]), \
             mock.patch.object(usbport, "_interface_port", side_effect=lambda cfgmgr, path: ports[path]):
            self.assertEqual(usbport._read_port_status(["usb001"]), {"USB001": 0x38})
            self.assertEqual([c[1] for c in k.calls if c[0] == "open"], ["\\\\?\\a"])   # USB002 는 열지 않았다 (경로는 \\?\ 로 맞춤)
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
             mock.patch.object(usbport, "_read_port_status", side_effect=OSError("cfgmgr32 없음")), \
             self.assertLogs("app.usbport", "DEBUG") as logs:
            self.assertEqual(usbport.usb_port_status(), {})
            self.assertEqual(usbport.usb_port_status(), {})
        # 예외는 처음 한 번 WARNING ([자세히 보기] · server.log), 되풀이되면 debug 로만 (1.0.2 는 debug 로만 남겨 현장에서 안 보였다)
        warnings = [r for r in logs.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("USB 프린터 상태 조회 중 오류: OSError: cfgmgr32 없음", warnings[0].getMessage())
        self.assertEqual(len(logs.records), 2)

    def test_diagnose_reports_found_ports_and_failures(self):
        details = {"USB006": {"path": "x", "byte": None, "error": "상태 읽기 실패 — 열기 오류 5(액세스 거부)", "model": ""}}
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport, "_read_port_details", return_value=details) as read:
            self.assertEqual(usbport.usb_port_diagnose(["USB006"]), {"ports": details, "error": ""})
            read.assert_called_once_with(["USB006"], with_id=True)
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport, "_read_port_details", return_value=None):
            self.assertEqual(usbport.usb_port_diagnose(["USB006"]),
                             {"ports": {}, "error": "USB 인쇄 장치 목록을 읽지 못함 (cfgmgr32)"})
        with mock.patch.object(usbport.os, "name", "posix"):
            self.assertEqual(usbport.usb_port_diagnose(["USB006"])["ports"], {})

    def test_read_port_details_keeps_path_and_model(self):
        k = FakeKernel32({0: 11}, byte=0x18)
        with mock.patch.object(usbport, "_load_cfgmgr", return_value=object()), \
             mock.patch.object(usbport, "_load_kernel32", return_value=k), \
             mock.patch.object(usbport, "_interface_paths", return_value=["\\\\?\\USB#VID_04B8&PID_1331#1#{g}"]), \
             mock.patch.object(usbport, "_interface_port", return_value="USB006"):
            self.assertEqual(usbport._read_port_details(["USB006"], with_id=True), {"USB006": {
                "path": "\\\\?\\USB#VID_04B8&PID_1331#1#{g}", "byte": 0x18, "error": "", "model": "EPSON L8050 Series"}})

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
             mock.patch.object(usbport, "_read_port_status", side_effect=slow), \
             self.assertLogs("app.usbport", "WARNING") as logs:
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=0.05), {})
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=0.05), {})
            self.assertEqual(len(calls), 1)
            self.assertEqual(usbport.usb_port_diagnose(["USB001"], timeout=0.05)["error"],
                             "앞선 조회가 아직 끝나지 않음 (장치가 답하지 않는 듯)")
            release.set()
            for _ in range(100):
                if usbport._lpt_reading.acquire(timeout=0.05):
                    usbport._lpt_reading.release()
                    break
            self.assertEqual(usbport.usb_port_status(["USB001"], timeout=1), {"USB001": 0x18})
        text = "\n".join(logs.output)
        self.assertEqual(text.count("0.05초 안에 끝나지 않았습니다"), 1)   # 시간 초과도 한 번만
        self.assertIn("기다리는 시간(0.05초)을 넘겼습니다", text)              # 늦게 온 답 — 얼마나 걸렸는지

    def test_a_thread_that_cannot_start_releases_the_lock(self):
        """조회 스레드를 못 만들면 {} — 잠금이 묶여 그 뒤로 영영 묻지 못하는 일이 없게."""
        with mock.patch.object(usbport.os, "name", "nt"), \
             mock.patch.object(usbport.threading.Thread, "start", side_effect=RuntimeError("can't start new thread")), \
             self.assertLogs("app.usbport", "WARNING"):
            self.assertEqual(usbport.usb_port_status(["USB001"]), {})
        self.assertTrue(usbport._lpt_reading.acquire(blocking=False))
        usbport._lpt_reading.release()


if __name__ == "__main__":
    unittest.main()
