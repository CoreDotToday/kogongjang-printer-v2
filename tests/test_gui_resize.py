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


class FakeUser32:
    """GetClassNameW · Get/SetClassLongPtrW · GetSystemMetrics · GetAsyncKeyState 가짜 — 창 손잡이마다 클래스 이름 · 스타일."""

    def __init__(self, classes, styles, swapped=False, pressed=()):
        self.classes, self.styles, self.swapped, self.pressed = classes, styles, swapped, set(pressed)
        self.set_calls = []

    def GetClassNameW(self, handle, buf, size):
        buf.value = self.classes.get(handle, "")
        return len(buf.value)

    def GetClassLongPtrW(self, handle, index):
        return self.styles[self.classes[handle]]

    def SetClassLongPtrW(self, handle, index, value):
        name = self.classes[handle]
        self.set_calls.append((name, index, value))
        old, self.styles[name] = self.styles[name], value
        return old

    def GetSystemMetrics(self, index):
        return 1 if index == 23 and self.swapped else 0

    def GetAsyncKeyState(self, key):
        return 0x8000 if key in self.pressed else 0


class FakeRoot:
    def __init__(self, child=101, wrapper="0x202"):
        self.child, self.wrapper = child, wrapper

    def update_idletasks(self):
        pass

    def winfo_id(self):
        return self.child

    def wm_frame(self):
        return self.wrapper


class NoFullRedrawTest(unittest.TestCase):
    """1.0.5 — 윈도우 Tk 창 클래스의 CS_HREDRAW · CS_VREDRAW 끄기 (위젯 창 300여 개를 끌기 한 걸음마다 다시 칠하던 것)."""

    def test_clears_only_the_redraw_bits_of_tk_classes(self):
        user32 = FakeUser32({101: "TkChild", 0x202: "TkTopLevel"},
                            {"TkChild": 0x0003 | 0x0008, "TkTopLevel": 0x0003})
        with mock.patch.object(gui.os, "name", "nt"):
            changed = gui.no_full_redraw_on_resize(FakeRoot(), user32)
        self.assertEqual(changed, ["TkChild", "TkTopLevel"])
        self.assertEqual(user32.styles, {"TkChild": 0x0008, "TkTopLevel": 0})   # 다른 비트(0x8)는 그대로
        self.assertTrue(all(index == -26 for _n, index, _v in user32.set_calls))   # GCL_STYLE

    def test_other_classes_and_already_cleared_are_left_alone(self):
        user32 = FakeUser32({101: "TkChild", 0x202: "SomethingElse"}, {"TkChild": 0x0008, "SomethingElse": 0x0003})
        with mock.patch.object(gui.os, "name", "nt"):
            changed = gui.no_full_redraw_on_resize(FakeRoot(), user32)
        self.assertEqual(changed, ["TkChild"])
        self.assertEqual(user32.set_calls, [])   # 이미 꺼져 있으면 쓰지 않는다
        self.assertEqual(user32.styles["SomethingElse"], 0x0003)

    def test_not_windows_does_nothing(self):
        user32 = FakeUser32({101: "TkChild"}, {"TkChild": 0x3})
        with mock.patch.object(gui.os, "name", "posix"):
            self.assertEqual(gui.no_full_redraw_on_resize(FakeRoot(), user32), [])
        self.assertEqual(user32.set_calls, [])

    def test_failure_is_swallowed(self):
        class Broken(FakeRoot):
            def winfo_id(self):
                raise gui.tk.TclError("창이 없다")
        with mock.patch.object(gui.os, "name", "nt"):
            self.assertEqual(gui.no_full_redraw_on_resize(Broken(), FakeUser32({}, {})), [])


class MouseButtonTest(unittest.TestCase):
    def test_primary_button_follows_swap_setting(self):
        with mock.patch.object(gui.os, "name", "nt"):
            self.assertTrue(gui.mouse_button_down(FakeUser32({}, {}, pressed={0x01})))
            self.assertFalse(gui.mouse_button_down(FakeUser32({}, {}, swapped=True, pressed={0x01})))
            self.assertTrue(gui.mouse_button_down(FakeUser32({}, {}, swapped=True, pressed={0x02})))

    def test_not_windows_is_never_down(self):
        with mock.patch.object(gui.os, "name", "posix"):
            self.assertFalse(gui.mouse_button_down(FakeUser32({}, {}, pressed={0x01})))


class FreezeHoldTest(unittest.TestCase):
    """1.0.5 — 단추를 누른 채 잠깐 멈춰도 끄는 도중에 카드를 풀지 않는다 (윈도우 실측: 2초 끌기에 6번 풀렸다)."""

    def make(self, down):
        root = FakeWidget()
        frame = mock.Mock()
        frame.winfo_ismapped.return_value = True
        frame.winfo_height.return_value = 500
        frame.winfo_x.return_value = frame.winfo_y.return_value = 0
        frame.winfo_width.return_value = 700
        clock = {"t": 0.0}
        with mock.patch.object(gui.tk.Misc, "bind") as bind:
            gui.freeze_while_resizing(root, frame, button_down=lambda: down["v"], clock=lambda: clock["t"])
        return root, bind.call_args[0][2], clock

    def drag(self, root, handler):
        with mock.patch.object(gui.tk.Pack, "pack_info", return_value={"fill": "both"}), \
                mock.patch.object(gui.tk.Pack, "pack_forget"), mock.patch.object(gui.tk.Place, "place_configure"), \
                mock.patch.object(gui.tk.Misc, "lower"):
            for h in (800, 790, 780):
                handler(SimpleNamespace(widget=root, height=h))

    def thaw(self, root):
        with mock.patch.object(gui.tk.Place, "place_forget") as forget, \
                mock.patch.object(gui.tk.Pack, "pack_configure") as pack:
            root.run_jobs()
        return pack.call_count

    def test_held_button_keeps_the_card_frozen_then_releases(self):
        down = {"v": True}
        root, handler, clock = self.make(down)
        self.drag(root, handler)
        clock["t"] = 0.3
        self.assertEqual(self.thaw(root), 0)       # 아직 누르고 있다 — 풀지 않고 다시 예약
        self.assertEqual(len(root.jobs), 1)
        down["v"] = False
        self.assertEqual(self.thaw(root), 1)       # 놓았다 — 한 번 푼다
        self.assertEqual(root.jobs, {})

    def test_gives_up_holding_after_the_limit(self):
        down = {"v": True}
        root, handler, clock = self.make(down)
        self.drag(root, handler)
        clock["t"] = gui.RESIZE_HOLD_MAX_MS / 1000 + 1
        self.assertEqual(self.thaw(root), 1)       # 단추 상태를 잘못 읽어도 멈춰 있지 않는다


if __name__ == "__main__":
    unittest.main()
