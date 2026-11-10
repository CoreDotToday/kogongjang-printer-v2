"""양면 카드 (2026-11-09) — back 을 함께 받으면 두 쪽짜리 한 파일로, 양면을 켜고, 못 하는 프린터는 큐에 넣기 전에 거절."""
import io
import os
import struct
import tempfile
import unittest
from unittest import mock

from fastapi import HTTPException
from PIL import Image

from app import api, devmode, duplex, printing


def png(size=(1016, 638), color="white", mode="RGB"):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, "PNG")
    return buf.getvalue()


def blob(fields=0, duplex_value=0):
    out = bytearray(220)
    struct.pack_into("<4H", out, 64, 0x401, 1, 220, 0)
    struct.pack_into("<I", out, 72, fields)
    struct.pack_into("<h", out, 94, duplex_value)
    return bytes(out)


class Upload:
    def __init__(self, data, filename="card.png"):
        self.file = io.BytesIO(data)
        self.filename = filename


class DevmodeDuplexTest(unittest.TestCase):
    def test_reads_duplex_only_when_the_field_is_in_use(self):
        self.assertIsNone(devmode.duplex_of(blob()))
        self.assertIsNone(devmode.duplex_of(b"short"))
        self.assertEqual(devmode.duplex_of(blob(0x1000, devmode.DMDUP_HORIZONTAL)), devmode.DMDUP_HORIZONTAL)

    def test_with_duplex_sets_the_field_and_keeps_the_rest(self):
        before = blob(0x2)
        after = devmode.with_duplex(before)
        self.assertEqual(devmode.duplex_of(after), devmode.DMDUP_VERTICAL)
        (fields,) = struct.unpack_from("<I", after, 72)
        self.assertEqual(fields, 0x2 | 0x1000)
        self.assertEqual(after[:72], before[:72])
        self.assertEqual(after[96:], before[96:])
        with self.assertRaises(ValueError):
            devmode.with_duplex(b"short")


class TwoSidedFileTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()

    def write(self, name, data):
        path = os.path.join(self.folder, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_front_and_back_become_two_pages_of_the_front_size(self):
        front = self.write("f.png", png(color="red"))
        back = self.write("b.png", png((508, 319), color="blue", mode="RGBA"))
        out = os.path.join(self.folder, "card.tif")
        self.assertEqual(duplex.two_sided(front, back, out), (1016, 638))
        self.assertEqual(duplex.pages(out), 2)
        with Image.open(out) as img:
            self.assertEqual(img.convert("RGB").getpixel((5, 5)), (255, 0, 0))
            img.seek(1)
            self.assertEqual(img.size, (1016, 638))
            self.assertEqual(img.convert("RGB").getpixel((5, 5)), (0, 0, 255))

    def test_transparent_back_prints_white(self):
        front = self.write("f.png", png())
        back = self.write("b.png", png(color=(0, 0, 0, 0), mode="RGBA"))
        out = os.path.join(self.folder, "card.tif")
        duplex.two_sided(front, back, out)
        with Image.open(out) as img:
            img.seek(1)
            self.assertEqual(img.convert("RGB").getpixel((5, 5)), (255, 255, 255))

    def test_a_single_png_is_one_page(self):
        self.assertEqual(duplex.pages(self.write("f.png", png())), 1)


class PrintImageDuplexTest(unittest.TestCase):
    def take(self, back, supports=True, central_link=None):
        submitted = {}

        def submit(path, printer, **kw):
            submitted["pages"] = duplex.pages(path)
            submitted["printer"] = printer
            return "job-1"

        box = mock.Mock()
        box.get.return_value = None
        with mock.patch.object(api, "_get_outbox", return_value=box), \
                mock.patch.object(api.central, "get_link", return_value=central_link), \
                mock.patch.object(api, "_forward_to_central", return_value=None) as forward, \
                mock.patch.object(api, "_route_card", return_value=("CARD", None, "first")), \
                mock.patch.object(api.printing, "supports_duplex", return_value=supports), \
                mock.patch.object(api.jobs, "submit", side_effect=submit):
            result = api._take_print(Upload(png()), None, None, None, None, {"job_key": "k-1"}, back)
        return result, submitted, forward

    def test_front_only_still_prints_one_page(self):
        result, submitted, forward = self.take(None)
        self.assertEqual(submitted["pages"], 1)
        self.assertNotIn("duplex", result)
        forward.assert_called_once()

    def test_back_makes_one_two_page_job(self):
        result, submitted, forward = self.take(Upload(png(color="blue")))
        self.assertEqual(submitted, {"pages": 2, "printer": "CARD"})
        self.assertTrue(result["duplex"])

    def test_back_goes_to_central_as_one_two_page_tiff(self):
        """현장(11-10): 넘기기만 하는 PC 에 온 양면 카드가 그 PC 에 없는 카드 프린터를 찾다 못 나왔다 — 중앙으로 넘긴다."""
        sent = {}

        def forward(tmp_path, filename, *args):
            sent["pages"], sent["filename"] = duplex.pages(tmp_path), filename
            return {"status": "queued", "central": True}

        box = mock.Mock()
        box.get.return_value = None
        with mock.patch.object(api, "_get_outbox", return_value=box), \
                mock.patch.object(api, "_forward_to_central", side_effect=forward), \
                mock.patch.object(api.jobs, "submit", side_effect=AssertionError("이 PC 에서 찍지 않는다")):
            result = api._take_print(Upload(png()), None, None, None, None, {"job_key": "k-1"}, Upload(png(color="blue")))
        self.assertEqual(sent, {"pages": 2, "filename": "card.tif"})
        self.assertTrue(result["central"])

    def test_two_page_tiff_is_labelled_for_central(self):
        self.assertEqual(api._content_type("card.tif"), "image/tiff")
        self.assertEqual(api._content_type("card.png"), "image/png")
        self.assertEqual(api._content_type("card.JPG"), "image/jpeg")
        self.assertEqual(api._content_type(None), "image/png")

    def test_a_printer_without_duplex_is_refused_before_queueing(self):
        with self.assertRaises(HTTPException) as caught:
            self.take(Upload(png()), supports=False)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(caught.exception.headers, {"X-Print-Reason": "no-duplex"})

    def test_a_broken_back_is_refused(self):
        with self.assertRaises(HTTPException) as caught:
            self.take(Upload(b"not an image"))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("뒷면", caught.exception.detail)


class CentralCommandDuplexTest(unittest.TestCase):
    """중앙이 보낸 양면 카드(두 쪽짜리) — 양면을 못 하는 프린터면 큐에 넣지 않고 실패로 (뒷면이 다음 카드를 버리지 않게)."""

    def printers(self):
        from app import central

        submit = mock.Mock(return_value="job-1")
        printers = central.LocalPrinters(submit, mock.Mock(return_value={"status": "done", "win_job": 7}),
                                         lambda k, d=None: d)
        printers.devmode_for = lambda printer, paper: None
        return printers, submit

    def two_pages(self):
        folder = tempfile.mkdtemp()
        out = os.path.join(folder, "card_0001_.png")   # 지시로 받은 그림은 이름이 늘 .png 다 — 내용으로 쪽을 센다
        front, back = os.path.join(folder, "f.png"), os.path.join(folder, "b.png")
        for path, color in ((front, "red"), (back, "blue")):
            with open(path, "wb") as f:
                f.write(png(color=color))
        tif = os.path.join(folder, "card.tif")
        duplex.two_sided(front, back, tif)
        os.replace(tif, out)
        return out

    def test_a_one_sided_printer_refuses_before_the_queue(self):
        from app import central

        printers, submit = self.printers()
        path = self.two_pages()
        with mock.patch.object(printing, "supports_duplex", return_value=False):
            with self.assertRaises(central.NotSpooled) as caught:
                printers.print_file(path, "PHOTO", "card-0001")
        self.assertIn("양면", str(caught.exception))
        submit.assert_not_called()
        self.assertFalse(os.path.exists(path))   # 큐에 넣기 전 실패 — 파일은 여기서 지운다

    def test_a_duplex_printer_takes_the_two_pages(self):
        printers, submit = self.printers()
        path = self.two_pages()
        with mock.patch.object(printing, "supports_duplex", return_value=True):
            printers.print_file(path, "CARD", "card-0001")
        submit.assert_called_once()

    def test_a_single_card_does_not_ask_about_duplex(self):
        printers, submit = self.printers()
        fd, path = tempfile.mkstemp(suffix=".png")
        with os.fdopen(fd, "wb") as f:
            f.write(png())
        with mock.patch.object(printing, "supports_duplex", side_effect=AssertionError("묻지 않는다")):
            printers.print_file(path, "PHOTO", "card-0001")
        submit.assert_called_once()


class SupportsDuplexTest(unittest.TestCase):
    def test_saved_driver_settings_with_duplex_are_trusted(self):
        with mock.patch.object(printing.win32print, "OpenPrinter", side_effect=AssertionError("묻지 않는다")):
            self.assertTrue(printing.supports_duplex("CARD", blob(0x1000, devmode.DMDUP_VERTICAL)))

    def test_asks_the_driver_otherwise(self):
        with mock.patch.object(printing.win32print, "OpenPrinter", return_value=1), \
                mock.patch.object(printing.win32print, "ClosePrinter"), \
                mock.patch.object(printing.win32print, "GetPrinter", return_value={"pPortName": "USB001"}), \
                mock.patch.object(printing.win32print, "DeviceCapabilities", side_effect=[1, 0]) as caps:
            self.assertTrue(printing.supports_duplex("CARD"))
            self.assertFalse(printing.supports_duplex("CARD"))
        self.assertEqual(caps.call_args.args, ("CARD", "USB001", 7))

    def test_unknown_means_no(self):
        with mock.patch.object(printing.win32print, "OpenPrinter", side_effect=Exception("없음")):
            self.assertFalse(printing.supports_duplex("GONE"))


class DuplexDevmodeTest(unittest.TestCase):
    """두 쪽짜리 인쇄는 드라이버 설정을 바꾸지 않고 그대로 넘긴다 (현장 11-10: 에볼리스 아질리아 — 공통 양면 칸을 덮어쓰자 두 장으로)."""

    def print_two_pages(self, devmode_blob):
        folder = tempfile.mkdtemp()
        front, back = os.path.join(folder, "f.png"), os.path.join(folder, "b.png")
        for path, color in ((front, "red"), (back, "blue")):
            with open(path, "wb") as f:
                f.write(png(color=color))
        tif = os.path.join(folder, "card.tif")
        duplex.two_sided(front, back, tif)
        hdc = mock.Mock()
        hdc.GetDeviceCaps.side_effect = lambda i: {110: 1016, 111: 638}.get(i, 0)
        with mock.patch.object(printing, "_create_printer_dc", return_value=hdc) as create, \
                mock.patch.object(printing, "_start_doc", return_value=7), \
                mock.patch.object(printing.ImageWin, "Dib"), \
                mock.patch.object(printing.devmode, "default_devmode", return_value=blob()):
            job = printing.print_without_margins(tif, "CARD", devmode_blob=devmode_blob)
        return create, hdc, job

    def test_saved_settings_go_through_unchanged(self):
        saved = blob(0x2, 0)   # 공통 양면 칸을 쓰지 않는 설정 — 예전엔 여기에 '긴 변' 을 덮어썼다
        create, hdc, job = self.print_two_pages(saved)
        create.assert_called_once_with("CARD", saved)
        self.assertEqual(hdc.StartPage.call_count, 2)
        self.assertEqual(job, 7)

    def test_without_saved_settings_the_windows_default_is_used_as_it_is(self):
        create, hdc, _ = self.print_two_pages(None)
        create.assert_called_once_with("CARD", None)
        self.assertEqual(hdc.StartPage.call_count, 2)

    def test_the_log_names_the_settings_and_the_duplex_field(self):
        with self.assertLogs(printing.logger, "INFO") as logs:
            self.print_two_pages(blob(0x1000, devmode.DMDUP_HORIZONTAL))
        self.assertIn("짧은 변", logs.output[0])
        self.assertIn("줄 · 중앙의 드라이버 설정", logs.output[0])


if __name__ == "__main__":
    unittest.main()
