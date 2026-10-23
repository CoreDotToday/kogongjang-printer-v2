# -*- coding: utf-8 -*-
"""중앙제어(app.central) — 가짜 중앙·가짜 프린터로 연결·페어링·명령·전달 흐름을 검증 (win32 불필요)."""
import hashlib
import json
import os
import struct
import threading
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from app import central, devmode
from app.central import (
    CentralClient, CentralLink, CentralRefused, CentralUnavailable, KEY_CENTRALS, KEY_ENABLED, KEY_URL,
    central_job_status, host_name_of, kind_for_request, multipart_parts, new_pair_code, normalize_url,
    parse_beacon,
)

#: 가짜 중앙의 ID · 기능 (약속 파일의 중앙 기능 — 지금 중앙처럼)
CENTRAL_ID = "C1"
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "contract.json"), encoding="utf-8") as _f:
    CENTRAL_CAPS = sorted(n for n, i in json.load(_f)["capabilities"]["central"].items() if i.get("since"))


def paired(token="tok-1", central_id=CENTRAL_ID):
    """그 중앙에 이미 붙어 있던 PC 의 설정 — 중앙마다의 토큰."""
    return {KEY_CENTRALS: {central_id: {"token": token}}}


def token_of(cfg, central_id=CENTRAL_ID):
    known = (cfg.get(KEY_CENTRALS, {}) or {}).get(central_id)
    return known.get("token", "") if isinstance(known, dict) else ""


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
    """중앙 흉내 — 라우트 몇 개만. approve 를 부르면 다음 status 에 토큰을 준다.

    지금 중앙처럼 /central/info 에 ID · 닿은 주소 · 그 PC 토큰의 서명(token_proof)을 싣고, /session 에 기능 목록을 싣는다.
    default_token: 이 중앙이 (따로 적지 않은) PC 마다 들고 있는 토큰 — 서명에 쓴다."""

    central_id = CENTRAL_ID
    caps = None             # None 이면 약속 파일의 중앙 기능 모두
    default_token = "tok-1"

    def __init__(self, target, token="", timeout=30.0):
        super().__init__(target, token, timeout)
        self.host_tokens = {}
        self.offers = []
        self.approved = None
        self.reachable = True
        self.heartbeats = []
        self.results = []
        self.commands = []
        self.forwarded = []
        self.valid_tokens = {"tok-1"}
        self.unprocessable = False   # True 면 /print-image 가 422
        self.forbidden = False       # True 면 토큰이 다른 PC 이름의 것 (403)

    def _auth(self):
        if self.token and self.forbidden:
            raise http_error(403, "이 토큰은 다른 PC 의 것입니다")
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
        if path.startswith("/central/info"):
            return self._info(path)
        if path.startswith("/agents/pair/status?"):
            if self.approved and f"code={self.approved}" in path:
                self.approved = None
                host = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query)).get("host", "")
                self.host_tokens[host] = "tok-1"
                return {"paired": True, "token": "tok-1"}
            return {"paired": False}
        self._auth()
        if path == "/session":
            return {"version": "2.2.5", "caps": list(CENTRAL_CAPS if self.caps is None else self.caps)}
        if path.endswith("/poll"):
            if self.commands:
                return self.commands.pop(0)
            time.sleep(0.02)
            return None
        if path.startswith("/jobs/"):
            return {"print_no": 7, "status": "completed", "print_job": "gdi -> P", "fields": {"artwork": "card_0007.png"}}
        raise AssertionError(path)

    def _addr(self):
        parts = urllib.parse.urlsplit(self.target)
        return parts.hostname + (f":{parts.port}" if parts.port else "")

    def _info(self, path):
        """중앙의 /central/info — 그 이름의 PC 토큰으로 서명 (붙지 않은 이름에는 아무도 맞힐 수 없는 값)."""
        info = {"id": self.central_id, "name": "CENTRAL", "version": "2.2.5", "addr": self._addr()}
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        host = query.get("host", "")
        if query.get("nonce") and host:
            token = self.host_tokens.get(host, self.default_token)
            secret = hashlib.sha256((token if token in self.valid_tokens else f"unpaired|{host}").encode()).hexdigest()
            info["token_proof"] = central.central_proof(secret, query["nonce"], f"{host}|{info['addr']}")
        return info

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
        if self.unprocessable:
            raise http_error(422, "형식이 맞지 않습니다")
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
        header, parts, _ = multipart_parts({"kind": "포토카드", "name": "", "ref": "db-1"}, "file", "a.png", b"PNGDATA")
        body = b"".join(parts)
        self.assertTrue(header.startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="kind"\r\n\r\n\xed\x8f\xac', body)   # 포토카드 (UTF-8)
        self.assertNotIn(b'name="name"', body)                     # 빈 값은 보내지 않는다
        self.assertIn(b'filename="a.png"\r\nContent-Type: image/png\r\n\r\nPNGDATA\r\n', body)

    def test_the_multipart_goes_in_pieces_without_copying_the_picture(self):
        """그림은 받은 그대로 한 조각 — 길이를 주어 chunked 가 아니고, 받는 쪽에는 이어 붙인 본문과 같다 (중앙 개편 D1-9)."""
        import http.server

        got = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got["length"] = self.headers.get("Content-Length")
                got["chunked"] = self.headers.get("Transfer-Encoding")
                got["type"] = self.headers.get("Content-Type")
                got["body"] = self.rfile.read(int(got["length"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"print_no": 7}')

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.handle_request, daemon=True).start()
        picture = b"\x89PNG" + bytes(range(256)) * 4000
        client = CentralClient(f"http://127.0.0.1:{server.server_address[1]}")
        try:
            answer = client.post_multipart("/print-image", {"kind": "sticker", "host": "K1"}, "file", "a.png", picture)
        finally:
            server.server_close()
        header, parts, length = multipart_parts({"kind": "sticker", "host": "K1"}, "file", "a.png", picture)
        self.assertIs(parts[1], picture)                                    # 복사하지 않은 그 바이트
        self.assertEqual(answer, {"print_no": 7})
        self.assertIsNone(got["chunked"])
        self.assertEqual(int(got["length"]), length)
        boundary = got["type"].split("boundary=")[1]
        expected = b"".join(parts).replace(header.split("boundary=")[1].encode(), boundary.encode())
        self.assertEqual(got["body"], expected)

    def test_kind_comes_from_alias_only(self):
        rows = [{"alias": "포토카드", "printer": "P1", "devmode": None, "paper": None},
                {"alias": "", "printer": "P2", "devmode": None, "paper": None}]
        self.assertEqual(kind_for_request("포토카드", rows), "포토카드")
        self.assertEqual(kind_for_request("P1", rows), "포토카드")   # 윈도우 프린터 이름이면 그 프린터를 쓰는 줄의 별칭
        self.assertEqual(kind_for_request("P2", rows), "")           # 별칭 없는 줄 — 중앙이 크기 · 그림으로 정한다
        self.assertEqual(kind_for_request("없는 프린터", rows), "")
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

        def factory(target, token=""):
            self.fake = FakeCentral(target, token)
            self.fake.forbidden = getattr(self, "forbidden", False)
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
        self.assertEqual(token_of(cfg), "tok-1")
        self.assertEqual(link.code, "")
        self.assertTrue(self.fake.heartbeats and self.fake.heartbeats[0]["printers"][0]["name"] == "가짜-1")
        link.stop()
        self.assertEqual(link.state, "off")

    def test_a_central_that_says_it_cannot_withdraw_is_not_asked(self):
        """판 · 기능 목록 — 중앙이 /session 의 caps 로 '빼기' 를 안 한다고 알렸으면 부르지 않는다 (부르면 404 를 받아야 알던 것)."""
        cfg, link = self.make(**paired())
        link.client = self.factory("http://127.0.0.1:8000")
        link.central_caps = {"by-key"}
        link.journal.note_withdraw("k-1")
        link._send_withdrawals()                      # FakeCentral 은 모르는 길이면 AssertionError — 부르면 줄에 남는다
        self.assertEqual(list(link.withdraw), [])
        self.assertTrue(link.central_has("by-key") and not link.central_has("withdraw"))
        link.central_caps = None                      # 아직 못 물었다 — 불러 보고 답으로 가린다
        self.assertTrue(link.central_has("withdraw"))

    def test_a_korean_pc_name_still_gets_commands(self):
        """PC 이름이 한글이어도 지시를 받는다 — 예전엔 주소에 한글이 그대로 들어가 보내기 전에 깨져(UnicodeEncodeError)
        신호만 가고 지시는 영영 못 받았다. 아무 기록도 없이."""
        paths = []
        base = self.factory

        def factory(target, token=""):
            fake = base(target, token)
            for name in ("get_json", "post_json"):
                orig = getattr(fake, name)

                def wrapped(path, *a, _orig=orig, **k):
                    paths.append(path)
                    path.encode("ascii")   # 진짜 urllib 도 여기서 깨진다
                    return _orig(path, *a, **k)
                setattr(fake, name, wrapped)
            return fake

        self.factory = factory
        cfg, link = self.make(**paired(), central_host="키오스크1")
        link.start()
        self.assertTrue(wait_until(lambda: any(p.endswith("/poll") for p in paths)))
        link.stop()
        self.assertIn("/agents/%ED%82%A4%EC%98%A4%EC%8A%A4%ED%81%AC1/poll", paths)

    def test_saved_token_skips_pairing_and_stop_says_bye(self):
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.assertEqual(self.fake.offers, [])
        link.stop()
        self.assertEqual(getattr(self.fake, "byes", 0), 1)   # 끄면 바로 '끊김'이 되게 알린다
        self.assertEqual(link.state, "off")

    def test_revoked_token_falls_back_to_pairing(self):
        """중앙이 그 토큰으로 서명하지 못한다(연결 해제됨) — 토큰을 보내지 않고 연결 번호로."""
        cfg, link = self.make(**paired("tok-old"))
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code, timeout=5))
        self.assertEqual(self.fake.heartbeats, [])
        link.stop()

    def test_forget_token_restarts_pairing(self):
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.forget_token()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code, timeout=5))
        link.stop()

    def test_print_command_downloads_and_prints_then_reports(self):
        cfg, link = self.make(**paired())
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
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.fake.commands.append({"id": "11111111", "type": "test-print", "printer": "가짜-1", "alias": "왼쪽"})
        self.fake.commands.append({"id": "22222222", "type": "dance"})
        self.assertTrue(wait_until(lambda: len(self.fake.results) == 2))
        # 프린터마다 따로 돈다 — 다른 프린터의 지시끼리는 끝나는 순서가 정해져 있지 않다
        by_id = {r["id"]: r for r in self.fake.results}
        self.assertEqual((by_id["11111111"]["ok"], by_id["22222222"]["ok"]), (True, False))
        self.assertIn("모르는 명령", by_id["22222222"]["error"])
        self.assertEqual(self.printers.printed[0][1], "printer-test")
        link.stop()

    def test_unreachable_central_keeps_trying_quietly(self):
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: self.fake is not None))
        self.fake.reachable = False
        self.assertTrue(wait_until(lambda: link.state == "disconnected"))
        self.fake.reachable = True
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop()

    def test_forward_print_only_when_connected(self):
        cfg, link = self.make(**paired())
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
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        status = link.job_status(7)
        self.assertEqual((status["id"], status["status"], status["print_no"]), ("central-7", "done", 7))
        self.assertEqual(status["printer"], "gdi -> P")   # print_job 의 '|' 앞만
        link.stop()

    # ---- 2026-10-16 점검 --------------------------------------------------
    def test_turning_it_off_and_on_quickly_works(self):
        """끄고 바로 켜면 옛 스레드가 살아 있어 start() 가 조용히 돌아가고 영영 안 켜졌다."""
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.stop(timeout=0.01)          # 옛 스레드가 아직 끝나지 않은 채로
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected", timeout=5))
        link.stop()
        self.assertEqual(link.state, "off")

    def test_heartbeat_carries_finished_commands_before_the_report(self):
        """중앙은 '이 보고를 만들기 전에 끝낸 명령'이 실린 보고만 믿고 '나왔다'를 판단한다."""
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        self.fake.commands.append({"id": "abcdefgh", "type": "print", "print_no": 7, "printer": "가짜-1",
                                   "title": "card-0007"})
        self.assertTrue(wait_until(lambda: any("abcdefgh" in (h.get("after") or []) for h in self.fake.heartbeats)))
        self.assertEqual(self.fake.heartbeats[-1]["mode"], "real")
        link.stop()

    def test_long_fields_are_trimmed_and_422_falls_back(self):
        """중앙은 source/name/ref 를 64자로 받는다 — 넘으면 422 로 카드가 통째로 거절됐다."""
        cfg, link = self.make(**paired())
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "connected"))
        link.forward_print(b"png", "a.png", source="EPSON L8050 Series (복사 1)-" + "X" * 60, name="가" * 80)
        fields = self.fake.forwarded[-1][0]
        self.assertLessEqual(len(fields["source"]), 64)
        self.assertLessEqual(len(fields["name"]), 64)
        self.fake.unprocessable = True
        with self.assertRaises(CentralUnavailable):   # 이 PC 에서 바로 찍는 쪽으로
            link.forward_print(b"png", "a.png")
        link.stop()

    def test_a_token_from_another_pc_triggers_pairing(self):
        """다른 PC 의 config.json 을 복사해 오면 토큰의 PC 이름이 달라 403 — 다시 번호를 낸다."""
        cfg, link = self.make(**paired())
        self.forbidden = True
        link.start()
        self.assertTrue(wait_until(lambda: link.state == "pairing" and link.code, timeout=5))
        link.stop()


class LocalQueueTest(unittest.TestCase):
    """중앙의 지시를 이 PC 의 큐가 못 잡으면 빼고 실패로 — 빼지 않으면 나중에 찍혀 두 장이 된다."""

    def test_a_stuck_queue_gives_the_card_back(self):
        import tempfile

        from app.jobs import PrintJobQueue

        q = PrintJobQueue(print_func=lambda *a, **k: None)   # 워커를 켜지 않는다 = 큐가 막힌 상태
        printers = central.LocalPrinters(q.submit, q.get_job, lambda k, d=None: d, cancel=q.cancel)
        printers.devmode_for = lambda printer, paper: None
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        with self.assertRaises(RuntimeError):
            printers.print_file(path, "P1", "card-0001", queue_wait=0.2)
        # 큐에서 빠졌다 — 워커가 나중에 그 자리에 와도 찍지 않고 파일만 지운다
        printed = []
        q._print_func = lambda *a, **k: printed.append(a)
        q._process(*q._queue.get_nowait())
        self.assertEqual(printed, [])
        self.assertFalse(os.path.exists(path))

    def test_the_windows_job_id_rides_from_the_queue_to_the_result(self):
        """StartDoc 이 준 윈도우 작업 ID 가 결과에 실린다 — 중앙이 문서 이름 대신 그것으로 그 장을 따라간다 (중앙 D1-4)."""
        import tempfile
        import threading

        from app.jobs import PrintJobQueue

        q = PrintJobQueue(print_func=lambda *a, **k: 4242)
        printers = central.LocalPrinters(q.submit, q.get_job, lambda k, d=None: d, cancel=q.cancel)
        printers.devmode_for = lambda printer, paper: None
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", printers.print_file(path, "P1", "card-0001-ab12cd")))
        t.start()
        while not q._queue.qsize():
            pass
        q._process(*q._queue.get_nowait())
        t.join(5)
        self.assertEqual(out["r"].win_job, 4242)
        self.assertIn("doc=card-0001-ab12cd", out["r"])
        sent = []
        link = central.CentralLink.__new__(central.CentralLink)
        link.client = type("C", (), {"post_json": lambda self, path, body, timeout=0: sent.append(body)})()
        link.host = "KIOSK1"
        link._stop = threading.Event()
        link._report("c1", True, str(out["r"]), "", "", out["r"].win_job)
        self.assertEqual(sent[0]["job_id"], 4242)
        link._report("c2", True, "ok", "", "", None)
        self.assertNotIn("job_id", sent[1])   # 모르면 싣지 않는다


if __name__ == "__main__":
    unittest.main()


class MarkConfiguredTest(unittest.TestCase):
    """중앙이 '이 PC 에서 쓰는 프린터'와 그 별칭(=종류)을 알 수 있게 — 중앙에서 다시 고르지 않도록."""

    def test_configured_rows_and_aliases_ride_on_the_report(self):
        entries = [{"name": "IDP SMART-32"}, {"name": "EPSON L8050"}, {"name": "OneNote (Desktop)"}]
        rows = [
            {"alias": "", "printer": "IDP SMART-32"},
            {"alias": "스티커", "printer": "EPSON L8050"},
        ]
        out = central.mark_configured(entries, rows)
        self.assertEqual(
            [(e["name"], e["configured"], e["alias"]) for e in out],
            [("IDP SMART-32", True, ""), ("EPSON L8050", True, "스티커"), ("OneNote (Desktop)", False, "")],
        )

    def test_same_printer_in_two_rows_uses_the_first_alias(self):
        out = central.mark_configured([{"name": "IDP"}], [{"alias": "", "printer": "IDP"}, {"alias": "포토카드", "printer": "IDP"}])
        self.assertEqual((out[0]["configured"], out[0]["alias"]), (True, "포토카드"))

    def test_the_paper_set_on_the_row_is_reported_instead_of_the_driver_default(self):
        four_by_six = {"name": "10 x 15 cm", "width_mm": 101.6, "height_mm": 152.4, "width_px": 1200}
        entries = [{"name": "EPSON", "paper": {"name": "A4", "width_mm": 210.0, "height_mm": 297.0}},
                   {"name": "IDP", "paper": {"name": "CR80", "width_mm": 54.0, "height_mm": 86.0}}]
        rows = [{"alias": "", "printer": "EPSON", "devmode": "blob", "paper": four_by_six},
                {"alias": "", "printer": "IDP", "devmode": None, "paper": None}]
        out = central.mark_configured(entries, rows)
        self.assertEqual(out[0]["paper"], {"name": "10 x 15 cm", "width_mm": 101.6, "height_mm": 152.4})
        self.assertEqual(out[1]["paper"]["name"], "CR80")   # 줄에 용지를 안 정했으면 드라이버 기본값 그대로


class QuickBeatTest(unittest.TestCase):
    """넘긴 문서가 윈도우 대기열에서 빠지면 3초를 기다리지 않고 곧바로 신호 — 중앙이 '나옴' 을 바로 안다 (중앙 D1-8)."""

    def test_a_doc_leaving_the_queue_wakes_the_heartbeat(self):
        import threading

        queue = {"P1": {"card-0001-ab12cd"}}
        link = central.CentralLink.__new__(central.CentralLink)
        link._stop = threading.Event()
        link._beat_now = threading.Event()
        link._watch_docs = {}
        link._watch_lock = threading.Lock()
        link.printers = type("P", (), {"queue_docs": lambda self, name: set(queue.get(name, set()))})()
        link._watch_doc("P1", "card-0001-ab12cd")
        started = time.monotonic()
        threading.Timer(0.3, lambda: queue.__setitem__("P1", set())).start()   # 0.3초 뒤 나옴
        with mock.patch.object(central, "HEARTBEAT_SECONDS", 3.0):            # 다른 시험이 0.05 로 둔 채일 수 있다
            link._wait_beat()
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertEqual(link._watch_docs, {})
        link._beat_now.set()                                                   # 지시를 끝냄 — 곧바로
        started = time.monotonic()
        link._wait_beat()
        self.assertLess(time.monotonic() - started, 0.2)
