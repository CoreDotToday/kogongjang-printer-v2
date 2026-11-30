# -*- coding: utf-8 -*-
"""창 크기 조절 렉 (1.0.3) — 끄는 동안 무거운 일을 미루고 멈춘 뒤 한 번만. 창은 띄우지 않는다 (위젯은 가짜)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import gui


class FakeWidget:
    def __init__(self):
        self.jobs = {}
        self.next = 0
        self.drawn = []
        self._update_dimensions_event = self.drawn.append

    def after(self, ms, func):
        self.next += 1
        self.jobs[self.next] = (ms, func)
        return self.next

    def after_cancel(self, job):
        self.jobs.pop(job, None)

    def run_jobs(self):
        jobs, self.jobs = self.jobs, {}
        for _ms, func in jobs.values():
            func()


class DebounceRedrawTest(unittest.TestCase):
    def test_redraws_once_after_the_drag_stops(self):
        w = FakeWidget()
        with mock.patch.object(gui.tk.Misc, "bind") as bind:
            gui.debounce_redraw(w)
        (widget, sequence, handler), _ = bind.call_args
        self.assertEqual((widget, sequence), (w, "<Configure>"))   # customtkinter 의 바인딩을 바꿔 건다 (덧붙이지 않음)
        for height in range(600, 700, 4):                           # 끄는 동안 — 그리지 않는다
            handler(SimpleNamespace(width=700, height=height))
        self.assertEqual(w.drawn, [])
        self.assertEqual(len(w.jobs), 1)                             # 예약은 늘 하나
        self.assertEqual(list(w.jobs.values())[0][0], gui.RESIZE_SETTLE_MS)
        w.run_jobs()
        self.assertEqual([e.height for e in w.drawn], [696])         # 마지막 크기로 한 번

    def test_widget_without_ctk_handler_is_left_alone(self):
        with mock.patch.object(gui.tk.Misc, "bind") as bind:
            gui.debounce_redraw(None)
            gui.debounce_redraw(object())
        bind.assert_not_called()


class RootConfigureTest(unittest.TestCase):
    def test_only_the_window_itself(self):
        root = SimpleNamespace(seen=[])
        root._update_dimensions_event = root.seen.append
        with mock.patch.object(gui.tk.Tk, "bind") as bind:
            gui.root_configure_only_for_itself(root)
        handler = bind.call_args[0][2]
        handler(SimpleNamespace(widget=object()))     # 자식 위젯의 Configure — 창 태그로 올라와도 무시
        handler(SimpleNamespace(widget=root))
        self.assertEqual(len(root.seen), 1)


class ScrollbarTest(unittest.TestCase):
    def test_scrollbar_canvas_no_longer_forces_update_idletasks(self):
        """CTkScrollbar._draw 끝의 self._canvas.update_idletasks() 를 그 캔버스에서만 빈 함수로 (한 번만 고친다)."""
        import sys

        class Canvas:
            def update_idletasks(self):
                raise AssertionError("부르면 안 된다")

        class Scrollbar:
            def __init__(self, *args, **kwargs):
                self._canvas = Canvas()

            def _draw(self):
                self._canvas.update_idletasks()

        with mock.patch.object(sys.modules["customtkinter"], "CTkScrollbar", Scrollbar, create=True):
            gui.make_scrollbars_light()
            init = Scrollbar.__init__
            gui.make_scrollbars_light()
            self.assertIs(Scrollbar.__init__, init)
            Scrollbar()._draw()
        self.assertRaises(AssertionError, Canvas().update_idletasks)   # 다른 캔버스는 그대로


if __name__ == "__main__":
    unittest.main()
