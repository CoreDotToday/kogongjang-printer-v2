"""껐다 켜도 남아야 하는 설정 (현장 2026-10-27) — 키오스크 주소 · 시작 옵션은 [저장] 을 안 눌러도 적은 값이 남고,
윈도우 시작 시 자동 실행은 프린터를 고른 뒤에 켠다. 창은 띄우지 않는다 (위젯은 가짜). 실제 창으로 껐다 켜 보는 확인은
card_print_v2 쪽이 아닌 시험 스크립트(gui_save_check)로 했다."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import gui


class FakeConfig:
    def __init__(self, **data):
        self.data = dict(data)
        self.writes = []

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.writes.append(key)


def var(value):
    return SimpleNamespace(get=lambda: value, set=mock.Mock())


def window(url="", args=(), **config):
    w = SimpleNamespace(config=FakeConfig(**config), kiosk_url_var=var(url))
    w._kiosk_arg_values = lambda: list(args)
    return w


class RememberKioskInputsTest(unittest.TestCase):
    def test_a_typed_url_and_options_are_kept_without_pressing_save(self):
        w = window("https://uc-jisanhak.chldo.ai", ["--disable-pinch"])
        gui.PrinterAPILauncher._remember_kiosk_inputs(w)
        self.assertEqual(w.config.data["kiosk_url"], "https://uc-jisanhak.chldo.ai")
        self.assertEqual(w.config.data["kiosk_args"], ["--disable-pinch"])

    def test_nothing_is_written_when_nothing_changed(self):
        w = window("https://a", ["--x"], kiosk_url="https://a", kiosk_args=["--x"])
        gui.PrinterAPILauncher._remember_kiosk_inputs(w)
        self.assertEqual(w.config.writes, [])

    def test_an_empty_url_box_does_not_erase_the_saved_url(self):
        """지우기는 [삭제] — 칸을 비운 채 벗어났다고 저장된 주소를 지우지 않는다."""
        w = window("  ", kiosk_url="https://a")
        gui.PrinterAPILauncher._remember_kiosk_inputs(w)
        self.assertEqual(w.config.data["kiosk_url"], "https://a")

    def test_emptied_option_boxes_are_kept_empty(self):
        w = window("https://a", [], kiosk_url="https://a", kiosk_args=["--x"])
        gui.PrinterAPILauncher._remember_kiosk_inputs(w)
        self.assertEqual(w.config.data["kiosk_args"], [])

    def test_a_failure_never_breaks_closing(self):
        w = window("https://a")
        w.config.set = mock.Mock(side_effect=OSError("disk"))
        gui.PrinterAPILauncher._remember_kiosk_inputs(w)   # 예외가 밖으로 나오지 않는다 (닫기 · 키오스크 열기가 멈추지 않게)


class AutoStartTest(unittest.TestCase):
    def window(self, printer):
        w = SimpleNamespace(config=FakeConfig(), auto_start_var=SimpleNamespace(get=lambda: True, set=mock.Mock()),
                            selected_printer=var(printer),
                            _update_auto_start_info=mock.Mock(), _append_log=mock.Mock())
        return w

    def run_check(self, w):
        with mock.patch.object(gui.autostart, "set_auto_start", return_value=(True, None)) as reg, \
                mock.patch.object(gui.messagebox, "showwarning") as warn:
            gui.PrinterAPILauncher._on_auto_start_changed(w)
        return reg, warn

    def test_without_a_printer_it_asks_for_a_printer(self):
        w = self.window("")
        reg, warn = self.run_check(w)
        warn.assert_called_once()
        reg.assert_not_called()
        w.auto_start_var.set.assert_called_once_with(False)

    def test_with_a_printer_it_is_saved_as_before(self):
        w = self.window("Evolis Agilia")
        reg, warn = self.run_check(w)
        warn.assert_not_called()
        self.assertEqual(w.config.data, {"auto_start": True, "printer": "Evolis Agilia"})


class AdvancedSettingsTest(unittest.TestCase):
    """[고급 설정] 접기 (1.0.2) — 기본은 접힘, 편 상태는 설정에 남는다. 칸의 동작은 그대로다."""

    def window(self, **config):
        return SimpleNamespace(config=FakeConfig(**config), advanced_frame=mock.Mock(), advanced_button=mock.Mock(),
                               _fit_extra_rows=mock.Mock(), _advanced_open=False)

    def test_opening_shows_the_fields_and_is_remembered(self):
        w = self.window()
        w._show_advanced = lambda open_, remember=True: gui.PrinterAPILauncher._show_advanced(w, open_, remember)
        gui.PrinterAPILauncher._toggle_advanced(w)
        w.advanced_frame.pack.assert_called_once()
        self.assertEqual(w.config.data, {gui.ADVANCED_OPEN_KEY: True})
        self.assertIn("▾", w.advanced_button.configure.call_args.kwargs["text"])
        gui.PrinterAPILauncher._toggle_advanced(w)
        w.advanced_frame.pack_forget.assert_called_once()
        self.assertEqual(w.config.data, {gui.ADVANCED_OPEN_KEY: False})
        self.assertEqual(w._fit_extra_rows.call_count, 2)   # 편 만큼 창 높이를 맞춘다

    def test_folding_scrolls_the_basic_tab_back_to_the_top(self):
        """아래로 내린 채 접으면 줄어든 칸이 보이는 곳 위로 밀려나 빈 칸만 보였다 (2차 점검 — 맥에서 창을 띄워 찾음)."""
        w = self.window()
        w.basic_body = SimpleNamespace(_parent_canvas=mock.Mock())
        gui.PrinterAPILauncher._show_advanced(w, True)
        w.basic_body._parent_canvas.yview_moveto.assert_not_called()   # 펼 때는 그 자리 그대로
        gui.PrinterAPILauncher._show_advanced(w, False)
        w.basic_body._parent_canvas.yview_moveto.assert_called_once_with(0)

    def test_restoring_at_start_does_not_write_the_config(self):
        w = self.window()
        gui.PrinterAPILauncher._show_advanced(w, True, remember=False)
        self.assertTrue(w._advanced_open)
        self.assertEqual(w.config.writes, [])


class RecentLinesTest(unittest.TestCase):
    def test_the_basic_tab_shows_the_last_lines_in_colour(self):
        labels = [mock.Mock() for _ in range(gui.RECENT_LINES)]
        w = SimpleNamespace(_recent_labels=labels)
        feed = gui.events.Feed()
        with mock.patch.object(gui.events, "feed", feed):
            gui.PrinterAPILauncher._refresh_recent_lines(w)
            self.assertEqual(labels[0].configure.call_args.kwargs["text"], "아직 기록이 없습니다")
            for pair in (gui.events.print_sent("EPSON"), gui.events.printer_problem("EPSON", "용지가 없습니다"),
                         gui.events.printer_ok("EPSON"), gui.events.print_received("EPSON")):
                gui.events.note(pair)
            gui.PrinterAPILauncher._refresh_recent_lines(w)
        shown = [(label.configure.call_args.kwargs["text"].split("   ", 1)[1], label.configure.call_args.kwargs["text_color"])
                 for label in labels]
        self.assertEqual(shown, [("용지가 없습니다 (EPSON)", gui.theme.BAD), ("다시 정상입니다 (EPSON)", gui.theme.OK),
                                 ("증서 1장을 받았습니다 (EPSON)", gui.theme.INK)])


class WindowHeightTest(unittest.TestCase):
    """처음 창 높이 — 화면 작업 영역에 맞춰 줄인다 (1.0.2: 870 · 최소 720 이면 1366×768 · 125% 에서 아래가 잘렸다)."""

    def test_fits_the_work_area(self):
        self.assertEqual(gui.WINDOW_MIN_HEIGHT, 600)
        self.assertEqual(gui.start_height(728), 688)                      # 1366×768, 작업 표시줄 40
        self.assertEqual(gui.start_height(1032, 1.25), 785)               # 1920×1080 · 125%
        self.assertEqual(gui.start_height(1400), gui.WINDOW_HEIGHT)       # 넉넉하면 그대로 870
        self.assertEqual(gui.start_height(400), gui.WINDOW_MIN_HEIGHT)    # 너무 낮아도 최소 높이는 지킨다

    def test_the_work_area_falls_back_to_the_screen_height(self):
        root = mock.Mock()
        root.winfo_screenheight.return_value = 768
        with mock.patch.object(gui.os, "name", "posix"):
            self.assertEqual(gui.work_area(root), (0, 768 - gui.FALLBACK_TASKBAR))

    def test_a_low_screen_puts_the_window_at_the_top(self):
        w = SimpleNamespace(root=mock.Mock())
        w.root._get_window_scaling.return_value = 1.0
        w.root.winfo_screenwidth.return_value = 1366
        with mock.patch.object(gui, "work_area", return_value=(0, 728)):
            self.assertEqual(gui.PrinterAPILauncher._start_geometry(w), f"{gui.WINDOW_WIDTH}x688+323+0")
        with mock.patch.object(gui, "work_area", return_value=(0, 1400)):
            self.assertEqual(gui.PrinterAPILauncher._start_geometry(w), f"{gui.WINDOW_WIDTH}x{gui.WINDOW_HEIGHT}")


if __name__ == "__main__":
    unittest.main()
