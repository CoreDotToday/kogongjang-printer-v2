# -*- coding: utf-8 -*-
"""앱 화면의 업데이트 버튼 (1.0.2) — [업데이트 확인] · [지금 v… 로 바꾸기]. 창은 띄우지 않는다 (위젯은 가짜)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import VERSION, gui


def snap(**kw):
    base = {"version": VERSION, "latest": None, "ready": None, "downloading": False, "status": "", "checked_at": None}
    return {**base, **kw}


def window(state):
    u = mock.Mock()
    u.snapshot.side_effect = lambda: state
    u.enabled.return_value = True
    u.apply_now.return_value = None
    w = SimpleNamespace(updater=u, version_inline=mock.Mock(), update_apply_button=mock.Mock(),
                        update_check_button=mock.Mock(), _update_apply_shown=False, root=mock.Mock(),
                        _append_log=mock.Mock(), _refresh_update_ui=mock.Mock())
    return w


class ApplyButtonTest(unittest.TestCase):
    def test_refuses_while_printing_without_asking(self):
        w = window(snap(ready="v9.0.0"))
        with mock.patch.object(gui, "print_idle", return_value=False), \
                mock.patch.object(gui.messagebox, "showwarning") as warn, \
                mock.patch.object(gui.messagebox, "askyesno") as ask:
            gui.PrinterAPILauncher._on_apply_update(w)
        warn.assert_called_once()
        self.assertIn("인쇄 중", warn.call_args[0][1])
        ask.assert_not_called()
        w.updater.apply_now.assert_not_called()

    def test_asks_then_swaps(self):
        w = window(snap(ready="v9.0.0"))
        with mock.patch.object(gui, "print_idle", return_value=True), \
                mock.patch.object(gui.messagebox, "askyesno", return_value=True) as ask:
            gui.PrinterAPILauncher._on_apply_update(w)
        self.assertIn("v9.0.0", ask.call_args[0][1])
        w.updater.apply_now.assert_called_once()

    def test_no_means_nothing(self):
        w = window(snap(ready="v9.0.0"))
        with mock.patch.object(gui, "print_idle", return_value=True), \
                mock.patch.object(gui.messagebox, "askyesno", return_value=False):
            gui.PrinterAPILauncher._on_apply_update(w)
        w.updater.apply_now.assert_not_called()

    def test_the_button_shows_only_with_a_ready_version(self):
        state = snap()
        w = window(state)
        gui.PrinterAPILauncher._refresh_update_ui(w)
        w.update_apply_button.pack.assert_not_called()
        state.update(ready="v9.0.0", latest="v9.0.0", checked_at="2026-11-30T10:00:00+09:00")
        gui.PrinterAPILauncher._refresh_update_ui(w)
        w.update_apply_button.pack.assert_called_once()
        w.update_apply_button.configure.assert_called_with(text="지금 v9.0.0 로 바꾸기")
        self.assertIn("새 판 v9.0.0 받아 둠", w.version_inline.configure.call_args[1]["text"])
        state.update(ready=None)
        gui.PrinterAPILauncher._refresh_update_ui(w)
        w.update_apply_button.pack_forget.assert_called_once()

    def test_check_button_asks_the_updater(self):
        w = window(snap())
        gui.PrinterAPILauncher._on_check_update(w)
        w.updater.check_now.assert_called_once()
        w._append_log.assert_called_once()


if __name__ == "__main__":
    unittest.main()
