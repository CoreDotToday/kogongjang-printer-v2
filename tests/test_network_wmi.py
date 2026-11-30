# -*- coding: utf-8 -*-
"""윈도우 네트워크 읽기 — WMI 에서 읽은 줄 → PS_SCRIPT 와 같은 모양 → parse (2026-11-30, PowerShell 대신)."""
import json
import unittest

from app import network


def route(i, m=0):
    return {"InterfaceIndex": i, "RouteMetric": m}


def itf(i, m=25, up=1):
    return {"InterfaceIndex": i, "InterfaceMetric": m, "ConnectionState": up}


def adapter(i, name, medium, desc=""):
    return {"InterfaceIndex": i, "Name": name, "NdisPhysicalMedium": medium, "InterfaceDescription": desc}


def profile(i, name, conn=4):
    return {"InterfaceIndex": i, "Name": name, "IPv4Connectivity": conn}


class PickTest(unittest.TestCase):
    def test_wifi(self):
        got = network.pick([route(7)], [itf(7)], [adapter(7, "Wi-Fi", 9, "Intel(R) Wi-Fi 6 AX201")], [profile(7, "MyShop_5G")])
        self.assertEqual(got, {"adapter": "Wi-Fi", "media": "Native 802.11", "description": "Intel(R) Wi-Fi 6 AX201",
                               "profile": "MyShop_5G", "connectivity": "Internet"})
        out = network.parse(json.dumps(got))
        self.assertEqual((out["type"], out["ssid"], out["internet"]), ("wifi", "MyShop_5G", True))

    def test_lan(self):
        got = network.pick([route(3)], [itf(3)], [adapter(3, "이더넷", 14, "Realtek PCIe GbE")], [profile(3, "네트워크", 4)])
        out = network.parse(json.dumps(got))
        self.assertEqual((out["type"], out["adapter"], out["internet"]), ("lan", "이더넷", True))
        self.assertNotIn("ssid", out)

    def test_lowest_route_plus_interface_metric_wins(self):
        # 둘 다 연결 — 윈도우처럼 경로 + 인터페이스 지표 합이 작은 쪽(유선 5+5)을 쓴다
        got = network.pick([route(7, 0), route(3, 5)], [itf(7, 50), itf(3, 5)],
                           [adapter(7, "Wi-Fi", 9), adapter(3, "이더넷", 14)], [profile(7, "ssid"), profile(3, "lan")])
        self.assertEqual(got["adapter"], "이더넷")

    def test_disconnected_interface_skipped(self):
        got = network.pick([route(7), route(3)], [itf(7, up=2), itf(3)], [adapter(7, "Wi-Fi", 9), adapter(3, "이더넷", 14)], [])
        self.assertEqual(got["adapter"], "이더넷")
        self.assertEqual(got["connectivity"], "")   # 프로필을 못 찾으면 인터넷 여부는 모름
        self.assertFalse(network.parse(json.dumps(got))["internet"])

    def test_no_default_route_is_offline(self):
        self.assertEqual(network.pick([], [itf(3)], [adapter(3, "이더넷", 14)], []), {})
        self.assertEqual(network.parse(json.dumps({}))["type"], "offline")

    def test_no_internet(self):
        got = network.pick([route(3)], [itf(3)], [adapter(3, "이더넷", 14)], [profile(3, "식별되지 않은 네트워크", 3)])
        self.assertFalse(network.parse(json.dumps(got))["internet"])

    def test_unknown_medium_falls_back_to_description(self):
        got = network.pick([route(4)], [itf(4)], [adapter(4, "USB LAN", None, "ASIX AX88179 USB 3.0 to Gigabit Ethernet")], [])
        self.assertEqual(network.parse(json.dumps(got))["type"], "lan")

    def test_default_reader_is_wmi_not_powershell(self):
        self.assertIs(network.Network().__dict__["_run"], network._read_wmi)


if __name__ == "__main__":
    unittest.main()
