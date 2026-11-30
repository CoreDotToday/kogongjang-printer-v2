"""[기본] 탭 프린터 줄의 '→ USB006 로 대신' (1.0.3) — 줄 끝 용지 글 뒤에 붙이면 720 폭 창에서 잘려 보이지 않아
줄 아래 따로 한 줄로 보인다 (2차 점검, 맥에서 창을 띄워 확인). 창은 띄우지 않는다 (위젯은 가짜)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app import gui


class FakeNote:
    def __init__(self):
        self.manager = ""
        self.text = ""
        self.packed_after = None

    def configure(self, text=None, **_):
        if text is not None:
            self.text = text

    def winfo_manager(self):
        return self.manager

    def pack(self, after=None, **_):
        self.manager, self.packed_after = "pack", after

    def pack_forget(self):
        self.manager = ""


def row(printer="EPSON L8050 Series", devmode=b"x", paper=None):
    return {"frame": object(), "combo": SimpleNamespace(get=lambda: printer), "devmode": devmode,
            "paper": paper or {"width_mm": 210, "height_mm": 297},
            "summary": mock.Mock(), "swap_note": FakeNote()}


def window(swaps):
    w = SimpleNamespace(_printer_swaps=swaps)
    for name in ("_swap_text", "_refresh_swap_note", "_refresh_row_summary"):
        setattr(w, name, getattr(gui.PrinterAPILauncher, name).__get__(w))
    w._paper_size_text = gui.PrinterAPILauncher._paper_size_text
    w._default_paper = lambda printer: None
    return w


class SwapNoteTest(unittest.TestCase):
    SWAP = {"EPSON L8050 Series": ("EPSON L8050 Series (2 복사)", "USB006")}

    def test_swap_is_a_line_under_the_row_not_after_the_paper(self):
        w, r = window(self.SWAP), row()
        w._refresh_row_summary(r)
        summary = r["summary"].configure.call_args.kwargs["text"]
        self.assertEqual(summary, "✔ 210×297mm")   # 용지 글만 — 대신 쓰는 대기열은 줄 아래에
        self.assertEqual(r["swap_note"].manager, "pack")
        self.assertIs(r["swap_note"].packed_after, r["frame"])
        self.assertEqual(r["swap_note"].text,
                         "→ USB006 로 대신 — 꽂혀 있지 않아 같은 기종 EPSON L8050 Series (2 복사) 로 보냅니다")

    def test_note_hides_again_when_the_printer_is_back(self):
        w, r = window(dict(self.SWAP)), row()
        w._refresh_row_summary(r)
        w._printer_swaps = {}
        w._refresh_row_summary(r)
        self.assertEqual(r["swap_note"].manager, "")

    def test_no_note_for_rows_that_are_not_swapped(self):
        w, r = window(self.SWAP), row(printer="Canon SELPHY CP1500")
        w._refresh_row_summary(r)
        self.assertEqual(r["swap_note"].manager, "")
        self.assertEqual(w._swap_text(r), "")

    def test_queue_name_when_the_port_is_unknown(self):
        w = window({"EPSON L8050 Series": ("EPSON L8050 Series (2 복사)", "")})
        self.assertEqual(w._swap_text(row()), "→ EPSON L8050 Series (2 복사) 로 대신 — 꽂혀 있지 않아 같은 기종으로 보냅니다")


if __name__ == "__main__":
    unittest.main()
