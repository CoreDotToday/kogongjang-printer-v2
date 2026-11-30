# -*- coding: utf-8 -*-
"""키오스크 크롬 카메라 자동 허용 — 전용 프로필 Preferences 에 적는다 (2026-11-30, 설치본 정책 대신)."""
import json
import os
import tempfile
import unittest

from app import kiosk


class AllowCameraTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.prefs = os.path.join(self.dir, "Default", "Preferences")

    def table(self):
        with open(self.prefs, encoding="utf-8") as f:
            return json.load(f)["profile"]["content_settings"]["exceptions"]["media_stream_camera"]

    def test_origin_key(self):
        self.assertEqual(kiosk._site_origin("https://imaum-kiosk.chldo.ai/?printer=1"), "https://imaum-kiosk.chldo.ai:443,*")
        self.assertEqual(kiosk._site_origin("http://localhost:3000/x"), "http://localhost:3000,*")
        self.assertIsNone(kiosk._site_origin("file:///C:/a.html"))
        self.assertIsNone(kiosk._site_origin(""))

    def test_first_run_creates_preferences(self):
        self.assertTrue(kiosk.allow_camera("https://imaum-kiosk.chldo.ai", self.dir))
        self.assertEqual(self.table(), {"https://imaum-kiosk.chldo.ai:443,*": {"setting": 1}})

    def test_keeps_other_settings_and_is_idempotent(self):
        os.makedirs(os.path.dirname(self.prefs))
        with open(self.prefs, "w", encoding="utf-8") as f:
            json.dump({"browser": {"x": 1}, "profile": {"content_settings": {"exceptions": {
                "media_stream_camera": {"https://other.example:443,*": {"setting": 2}}}}}}, f)
        self.assertTrue(kiosk.allow_camera("https://jangnangam-kiosk.chldo.ai", self.dir))
        self.assertFalse(kiosk.allow_camera("https://jangnangam-kiosk.chldo.ai/", self.dir))   # 이미 있으면 그대로
        with open(self.prefs, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["browser"], {"x": 1})
        self.assertEqual(self.table()["https://other.example:443,*"], {"setting": 2})
        self.assertEqual(self.table()["https://jangnangam-kiosk.chldo.ai:443,*"], {"setting": 1})

    def test_broken_preferences_left_alone(self):
        os.makedirs(os.path.dirname(self.prefs))
        with open(self.prefs, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertFalse(kiosk.allow_camera("https://imaum-kiosk.chldo.ai", self.dir))
        with open(self.prefs, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{not json")


if __name__ == "__main__":
    unittest.main()
