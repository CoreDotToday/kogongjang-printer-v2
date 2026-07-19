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

    def test_falls_back_to_localhost_on_socket_error(self):
        with mock.patch.object(socket, "socket", side_effect=OSError("no network")):
            self.assertEqual(get_local_ip(), "localhost")


if __name__ == "__main__":
    unittest.main()
