# -*- coding: utf-8 -*-
"""크롬 허용 미리 하기 (B6) — 키오스크 사이트 주소를 크롬 정책 LocalNetworkAccessAllowedForUrls 에 넣는다.

사용자 결정 (2026-10-21): 코어닷프린트 하나 깔고, 버튼 누르고, 윈도우의 [예] 만 누르면 끝나게. 진짜 관리자 창은 시험에서 띄울 수
없어 그 자리는 가짜로 — 넘기는 PowerShell 스크립트와 '아니요' 처리, 다시 읽어 확인을 본다. 이 사용자 범위는 시험용 키에 진짜로 써 본다.
"""
import os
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

    def test_the_machine_scope_is_written_as_admin_without_a_file_and_a_no_is_reported(self):
        """다시 점검의 리뷰: 예전엔 .reg 파일을 사용자 임시 폴더에 두고 관리자로 reg import — [예] 를 누르기 전까지 이 PC 의
        다른(관리자 아닌) 프로그램이 그 파일을 바꿔치기하면 사람의 [예] 로 HKLM 에 아무것이나 들어갔다. 이제 스크립트를 명령줄에 싣는다."""
        import base64

        seen = {}

        def declined(exe, params):
            seen["exe"] = exe
            seen["script"] = base64.b64decode(params.rsplit(" ", 1)[1]).decode("utf-16-le")
            return None   # 사람이 [아니요]

        ok, message = chrome_policy.write_machine(["https://photo.example.com"], path=self.path, run_elevated=declined)
        self.assertFalse(ok)
        self.assertIn("아니요", message)
        self.assertTrue(seen["exe"].lower().endswith("powershell.exe"))
        self.assertIn(f"HKLM:\\{self.path}", seen["script"])
        self.assertIn("-Name '1' -Value 'https://photo.example.com'", seen["script"])
        self.assertNotIn(".reg", seen["script"])

    def test_a_yes_that_did_not_land_is_not_reported_as_done(self):
        ok, message = chrome_policy.write_machine(["https://photo.example.com"], path=self.path, run_elevated=lambda e, p: 0)
        self.assertFalse(ok)                                  # 들어갔는지 다시 읽어 보니 없다 (예전엔 '넣었습니다' 라고 했다)
        self.assertNotIn("넣었습니다", message)

    def test_chrome_reads_the_machine_list_first(self):
        """크롬은 같은 정책이 HKLM 에 있으면 HKCU 를 보지 않는다 — 예전엔 이 사용자 범위에만 있어도 초록 '미리 허용됨' 이었다."""
        want = ["https://new.example"]
        self.assertEqual(chrome_policy.effective(["https://old.example"], want, want)[0], "machine-other")
        self.assertEqual(chrome_policy.effective([], want, want), ("ok", "이 사용자"))
        self.assertEqual(chrome_policy.effective(want, [], want), ("ok", "이 PC 전체"))
        self.assertEqual(chrome_policy.effective([], [], want)[0], "missing")


if __name__ == "__main__":
    unittest.main()
