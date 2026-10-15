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


if __name__ == "__main__":
    unittest.main()
