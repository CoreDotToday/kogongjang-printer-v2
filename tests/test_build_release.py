# -*- coding: utf-8 -*-
"""빌드 스크립트 (1.0.2) — 이름 · 시작 화면 그림 · 릴리스 설명. 빌드(Nuitka)는 돌리지 않는다."""
import os
import shutil
import tempfile
import unittest

import build_release
from app import VERSION


class BuildReleaseTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(build_release.EXE_NAME, "KogongjangPrinter.exe")
        self.assertEqual(build_release.ASSET_PREFIX, "KogongjangPrinter")
        self.assertEqual(build_release.LEGACY_ASSET_PREFIX, "CoreDotPrinter")   # 1.0.1 까지의 자동 업데이트가 찾는 이름

    def test_the_splash_is_drawn(self):
        from PIL import Image

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = build_release.make_splash(VERSION, os.path.join(folder, "splash.png"))
        self.assertIsNotNone(path)
        with Image.open(path) as img:
            self.assertEqual(img.size, (480, 220))
            self.assertEqual(img.getpixel((2, 2))[:3], build_release.SPLASH_SKY)   # 하늘색 바탕

    def test_release_notes_come_from_the_changelog(self):
        notes = build_release.release_notes(VERSION)
        self.assertTrue(notes.startswith(f"코끼리공장 프린터 {VERSION}"))
        self.assertIn(f"KogongjangPrinter-{VERSION}.exe", notes)
        self.assertIn(f"CoreDotPrinter-{VERSION}.exe", notes)
        self.assertIsNone(build_release.release_notes("0.0.0"))
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        self.assertTrue(build_release.write_release_notes(VERSION, os.path.join(folder, "notes.md")))
        self.assertFalse(build_release.write_release_notes("0.0.0", os.path.join(folder, "none.md")))
        self.assertFalse(os.path.exists(os.path.join(folder, "none.md")))


if __name__ == "__main__":
    unittest.main()
