# -*- coding: utf-8 -*-
"""크롬 허용 미리 하기 (B6) — 키오스크 사이트 주소를 크롬 정책 LocalNetworkAccessAllowedForUrls 에 넣는다.

사용자 결정 (2026-10-21): 코어닷프린트 하나 깔고, 버튼 누르고, 윈도우의 [예] 만 누르면 끝나게. 진짜 관리자 창은 시험에서 띄울 수
없어 그 자리는 가짜로 — 넘기는 .reg 내용과 '아니요' 처리를 본다. 이 사용자 범위는 시험용 키에 진짜로 써 본다.
"""
import os
import re
import unittest
import uuid

from app import chrome_policy


class OriginTest(unittest.TestCase):
    def test_the_site_origin_is_what_goes_into_the_policy(self):
        self.assertEqual(chrome_policy.origin_of("https://Photo.Example.com/kiosk?x=1#a"), "https://photo.example.com")
        self.assertEqual(chrome_policy.origin_of("http://10.0.0.5:5173/"), "http://10.0.0.5:5173")
        self.assertEqual(chrome_policy.origin_of("http://localhost:4173/"), "")   # 이 PC 자신 — 묻지 않는다
        self.assertEqual(chrome_policy.origin_of("file:///C:/x.html"), "")
        self.assertEqual(chrome_policy.origins(["https://a.com/x", "https://a.com/y", "", "https://b.com"]),
                         ["https://a.com", "https://b.com"])

    def test_existing_entries_are_kept(self):
        self.assertEqual(chrome_policy.merged(["https://old.com"], ["https://a.com", "https://old.com"]),
                         ["https://old.com", "https://a.com"])


@unittest.skipUnless(os.name == "nt", "윈도우 레지스트리")
class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.path = rf"Software\CoreDotPrinterTest\{uuid.uuid4().hex[:8]}"
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        import winreg

        for key in (self.path, r"Software\CoreDotPrinterTest"):   # 시험 키와 (비었으면) 그 위 — 레지스트리에 남기지 않는다
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass

    def test_the_user_scope_is_written_without_admin_and_read_back(self):
        chrome_policy.write_user(["https://old.com"], path=self.path)
        values = chrome_policy.write_user(["https://a.com", "https://old.com"], path=self.path)
        self.assertEqual(values, ["https://old.com", "https://a.com"])
        self.assertEqual(chrome_policy.read(False, self.path), ["https://old.com", "https://a.com"])

    def test_the_machine_scope_imports_a_reg_file_as_admin_and_a_no_is_reported(self):
        seen = {}

        def declined(exe, params):
            path = re.search(r'"(.+)"', params).group(1)
            with open(path, encoding="utf-16") as f:
                seen["text"] = f.read()
            seen["exe"] = exe
            return None   # 사람이 [아니요]

        ok, message = chrome_policy.write_machine(["https://photo.example.com"], path=self.path, run_elevated=declined)
        self.assertFalse(ok)
        self.assertIn("아니요", message)
        self.assertTrue(seen["exe"].lower().endswith("reg.exe"))
        self.assertIn(f"[HKEY_LOCAL_MACHINE\\{self.path}]", seen["text"])
        self.assertIn('"1"="https://photo.example.com"', seen["text"])
        self.assertTrue(seen["text"].startswith("Windows Registry Editor Version 5.00"))


if __name__ == "__main__":
    unittest.main()
