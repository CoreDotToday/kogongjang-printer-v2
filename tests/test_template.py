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

    def test_integral_float_dpi_accepted(self):
        t = tpl.validate_template(minimal_template(dpi=300.0))
        self.assertEqual(t["dpi"], 300)
        self.assertIsInstance(t["dpi"], int)

    def test_fractional_or_bool_dpi_rejected(self):
        for bad in (300.5, True, "300"):
            with self.assertRaises(tpl.TemplateError):
                tpl.validate_template(minimal_template(dpi=bad))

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

    def test_works_without_the_data_folder(self):
        """1.0.2 — 켤 때 exe 옆 data/ 를 풀지 않는다. data/ 가 없어도 exe 안의 기본 자원으로 API 가 그대로 된다."""
        shutil.rmtree(self.data)
        self._write(self.bundled, "감사장", minimal_template(dpi=150))
        self.assertEqual(tpl.load_template("감사장")["dpi"], 150)
        self.assertEqual([t["id"] for t in tpl.list_templates()], ["감사장"])
        self.assertFalse(os.path.exists(self.data))
        import inspect
        from app import gui
        self.assertNotIn("ensure_default_data", inspect.getsource(gui.PrinterAPILauncher.__init__))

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


class AssetAndSaveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.bundled = os.path.join(self.tmp, "assets")
        for base in (self.data, self.bundled):
            for kind in ("templates", "backgrounds", "fonts"):
                os.makedirs(os.path.join(base, kind))
        self.p1 = mock.patch.object(tpl, "data_dir", lambda: self.data)
        self.p2 = mock.patch.object(tpl, "bundled_dir", lambda: self.bundled)
        self.p1.start(); self.p2.start()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_template(self, base, stem, data):
        with open(os.path.join(base, "templates", stem + ".json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def test_load_template_sets_id_from_filename(self):
        self._write_template(self.data, "파일명", minimal_template())  # name 필드는 "테스트"
        t = tpl.load_template("파일명")
        self.assertEqual(t["id"], "파일명")
        self.assertEqual(t["name"], "테스트")

    def test_list_assets_merges_dedups_sorts(self):
        open(os.path.join(self.data, "backgrounds", "b.png"), "w").close()
        open(os.path.join(self.data, "backgrounds", "a.png"), "w").close()
        open(os.path.join(self.bundled, "backgrounds", "a.png"), "w").close()
        open(os.path.join(self.bundled, "backgrounds", "c.png"), "w").close()
        self.assertEqual(tpl.list_assets("backgrounds"), ["a.png", "b.png", "c.png"])

    def test_save_template_roundtrip_without_id_key(self):
        saved = tpl.save_template("감사장사본", minimal_template())
        self.assertEqual(saved["id"], "감사장사본")
        path = os.path.join(self.data, "templates", "감사장사본.json")
        with open(path, encoding="utf-8") as f:
            on_disk = json.load(f)
        self.assertNotIn("id", on_disk)
        self.assertEqual(tpl.load_template("감사장사본")["name"], "테스트")

    def test_save_template_strips_id_from_input(self):
        data = minimal_template()
        data["id"] = "무시됨"
        tpl.save_template("실제이름", data)
        with open(os.path.join(self.data, "templates", "실제이름.json"), encoding="utf-8") as f:
            self.assertNotIn("id", json.load(f))

    def test_save_template_rejects_bad_id(self):
        for bad in ("../x", "a/b", "C:evil", "", ".."):
            with self.assertRaises(tpl.TemplateError):
                tpl.save_template(bad, minimal_template())

    def test_save_template_rejects_invalid_data(self):
        with self.assertRaises(tpl.TemplateError):
            tpl.save_template("x", {"elements": "broken"})
        self.assertFalse(os.path.exists(os.path.join(self.data, "templates", "x.json")))

    def test_save_leaves_no_tmp_files(self):
        tpl.save_template("정상", minimal_template())
        leftovers = [f for f in os.listdir(os.path.join(self.data, "templates")) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class ImageParamSourceTest(unittest.TestCase):
    """템플릿 이미지 파라미터 — 기본으로 http(s) 주소는 거절 (이 PC 가 대신 받아 오는 SSRF, 1.0.2). 업로드 · data URI 는 그대로."""

    @staticmethod
    def png_bytes():
        import io

        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (4, 3), "red").save(buf, "PNG")
        return buf.getvalue()

    def cfg(self, **values):
        config = mock.Mock()
        config.get.side_effect = lambda k, d=None: values.get(k, d)
        return mock.patch("app.config.get_config", return_value=config)

    def test_a_remote_url_is_refused_by_default_without_fetching(self):
        from app import compose

        for url in ("http://192.168.0.1/admin.png", "https://example.com/a.png", "http://127.0.0.1:8000/status"):
            with self.cfg(), mock.patch.object(compose.urllib.request, "urlopen") as urlopen:
                with self.assertRaises(tpl.TemplateParamError) as caught:
                    compose._load_image_param(url, "photo")
            urlopen.assert_not_called()
            self.assertIn(compose.KEY_REMOTE_IMAGES, str(caught.exception))

    def test_upload_and_data_uri_still_work(self):
        import base64

        from app import compose
        data = self.png_bytes()
        with self.cfg():
            self.assertEqual(compose._load_image_param(data, "photo").size, (4, 3))
            uri = "data:image/png;base64," + base64.b64encode(data).decode()
            self.assertEqual(compose._load_image_param(uri, "photo").size, (4, 3))

    def test_the_setting_turns_remote_urls_back_on(self):
        import io

        from app import compose

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()
        with self.cfg(template_remote_images=True), \
                mock.patch.object(compose.urllib.request, "urlopen", return_value=Resp(self.png_bytes())) as urlopen:
            self.assertEqual(compose._load_image_param("http://lan-server/a.png", "photo").size, (4, 3))
        urlopen.assert_called_once()
        with self.cfg(template_remote_images="yes"):                              # true 만 켠 것으로 본다
            self.assertFalse(compose.remote_images_allowed())


if __name__ == "__main__":
    unittest.main()
