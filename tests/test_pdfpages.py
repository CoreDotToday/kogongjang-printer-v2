"""PDF 인쇄 (2026-11-10) — 쪽마다 그림으로, 두 쪽이면 앞 · 뒤 양면 카드처럼."""
import io
import os
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from app import api, duplex, pdfpages


def pdf(*colors, size=(1016, 638), dpi=300):
    """쪽마다 한 색으로 칠한 PDF. Pillow 는 resolution 으로 쪽 크기(포인트)를 정한다."""
    pages = [Image.new("RGB", size, c) for c in colors]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", resolution=dpi, save_all=True, append_images=pages[1:])
    return buf.getvalue()


def png(size=(1016, 638), color="white"):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


class Upload:
    def __init__(self, data, filename="card.pdf"):
        self.file = io.BytesIO(data)
        self.filename = filename


def near(pixel, color, tolerance=8):
    return all(abs(a - b) <= tolerance for a, b in zip(pixel, color))


class ToImageTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def write(self, data, name="in.pdf"):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_recognises_pdf_by_content_not_name(self):
        self.assertTrue(pdfpages.is_pdf(self.write(pdf("red"), "card.png")))
        self.assertFalse(pdfpages.is_pdf(self.write(png(), "card.pdf")))

    def test_two_pages_become_a_two_page_file_front_then_back(self):
        out, pages, size = pdfpages.to_image(self.write(pdf("red", "blue")), os.path.join(self.folder, "out"))
        self.assertEqual(pages, 2)
        self.assertTrue(out.endswith(duplex.SUFFIX))
        self.assertEqual(duplex.pages(out), 2)
        self.assertEqual(size, (1016, 638))   # 300dpi 로 그린 CR80 — 보낸 그림과 같은 크기
        with Image.open(out) as img:
            self.assertTrue(near(img.convert("RGB").getpixel((500, 300)), (255, 0, 0)))
            img.seek(1)
            self.assertEqual(img.size, (1016, 638))
            self.assertTrue(near(img.convert("RGB").getpixel((500, 300)), (0, 0, 255)))

    def test_one_page_is_a_plain_png(self):
        out, pages, size = pdfpages.to_image(self.write(pdf("green")), os.path.join(self.folder, "out"))
        self.assertEqual(pages, 1)
        self.assertTrue(out.endswith(".png"))
        self.assertEqual(duplex.pages(out), 1)

    def test_back_of_another_size_is_fitted_to_the_front(self):
        front = Image.new("RGB", (1016, 638), "red")
        back = Image.new("RGB", (508, 319), "blue")
        buf = io.BytesIO()
        front.save(buf, "PDF", resolution=300, save_all=True, append_images=[back])
        out, _, size = pdfpages.to_image(self.write(buf.getvalue()), os.path.join(self.folder, "out"))
        with Image.open(out) as img:
            img.seek(1)
            self.assertEqual(img.size, size)

    def test_huge_pages_are_drawn_within_the_limit(self):
        # 1m x 1m 쪽 — 300dpi 그대로면 11811px 사방이다
        out, _, size = pdfpages.to_image(self.write(pdf("white", size=(1000, 1000), dpi=25.4)),
                                         os.path.join(self.folder, "out"))
        self.assertLessEqual(max(size), pdfpages.MAX_SIDE)

    def test_more_than_two_pages_is_refused(self):
        with self.assertRaises(pdfpages.NotPrintable):
            pdfpages.to_image(self.write(pdf("red", "green", "blue")), os.path.join(self.folder, "out"))

    def test_broken_pdf_is_refused(self):
        with self.assertRaises(pdfpages.NotPrintable):
            pdfpages.to_image(self.write(b"%PDF-1.7\nnot really"), os.path.join(self.folder, "out"))


class PrintImagePdfTest(unittest.TestCase):
    def take(self, upload, back=None, supports=True, central_link=None):
        submitted = {}

        def submit(path, printer, **kw):
            submitted["pages"] = duplex.pages(path)
            submitted["printer"] = printer
            submitted["filename"] = kw.get("filename")
            return "job-1"

        box = mock.Mock()
        box.get.return_value = None
        with mock.patch.object(api, "_get_outbox", return_value=box), \
                mock.patch.object(api.central, "get_link", return_value=central_link), \
                mock.patch.object(api, "_forward_to_central", return_value=None) as forward, \
                mock.patch.object(api, "_route_card", return_value=("CARD", None, "first")) as route, \
                mock.patch.object(api.printing, "supports_duplex", return_value=supports), \
                mock.patch.object(api.jobs, "submit", side_effect=submit):
            result = api._take_print(upload, None, None, None, None, {"job_key": "k-1"}, back)
        return result, submitted, forward, route

    def test_two_page_pdf_prints_as_one_duplex_job(self):
        link = mock.Mock(enabled=True)
        result, submitted, forward, route = self.take(Upload(pdf("red", "blue")), central_link=link)
        self.assertEqual(submitted, {"pages": 2, "printer": "CARD", "filename": "card.tif"})
        self.assertTrue(result["duplex"])
        self.assertEqual(result["file"], "card.pdf")
        # 중앙제어면 중앙으로 먼저 (두 쪽짜리 TIFF 그대로) — 중앙이 받지 않았을 때(None)만 이 PC 에서
        forward.assert_called_once()
        self.assertEqual(forward.call_args.args[1], "card.tif")
        self.assertEqual(route.call_args.args[-1], (1016, 638))   # 줄 고르기는 앞면 크기로

    def test_one_page_pdf_is_like_a_single_picture(self):
        result, submitted, forward, _ = self.take(Upload(pdf("red")))
        self.assertEqual(submitted["pages"], 1)
        self.assertEqual(submitted["filename"], "card.png")
        self.assertNotIn("duplex", result)
        forward.assert_called_once()
        self.assertEqual(forward.call_args.args[1], "card.png")

    def test_two_page_pdf_on_a_one_sided_printer_is_refused_before_the_queue(self):
        with self.assertRaises(HTTPException) as caught:
            self.take(Upload(pdf("red", "blue")), supports=False)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.headers, {"X-Print-Reason": "no-duplex"})

    def test_pdf_with_back_is_refused(self):
        with self.assertRaises(HTTPException) as caught:
            self.take(Upload(pdf("red")), back=Upload(png(), "back.png"))
        self.assertEqual(caught.exception.status_code, 400)

    def test_three_page_pdf_is_refused(self):
        with self.assertRaises(HTTPException) as caught:
            self.take(Upload(pdf("red", "green", "blue")))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("2쪽", caught.exception.detail)

    def test_no_temporary_files_are_left_when_refused(self):
        before = set(os.listdir(tempfile.gettempdir()))
        with self.assertRaises(HTTPException):
            self.take(Upload(pdf("red", "green", "blue")))
        self.assertEqual(set(os.listdir(tempfile.gettempdir())) - before, set())


if __name__ == "__main__":
    unittest.main()
