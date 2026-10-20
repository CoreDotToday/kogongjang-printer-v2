"""받았을 수도 있는 장 → 이 PC 에서 직접 뽑음 → (프로그램이 다시 켜져도) 다시 붙으면 '빼 달라' → 중앙의 답.

예전 시험은 조각만 봤다 (_send_held 가 note_direct_print 를 부르는지, _send_withdrawals 의 답 처리).
여기서는 디스크 일지를 거쳐 다시 켜진 프로그램이 이어서 알리는 것까지 한 흐름으로 본다.
"""
import io
import logging
import os
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image

from app import api, central, outbox


def png():
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), "white").save(buf, "PNG")
    return buf.getvalue()


class Cfg:
    def __init__(self, path):
        self.path = path
        self.values = {}

    def get(self, key, default=None):
        return self.values.get(key, default)

    def set(self, key, value):
        self.values[key] = value


class DirectPrintFlowTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.cfg = Cfg(os.path.join(self.folder, "config.json"))
        self.image = os.path.join(self.folder, "x.bin")
        with open(self.image, "wb") as f:
            f.write(png())

    def link(self):
        link = central.CentralLink(self.cfg, mock.Mock())
        link.host = "KIOSK1"
        link.client = mock.Mock()
        return link

    def test_a_card_printed_here_is_withdrawn_after_a_restart_and_a_late_answer_is_warned(self):
        meta = {"key": "k-77", "filename": "x.png", "created": time.time() - api.OUTBOX_LOCAL_AFTER - 1,
                "forward": False, "tag": {"job_key": "k-77", "width_mm": "102", "height_mm": "152"}, "kind": "card"}
        first = self.link()
        first.state = "unreachable"                       # 중앙에 닿지 않는다 (받았을 수도 있음)
        with mock.patch.object(central, "get_link", return_value=mock.Mock(
                enabled=True, connected=False, forward_only=False, host="KIOSK1", note_direct_print=first.note_direct_print,
                central_id="K7Q2")), \
                mock.patch.object(api, "_STARTED", time.monotonic() - 3600), \
                mock.patch.object(api, "_outbox", outbox.Outbox(os.path.join(self.folder, "box"), lambda m, p: None)), \
                mock.patch.object(api, "_route_card", return_value=("PHOTO", None, "paper")), \
                mock.patch.object(api.jobs, "submit", return_value="local-1") as submit:
            done = api._send_held(meta, self.image)
        self.assertEqual(done["state"], "local")
        submit.assert_called_once()
        self.assertEqual(list(first.withdraw), ["k-77"])

        # 프로그램이 다시 켜졌다 — 일지에서 '빼 달라' 를 이어받는다
        second = self.link()
        self.assertEqual(list(second.withdraw), ["k-77"])
        second.client.post_json.return_value = {"result": "late", "print_no": 31}
        with self.assertLogs(level=logging.WARNING) as logs:
            second._send_withdrawals()
        second.client.post_json.assert_called_once_with("/print-image/withdraw", {"job_key": "k-77", "host": "KIOSK1"},
                                                        timeout=5)
        self.assertTrue(any("두 장 나갔을 수 있습니다" in line for line in logs.output))
        self.assertEqual(list(second.withdraw), [])
        self.assertEqual(list(self.link().withdraw), [])  # 다시 켜져도 또 보내지 않는다

    def test_an_unreachable_central_keeps_the_withdrawal_for_later(self):
        link = self.link()
        link.note_direct_print("k-1")
        link.client.post_json.side_effect = OSError("no route")
        link._send_withdrawals()
        self.assertEqual(list(self.link().withdraw), ["k-1"])   # 다음 신호 · 다시 켜진 뒤 다시


if __name__ == "__main__":
    unittest.main()
