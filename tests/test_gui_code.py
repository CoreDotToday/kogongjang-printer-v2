"""중앙제어 탭의 연결 번호 칸 (현장 시험 2026-10-24) — 번호는 늘 있는 칸(연결 키 바로 아래)에 뜨고, 없어지면 칸은 남은 채 비운다.
예전엔 번호가 뜰 때 탭 맨 아래에 큰 상자를 붙여, 창이 작으면 잘려 '버그인가' 했다. 창은 띄우지 않는다 (위젯은 가짜)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import gui


def window():
    return SimpleNamespace(central_code_var=mock.Mock(), central_code_label=mock.Mock(), central_code_hint=mock.Mock(),
                           central_status_label=mock.Mock(), tabview=mock.Mock(), central_link=SimpleNamespace(host="KIOSK-A"))


class CodeFieldTest(unittest.TestCase):
    def test_the_code_goes_into_the_fixed_field_and_the_tab_comes_forward(self):
        w = window()
        gui.PrinterAPILauncher._apply_central_event(w, "code", "4821")
        w.central_code_var.set.assert_called_once_with("48 21")
        self.assertIn("KIOSK-A", w.central_code_hint.configure.call_args.kwargs["text"])
        w.tabview.set.assert_called_once_with("중앙제어")
        self.assertEqual(w.central_code_label.pack.call_count, 0)          # 새로 붙이는 상자가 없다 — 칸은 처음부터 그 자리에

    def test_no_code_empties_the_field_but_keeps_it(self):
        w = window()
        gui.PrinterAPILauncher._apply_central_event(w, "code", "")
        w.central_code_var.set.assert_called_once_with(gui.CODE_EMPTY)
        self.assertEqual(w.central_code_hint.configure.call_args.kwargs["text"], gui.CODE_HINT_EMPTY)
        w.central_code_label.pack_forget.assert_not_called()
        w.tabview.set.assert_not_called()


if __name__ == "__main__":
    unittest.main()
