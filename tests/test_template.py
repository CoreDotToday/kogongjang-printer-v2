# -*- coding: utf-8 -*-
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from app import template as tpl


def minimal_template(**overrides):
    data = {
        "name": "테스트",
        "background": "bg.png",
        "elements": [
            {"type": "text", "param": "name", "box_mm": [10, 20, 100, 30],
             "font": "nanum.ttf", "size_pt": 24},
        ],
    }
    data.update(overrides)
    return data


class ValidateTemplateTest(unittest.TestCase):
    def test_minimal_valid_fills_defaults(self):
        t = tpl.validate_template(minimal_template())
        self.assertEqual(t["size"], "A4")
        self.assertEqual(t["dpi"], 300)
        self.assertEqual(t["orientation"], "portrait")
        el = t["elements"][0]
        self.assertEqual(el["align"], "center")
        self.assertEqual(el["valign"], "middle")
        self.assertEqual(el["color"], "#000000")
        self.assertTrue(el["required"])

    def test_unknown_element_type_rejected(self):
        data = minimal_template()
        data["elements"][0]["type"] = "barcode"
        with self.assertRaises(tpl.TemplateError):
            tpl.validate_template(data)

    def test_bad_box_rejected(self):
        for bad in ([1, 2, 3], "box", [0, 0, -5, 10]):
            data = minimal_template()
            data["elements"][0]["box_mm"] = bad
            with self.assertRaises(tpl.TemplateError):
                tpl.validate_template(data)

    def test_duplicate_param_rejected(self):
        data = minimal_template()
        data["elements"].append({"type": "qr", "param": "name", "box_mm": [1, 1, 20, 20]})
        with self.assertRaises(tpl.TemplateError):
            tpl.validate_template(data)

    def test_qr_and_image_defaults(self):
        data = minimal_template()
        data["elements"].append({"type": "qr", "param": "qr", "box_mm": [1, 1, 20, 20]})
        data["elements"].append({"type": "image", "param": "photo", "box_mm": [1, 1, 20, 20],
                                 "required": False})
        t = tpl.validate_template(data)
        self.assertEqual(t["elements"][1]["color"], "#000000")
        self.assertEqual(t["elements"][2]["fit"], "cover")
        self.assertIsNone(t["elements"][2]["border"])
        self.assertFalse(t["elements"][2]["required"])

    def test_custom_size_and_landscape(self):
        t = tpl.validate_template(minimal_template(size=[100, 150], orientation="landscape"))
        self.assertEqual(tpl.page_size_mm(t), (150.0, 100.0))

    def test_a4_portrait_size(self):
        t = tpl.validate_template(minimal_template())
        self.assertEqual(tpl.page_size_mm(t), (210.0, 297.0))


class MmToPxTest(unittest.TestCase):
    def test_conversion(self):
        self.assertEqual(tpl.mm_to_px(25.4, 300), 300)
        self.assertEqual(tpl.mm_to_px(210, 300), 2480)


class ParamSchemaTest(unittest.TestCase):
    def test_schema(self):
        data = minimal_template()
        data["elements"].append({"type": "qr", "param": "qr", "box_mm": [1, 1, 20, 20],
                                 "required": False})
        schema = tpl.param_schema(tpl.validate_template(data))
        self.assertEqual(schema, [
            {"param": "name", "type": "text", "required": True},
            {"param": "qr", "type": "qr", "required": False},
        ])


class TemplateFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.bundled = os.path.join(self.tmp, "assets")
        for base in (self.data, self.bundled):
            os.makedirs(os.path.join(base, "templates"))
        self.p1 = mock.patch.object(tpl, "data_dir", lambda: self.data)
        self.p2 = mock.patch.object(tpl, "bundled_dir", lambda: self.bundled)
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, base, name, data):
        with open(os.path.join(base, "templates", name + ".json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_load_template_prefers_data_dir(self):
        self._write(self.bundled, "감사장", minimal_template(dpi=150))
        self._write(self.data, "감사장", minimal_template(dpi=200))
        self.assertEqual(tpl.load_template("감사장")["dpi"], 200)

    def test_load_template_not_found(self):
        with self.assertRaises(tpl.TemplateNotFound):
            tpl.load_template("없음")

    def test_resolve_asset_rejects_path_tricks(self):
        for bad in ("../x.json", "a/b.json", "a\\b.json", "C:evil.json", "..", "."):
            self.assertIsNone(tpl.resolve_asset("templates", bad))

    def test_list_templates_skips_invalid(self):
        self._write(self.data, "정상", minimal_template())
        self._write(self.data, "고장", {"elements": "broken"})
        names = [t["name"] for t in tpl.list_templates()]
        self.assertEqual(names, ["테스트"])   # minimal_template의 name 필드

    def test_ensure_default_data_copies_once(self):
        self._write(self.bundled, "감사장", minimal_template())
        tpl.ensure_default_data()
        target = os.path.join(self.data, "templates", "감사장.json")
        self.assertTrue(os.path.exists(target))
        with open(target, "w", encoding="utf-8") as f:   # 사용자 수정
            json.dump(minimal_template(dpi=96), f)
        tpl.ensure_default_data()                        # 재실행해도 덮어쓰지 않음
        with open(target, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["dpi"], 96)


if __name__ == "__main__":
    unittest.main()
