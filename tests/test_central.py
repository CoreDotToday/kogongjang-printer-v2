# -*- coding: utf-8 -*-
"""중앙제어(app.central) — 가짜 중앙·가짜 프린터로 연결·페어링·명령·전달 흐름을 검증 (win32 불필요)."""
import json
import struct
import threading
import time
import unittest
import urllib.error

from app import central, devmode
from app.central import (
    CentralClient, CentralLink, CentralRefused, CentralUnavailable, KEY_ENABLED, KEY_TOKEN, KEY_URL,
    central_job_status, encode_multipart, host_name_of, kind_for_request, new_pair_code, normalize_url,
    parse_beacon,
)


class FakeConfig:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class FakePrinters:
    def __init__(self):
        self.printed = []

    def report(self):
        return [{"name": "가짜-1", "status": {"state": "ready", "detail": "", "queued": 0},
                 "jobs": [], "paper": {}, "papers": []}]

    def print_file(self, path, printer, title, paper="", offset=None, wait=0):
        self.printed.append((printer, title, paper, offset))
        return f"gdi -> {printer}|doc={title}|printer={printer}"

    def test_page(self, printer, alias=""):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".png")
        import os
        os.close(fd)
        return path


def http_error(code, detail="nope"):
    body = json.dumps({"detail": detail}).encode()
    import io
    return urllib.error.HTTPError("http://c", code, "err", {}, io.BytesIO(body))


class FakeCentral(CentralClient):
    """중앙 흉내 — 라우트 몇 개만. approve 를 부르면 다음 status 에 토큰을 준다."""

    def __init__(self, target, api_key="", token="", timeout=30.0):
        super().__init__(target, api_key, token, timeout)
        self.offers = []
        self.approved = None
        self.reachable = True
        self.heartbeats = []
        self.results = []
        self.commands = []
        self.forwarded = []
        self.valid_tokens = {"tok-1"}

    def _auth(self):
        if self.token and self.token not in self.valid_tokens:
            raise http_error(401, "이 PC 의 연결이 해제되었습니다")

    def post_json(self, path, payload, timeout=None):
        if not self.reachable:
            raise OSError("unreachable")
        if path == "/agents/pair/offer":
            self.offers.append(payload)
            return {}
        self._auth()
        if path == "/agents/heartbeat":
            self.heartbeats.append(payload)
            return {}
        if path.endswith("/bye"):
            self.byes = getattr(self, "byes", 0) + 1
            return {}
        if path.endswith("/result"):
            self.results.append(payload)
            return {}
        raise AssertionError(path)

    def get_json(self, path, timeout=None):
        if not self.reachable:
            raise OSError("unreachable")
        if path.startswith("/agents/pair/status?"):
            if self.approved and f"code={self.approved}" in path:
                self.approved = None
                return {"paired": True, "token": "tok-1"}
            return {"paired": False}
        self._auth()
        if path.endswith("/poll"):
            if self.commands:
                return self.commands.pop(0)
            time.sleep(0.02)
            return None
        if path.startswith("/jobs/"):
            return {"print_no": 7, "status": "completed", "print_job": "gdi -> P", "fields": {"artwork": "card_0007.png"}}
        raise AssertionError(path)

    def download(self, path, timeout=None):
        self._auth()
        return b"\x89PNG fake"

    def post_multipart(self, path, fields, file_field, filename, data, content_type="image/png", timeout=None):
        if not self.reachable:
            raise OSError("unreachable")
        self._auth()
        self.forwarded.append((fields, filename, data, content_type))
        if fields.get("kind") == "unknown":
            raise http_error(400, "kind 는 등록된 종류 중 하나여야 합니다")
        return {"print_no": 42, "kind": fields.get("kind") or "photocard", "status": "queued"}


def wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class PureLogicTest(unittest.TestCase):
    def test_pair_code_is_four_digits_never_0000(self):
        for _ in range(200):
            code = new_pair_code()
            self.assertTrue(len(code) == 4 and code.isdigit() and code != "0000")

    def test_host_name_is_safe(self):
        self.assertEqual(host_name_of("KIOSK 2F-1!"), "KIOSK2F-1")
        self.assertEqual(host_name_of(""), "pc")

    def test_normalize_url(self):
        self.assertEqual(normalize_url(" 192.168.0.10:8000/ "), "http://192.168.0.10:8000")
        self.assertEqual(normalize_url("https://c"), "https://c")
        self.assertEqual(normalize_url(""), "")

    def test_parse_beacon(self):
        self.assertEqual(parse_beacon(b'{"app":"card-print-central","port":8000}', "10.0.0.5"), "http://10.0.0.5:8000")
        self.assertIsNone(parse_beacon(b"junk", "1.2.3.4"))
        self.assertIsNone(parse_beacon(b'{"app":"other","port":8000}', "1.2.3.4"))
        self.assertIsNone(parse_beacon(b'{"app":"card-print-central","port":99999}', "1.2.3.4"))

    def test_central_job_status_map(self):
        self.assertEqual(central_job_status("completed"), "done")
        self.assertEqual(central_job_status("failed"), "error")
        self.assertEqual(central_job_status("printing"), "printing")
        self.assertEqual(central_job_status("queued"), "queued")

    def test_multipart_body_carries_fields_and_file(self):
        header, body = encode_multipart({"kind": "포토카드", "name": "", "ref": "db-1"}, "file", "a.png", b"PNGDATA")
        self.assertTrue(header.startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="kind"\r\n\r\n\xed\x8f\xac', body)   # 포토카드 (UTF-8)
        self.assertNotIn(b'name="name"', body)                     # 빈 값은 보내지 않는다
        self.assertIn(b'filename="a.png"\r\nContent-Type: image/png\r\n\r\nPNGDATA\r\n', body)

    def test_kind_comes_from_alias_only(self):
        rows = [{"alias": "포토카드", "printer": "P1", "devmode": None, "paper": None},
                {"alias": "", "printer": "P2", "devmode": None, "paper": None}]
        self.assertEqual(kind_for_request("포토카드", rows), "포토카드")
        self.assertEqual(kind_for_request("P2", rows), "")     # 프린터 이름은 종류가 아니다
        self.assertEqual(kind_for_request("", rows), "")

    def test_devmode_with_paper_patches_only_paper_fields(self):
        blob = bytearray(200)
        struct.pack_into("<4H", blob, 64, 0x401, 1, 180, 20)
        struct.pack_into("<I", blob, 72, 0x4 | 0x8 | 0x1)          # length·width·orientation
        struct.pack_into("<4h", blob, 76, 1, 9, 2970, 2100)        # A4 with explicit size
        out = devmode.with_paper(bytes(blob), 256, "CR80 SMART")
        info = devmode.header(out)
        self.assertEqual((info["paper_size"], info["paper_length"], info["paper_width"], info["orientation"]), (256, 0, 0, 1))
        (fields,) = struct.unpack_from("<I", out, 72)
        self.assertEqual(fields, 0x1 | 0x2 | 0x10000)              # orientation kept, papersize+formname set, length/width cleared
        self.assertEqual(out[102:102 + 20].decode("utf-16-le"), "CR80 SMART")
        self.assertEqual(len(out), 200)


class CentralLinkTest(unittest.TestCase):
    def setUp(self):
        central.PAIR_POLL_SECONDS = 0.02
        central.HEARTBEAT_SECONDS = 0.05
        central.RETRY_SECONDS = 0.02
        central.POLL_TIMEOUT = 0.05
        self.events = []
        self.printers = FakePrinters()
        self.fake = None

        def factory(target, api_key="", token=""):
            self.fake = FakeCentral(target, api_key, token)
            return self.fake

        self.factory = factory

    def make(self, **config):
        cfg = FakeConfig(**{KEY_ENABLED: True, KEY_URL: "http://127.0.0.1:8000", "central_host": "KIOSK1", **config})
        link = CentralLink(cfg, self.printers, on_event=lambda k, v: self.events.append((k, v)), client_factory=self.factory)
        return cfg, link

    def tearDown(self):
        central.set_link(None)

    def test_pairs_then_connects_and_saves_token(self):
        cfg, link = self.make()
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code))
        code = link.code
        self.assertEqual(self.fake.offers[0]["host"], "KIOSK1")
        self.assertEqual(self.fake.offers[0]["code"], code)
        self.assertIn(("code", code), self.events)

        self.fake.approved = code          # 운영자가 대시보드에서 번호를 쳤다
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(cfg.get(KEY_TOKEN), "tok-1")
        self.assertEqual(link.code, "")
        self.assertTrue(self.fake.heartbeats and self.fake.heartbeats[0]["printers"][0]["name"] == "가짜-1")
        link.stop()
        self.assertEqual(link.state, "off")

    def test_saved_token_skips_pairing_and_stop_says_bye(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(self.fake.offers, [])
        link.stop()
        self.assertEqual(getattr(self.fake, "byes", 0), 1)   # 끄면 바로 '끊김'이 되게 알린다
        self.assertEqual(link.state, "off")

    def test_revoked_token_falls_back_to_pairing(self):
        cfg, link = self.make(central_token="tok-old")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code, timeout=5))
        self.assertEqual(cfg.get(KEY_TOKEN), "")
        link.stop()

    def test_forget_token_restarts_pairing(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.forget_token()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code, timeout=5))
        link.stop()

    def test_print_command_downloads_and_prints_then_reports(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.fake.commands.append({"id": "abcdefgh", "type": "print", "print_no": 7, "printer": "가짜-1",
                                   "title": "card-0007", "paper": "CR80 SMART", "offset": [3, -2]})
        self.assertTrue(wait_until(lambda: self.fake.results))
        self.assertEqual(self.printers.printed, [("가짜-1", "card-0007", "CR80 SMART", (3, -2))])
        result = self.fake.results[0]
        self.assertTrue(result["ok"])
        self.assertEqual(result["id"], "abcdefgh")
        self.assertIn("doc=card-0007", result["result"])
        link.stop()

    def test_test_print_and_unknown_command(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.fake.commands.append({"id": "11111111", "type": "test-print", "printer": "가짜-1", "alias": "왼쪽"})
        self.fake.commands.append({"id": "22222222", "type": "dance"})
        self.assertTrue(wait_until(lambda: len(self.fake.results) == 2))
        self.assertEqual([r["ok"] for r in self.fake.results], [True, False])
        self.assertIn("모르는 명령", self.fake.results[1]["error"])
        self.assertEqual(self.printers.printed[0][1], "printer-test")
        link.stop()

    def test_unreachable_central_keeps_trying_quietly(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: self.fake is not None))
        self.fake.reachable = False
        self.assertTrue(wait_until(lambda: link.state == "disconnected"))
        self.fake.reachable = True
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()

    def test_forward_print_only_when_connected(self):
        cfg, link = self.make(central_token="tok-1")
        with self.assertRaises(CentralUnavailable):
            link.forward_print(b"png", "a.png")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        job = link.forward_print(b"png", "a.png", kind="포토카드", name="홍길동", ref="db-9")
        self.assertEqual(job["print_no"], 42)
        fields = self.fake.forwarded[0][0]
        self.assertEqual((fields["kind"], fields["name"], fields["ref"], fields["host"]), ("포토카드", "홍길동", "db-9", "KIOSK1"))
        self.assertEqual(fields["source"], "kiosk-KIOSK1")
        with self.assertRaises(CentralRefused) as caught:
            link.forward_print(b"png", "a.png", kind="unknown")
        self.assertEqual(caught.exception.status, 400)
        self.fake.reachable = False
        with self.assertRaises(CentralUnavailable):
            link.forward_print(b"png", "a.png")
        link.stop()

    def test_job_status_maps_central_shape(self):
        cfg, link = self.make(central_token="tok-1")
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        status = link.job_status(7)
        self.assertEqual((status["id"], status["status"], status["print_no"]), ("central-7", "done", 7))
        link.stop()


if __name__ == "__main__":
    unittest.main()
