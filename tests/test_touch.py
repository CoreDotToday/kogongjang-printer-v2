# -*- coding: utf-8 -*-
"""touch 모듈 — 마우스 메시지가 터치에서 왔는지 판정 (순수 로직). 화면 동작은 터치 기기에서 수동 확인."""
import unittest

from app import touch


class IsTouchMessageTest(unittest.TestCase):
    def test_touch_signature(self):
        self.assertTrue(touch.is_touch_message(0xFF515780))
        self.assertTrue(touch.is_touch_message(0xFF5157FF))      # 아래 7비트는 접촉 번호 — 무엇이든 터치다

    def test_pen_is_not_touch(self):
        """펜도 같은 표식을 쓰지만 터치 비트가 꺼져 있다 — 펜은 키보드를 띄우지 않는다."""
        self.assertFalse(touch.is_touch_message(0xFF515700))
        self.assertFalse(touch.is_touch_message(0xFF51577F))

    def test_mouse_is_not_touch(self):
        for extra in (0, 1, 0x80, 0xFF515680, 0x12345680):
            self.assertFalse(touch.is_touch_message(extra), hex(extra))

    def test_64bit_value_uses_low_32_bits(self):
        """64비트 Windows에서는 값이 부호 확장되어 온다."""
        self.assertTrue(touch.is_touch_message(0xFFFFFFFFFF515780))


class NonWindowsTest(unittest.TestCase):
    def test_no_op_outside_windows(self):
        import os
        from unittest import mock
        with mock.patch.object(os, "name", "posix"):
            self.assertFalse(touch.last_input_was_touch())
            self.assertFalse(touch.show_keyboard())
            self.assertFalse(touch.hide_keyboard())
            self.assertIsNone(touch.keyboard_visible())


if __name__ == "__main__":
    unittest.main()
