# -*- coding: utf-8 -*-
"""Windows 자동 실행 이름 (1.0.2) — '코끼리공장 프린터' 로 등록하고, 옛 이름('코어닷투데이 프린터서버')은 그 경로가 지금 이 exe
일 때만 옮기고 지운다. 원래 코어닷프린터의 등록은 건드리지 않는다. 레지스트리는 가짜로."""
import os
import unittest
from unittest import mock

from app import autostart

THIS = r"C:\Users\pc\Desktop\CoreDotPrinter-1.0.1.exe"          # 1.0.1 로 깔렸다가 1.0.2 로 바뀐 exe (자리 · 이름 그대로)
OTHER = r"C:\Users\pc\Downloads\CoreDotPrinter-2.10.15.exe"     # 같은 PC 의 원래 코어닷프린터


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self, values):
        self.values = dict(values)

    def OpenKey(self, *_a):
        return "key"

    def CloseKey(self, _key):
        pass

    def QueryValueEx(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name], self.REG_SZ

    def SetValueEx(self, _key, name, _reserved, _type, value):
        self.values[name] = value

    def DeleteValue(self, _key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class AutostartNameTest(unittest.TestCase):
    def run_with(self, values, fn, exe=THIS):
        reg = FakeWinreg(values)
        with mock.patch.object(autostart, "winreg", reg), \
                mock.patch.object(autostart, "get_exe_path", return_value=exe), \
                mock.patch.object(autostart.os.path, "normcase", lambda p: p.lower()), \
                mock.patch.object(autostart.os.path, "normpath", lambda p: p):
            got = fn()
        return got, reg.values

    def test_the_names(self):
        self.assertEqual(autostart.REGISTRY_VALUE_NAME, "코끼리공장 프린터")
        self.assertEqual(autostart.LEGACY_VALUE_NAME, "코어닷투데이 프린터서버")

    def test_the_old_entry_of_this_exe_moves_to_the_new_name(self):
        got, values = self.run_with({autostart.LEGACY_VALUE_NAME: f'"{THIS}"'}, autostart.adopt_legacy)
        self.assertTrue(got)
        self.assertEqual(values, {autostart.REGISTRY_VALUE_NAME: f'"{THIS}"'})

    def test_the_path_compare_ignores_case(self):
        got, values = self.run_with({autostart.LEGACY_VALUE_NAME: f'"{THIS.upper()}"'}, autostart.adopt_legacy)
        self.assertTrue(got)
        self.assertNotIn(autostart.LEGACY_VALUE_NAME, values)

    def test_another_programs_old_entry_is_left_alone(self):
        before = {autostart.LEGACY_VALUE_NAME: f'"{OTHER}"'}
        got, values = self.run_with(before, autostart.adopt_legacy)
        self.assertFalse(got)
        self.assertEqual(values, before)

    def test_an_existing_new_entry_is_kept_and_the_old_one_of_this_exe_goes(self):
        newer = r"C:\Kiosk\KogongjangPrinter-1.0.2.exe"
        got, values = self.run_with({autostart.REGISTRY_VALUE_NAME: f'"{newer}"',
                                     autostart.LEGACY_VALUE_NAME: f'"{THIS}"'}, autostart.adopt_legacy)
        self.assertTrue(got)
        self.assertEqual(values, {autostart.REGISTRY_VALUE_NAME: f'"{newer}"'})

    def test_nothing_registered_means_nothing(self):
        got, values = self.run_with({}, autostart.adopt_legacy)
        self.assertFalse(got)
        self.assertEqual(values, {})

    def test_turning_on_writes_the_new_name_and_clears_only_our_old_entry(self):
        (ok, err), values = self.run_with({autostart.LEGACY_VALUE_NAME: f'"{THIS}"'},
                                          lambda: autostart.set_auto_start(True))
        self.assertTrue(ok)
        self.assertEqual(values, {autostart.REGISTRY_VALUE_NAME: f'"{THIS}"'})
        (ok, err), values = self.run_with({autostart.LEGACY_VALUE_NAME: f'"{OTHER}"'},
                                          lambda: autostart.set_auto_start(True))
        self.assertEqual(values, {autostart.REGISTRY_VALUE_NAME: f'"{THIS}"', autostart.LEGACY_VALUE_NAME: f'"{OTHER}"'})

    def test_turning_off_clears_both_names_of_this_exe_but_not_another_program(self):
        (ok, _), values = self.run_with({autostart.REGISTRY_VALUE_NAME: f'"{THIS}"',
                                         autostart.LEGACY_VALUE_NAME: f'"{THIS}"'},
                                        lambda: autostart.set_auto_start(False))
        self.assertTrue(ok)
        self.assertEqual(values, {})
        (ok, _), values = self.run_with({autostart.LEGACY_VALUE_NAME: f'"{OTHER}"'},
                                        lambda: autostart.set_auto_start(False))
        self.assertEqual(values, {autostart.LEGACY_VALUE_NAME: f'"{OTHER}"'})

    def test_is_this_exe(self):
        with mock.patch.object(autostart, "get_exe_path", return_value=os.path.abspath("x.exe")):
            self.assertTrue(autostart.is_this_exe(f'"{os.path.abspath("x.exe")}"'))
            self.assertFalse(autostart.is_this_exe(f'"{os.path.abspath("y.exe")}"'))
            self.assertFalse(autostart.is_this_exe(None))


if __name__ == "__main__":
    unittest.main()
