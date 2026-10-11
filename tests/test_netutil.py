# -*- coding: utf-8 -*-
import re
import socket
import unittest
from unittest import mock

from app.netutil import get_local_ip


class GetLocalIpTest(unittest.TestCase):
    def test_returns_ipv4_or_localhost(self):
        ip = get_local_ip()
        self.assertIsInstance(ip, str)
        self.assertTrue(
            ip == "localhost" or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip),
            f"IPv4 형식이 아님: {ip!r}",
        )

    def test_offline_lan_falls_back_to_hostname_address(self):
        """기본 게이트웨이가 없어도(UDP connect 실패) 호스트명에 묶인 LAN 주소를 쓴다."""
        with mock.patch.object(socket, "socket", side_effect=OSError("no route")), \
             mock.patch.object(socket, "gethostbyname_ex",
                               return_value=("kiosk", [], ["127.0.0.1", "192.168.0.23"])):
            self.assertEqual(get_local_ip(), "192.168.0.23")

    def test_falls_back_to_localhost_when_nothing_works(self):
        with mock.patch.object(socket, "socket", side_effect=OSError("no network")), \
             mock.patch.object(socket, "gethostbyname_ex", side_effect=OSError("no name")):
            self.assertEqual(get_local_ip(), "localhost")

    def test_only_loopback_bound_means_localhost(self):
        with mock.patch.object(socket, "socket", side_effect=OSError("no network")), \
             mock.patch.object(socket, "gethostbyname_ex", return_value=("h", [], ["127.0.0.1"])):
            self.assertEqual(get_local_ip(), "localhost")


if __name__ == "__main__":
    unittest.main()
