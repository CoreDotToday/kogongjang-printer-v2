"""코어닷프린트 단독(중앙제어 꺼짐) — 밖에서 보이는 동작의 정답 시험.

개편 원칙: "단독은 그대로" = 사이트가 받는 응답, job_id 모양, 고른 프린터, 윈도우 문서 이름, /print-jobs · /health ·
/printers 답이 같다. 이 시험은 지금 동작을 tests/golden_standalone.json 에 고정한다. 개편 중에 단독 동작이
바뀌면 여기서 실패한다 — 일부러 바꾼 것이면(사용자 확인 뒤) GOLDEN_UPDATE=1 로 다시 만들고 차이를 커밋 메시지에 적는다.

    GOLDEN_UPDATE=1 build_venv\\Scripts\\python -m unittest tests.test_standalone_golden
"""
import asyncio
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
from unittest import mock

from fastapi import HTTPException
from PIL import Image
from starlette.datastructures import UploadFile

from app import api, central, outbox, printing, routing
from app.jobs import PrintJobQueue
from app.once import Once

GOLDEN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "golden_standalone.json")

ROWS = [
    {"alias": "포토카드, card", "printer": "PHOTO-A", "devmode": "UEhPVE8=",
     "paper": {"name": "4x6", "width_mm": 101.6, "height_mm": 152.4}},
    {"alias": "A4, plan", "printer": "A4-B", "devmode": "QTQ=", "paper": {"name": "A4", "width_mm": 210, "height_mm": 297}},
    {"alias": "스티커", "printer": "STK-C", "devmode": None, "paper": None},
]
PRINTERS = ["PHOTO-A", "A4-B", "STK-C"]


def png(w=800, h=800):   # 어느 줄 비율과도 안 맞는 정사각형 — 비율로 고르기는 1b 에서만
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, "PNG")
    return buf.getvalue()


class FakeConfig:
    def __init__(self, values):
        self.values = values
        self.path = None

    def get(self, key, default=None):
        return self.values.get(key, default)


def _norm(value):
    """job_id 같은 그때그때 다른 값은 모양만 남긴다."""
    if isinstance(value, dict):
        return {k: _norm(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_norm(v) for v in value]
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value):
        return "<uuid32>"
    return value


class StandaloneGoldenTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.printed = []
        self.done = threading.Event()

        def fake_print(path, printer, doc_name=None, devmode_blob=None, offset=None):
            self.printed.append({"printer": printer, "doc_name": doc_name,
                                 "devmode": devmode_blob.decode() if devmode_blob else None, "offset": offset})

        queue = PrintJobQueue(print_func=fake_print)
        queue.start()
        config = FakeConfig({"printer_rows": ROWS, "printer": "PHOTO-A"})
        self.patches = [
            mock.patch.object(api, "jobs", queue),
            mock.patch.object(api, "_once", Once()),
            mock.patch.object(api, "_turns", routing.RoundRobin()),
            mock.patch.object(api, "_outbox", outbox.Outbox(os.path.join(self.tmp, "outbox"), lambda m, p: None)),
            mock.patch.object(api, "get_config", return_value=config),
            mock.patch.object(api, "_selected_printer", None),
            mock.patch.object(central, "get_link", return_value=None),
            mock.patch.object(printing, "printer_exists", side_effect=lambda n: n in PRINTERS),
            mock.patch.object(printing, "get_default_printer", return_value="PHOTO-A"),
            mock.patch.object(printing, "get_available_printers",
                              return_value=[{"name": n, "is_default": n == "PHOTO-A"} for n in PRINTERS]),
            mock.patch.object(printing, "is_printer_connected", return_value=True),
            mock.patch.object(api.devmode, "paper_info", return_value=None),
        ]
        for p in self.patches:
            p.start()
        self.queue = queue

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def send(self, data=None, filename="card.png", **form):
        upload = UploadFile(file=io.BytesIO(data if data is not None else png()), filename=filename)
        args = {k: form.get(k) for k in ("printer", "kind", "name", "ref", "width_mm", "height_mm", "paper",
                                         "job_key", "code", "kiosk", "replaces")}
        try:
            return {"code": 200, "body": api.print_image(file=upload, **args)}
        except HTTPException as e:
            return {"code": e.status_code, "detail": e.detail, "headers": dict(e.headers or {})}

    def wait_printed(self, n):
        deadline = time.monotonic() + 5
        while len(self.printed) < n and time.monotonic() < deadline:
            time.sleep(0.01)

    def run_scenarios(self):
        out = {}
        out["1 아무것도 안 보냄 → 첫 줄"] = self.send()
        out["1b 2:3 그림만 → 비율로"] = self.send(data=png(600, 900))
        out["2 printer=A4 (줄 이름)"] = self.send(printer="A4")
        out["3 용지 102×152 → 그 용지 줄"] = self.send(width_mm="102", height_mm="152")
        out["4 용지 A4 + kind plan"] = self.send(width_mm="210", height_mm="297", kind="plan")
        out["5 용지 54×86 (맞는 줄 없음, 이름 없음)"] = self.send(width_mm="54", height_mm="86")
        out["5b 용지 54×86 + 2:3 그림"] = self.send(data=png(600, 900), width_mm="54", height_mm="86")
        out["5c 용지 102×152 + kind 스티커 (엇갈림 → 이름)"] = self.send(width_mm="102", height_mm="152", kind="스티커")
        out["6 없는 프린터 이름"] = self.send(printer="없는프린터")
        out["7 그림이 아님"] = self.send(data=b"not an image")
        first = self.send(job_key="k1")
        again = self.send(job_key="k1")
        out["8 같은 열쇠 두 번 — 첫 답"] = first
        out["8 같은 열쇠 두 번 — 두 번째"] = again
        out["8 두 번째가 같은 job_id"] = (first.get("body", {}).get("job_id") == again.get("body", {}).get("job_id"))
        out["9 kind 스티커 (크기 없음)"] = self.send(kind="스티커")
        out["10 확장자가 이상한 파일 이름"] = self.send(filename="a?b.exe")
        self.wait_printed(sum(1 for v in out.values()
                              if isinstance(v, dict) and v.get("code") == 200 and not v["body"].get("duplicate")))
        self.queue._queue.join()   # 마지막 장까지 다 찍힌 뒤에 본다
        out["인쇄된 순서 (프린터 · 문서 이름 · 드라이버 설정)"] = self.printed
        job_id = out["1 아무것도 안 보냄 → 첫 줄"]["body"]["job_id"]
        out["/print-jobs/{id} (첫 장)"] = api.get_print_job(job_id)
        try:
            api.get_print_job("없는작업")
        except HTTPException as e:
            out["/print-jobs/없는작업"] = {"code": e.status_code, "detail": e.detail}
        try:
            api.get_print_job_by_key("모르는열쇠")
        except HTTPException as e:
            out["/print-jobs/by-key/모르는열쇠"] = {"code": e.status_code, "detail": e.detail}
        out["/print-jobs/by-key/k1"] = api.get_print_job_by_key("k1")
        health = asyncio.run(api.health_check())
        health["version"] = "<판>"
        out["/health"] = health
        out["/printers"] = api.list_printers()
        return _norm(out)

    def test_standalone_behaviour_is_unchanged(self):
        actual = self.run_scenarios()
        if os.environ.get("GOLDEN_UPDATE") or not os.path.exists(GOLDEN):
            with open(GOLDEN, "w", encoding="utf-8") as f:
                json.dump(actual, f, ensure_ascii=False, indent=2)
                f.write("\n")
            if os.environ.get("GOLDEN_UPDATE"):
                return
            self.fail("정답 파일이 없어 새로 만들었습니다 — 내용을 확인하고 커밋하세요")
        with open(GOLDEN, encoding="utf-8") as f:
            expected = json.load(f)
        self.maxDiff = None
        self.assertEqual(actual, expected, "코어닷프린트 단독 동작이 바뀌었습니다 (tests/golden_standalone.json)")


if __name__ == "__main__":
    unittest.main()
