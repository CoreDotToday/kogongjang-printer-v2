# -*- coding: utf-8 -*-
"""키오스크 요청을 어느 프린터 줄로 (2.10.5) — 용지 크기가 먼저, 겹치면 이름, 엇갈리면 이름 + 경고.

규칙은 중앙과 같은 시험표(tests/kind_rules.json — 중앙 저장소 backend/tests/kind_rules.json 의 사본)를 돌린다.
표의 종류 하나가 이 프로그램의 프린터 줄 하나다 (별칭 = '화면 이름, id, 다른 이름…', 속성의 용지 = paper_mm).
함께: 줄 별칭의 다른 이름, 같은 열쇠(job_key) 한 번만, 중앙에 직접 뽑은 장 알리기, 경고를 중앙 로그로.
"""
import json
import os
import threading
import time
import unittest
from unittest import mock

from app import aliases, central, routing
from app.once import Once, StillWorking

TABLE = json.loads(open(os.path.join(os.path.dirname(__file__), "kind_rules.json"), encoding="utf-8").read())


def row(alias, printer, paper=None):
    if paper:
        return {"alias": alias, "printer": printer, "devmode": "blob",
                "paper": {"name": "", "width_mm": paper[0], "height_mm": paper[1]}}
    return {"alias": alias, "printer": printer, "devmode": None, "paper": None}


def rows_from_table():
    return [row(", ".join([k["label"], k["id"], *k["aliases"]]), k["id"], k["paper_mm"] or None)
            for k in TABLE["kinds"]]


class SharedTableTest(unittest.TestCase):
    def test_same_answers_as_the_central(self):
        rows = rows_from_table()
        for case in TABLE["cases"]:
            with self.subTest(case["say"]):
                choice = routing.choose_rows(rows, case.get("kind", ""), case.get("width_mm"), case.get("height_mm"),
                                             case.get("image_px"))
                got = choice.rows[0]["printer"] if choice.rows else None
                self.assertEqual(got, case["expect"], choice)
                self.assertEqual(bool(choice.warning), case["warn"], choice)
                if case["expect"] is None:
                    self.assertTrue(choice.error)


class OtherNamesTest(unittest.TestCase):
    def test_the_first_name_is_the_row_name_and_the_rest_match_the_site(self):
        rows = [row("포토카드, card", "EPSON"), row("A4, plan", "HP")]
        self.assertEqual(aliases.row_name(rows[0]), "포토카드")
        self.assertEqual(aliases.find_alias("plan", rows)["printer"], "HP")
        self.assertEqual(aliases.find_alias("포토카드", rows)["printer"], "EPSON")
        self.assertEqual(aliases.resolve("card", rows), ("EPSON", rows[0], "포토카드"))
        self.assertEqual(central.kind_for_request("card", rows), "포토카드")   # 중앙에는 줄 이름(첫 이름)

    def test_rows_may_share_names_unless_they_are_the_same_printer(self):
        self.assertIsNone(aliases.validate([("포토카드1, card", "EPSON"), ("포토카드2, card", "EPSON (1 복사)")]))
        self.assertIsNone(aliases.validate([("포토카드, a", "EPSON"), ("포토카드, b", "HP")]))     # 2.10.11 — 프린터가 다르면 된다
        self.assertIn("이미 있습니다", aliases.validate([("포토카드, a", "EPSON"), ("포토카드, b", "EPSON")]))
        self.assertIn("실제 프린터", aliases.validate([("포토카드, HP", "EPSON")], installed_printers=["HP"]))

    def test_rows_sharing_the_row_name_take_turns_by_kind_and_by_printer_name(self):
        from app import api

        rows = [row("photo", "EPSON", (101.6, 152.4)), row("photo", "EPSON2", (101.6, 152.4)), row("plan", "HP", (210, 297))]
        choice = routing.choose_rows(rows, "photo")
        self.assertEqual([r["printer"] for r in choice.rows], ["EPSON", "EPSON2"])
        with mock.patch.object(api.aliases, "load_rows", return_value=rows), \
                mock.patch.object(api.printing, "printer_exists", return_value=True), \
                mock.patch.object(api.emergency, "active_rows", return_value=[]):
            got = [api._route_card("photo", None, None, None, None)[0] for _ in range(4)]   # 사이트가 printer=photo
        self.assertEqual(sorted(got), ["EPSON", "EPSON", "EPSON2", "EPSON2"])

    def test_the_central_hears_the_row_name_only(self):
        entries = [{"name": "EPSON", "paper": {}}]
        out = central.mark_configured(entries, [row("포토카드, card", "EPSON", (101.6, 152.4))])
        self.assertEqual(out[0]["alias"], "포토카드")


class TakingTurnsTest(unittest.TestCase):
    def test_rows_sharing_a_name_take_turns(self):
        rows = [row("포토카드1, card", "EPSON", (101.6, 152.4)), row("포토카드2, card", "EPSON2", (101.6, 152.4)),
                row("A4, plan", "HP", (210, 297))]
        choice = routing.choose_rows(rows, "card", "102", "152")
        self.assertEqual([r["printer"] for r in choice.rows], ["EPSON", "EPSON2"])
        turns = routing.RoundRobin()
        self.assertEqual([turns.pick(choice.rows)["printer"] for _ in range(4)], ["EPSON", "EPSON2", "EPSON", "EPSON2"])

    def test_unnamed_rows_of_one_size_are_the_same_paper(self):
        rows = [row("", "EPSON", (101.6, 152.4)), row("", "EPSON2", (101.6, 152.4))]
        self.assertEqual(len(routing.choose_rows(rows, "", "102", "152").rows), 2)

    def test_two_named_rows_of_one_size_go_to_the_first_row_if_it_is_one_of_them(self):
        rows = [row("포토1", "EPSON", (101.6, 152.4)), row("포토2", "EPSON2", (101.6, 152.4))]
        choice = routing.choose_rows(rows, "card", "102", "152")
        self.assertEqual([r["printer"] for r in choice.rows], ["EPSON"])
        self.assertIn("card", choice.warning)   # 별칭 뒤에 이름을 붙이라고 알려 준다


class RouteCardTest(unittest.TestCase):
    """api._route_card — 사이트가 고른 printer, 용지 크기, 거절은 크기를 보냈을 때만."""

    def route(self, rows, printer=None, kind=None, w=None, h=None, size=None, installed=("EPSON", "HP", "EPSON2")):
        from app import api

        cfg = mock.Mock()
        cfg.get = lambda key, default=None: {"printer_rows": rows, "printer": rows[0]["printer"]}.get(key, default)
        with mock.patch.object(api, "get_config", return_value=cfg), \
                mock.patch.object(api.printing, "printer_exists", side_effect=lambda n: n in installed), \
                mock.patch.object(api.printing, "get_default_printer", return_value="EPSON"), \
                mock.patch.object(api, "get_selected_printer", return_value=None), \
                mock.patch.object(api.devmode, "decode", side_effect=lambda blob: blob):
            return api._route_card(printer, kind, w, h, size)

    def test_the_photo_site_without_printer_names_lands_by_paper(self):
        rows = [row("포토카드", "EPSON", (101.6, 152.4)), row("A4", "HP", (210, 297))]
        self.assertEqual(self.route(rows, kind="plan", w="210", h="297")[::2], ("HP", "paper"))
        self.assertEqual(self.route(rows, kind="card", w="102", h="152")[::2], ("EPSON", "paper"))

    def test_a_printer_name_the_pc_does_not_have_falls_back_to_paper(self):
        rows = [row("포토카드", "EPSON", (101.6, 152.4)), row("A4", "HP", (210, 297))]
        # 사이트의 기본값 printer=a4 — 그 별칭이 없어도 A4 크기로 찾는다 (예전엔 400)
        self.assertEqual(self.route(rows, printer="a4", kind="plan", w="210", h="297")[0], "HP")

    def test_without_size_or_without_any_paper_set_it_goes_to_the_first_row_as_before(self):
        rows = [row("포토카드", "EPSON"), row("A4", "HP")]
        self.assertEqual(self.route(rows, kind="plan", w="210", h="297")[::2], ("EPSON", "default"))
        rows = [row("포토카드", "EPSON", (101.6, 152.4)), row("A4", "HP", (210, 297))]
        self.assertEqual(self.route(rows, kind="xyz")[::2], ("EPSON", "default"))   # kid_story 처럼 크기 없음

    def test_refused_only_when_the_size_was_sent_and_no_row_fits(self):
        from fastapi import HTTPException

        rows = [row("포토카드", "EPSON", (101.6, 152.4)), row("스티커", "HP", (210, 297)), row("A4", "EPSON2", (210, 297))]
        with self.assertRaises(HTTPException) as caught:
            self.route(rows, kind="", w="210", h="297")
        self.assertEqual(caught.exception.status_code, 400)

    def test_the_site_chosen_printer_still_wins(self):
        rows = [row("포토카드", "EPSON", (101.6, 152.4)), row("A4", "HP", (210, 297))]
        with self.assertLogs("app.api", "WARNING"):
            self.assertEqual(self.route(rows, printer="A4", kind="card", w="102", h="152")[0], "HP")


class OnceTest(unittest.TestCase):
    def test_the_same_key_is_done_once(self):
        once, calls = Once(), []
        work = lambda: calls.append(1) or {"job_id": "j1"}  # noqa: E731
        self.assertEqual(once.run("k", work), ({"job_id": "j1"}, False))
        self.assertEqual(once.run("k", work), ({"job_id": "j1"}, True))
        self.assertEqual(once.run("", work)[1], False)
        self.assertEqual(len(calls), 2)

    def test_a_twin_waits_for_the_first_and_a_failure_is_forgotten(self):
        once, gate, calls = Once(), threading.Event(), []

        def slow():
            calls.append(1)
            gate.wait(2)
            return {"job_id": "j1"}

        first = threading.Thread(target=once.run, args=("k", slow))
        first.start()
        time.sleep(0.05)
        threading.Timer(0.1, gate.set).start()
        self.assertEqual(once.run("k", slow), ({"job_id": "j1"}, True))
        first.join()
        self.assertEqual(len(calls), 1)

        def boom():
            raise ValueError("x")

        with self.assertRaises(ValueError):
            once.run("k2", boom)
        self.assertEqual(once.run("k2", lambda: "ok"), ("ok", False))

    def test_a_twin_gives_up_after_waiting(self):
        once, gate = Once(wait=0.05), threading.Event()
        threading.Thread(target=once.run, args=("k", lambda: gate.wait(1))).start()
        time.sleep(0.02)
        with self.assertRaises(StillWorking):
            once.run("k", lambda: None)
        gate.set()


class CentralPiecesTest(unittest.TestCase):
    def test_the_tag_rides_along_and_the_wait_is_shorter_than_the_site(self):
        self.assertLess(central.FORWARD_TIMEOUT, 20)
        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state = "connected"
        link.client = mock.Mock()
        link.client.post_multipart.return_value = {"print_no": 3, "kind": "a4"}
        link.forward_print(b"png", "a.png", kind="plan", tag={"width_mm": "210", "height_mm": "297", "job_key": "k1",
                                                               "code": "1234", "kiosk": "photo-1", "paper": "A4"})
        fields = link.client.post_multipart.call_args[0][1]
        self.assertEqual((fields["width_mm"], fields["height_mm"], fields["job_key"], fields["code"], fields["kiosk"]),
                         ("210", "297", "k1", "1234", "photo-1"))
        self.assertEqual(link.client.post_multipart.call_args[1]["timeout"], central.FORWARD_TIMEOUT)

    def test_a_timeout_may_have_reached_the_central_but_a_refused_connection_did_not(self):
        import socket
        import urllib.error

        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock())
        link.state, link.client = "connected", mock.Mock()
        link.client.post_multipart.side_effect = urllib.error.URLError(ConnectionRefusedError())
        with self.assertRaises(central.CentralUnavailable) as caught:
            link.forward_print(b"png", "a.png")
        self.assertFalse(caught.exception.maybe_received)
        link.client.post_multipart.side_effect = socket.timeout("timed out")
        with self.assertRaises(central.CentralUnavailable) as caught:
            link.forward_print(b"png", "a.png")
        self.assertTrue(caught.exception.maybe_received)

    def test_cards_printed_here_are_withdrawn_when_the_central_answers_again(self):
        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock(report=lambda: []))
        link.client = mock.Mock(target="http://c")
        link.client.post_json.side_effect = lambda path, payload, timeout=None: (
            {"result": "withdrawn", "print_no": 9} if path == "/print-image/withdraw" else {})
        link.note_direct_print("k1")
        link._local_ip = lambda: ""
        with self.assertLogs("app.central", "INFO") as logs:
            self.assertTrue(link.heartbeat_once())
        paths = [c[0][0] for c in link.client.post_json.call_args_list]
        # '빼 달라' 가 신호보다 먼저 — 신호가 이 PC 의 프린터를 살린 뒤면 워커가 이 PC 가 뽑은 장을 다시 넘길 수 있다 (C 끝 검토)
        self.assertEqual(paths, ["/print-image/withdraw", "/agents/heartbeat"])
        self.assertEqual(list(link.withdraw), [])
        self.assertTrue(any("#0009" in line for line in logs.output))

    def test_warnings_ride_on_the_heartbeat_and_come_back_if_it_fails(self):
        central.OUTBOX.take(1000)
        import logging

        logging.getLogger("app.api").warning("이름 'sticker' 와 보낸 용지가 엇갈립니다")
        logging.getLogger("app.central").warning("[중앙제어] 연결 끊김")   # 중앙이 이미 아는 말은 싣지 않는다
        link = central.CentralLink(mock.Mock(get=lambda k, d=None: d), mock.Mock(report=lambda: []))
        link.client = mock.Mock(target="http://c")
        link._local_ip = lambda: ""
        link.client.post_json.side_effect = OSError("down")
        link.heartbeat_once()
        sent = link.client.post_json.call_args[0][1]["logs"]
        self.assertEqual([line["message"] for line in sent], ["이름 'sticker' 와 보낸 용지가 엇갈립니다"])
        link.client.post_json.side_effect = None
        link.client.post_json.return_value = {}
        link.heartbeat_once()   # 못 보낸 줄은 다음 신호에 다시
        self.assertEqual(len(link.client.post_json.call_args_list[-1][0][1]["logs"]), 1)
        self.assertEqual(central.OUTBOX.take(10), [])


if __name__ == "__main__":
    unittest.main()
