# -*- coding: utf-8 -*-
"""지역 이름 · 네트워크 종류 · 인쇄 막힘 — GET /status (2026-11-27). 윈도우 읽기는 가짜로."""
import os
import tempfile
import time
import unittest
from unittest import mock

from app import api, network, place, printed, printwatch


class FakeConfig:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class PlaceTest(unittest.TestCase):
    def test_the_name_is_trimmed_and_the_device_id_is_made_once(self):
        cfg = FakeConfig({place.KEY_SITE: "  동탄\n점  "})
        self.assertEqual(place.site_name(cfg), "동탄 점")
        first = place.device_id(cfg)
        self.assertEqual(len(first), 12)
        self.assertEqual(place.device_id(cfg), first)          # 다시 켜도 같은 ID
        self.assertEqual(cfg.values[place.KEY_DEVICE], first)

    def test_a_device_id_that_could_not_be_saved_is_warned(self):
        class Unsaved(FakeConfig):
            last_save_ok = False

        with mock.patch.object(place, "_unsaved", False):
            self.assertFalse(place.device_id_unsaved())
            place.device_id(FakeConfig())                       # 저장됨 — 경고 없음
            self.assertFalse(place.device_id_unsaved())
            with self.assertLogs("app.place", "WARNING") as logs:
                place.device_id(Unsaved())
            self.assertIn("다음에 켤 때 새 ID", logs.output[0])
            self.assertTrue(place.device_id_unsaved())

    def test_no_name_is_an_empty_string(self):
        self.assertEqual(place.site_name(FakeConfig()), "")
        self.assertEqual(place.site_name(FakeConfig({place.KEY_SITE: 3})), "")
        self.assertEqual(len(place.clean_name("가" * 100)), place.MAX_NAME)


class NetworkTest(unittest.TestCase):
    def test_media_names(self):
        self.assertEqual(network.classify("Native 802.11", "Intel(R) Wi-Fi 6 AX201"), network.WIFI)
        self.assertEqual(network.classify("802.3", "Realtek PCIe GbE Family Controller"), network.LAN)
        self.assertEqual(network.classify("", "Realtek PCIe GbE Family Controller", "이더넷"), network.LAN)
        self.assertEqual(network.classify("", "TAP-Windows Adapter V9"), network.OTHER)

    def test_parse(self):
        wifi = network.parse('{"adapter":"Wi-Fi","media":"Native 802.11","description":"Intel Wi-Fi",'
                             '"profile":"Kiosk-5G","connectivity":"Internet"}')
        self.assertEqual((wifi["type"], wifi["label"], wifi["ssid"], wifi["internet"]), ("wifi", "Wi-Fi", "Kiosk-5G", True))
        lan = network.parse('{"adapter":"이더넷","media":"802.3","description":"Realtek","profile":"네트워크 2",'
                            '"connectivity":"LocalNetwork"}')
        self.assertEqual((lan["type"], lan["internet"]), ("lan", False))
        self.assertNotIn("ssid", lan)                    # 유선은 프로필 이름을 SSID 로 내지 않는다
        self.assertEqual(network.parse("{}")["type"], network.OFFLINE)
        self.assertEqual(network.parse("오류")["type"], network.UNKNOWN)

    def test_remembers_for_a_while_and_not_windows_is_unknown(self):
        now = [0.0]
        runs = []
        net = network.Network(run=lambda: runs.append(1) or '{"media":"802.3"}', clock=lambda: now[0], windows=True)
        self.assertFalse(net.cached())
        self.assertEqual(net.read()["type"], "lan")
        now[0] = network.CACHE_SECONDS - 1
        net.read()
        self.assertEqual(len(runs), 1)
        now[0] = network.CACHE_SECONDS + 1
        net.read()
        self.assertEqual(len(runs), 2)
        self.assertEqual(network.Network(run=lambda: 1 / 0, windows=False, mac=False).read()["type"], "unknown")
        self.assertEqual(network.Network(run=lambda: 1 / 0, windows=True).read()["type"], "unknown")   # 읽다 실패해도


PORTS = """
Hardware Port: Ethernet
Device: en0
Ethernet Address: 00:11:22:33:44:55

Hardware Port: Wi-Fi
Device: en1
Ethernet Address: a0:78:17:7c:23:31

Hardware Port: USB 10/100/1000 LAN
Device: en7
Ethernet Address: 00:aa:bb:cc:dd:ee

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 36:bd:cf:af:10:80
"""


class MacNetworkTest(unittest.TestCase):
    """맥(개발 · 시험용, 2026-11-28) — 기본 경로의 장치가 어느 하드웨어 포트인지로 가른다."""

    def route(self, dev):
        return f"   route to: default\ndestination: default\n    gateway: 192.168.0.1\n  interface: {dev}\n"

    def test_wifi_lan_usb_lan_and_offline(self):
        wifi = network.parse_mac(self.route("en1"), PORTS, "  InterfaceType : WiFi\n  SSID : Imaum-5G\n")
        self.assertEqual((wifi["type"], wifi["label"], wifi["ssid"]), ("wifi", "Wi-Fi", "Imaum-5G"))
        self.assertEqual(network.parse_mac(self.route("en0"), PORTS)["type"], "lan")
        self.assertEqual(network.parse_mac(self.route("en7"), PORTS)["label"], "유선 LAN")     # USB 랜 어댑터
        self.assertEqual(network.parse_mac(self.route("bridge0"), PORTS)["type"], "other")
        self.assertEqual(network.parse_mac("route: writing to routing socket: not in table", PORTS)["type"], "offline")

    def test_a_hidden_ssid_is_left_out(self):
        got = network.parse_mac(self.route("en1"), PORTS, "  SSID : <redacted>\n")
        self.assertEqual(got["type"], "wifi")
        self.assertNotIn("ssid", got)                       # 최신 macOS 는 위치 권한 없이 SSID 를 가린다

    def test_the_mac_reader_is_used_on_a_mac(self):
        net = network.Network(windows=False, mac=True, read_mac=lambda: {"type": "lan", "label": "유선 LAN"})
        self.assertEqual(net.read()["type"], "lan")


READY = {"state": "ready", "detail": ""}


def job(job_id, status=0, pages=0):
    return {"id": job_id, "doc": f"card-{job_id}", "status": status, "pages": pages}


class PrintWatchTest(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.watch = printwatch.PrintWatch(lambda: [], lambda: [], clock=lambda: self.now[0], stuck_seconds=120)

    def at(self, seconds):
        self.now[0] = 1000.0 + seconds

    def test_a_queue_that_moves_is_not_stuck(self):
        r = self.watch.assess("SL-D540", READY, [job(1), job(2)], 0)
        self.assertTrue(r["ok"])
        self.at(100)
        self.watch.assess("SL-D540", READY, [job(2), job(3)], 0)   # 1 이 나갔다 — 2 는 이제 맨 앞
        self.at(200)
        r = self.watch.assess("SL-D540", READY, [job(3)], 0)       # 2 도 나갔다
        self.assertFalse(r["stuck"])
        self.assertEqual(r["queued"], 1)

    def test_a_head_job_that_does_not_move_for_two_minutes_is_stuck(self):
        self.watch.assess("SL-D540", READY, [job(1), job(2)], 0)
        self.at(119)
        self.assertTrue(self.watch.assess("SL-D540", READY, [job(1), job(2)], 0)["ok"])
        self.at(121)
        r = self.watch.assess("SL-D540", READY, [job(1), job(2), job(3)], 0)
        self.assertTrue(r["stuck"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["problem"], printwatch.STUCK_TEXT)   # 1.0.2: 글은 고정 — 분 숫자를 넣지 않는다
        self.assertFalse(any(ch.isdigit() for ch in r["problem"]))
        self.assertEqual(r["stalled_seconds"], 121)            # 얼마나는 숫자로
        self.assertEqual(r["queued"], 3)
        self.at(400)
        later = self.watch.assess("SL-D540", READY, [job(1), job(2), job(3)], 0)
        self.assertEqual(later["problem"], r["problem"])        # 분이 지나도 같은 글
        self.assertEqual(later["stalled_seconds"], 400)

    def test_progress_on_the_head_job_resets_the_clock(self):
        self.watch.assess("P", READY, [job(1, pages=0)], 0)
        self.at(100)
        self.watch.assess("P", READY, [job(1, pages=1)], 0)   # 한 쪽 찍혔다
        self.at(200)
        self.assertFalse(self.watch.assess("P", READY, [job(1, pages=1)], 0)["stuck"])

    def test_a_job_flag_or_a_printer_problem_is_reported_at_once(self):
        r = self.watch.assess("P", READY, [job(1, status=0x40)], 0)
        self.assertEqual(r["problem"], "용지가 없습니다")
        r = self.watch.assess("Q", {"state": "offline", "detail": "프린터가 오프라인입니다"}, [], 0)
        self.assertFalse(r["ok"])
        self.assertEqual(r["problem"], "프린터가 오프라인입니다")
        self.assertFalse(r["stuck"])                        # 쌓인 장이 없으면 '막힘' 은 아니다 — 문제는 알린다

    def test_handing_a_job_to_windows_too_long_is_stuck(self):
        r = self.watch.assess("P", READY, [], 130)
        self.assertTrue(r["stuck"])
        self.assertFalse(self.watch.assess("P", READY, [], 10)["stuck"])

    def test_check_once_reads_each_printer_once_and_logs_changes(self):
        jobs = {"A": [job(7)], "B": None}
        watch = printwatch.PrintWatch(lambda: ["A", "B", "A", ""], lambda: [("A", 5.0)],
                                      read_state=lambda n, presence: READY, read_jobs=lambda n: jobs[n],
                                      presence=lambda: {}, clock=lambda: self.now[0], stuck_seconds=120)
        report = watch.check_once()
        self.assertEqual([r["printer"] for r in report], ["A", "B"])
        self.at(200)
        with self.assertLogs("app.printwatch", "WARNING") as logs:
            watch.check_once()
            jobs["A"] = []
            watch.check_once()
        self.assertIn("넘어가지 않습니다", logs.output[0])
        self.assertIn("다시 정상", logs.output[1])
        self.assertTrue(all(r["ok"] for r in watch.report()))


class StatusEndpointTest(unittest.TestCase):
    def test_status_has_site_network_and_printers(self):
        cfg = FakeConfig({place.KEY_SITE: "동탄점", place.KEY_DEVICE: "abc123abc123"})
        report = [{"printer": "SL-D540", "ok": False, "problem": "용지가 없습니다", "stuck": False}]
        with mock.patch.object(api, "get_config", return_value=cfg), \
                mock.patch.object(api.watch, "report", return_value=report), \
                mock.patch.object(api.network.network, "read", return_value={"type": "wifi", "label": "Wi-Fi"}):
            got = api.status()
        self.assertEqual(got["site"]["name"], "동탄점")
        self.assertEqual(got["site"]["device_id"], "abc123abc123")
        self.assertEqual(got["network"]["type"], "wifi")
        self.assertFalse(got["ok"])
        self.assertEqual(got["printers"][0]["problem"], "용지가 없습니다")


class PrintedTest(unittest.TestCase):
    def test_a_record_survives_a_restart_for_a_day(self):
        folder = tempfile.mkdtemp()
        now = [0.0]
        first = printed.Printed(folder, clock=lambda: now[0])
        first.note("k1", {"state": "local", "local_job": "j1", "filename": "a.png"})
        self.assertEqual(first.note("k1", {"state": "local", "local_job": "OTHER"})["local_job"], "j1")
        again = printed.Printed(folder, clock=lambda: now[0])            # 다시 켬
        self.assertEqual(again.get("k1")["local_job"], "j1")
        now[0] = printed.KEEP_SECONDS + 1
        later = printed.Printed(folder, clock=lambda: now[0])
        self.assertIsNone(later.get("k1"))
        self.assertEqual([n for n in os.listdir(folder) if n.endswith(".json")], [])


if __name__ == "__main__":
    unittest.main()


class PrintCountTest(unittest.TestCase):
    def test_counts_by_day_and_survives_a_restart(self):
        from app import printcount

        folder = tempfile.mkdtemp()
        now = [time.mktime((2026, 11, 27, 10, 0, 0, 0, 0, -1))]
        count = printcount.PrintCount(folder, clock=lambda: now[0])
        count.add("sent")
        count.add("sent")
        count.add("failed")
        count.add("뭔가")                                  # 모르는 종류는 무시
        now[0] += 86400                                     # 다음 날
        count.add("sent")
        again = printcount.PrintCount(folder, clock=lambda: now[0])
        days = again.days(3)
        self.assertEqual([d["date"] for d in days], ["2026-11-26", "2026-11-27", "2026-11-28"])
        self.assertEqual([(d["sent"], d["failed"]) for d in days], [(0, 0), (2, 1), (1, 0)])


class JobsOnDoneTest(unittest.TestCase):
    def test_done_and_error_are_reported_once_and_exit_cancel_is_not(self):
        from app.jobs import PrintJobQueue

        def fake_print(path, printer, doc_name=None, **kw):
            if printer == "BAD":
                raise RuntimeError("프린터 없음")

        seen = []
        q = PrintJobQueue(print_func=fake_print)
        folder = tempfile.mkdtemp()
        paths = []
        for i in range(3):
            p = os.path.join(folder, f"{i}.png")
            open(p, "wb").close()
            paths.append(p)
        q.submit(paths[0], "GOOD", on_done=seen.append)
        q.submit(paths[1], "BAD", on_done=seen.append)
        q.submit(paths[2], "GOOD", on_done=seen.append)
        self.assertEqual(q.drain(), 3)                      # 워커를 켜기 전에 종료 — 세 장 모두 취소
        self.assertEqual(seen, [])                          # 종료 취소는 실패로 세지 않는다
        q.start()
        for i, printer in enumerate(("GOOD", "BAD")):
            p = os.path.join(folder, f"r{i}.png")
            open(p, "wb").close()
            q.submit(p, printer, on_done=seen.append)
        q._queue.join()
        self.assertEqual(seen, ["done", "error"])
