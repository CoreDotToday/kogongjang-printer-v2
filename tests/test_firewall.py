# -*- coding: utf-8 -*-
"""[방화벽 허용] (B6) — 관리자 [예] 한 번으로 이 프로그램 · central.exe · 포트를 열고, [취소] 로 생긴 막는 규칙을 지운다.

진짜 관리자 창은 시험에서 띄울 수 없어 그 자리는 가짜 — 넘기는 PowerShell 과 '아니요' 처리를 본다. 상태 읽기는 진짜로 (관리자 없이).
"""
import base64
import os
import tempfile
import unittest
from unittest import mock

from app import elevate, firewall


def decoded(params):
    return base64.b64decode(params.rsplit(" ", 1)[1]).decode("utf-16-le")


class FirewallTest(unittest.TestCase):
    def test_the_script_clears_our_old_rules_and_the_cancel_blocks_then_allows_everywhere(self):
        script = firewall.allow_script([r"C:\행사\프린터서버.exe", r"C:\행사\central.exe"], [8000, 8100], [38000])
        self.assertIn("Get-NetFirewallRule -Group 'CoreDotPrinter'", script)
        self.assertIn("$_.Program -like '*\\central.exe'", script)          # 옛 판 경로의 [취소] 흔적까지
        self.assertIn("$_.Action -eq 'Block'", script)
        self.assertIn("-Program 'C:\\행사\\프린터서버.exe' -Profile Any", script)
        self.assertIn("-Protocol TCP -LocalPort 8000,8100 -Profile Any", script)
        self.assertIn("-Protocol UDP -LocalPort 38000 -Profile Any", script)

    def test_quotes_in_a_path_do_not_break_the_script(self):
        script = firewall.allow_script([r"C:\O'Brien\central.exe"], [8100], [])
        self.assertIn("'C:\\O''Brien\\central.exe'", script)

    def test_curly_quotes_are_doubled_too(self):
        """PowerShell 은 ‘ ’ ‚ ‛ 도 작은따옴표로 읽는다 — 예전엔 ' 만 두 번 써, 폴더 이름의 ’ 가 문자열을 끝내 관리자로 아무 명령이나
        돌릴 수 있었다 (다시 점검의 리뷰)."""
        for q in "\u2018\u2019\u201a\u201b":
            self.assertEqual(firewall._q(f"a{q}b"), f"'a{q}{q}b'")

    def test_a_yes_that_left_a_block_rule_is_not_reported_as_open(self):
        """스크립트는 늘 exit 0 — 방화벽 서비스가 꺼졌거나 보안 프로그램이 막으면 규칙이 안 바뀌어도 '열었습니다' 였다. 다시 읽어 본다."""
        folder = tempfile.mkdtemp()
        with mock.patch.object(firewall, "status", return_value={"allow": 0, "block": 1}):
            ok, message = firewall.allow(folder, [8000], [38000], run_elevated=lambda e, p: 0)
        self.assertFalse(ok)
        self.assertIn("막는 규칙", message)
        with mock.patch.object(firewall, "status", return_value={"allow": 3, "block": 0}):
            self.assertTrue(firewall.allow(folder, [8000], [38000], run_elevated=lambda e, p: 0)[0])

    def test_python_itself_is_never_opened(self):
        folder = tempfile.mkdtemp()
        open(os.path.join(folder, "central.exe"), "wb").close()
        with mock.patch.object(firewall.sys, "executable", r"C:\Python312\python.exe"), \
                mock.patch.object(firewall.sys, "argv", ["printer_server.py"]):
            self.assertEqual(firewall.programs(folder), [os.path.join(os.path.abspath(folder), "central.exe")])

    def test_one_yes_runs_it_as_admin_and_a_no_is_reported(self):
        seen = {}

        def elevated(exe, params):
            seen["exe"], seen["script"] = exe, decoded(params)
            return seen.get("code")

        ok, message = firewall.allow(tempfile.mkdtemp(), [8000, 8100], [38000], run_elevated=elevated)
        self.assertFalse(ok)
        self.assertIn("아니요", message)
        self.assertTrue(seen["exe"].lower().endswith("powershell.exe"))
        self.assertIn("New-NetFirewallRule", seen["script"])
        seen["code"] = 0
        with mock.patch.object(firewall, "status", return_value={"allow": 4, "block": 0}):   # 다시 읽어 확인한다
            self.assertTrue(firewall.allow(tempfile.mkdtemp(), [8000], [38000], run_elevated=elevated)[0])

    def test_status_is_read_from_powershell_json(self):
        self.assertEqual(firewall.status(".", run=lambda s: 'WARNING\n{"allow":4,"block":1}'), {"allow": 4, "block": 1})
        self.assertIsNone(firewall.status(".", run=lambda s: "오류"))

    def test_the_encoded_command_round_trips_korean(self):
        self.assertEqual(base64.b64decode(elevate.encoded("한글 'x'")).decode("utf-16-le"), "한글 'x'")


if __name__ == "__main__":
    unittest.main()
