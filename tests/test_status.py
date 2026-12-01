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

    def test_peek_never_reads(self):
        """화면은 peek 만 — 기억이 지났어도 WMI 를 그 자리에서 읽지 않는다 (창이 멈추지 않게)."""
        now = [0.0]
        runs = []
        net = network.Network(run=lambda: runs.append(1) or '{"media":"802.3"}', clock=lambda: now[0], windows=True)
        self.assertIsNone(net.peek())
        net.read()
        now[0] = network.CACHE_SECONDS * 10
        self.assertEqual(net.peek()["type"], "lan")
        self.assertEqual(net.read(stale_ok=True)["type"], "lan")   # /status — 지난 값이라도 바로
        self.assertEqual(len(runs), 1)
        self.assertEqual(network.Network(run=lambda: '{"media":"802.3"}', windows=True).read(stale_ok=True)["type"],
                         "lan")                                     # 기억이 없으면 읽는다


class ProbeTest(unittest.TestCase):
    """뒤 스레드 (1.0.4) — 내 주소만 싸게 보고, 바뀌었거나 FULL_SECONDS 가 지났을 때만 WMI 를 읽는다."""

    def test_full_read_only_when_needed(self):
        now = [0.0]
        runs = []
        net = network.Network(run=lambda: runs.append(1) or '{"media":"802.3"}', clock=lambda: now[0], windows=True)
        self.assertTrue(net.need_full_read("192.168.0.5", None, None))       # 아직 값이 없다
        net.read(fresh=True)
        full_at = now[0]
        now[0] = network.PROBE_SECONDS
        self.assertFalse(net.need_full_read("192.168.0.5", "192.168.0.5", full_at))   # 그대로 — 읽지 않는다
        self.assertTrue(net.need_full_read("10.0.0.7", "192.168.0.5", full_at))       # Wi-Fi ↔ 유선 (주소 바뀜)
        self.assertTrue(net.need_full_read("", "192.168.0.5", full_at))               # 끊김
        now[0] = network.FULL_SECONDS
        self.assertTrue(net.need_full_read("192.168.0.5", "192.168.0.5", full_at))   # 2분마다 한 번은
        self.assertEqual(len(runs), 1)

    def test_fresh_skips_the_memory(self):
        runs = []
        net = network.Network(run=lambda: runs.append(1) or '{"media":"802.3"}', clock=lambda: 0.0, windows=True)
        net.read()
        net.read(fresh=True)
        self.assertEqual(len(runs), 2)

    def test_probe_answers_quickly_without_raising(self):
        got = network.route_probe()
        self.assertIsInstance(got, str)
        self.assertEqual(network.unknown()["type"], network.UNKNOWN)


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

    def test_an_unplugged_row_is_watched_through_its_stand_in(self):
        """1.0.3 — 줄의 프린터 A 가 뽑혀 B 로 대신 보내면 B 의 상태 · 장 · USB 포트를 본다. 결과는 줄 이름 A, using=B."""
        seen, resolved, asked = [], [], []

        def resolve(name, taken, presence, queues):
            resolved.append((name, set(taken)))
            return {"A": "B"}.get(name, name)

        def read_state(name, presence):
            seen.append(("state", name))
            return {"state": "ready", "detail": "", "port": {"B": "USB006"}.get(name, "USB001")}

        def read_jobs(name):
            seen.append(("jobs", name))
            return [job(1)] if name == "B" else []

        watch = printwatch.PrintWatch(lambda: ["A", "C"], lambda: [("B", 130.0)], read_state=read_state,
                                      read_jobs=read_jobs, presence=lambda: {"USB006": True},
                                      usb_status=lambda ports: asked.append(list(ports)) or {},
                                      clock=lambda: self.now[0], stuck_seconds=120, resolve=resolve)
        with self.assertLogs("app.printwatch", "WARNING") as logs, mock.patch.object(printwatch.events, "note") as note:
            a, c = watch.check_once()
        self.assertEqual(resolved, [("A", {"C"}), ("C", {"A"})])
        self.assertEqual(seen, [("state", "B"), ("jobs", "B"), ("state", "C"), ("jobs", "C")])
        self.assertEqual((a["printer"], a["using"]), ("A", "B"))
        self.assertNotIn("using", c)
        self.assertTrue(a["stuck"])                         # B 로 넘기는 중인 장(busy) 도 B 이름으로 센다
        self.assertEqual(asked, [["USB001"]])              # 인쇄 중인 B 의 포트(USB006)는 열지 않는다
        self.assertIn("[인쇄 확인] A → B — ", logs.output[0])
        note.assert_called_once_with(printwatch.events.printer_problem("A → B", printwatch.STUCK_TEXT))

    def test_taken_hook_replaces_the_other_watched_names(self):
        """taken 을 넘기면 지켜보는 다른 이름 대신 그것으로 뺀다 (api — 인쇄와 같은 규칙). 실패하면 줄 이름 그대로."""
        resolved = []

        def resolve(name, taken, presence, queues):
            resolved.append((name, set(taken)))
            return name

        def taken(name):
            if name == "D":
                raise RuntimeError("설정을 못 읽음")
            return {"C"} - {name}

        watch = printwatch.PrintWatch(lambda: ["A", "C", "D"], lambda: [], read_state=lambda n, presence: READY,
                                      read_jobs=lambda n: [], presence=lambda: {}, clock=lambda: self.now[0],
                                      resolve=resolve, taken=taken)
        report = watch.check_once()
        self.assertEqual(resolved, [("A", {"C"}), ("C", set())])   # 기본 프린터 D 는 빼지 않는다
        self.assertEqual([r["printer"] for r in report], ["A", "C", "D"])


USB_READY = {"state": "ready", "detail": "", "port": "USB001"}


class UsbStatusTest(unittest.TestCase):
    """USB 상태 바이트 판정 (1.0.2) — 윈도우는 정상인데 프린터가 USB 로 용지 없음을 알리는 경우."""

    def setUp(self):
        self.now = [1000.0]
        self.usb = {"USB001": 0x18}
        self.jobs = []
        self.state = dict(USB_READY)
        self.asked = []

        def usb_status(ports):
            self.asked.append(list(ports))
            return {p: self.usb[p] for p in ports if p in self.usb}
        self.watch = printwatch.PrintWatch(lambda: ["EPSON L8050 Series"], lambda: [],
                                           read_state=lambda n, presence: self.state,
                                           read_jobs=lambda n: list(self.jobs), presence=lambda: {},
                                           usb_status=usb_status, clock=lambda: self.now[0], stuck_seconds=120)

    def first(self):
        return self.watch.check_once()[0]

    def test_judgement_rules(self):
        j = printwatch.usb_judgement
        self.assertEqual(j(None, False), ("", ""))
        self.assertEqual(j(0x18, False), ("", ""))                                  # 용지 있음
        self.assertEqual(j(0x30, False), (printwatch.USB_PAPER_TEXT, ""))           # 용지 없음 + 오류 → 문제
        self.assertEqual(j(0x20, False), (printwatch.USB_PAPER_TEXT, ""))
        self.assertEqual(j(0x38, False), ("", printwatch.USB_HINT_TEXT))            # 용지 없음만 → 힌트
        self.assertEqual(j(0x38, True), (printwatch.USB_PAPER_TEXT, ""))            # 꺼진 것을 본 뒤 켜짐 → 문제
        self.assertEqual(printwatch.USB_PAPER_TEXT, "용지가 없습니다 (프린터가 USB 로 알림)")

    def test_paper_empty_with_error_is_a_problem(self):
        self.usb["USB001"] = 0x30
        r = self.first()
        self.assertFalse(r["ok"])
        self.assertEqual(r["problem"], printwatch.USB_PAPER_TEXT)
        self.assertEqual(r["usb_status"], 0x30)
        self.assertEqual(r["usb_hint"], "")
        self.assertEqual(r["state"], "ready")                # 윈도우는 여전히 정상

    def test_paper_empty_alone_from_the_start_is_only_a_hint(self):
        """늘 0x20 을 켜 두는 기종일 수 있다 — 꺼진 것을 본 적이 없으면 문제로 올리지 않는다."""
        self.usb["USB001"] = 0x38
        r = self.first()
        self.assertTrue(r["ok"])
        self.assertEqual(r["problem"], "")
        self.assertEqual(r["usb_hint"], printwatch.USB_HINT_TEXT)
        self.assertEqual(r["usb_status"], 0x38)

    def test_paper_empty_after_paper_was_seen_is_a_problem_and_clears(self):
        self.assertTrue(self.first()["ok"])                   # 0x18 — 용지 있음을 봤다
        self.usb["USB001"] = 0x38                             # 용지를 뺐다 (오류 비트는 그대로)
        with self.assertLogs("app.printwatch", "WARNING") as logs:
            r = self.first()
        self.assertEqual(r["problem"], printwatch.USB_PAPER_TEXT)
        self.assertIn("[인쇄 확인] EPSON L8050 Series — 용지가 없습니다 (프린터가 USB 로 알림)", logs.output[0])
        self.usb["USB001"] = 0x18                             # 다시 넣었다
        with self.assertLogs("app.printwatch", "WARNING") as logs:
            self.assertTrue(self.first()["ok"])
        self.assertIn("다시 정상", logs.output[0])

    def test_existing_checks_come_first(self):
        self.usb["USB001"] = 0x30
        self.state = {"state": "offline", "detail": "프린터가 오프라인입니다 (전원·케이블 확인)", "port": "USB001"}
        self.assertEqual(self.first()["problem"], "프린터가 오프라인입니다 (전원·케이블 확인)")
        r = self.watch.assess("P", USB_READY, [job(1, status=0x40)], 0, 0x30)   # 대기열 장의 오류 표시가 먼저
        self.assertEqual(r["problem"], "용지가 없습니다")
        self.watch.assess("Q", USB_READY, [job(2)], 0, 0x30)
        self.now[0] += 200
        r = self.watch.assess("Q", USB_READY, [job(2)], 0, 0x30)                # 막힘이 먼저
        self.assertEqual(r["problem"], printwatch.STUCK_TEXT)
        self.assertEqual(r["usb_status"], 0x30)                                  # 바이트는 그래도 보인다

    def test_printer_busy_is_not_asked_and_keeps_the_last_byte(self):
        """대기열에 장이 있으면 스풀러가 포트를 쓴다 — 열지 않고 지난 값을 그대로 둔다."""
        self.first()
        self.assertEqual(self.asked, [["USB001"]])
        self.jobs = [job(1)]
        self.usb["USB001"] = 0x30
        r = self.first()
        self.assertEqual(self.asked, [["USB001"]])          # 더 묻지 않았다
        self.assertEqual(r["usb_status"], 0x18)
        self.assertTrue(r["ok"])

    def test_a_port_shared_with_a_busy_printer_is_not_opened(self):
        asked = []
        watch = printwatch.PrintWatch(lambda: ["L8050", "L8050 (사본)"], lambda: [("L8050", 3.0)],
                                      read_state=lambda n, p: USB_READY, read_jobs=lambda n: [], presence=lambda: {},
                                      usb_status=lambda ports: asked.append(ports) or {})
        watch.check_once()
        self.assertEqual(asked, [])

    def test_non_usb_or_unreadable(self):
        self.state = {"state": "ready", "detail": "", "port": "IP_192.168.0.10"}
        r = self.first()
        self.assertIsNone(r["usb_status"])
        self.assertTrue(r["ok"])
        self.state = dict(USB_READY)
        self.usb["USB001"] = None                             # 열리지 않음 · IOCTL 실패
        with self.assertLogs("app.printwatch", "INFO") as logs:
            r = self.first()
        self.assertIsNone(r["usb_status"])
        self.assertTrue(r["ok"])
        self.assertIn("[USB 상태] EPSON L8050 Series (USB001): 읽지 못함", logs.output[0])

    def test_a_reader_error_does_not_break_the_check(self):
        def broken(ports):
            raise OSError("kernel32")
        watch = printwatch.PrintWatch(lambda: ["P"], lambda: [], read_state=lambda n, p: USB_READY,
                                      read_jobs=lambda n: [], presence=lambda: {}, usb_status=broken)
        from app import usbport
        usbport._warned.clear()
        with self.assertLogs("app.printwatch", "DEBUG") as logs:
            r = watch.check_once()[0]
            watch.check_once()
        self.assertTrue(r["ok"])
        self.assertIsNone(r["usb_status"])
        # 처음 한 번은 WARNING — [자세히 보기] 에 보인다 (1.0.2 는 debug 로만 남겨 현장 기록에 아무것도 없었다)
        self.assertEqual([x.levelname for x in logs.records], ["WARNING", "DEBUG"])
        self.assertIn("USB 상태 바이트 조회 실패: OSError: kernel32", logs.records[0].getMessage())

    def test_one_log_line_per_change(self):
        with self.assertLogs("app.printwatch", "INFO") as logs:
            self.first()                  # 처음 — 0x18
            self.first()                  # 같음 — 남기지 않는다
            self.usb["USB001"] = 0x38
            self.first()
        usb_lines = [line for line in logs.output if "[USB 상태]" in line]
        self.assertEqual(len(usb_lines), 2)
        self.assertTrue(usb_lines[0].endswith("[USB 상태] EPSON L8050 Series (USB001): 0x18 (용지 있음 · 선택됨 · 오류 아님)"))
        self.assertTrue(usb_lines[1].endswith(
            "[USB 상태] EPSON L8050 Series (USB001): 0x18 → 0x38 (용지 없음 · 선택됨 · 오류 아님)"))

    def test_one_missed_read_does_not_flap_the_problem(self):
        """용지 없음을 알리던 프린터를 한두 번 못 읽어도(상태 창 · 스풀러가 잠깐 포트를 씀) 문제가 풀렸다 다시 생기지 않는다.
        USB_MISS_LIMIT 번 잇달아 못 읽어야 '읽지 못함' 으로 — 로그 · 기록은 바뀔 때 한 줄씩만."""
        from app import events
        events.feed.clear()
        self.first()                                          # 0x18 — 용지 있음을 봤다
        self.usb["USB001"] = 0x38
        self.assertEqual(self.first()["problem"], printwatch.USB_PAPER_TEXT)
        with self.assertLogs("app.printwatch", "INFO") as logs:
            self.usb["USB001"] = None                         # 열리지 않음
            for _ in range(printwatch.USB_MISS_LIMIT - 1):
                r = self.first()
                self.assertEqual(r["problem"], printwatch.USB_PAPER_TEXT)
                self.assertEqual(r["usb_status"], 0x38)
            self.usb["USB001"] = 0x38                         # 다시 읽힘 — 세던 것은 처음부터
            self.first()
            self.usb["USB001"] = None
            for _ in range(printwatch.USB_MISS_LIMIT - 1):
                self.assertEqual(self.first()["problem"], printwatch.USB_PAPER_TEXT)
            r = self.first()                                  # 잇달아 USB_MISS_LIMIT 번 — 이제 '읽지 못함'
            self.assertIsNone(r["usb_status"])
            self.assertTrue(r["ok"])
            self.first()
        usb_lines = [line for line in logs.output if "[USB 상태]" in line]
        self.assertEqual(len(usb_lines), 1)
        self.assertIn("0x38 → 읽지 못함", usb_lines[0])
        problems = [line["text"] for line in events.feed.recent(50) if "용지" in line["text"]]
        self.assertEqual(len(problems), 1)                    # 용지 없음은 한 번만 찍혔다

    def test_a_reader_that_stops_answering_counts_as_a_miss(self):
        """물었는데 답이 오지 않으면(멈춘 장치 — 조회가 {}) 지난 값을 끝없이 들고 있지 않는다."""
        self.usb["USB001"] = 0x30
        self.assertEqual(self.first()["problem"], printwatch.USB_PAPER_TEXT)
        del self.usb["USB001"]
        for _ in range(printwatch.USB_MISS_LIMIT - 1):
            self.assertEqual(self.first()["usb_status"], 0x30)
        r = self.first()
        self.assertIsNone(r["usb_status"])
        self.assertTrue(r["ok"])

    def test_an_unreadable_queue_is_not_idle(self):
        """윈도우 대기열을 못 읽었으면(None) 인쇄 중인지 모른다 — 포트를 열지 않는다."""
        watch = printwatch.PrintWatch(lambda: ["P"], lambda: [], read_state=lambda n, p: USB_READY,
                                      read_jobs=lambda n: None, presence=lambda: {},
                                      usb_status=lambda ports: self.fail("열면 안 된다"))
        self.assertTrue(watch.check_once()[0]["ok"])

    def test_status_endpoint_has_usb_fields(self):
        self.usb["USB001"] = 0x30
        self.first()
        cfg = FakeConfig({place.KEY_SITE: "동탄점", place.KEY_DEVICE: "abc123abc123"})
        with mock.patch.object(api, "get_config", return_value=cfg), \
                mock.patch.object(api, "watch", self.watch), \
                mock.patch.object(api.network.network, "read", return_value={"type": "lan", "label": "유선 LAN"}):
            got = api.status()
        p = got["printers"][0]
        self.assertEqual(p["usb_status"], 0x30)
        self.assertEqual(p["usb_hint"], "")
        self.assertEqual(p["problem"], printwatch.USB_PAPER_TEXT)
        self.assertFalse(got["ok"])



class UsbDiagnosisTest(unittest.TestCase):
    """[USB 진단] (1.0.3) — 서버를 켠 뒤 프린터마다 한 번, 용지 감지를 쓸 수 있는지 판단할 줄."""
    PATH = "\\\\?\\USB#VID_04B8&PID_1331#5&2b&0&3#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"

    def setUp(self):
        self.state = {"state": "ready", "detail": "", "port": "USB006"}
        self.jobs = []
        self.diag = {"ports": {"USB006": {"path": self.PATH, "byte": 0x18, "error": "", "model": "EPSON L8050 Series"}},
                     "error": ""}
        self.calls = []

        def diagnose(ports):
            self.calls.append(("diag", list(ports)))
            return self.diag

        def status(ports):
            self.calls.append(("status", list(ports)))
            return {p: d["byte"] for p, d in self.diag["ports"].items() if p in ports}
        self.watch = printwatch.PrintWatch(lambda: ["EPSON L8050 Series (2 복사)"], lambda: [],
                                           read_state=lambda n, p: self.state, read_jobs=lambda n: list(self.jobs),
                                           presence=lambda: {"USB006": True}, usb_status=status,
                                           usb_diagnose=diagnose)

    def lines(self, checks=1):
        with self.assertLogs("app.printwatch", "INFO") as logs:
            for _ in range(checks):
                result = self.watch.check_once()[0]
        self.last = result
        return [line.split(":", 2)[2] for line in logs.output if "[USB 진단]" in line]

    def test_found_and_read(self):
        lines = self.lines(checks=2)
        self.assertEqual(lines, ["[USB 진단] EPSON L8050 Series (2 복사): 포트 USB006 · USB 장치 찾음("
                                 "\\\\?\\USB#VID_04B8&PID_1331#… · EPSON L8050 Series) · 상태 0x18 (용지 있음 · 선택됨 · 오류 아님)"])
        self.assertEqual(self.calls, [("diag", ["USB006"]), ("status", ["USB006"])])   # 진단은 한 번, 그 뒤는 평소대로
        self.assertEqual(self.last["usb_status"], 0x18)

    def test_diagnosis_byte_is_used_for_paper(self):
        """진단에서 읽은 바이트도 판정에 쓴다 — 엡손 L8050 실측: 용지 없이 인쇄하면 0x30 (용지 없음 + 오류)."""
        self.diag["ports"]["USB006"]["byte"] = 0x30
        self.lines()
        self.assertEqual(self.last["problem"], printwatch.USB_PAPER_TEXT)

    def test_open_failure_shows_windows_error(self):
        self.diag["ports"]["USB006"].update(byte=None, error="상태 읽기 실패 — 열기 오류 5(액세스 거부)", model="")
        self.assertTrue(self.lines()[0].endswith(
            "포트 USB006 · USB 장치 찾음(\\\\?\\USB#VID_04B8&PID_1331#…) · 상태 읽기 실패 — 열기 오류 5(액세스 거부)"))

    def test_device_not_found_and_lookup_failure(self):
        self.diag = {"ports": {}, "error": ""}
        self.assertTrue(self.lines()[0].endswith("포트 USB006 · USB 장치 못 찾음 (꽂힌 USB 인쇄 장치 가운데 이 포트가 없음)"))
        self.setUp()
        self.diag = {"ports": {}, "error": "8초 안에 끝나지 않음"}
        self.assertTrue(self.lines()[0].endswith("포트 USB006 · 조회 실패 — 8초 안에 끝나지 않음"))

    def test_waits_while_printing_then_diagnoses_when_idle(self):
        """인쇄 중이면 포트를 열지 않고 까닭을 한 번 남긴다 — 장이 프린터로 다 넘어가 대기열이 비면 그때 진단한다."""
        self.jobs = [job(1)]
        lines = self.lines(checks=3)
        self.assertEqual(len(lines), 1)
        self.assertIn("인쇄 중이라 묻지 않음", lines[0])
        self.assertEqual(self.calls, [])
        self.jobs = []
        self.diag["ports"]["USB006"]["byte"] = 0x30
        lines = self.lines()
        self.assertIn("상태 0x30 (용지 없음 · 선택됨 · 오류)", lines[0])
        self.assertEqual(self.last["problem"], printwatch.USB_PAPER_TEXT)

    def test_non_usb_and_disconnected(self):
        self.state = {"state": "ready", "detail": "", "port": "IP_192.168.0.10"}
        self.assertEqual(self.lines(checks=2), ["[USB 진단] EPSON L8050 Series (2 복사): 포트 IP_192.168.0.10 · "
                                                "USB 포트가 아니라 묻지 않음"])
        self.setUp()
        self.state = {"state": "disconnected", "detail": "연결 안 됨", "port": "USB006"}
        self.assertIn("USB 선이 빠져 있어 묻지 않음", self.lines(checks=2)[0])
        self.state = {"state": "ready", "detail": "", "port": "USB006"}
        self.assertIn("상태 0x18", self.lines()[0])

    def test_tests_with_a_fake_reader_do_not_diagnose(self):
        watch = printwatch.PrintWatch(lambda: ["P"], lambda: [], read_state=lambda n, p: USB_READY,
                                      read_jobs=lambda n: [], presence=lambda: {}, usb_status=lambda ports: {})
        self.assertIsNone(watch._usb_diagnose)
        from app import usbport
        self.assertIs(printwatch.PrintWatch(lambda: [], lambda: [])._usb_diagnose, usbport.usb_port_diagnose)

class StatusEndpointTest(unittest.TestCase):
    def test_status_has_site_network_and_printers(self):
        cfg = FakeConfig({place.KEY_SITE: "동탄점", place.KEY_DEVICE: "abc123abc123"})
        report = [{"printer": "SL-D540", "ok": False, "problem": "용지가 없습니다", "stuck": False}]
        with mock.patch.object(api, "get_config", return_value=cfg), \
                mock.patch.object(api.watch, "report", return_value=report), \
                mock.patch.object(api.network.network, "peek", return_value={"type": "wifi", "label": "Wi-Fi"}), \
                mock.patch.object(api.network.network, "read", side_effect=AssertionError("/status 는 WMI 를 기다리지 않는다")):
            got = api.status()
        self.assertEqual(got["site"]["name"], "동탄점")
        self.assertEqual(got["site"]["device_id"], "abc123abc123")
        self.assertEqual(got["network"]["type"], "wifi")
        self.assertFalse(got["ok"])
        self.assertEqual(got["printers"][0]["problem"], "용지가 없습니다")

    def test_status_before_the_first_network_read_answers_unknown_at_once(self):
        """켜진 직후(아직 한 번도 못 읽음) — 예전엔 /status 마다 그 자리에서 WMI 를 읽어 요청 스레드를 붙잡았다 (1.0.4)."""
        with mock.patch.object(api, "get_config", return_value=FakeConfig({})), \
                mock.patch.object(api.watch, "report", return_value=[]), \
                mock.patch.object(api.network.network, "peek", return_value=None), \
                mock.patch.object(api.network.network, "read", side_effect=AssertionError("기다리지 않는다")):
            self.assertEqual(api.status()["network"]["type"], "unknown")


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


class AccessLogFilterTest(unittest.TestCase):
    def test_health_and_status_polls_are_not_logged(self):
        """1.0.4 — 키오스크가 30초마다 부르는 /status 가 server.log 를 채우지 않게."""
        import logging

        from app import server

        def rec(msg):
            return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, msg, None, None)
        f = server.HealthAccessFilter()
        self.assertFalse(f.filter(rec('127.0.0.1:5 - "GET /status HTTP/1.1" 200')))
        self.assertFalse(f.filter(rec('127.0.0.1:5 - "GET /health HTTP/1.1" 200')))
        self.assertTrue(f.filter(rec('127.0.0.1:5 - "POST /print-image HTTP/1.1" 200')))


class TempFileTest(unittest.TestCase):
    def test_a_blocked_temp_folder_fails_at_once(self):
        """1.0.4 — 쓰기가 막힌 임시 폴더에서 끝없이 다시 하지 않고 바로 PermissionError."""
        from app import api
        with mock.patch.object(api.safefile.os, "open", side_effect=PermissionError(13, "거부")) as opened:
            with self.assertRaises(PermissionError):
                api._new_temp(".png")
        self.assertEqual(opened.call_count, 1)

    def test_a_temp_file_is_made_and_writable(self):
        from app import api
        f, path = api._new_temp(".png")
        with f:
            f.write(b"x")
        self.assertTrue(os.path.basename(path).startswith("kogongjang-"))
        os.remove(path)
