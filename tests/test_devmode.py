# -*- coding: utf-8 -*-
"""devmode 모듈 — 드라이버 설정 덩어리의 헤더 해석·일관성 검사·변환 (순수 로직) + Windows 실제 드라이버 왕복."""
import os
import struct
import unittest

from app import devmode


def make_blob(device="Test Printer", driver_version=0x601, size=220, extra=16,
              orientation=1, paper_size=9, length=2970, width=2100, quality=600, total=None):
    """DEVMODEW 모양의 가짜 덩어리."""
    blob = bytearray(total if total is not None else size + extra)
    name = device.encode("utf-16-le")[:62]
    blob[:len(name)] = name
    struct.pack_into("<4H", blob, 64, 0x401, driver_version, size, extra)
    struct.pack_into("<4h", blob, 76, orientation, paper_size, length, width)
    struct.pack_into("<h", blob, 90, quality)
    return bytes(blob)


class HeaderTest(unittest.TestCase):
    def test_reads_common_fields(self):
        info = devmode.header(make_blob(orientation=2, paper_size=285))
        self.assertEqual(info["device"], "Test Printer")
        self.assertEqual((info["driver_version"], info["size"], info["driver_extra"]), (0x601, 220, 16))
        self.assertEqual((info["orientation"], info["paper_size"], info["quality"]), (2, 285, 600))
        self.assertEqual((info["paper_width"], info["paper_length"]), (2100, 2970))

    def test_too_short_or_wrong_type(self):
        for blob in (b"", b"x" * 50, None, "text"):
            self.assertIsNone(devmode.header(blob), repr(blob)[:20])


class ConsistencyTest(unittest.TestCase):
    def test_complete_blob(self):
        self.assertTrue(devmode.is_consistent(make_blob()))

    def test_truncated_blob_is_rejected(self):
        """헤더가 말하는 길이보다 짧으면 드라이버가 메모리 밖을 읽게 되므로 넘기지 않는다."""
        self.assertFalse(devmode.is_consistent(make_blob()[:200]))
        self.assertFalse(devmode.is_consistent(make_blob(extra=5000, total=300)))

    def test_nonsense_size(self):
        self.assertFalse(devmode.is_consistent(make_blob(size=10, extra=0, total=220)))

    def test_same_driver(self):
        base = make_blob()
        self.assertTrue(devmode.same_driver(base, make_blob(orientation=2, paper_size=11)))
        self.assertFalse(devmode.same_driver(base, make_blob(driver_version=0x602)))
        self.assertFalse(devmode.same_driver(base, make_blob(extra=32)))
        self.assertFalse(devmode.same_driver(base, b""))


class EncodingTest(unittest.TestCase):
    def test_round_trip(self):
        blob = make_blob()
        self.assertEqual(devmode.decode(devmode.encode(blob)), blob)

    def test_bad_input_is_none(self):
        for text in (None, "", 5, "한글은 base64가 아님", "@@@"):
            self.assertIsNone(devmode.decode(text), repr(text))


class DescribeTest(unittest.TestCase):
    def test_summary(self):
        paper = {"name": "A4", "width_mm": 210.0, "height_mm": 297.0, "landscape": False, "dpi": [600, 600]}
        self.assertEqual(devmode.describe(paper), "A4 · 210×297mm · 세로")

    def test_without_name_and_landscape(self):
        paper = {"name": "", "width_mm": 152.4, "height_mm": 101.6, "landscape": True, "dpi": [758, 758]}
        self.assertEqual(devmode.describe(paper), "152.4×101.6mm · 가로")

    def test_empty(self):
        self.assertEqual(devmode.describe(None), "")


@unittest.skipUnless(os.name == "nt", "Windows 전용 — 실제 프린터 드라이버")
class RealDriverTest(unittest.TestCase):
    """Windows에 기본 설치된 가상 프린터로 꺼내기 → 검증 → 용지 조회 왕복 (인쇄는 하지 않는다)."""

    PRINTER = "Microsoft Print to PDF"

    def setUp(self):
        try:
            self.blob = devmode.default_devmode(self.PRINTER)
        except OSError:
            self.skipTest(f"{self.PRINTER} 프린터가 없음")

    def test_default_blob_is_usable(self):
        self.assertTrue(devmode.is_consistent(self.blob))
        self.assertEqual(devmode.header(devmode.validated(self.PRINTER, self.blob))["size"],
                         devmode.header(self.blob)["size"])

    def test_orientation_change_is_applied(self):
        """덩어리의 방향을 바꾸면 드라이버가 알려주는 용지의 가로·세로가 뒤바뀐다 — 설정이 실제로 적용된다는 뜻."""
        before = devmode.paper_info(self.PRINTER, self.blob)
        flipped = bytearray(self.blob)
        struct.pack_into("<h", flipped, 76, 1 if devmode.header(self.blob)["orientation"] == 2 else 2)
        after = devmode.paper_info(self.PRINTER, devmode.validated(self.PRINTER, bytes(flipped)))
        self.assertEqual((after["width_px"], after["height_px"]), (before["height_px"], before["width_px"]))
        self.assertNotEqual(after["landscape"], before["landscape"])

    def test_unusable_blobs_are_rejected(self):
        self.assertIsNone(devmode.validated(self.PRINTER, self.blob[:150]))
        stale = bytearray(self.blob)
        struct.pack_into("<H", stale, 66, devmode.header(self.blob)["driver_version"] + 1)
        self.assertIsNone(devmode.validated(self.PRINTER, bytes(stale)))
        self.assertIsNone(devmode.validated(self.PRINTER, b""))

    def test_missing_printer(self):
        with self.assertRaises(OSError):
            devmode.default_devmode("이런 프린터는 없음 9f3a")
        self.assertIsNone(devmode.paper_info("이런 프린터는 없음 9f3a"))


if __name__ == "__main__":
    unittest.main()
