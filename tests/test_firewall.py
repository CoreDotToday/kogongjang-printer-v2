# -*- coding: utf-8 -*-
"""방화벽 — 읽기만 한다 (사용자 결정 2026-10-24: 관리자로 윈도우 설정을 바꾸던 [방화벽 허용] 은 다른 PC 의 디펜더가 막아 뺐다).

윈도우가 '액세스 허용' 에서 만드는 규칙은 exe 경로 그대로 · 네트워크 종류(개인 2 · 공용 4)마다 따로다 — 가짜 정책으로 그 모양을 본다.
진짜 윈도우 방화벽 읽기도 한 번 (관리자 · PowerShell 없이).
"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from app import firewall

PRIVATE, PUBLIC = 2, 4


def rule(app, action=firewall.NET_FW_ACTION_ALLOW, profiles=PRIVATE, enabled=True, direction=firewall.NET_FW_RULE_DIR_IN):
    return SimpleNamespace(ApplicationName=app, Action=action, Profiles=profiles, Enabled=enabled, Direction=direction)


class Policy:
    def __init__(self, rules, current=PRIVATE, on=True):
        self.Rules, self.CurrentProfileTypes, self._on = rules, current, on

    def FirewallEnabled(self, profile):
        return self._on


CENTRAL = r"C:\행사\central.exe"
ME = r"C:\Users\x\AppData\Local\CoreDotPrinter\2.10.6.0\프린터서버.exe"


class ReadTest(unittest.TestCase):
    def test_a_yes_on_the_windows_prompt_is_allowed_on_that_network(self):
        state = firewall.read(Policy([rule(CENTRAL), rule(CENTRAL)]), [CENTRAL])
        self.assertEqual(state["programs"], {CENTRAL: "allowed"})
        self.assertEqual(state["network"], "개인")

    def test_private_only_is_blocked_on_a_public_network(self):
        """윈도우 창의 기본(개인만 체크)으로 [허용] 하면 공용 쪽에는 막는 규칙이 생긴다 — 행사장 와이파이가 공용이면 막힘."""
        rules = [rule(CENTRAL, profiles=PRIVATE), rule(CENTRAL, firewall.NET_FW_ACTION_BLOCK, profiles=PUBLIC)]
        self.assertEqual(firewall.read(Policy(rules, current=PRIVATE), [CENTRAL])["programs"][CENTRAL], "allowed")
        state = firewall.read(Policy(rules, current=PUBLIC), [CENTRAL])
        self.assertEqual((state["programs"][CENTRAL], state["network"]), ("blocked", "공용"))

    def test_a_block_wins_over_an_allow_and_other_paths_do_not_count(self):
        rules = [rule(CENTRAL), rule(CENTRAL, firewall.NET_FW_ACTION_BLOCK), rule(r"C:\옛 판\central.exe"),
                 rule(CENTRAL, enabled=False), rule(CENTRAL, direction=2)]
        self.assertEqual(firewall.read(Policy(rules), [CENTRAL])["programs"][CENTRAL], "blocked")
        self.assertEqual(firewall.read(Policy([rule(r"C:\옛 판\central.exe")]), [CENTRAL])["programs"][CENTRAL], "none")

    def test_paths_match_without_case(self):
        self.assertEqual(firewall.read(Policy([rule(CENTRAL.upper())]), [CENTRAL])["programs"][CENTRAL], "allowed")

    def test_a_firewall_that_is_off(self):
        self.assertFalse(firewall.read(Policy([], on=False), [CENTRAL])["firewall"])


class WordsTest(unittest.TestCase):
    def state(self, **programs):
        return {"firewall": True, "network": "공용", "programs": {CENTRAL if k == "central" else ME: v for k, v in programs.items()}}

    def test_a_blocked_central_is_red_and_says_what_to_tick(self):
        text, color = firewall.words(self.state(central="blocked", me="allowed"), hosting=True)
        self.assertEqual(color, firewall.RED)
        self.assertIn("central", text)
        self.assertIn("'공용'", text)
        self.assertIn("[방화벽 설정 열기]", text)

    def test_an_allowed_central_is_green(self):
        self.assertEqual(firewall.words(self.state(central="allowed"), hosting=True)[1], firewall.GREEN)

    def test_before_windows_asks_it_says_press_allow(self):
        text, color = firewall.words(self.state(central="none"), hosting=True)
        self.assertEqual(color, firewall.GRAY)
        self.assertIn("[허용]", text)

    def test_a_kiosk_pc_that_is_blocked_only_loses_finding_the_central(self):
        """키오스크 PC 는 중앙으로 나가기만 하고 사이트는 localhost — 막혀도 인쇄는 되고 저절로 찾기만 못 한다 (주소를 적으면 된다)."""
        text, color = firewall.words(self.state(me="blocked"), hosting=False)
        self.assertEqual(color, firewall.AMBER)
        self.assertIn("주소", text)

    def test_unread_and_off(self):
        self.assertIn("[방화벽 설정 열기]", firewall.words(None)[0])
        self.assertIn("꺼져", firewall.words({"firewall": False, "network": "개인", "programs": {}})[0])


class ProgramsTest(unittest.TestCase):
    def test_python_itself_is_never_looked_at(self):
        folder = tempfile.mkdtemp()
        open(os.path.join(folder, "central.exe"), "wb").close()
        with mock.patch.object(firewall.sys, "executable", r"C:\Python312\python.exe"):
            self.assertEqual(firewall.programs(folder), [os.path.join(os.path.abspath(folder), "central.exe")])

    def test_the_central_in_its_own_folder_is_looked_at(self):
        # 2.10.11 을 10-28 다시 낸 판 — central.exe 는 옆 '중앙제어' 폴더에. 아직 옮기지 못한 바로 옆의 것도 본다
        folder = tempfile.mkdtemp()
        os.makedirs(os.path.join(folder, "중앙제어"))
        open(os.path.join(folder, "중앙제어", "central.exe"), "wb").close()
        with mock.patch.object(firewall.sys, "executable", r"C:\Python312\python.exe"):
            self.assertEqual(firewall.programs(folder), [os.path.join(os.path.abspath(folder), "중앙제어", "central.exe")])
            open(os.path.join(folder, "central.exe"), "wb").close()
            self.assertEqual(len(firewall.programs(folder)), 2)


@unittest.skipUnless(os.name == "nt", "윈도우 방화벽")
class RealFirewallTest(unittest.TestCase):
    def test_reads_this_pcs_firewall_without_powershell_or_admin(self):
        folder = tempfile.mkdtemp()
        open(os.path.join(folder, "central.exe"), "wb").close()
        with mock.patch.object(firewall.subprocess, "Popen", side_effect=AssertionError("다른 프로그램을 띄우지 않는다")), \
                mock.patch.object(firewall.subprocess, "run", side_effect=AssertionError("다른 프로그램을 띄우지 않는다")):
            state = firewall.status(folder)
        self.assertIsNotNone(state)
        self.assertIn(state["programs"][os.path.join(os.path.abspath(folder), "central.exe")], ("allowed", "blocked", "none"))


if __name__ == "__main__":
    unittest.main()
