# -*- coding: utf-8 -*-
"""사이트 인쇄 목록과 프린터 줄 견주기 (2.10.5) — 첫 인쇄 전에 '맞는 줄 없음' 을 안다. 기종과 관계없이."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from app import sitecheck

PHOTO_SITE = {"version": 1, "site": "unist-startup-photo", "outputs": [
    {"kind": "card", "label": "포토카드", "paper": "4x6", "width_mm": 102, "height_mm": 152},
    {"kind": "plan", "label": "사업계획서", "paper": "A4", "width_mm": 210, "height_mm": 297}]}


def row(alias, printer, paper=None):
    if paper:
        return {"alias": alias, "printer": printer, "devmode": "blob",
                "paper": {"name": "", "width_mm": paper[0], "height_mm": paper[1]}}
    return {"alias": alias, "printer": printer, "devmode": None, "paper": None}


class ManifestTest(unittest.TestCase):
    def test_the_manifest_lives_at_the_site_root(self):
        self.assertEqual(sitecheck.manifest_url("https://unist-startup-photo.apps.core.today/?kiosk=1"),
                         "https://unist-startup-photo.apps.core.today/print-manifest.json")
        self.assertEqual(sitecheck.manifest_url("localhost:4173/app"), "http://localhost:4173/print-manifest.json")
        self.assertIsNone(sitecheck.manifest_url("file:///C:/kiosk/boot.html"))
        self.assertIsNone(sitecheck.manifest_url(""))

    def test_parse_keeps_what_it_knows_and_skips_the_rest(self):
        data = {"version": 2, "extra": 1, "outputs": [
            {"kind": "card", "label": "포토카드", "width_mm": "102", "height_mm": 152, "names": ["photo", 3], "x": 1},
            {"kind": "broken", "label": "크기 없음"}, "junk"]}
        out = sitecheck.parse(json.dumps(data))
        self.assertEqual(out, [{"kind": "card", "label": "포토카드", "paper": "", "width_mm": 102.0, "height_mm": 152.0,
                                "names": ["photo"]}])
        with self.assertRaises(ValueError):
            sitecheck.parse({"outputs": [{"kind": "x"}]})
        with self.assertRaises(ValueError):
            sitecheck.parse("[]")

    def test_fetch_reads_a_real_http_server(self):
        body = json.dumps(PHOTO_SITE).encode()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                ok = self.path == "/print-manifest.json"
                self.send_response(200 if ok else 404)
                self.end_headers()
                if ok:
                    self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            out = sitecheck.fetch(f"http://127.0.0.1:{server.server_port}/kiosk?x=1")
            self.assertEqual([o["kind"] for o in out], ["card", "plan"])
        finally:
            server.shutdown()


class CompareTest(unittest.TestCase):
    outputs = sitecheck.parse(PHOTO_SITE)

    def messages(self, rows):
        return [(f.ok, f.message) for f in sitecheck.compare(self.outputs, rows)]

    def test_rows_set_up_by_paper_match(self):
        # 사진 전용기와 A4 레이저 — 상표는 아무거나, 줄의 용지만 본다
        rows = [row("포토카드", "DNP DS620", (101.6, 152.4)), row("A4", "HP LaserJet M404", (210, 297))]
        found = self.messages(rows)
        self.assertTrue(all(ok for ok, _ in found), found)
        self.assertIn("'포토카드'", found[0][1])

    def test_no_row_for_a4_is_flagged(self):
        found = self.messages([row("포토카드", "Canon SELPHY CP1500", (100, 148))])
        self.assertEqual([ok for ok, _ in found], [True, False])
        self.assertIn("맞는 줄 없음", found[1][1])

    def test_no_paper_set_anywhere_means_everything_goes_to_the_first_row(self):
        found = self.messages([row("", "EPSON L8050 Series"), row("", "EPSON L8050 Series (1 복사)")])
        self.assertTrue(all(not ok and "첫 줄" in m for ok, m in found), found)

    def test_two_inkjets_of_one_model_need_names(self):
        rows = [row("", "EPSON L8050 Series", (101.6, 152.4)), row("A4", "EPSON L8050 Series (1 복사)", (101.6, 152.4))]
        found = self.messages(rows)
        self.assertFalse(found[1][0])   # A4 줄인데 용지를 4×6 으로 정해 뒀다 — 크기로 맞는 줄 없음

    def test_rows_sharing_a_site_name_take_turns(self):
        rows = [row("포토1, card", "HiTi P525L", (101.6, 152.4)), row("포토2, card", "HiTi P525L (1 복사)", (101.6, 152.4)),
                row("A4, plan", "Brother HL-L2350", (210, 297))]
        found = self.messages(rows)
        self.assertTrue(found[0][0] and "번갈아" in found[0][1])

    def test_a_row_named_but_without_paper_cannot_be_checked_by_size(self):
        rows = [row("포토카드, card", "Evolis Primacy"), row("A4, plan", "HP", (210, 297))]
        found = self.messages(rows)
        self.assertFalse(found[0][0])
        self.assertIn("용지를 정하지 않아", found[0][1])


if __name__ == "__main__":
    unittest.main()
