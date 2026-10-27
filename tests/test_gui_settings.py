"""껐다 켜도 남아야 하는 설정 (현장 2026-10-27) — 키오스크 주소 · 시작 옵션은 [저장] 을 안 눌러도 적은 값이 남고, 프린터가 중앙 PC 에
있는 PC 도 윈도우 시작 시 자동 실행을 켤 수 있다. 창은 띄우지 않는다 (위젯은 가짜). 실제 창으로 껐다 켜 보는 확인은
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
    def window(self, printer, central):
        w = SimpleNamespace(config=FakeConfig(), auto_start_var=SimpleNamespace(get=lambda: True, set=mock.Mock()),
                            selected_printer=var(printer), central_enabled_var=var(central),
                            _update_auto_start_info=mock.Mock(), _append_log=mock.Mock())
        return w

    def run_check(self, w):
        with mock.patch.object(gui.autostart, "set_auto_start", return_value=(True, None)) as reg, \
                mock.patch.object(gui.messagebox, "showwarning") as warn:
            gui.PrinterAPILauncher._on_auto_start_changed(w)
        return reg, warn

    def test_a_pc_whose_printers_are_at_the_central_can_auto_start(self):
        """중앙제어를 켠 PC 는 이 PC 에 고를 프린터가 없어도 — 예전엔 '먼저 프린터를 선택' 하며 체크를 풀었다."""
        w = self.window("", central=True)
        reg, warn = self.run_check(w)
        warn.assert_not_called()
        reg.assert_called_once_with(True)
        self.assertIs(w.config.data["auto_start"], True)
        self.assertNotIn("printer", w.config.data)    # 빈 프린터로 덮지 않는다

    def test_without_a_printer_or_the_central_it_still_asks_for_a_printer(self):
        w = self.window("", central=False)
        reg, warn = self.run_check(w)
        warn.assert_called_once()
        reg.assert_not_called()
        w.auto_start_var.set.assert_called_once_with(False)

    def test_with_a_printer_it_is_saved_as_before(self):
        w = self.window("Evolis Agilia", central=False)
        reg, warn = self.run_check(w)
        warn.assert_not_called()
        self.assertEqual(w.config.data, {"auto_start": True, "printer": "Evolis Agilia"})


if __name__ == "__main__":
    unittest.main()
