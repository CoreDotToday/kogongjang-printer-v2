"""중앙 · 코어닷프린트 · 포토 사이트 사이의 약속(tests/contract.json) — 코어닷프린트 쪽 값이 약속과 같고 순서가 지켜지는가.

contract.json 은 중앙 저장소(card_print_v2/contract/contract.json)의 사본이다. 값을 바꾸려면 그쪽을 먼저 고치고
여기로 복사한다. 중앙 저장소가 옆 폴더에 있으면 두 사본이 같은지도 본다.
"""
import json
import os
import re
import unittest

from app import api, central, giveback, once

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
with open(os.path.join(HERE, "contract.json"), encoding="utf-8") as f:
    CONTRACT = json.load(f)
SIBLING = os.path.join(os.path.dirname(ROOT), "card_print_v2", "contract", "contract.json")


def value(name):
    for group in ("seconds", "bytes"):
        if name in CONTRACT[group]:
            return CONTRACT[group][name]["value"]
    raise KeyError(name)


def source(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as f:
        return f.read()


ACTUAL = {
    "cdp.heartbeat": central.HEARTBEAT_SECONDS,
    "cdp.forward_timeout": central.FORWARD_TIMEOUT,
    "cdp.poll_client_timeout": central.POLL_TIMEOUT + 10,   # central.py: get_json(.../poll, timeout=POLL_TIMEOUT + 10)
    "cdp.once_wait": once.WAIT_SECONDS,
    "cdp.ack_retry": central.CentralLink.ACK_RETRY_SECONDS,
    "cdp.outbox_local_after": api.OUTBOX_LOCAL_AFTER,
    "cdp.outbox_max_age": api.OUTBOX_MAX_AGE,
    "cdp.max_upload": api.MAX_UPLOAD_BYTES,
    "cdp.return_fetch_timeout": giveback.FETCH_TIMEOUT,
    "cdp.leave_drain": giveback.DRAIN_SECONDS,
}


class ContractTest(unittest.TestCase):
    def test_coredotprinter_values_are_the_contract(self):
        mine = {n for g in ("seconds", "bytes") for n in CONTRACT[g] if n.startswith("cdp.")}
        self.assertEqual(mine, set(ACTUAL), "약속의 cdp.* 와 이 시험이 읽는 값이 다릅니다")
        for name, actual in ACTUAL.items():
            with self.subTest(name=name):
                self.assertEqual(actual, value(name), f"{name}: 코드 {actual} ≠ 약속 {value(name)}")

    def test_the_long_poll_wait_is_what_the_code_uses(self):
        self.assertIn("timeout=POLL_TIMEOUT + 10", source("app/central.py"))

    def test_the_order_holds(self):
        for rule in CONTRACT["order"]:
            with self.subTest(rule=rule["why"]):
                left = sum(value(n) for n in rule["left"]) * rule.get("factor", 1)
                right = value(rule["right"])
                self.assertTrue(left < right if rule["op"] == "<" else left <= right, rule)

    def test_the_status_mapping_is_the_contract(self):
        for status, seen in CONTRACT["cdp_view_of_status"].items():
            with self.subTest(status=status):
                self.assertEqual(central.central_job_status(status), seen)

    def test_the_caps_this_program_reports_are_the_contract(self):
        """판 · 기능 목록 — 약속 파일의 coredotprinter 가운데 since 가 있는 것(만든 것) 전부, 계획(planned)은 빼고."""
        want = {name for name, info in CONTRACT["capabilities"]["coredotprinter"].items() if "since" in info}
        self.assertEqual(set(central.CAPS), want)

    def test_heartbeat_fields_are_the_contract(self):
        body = re.search(r"payload = \{(.*?)\}\n", source("app/central.py"), re.S).group(1)
        self.assertEqual(sorted(set(re.findall(r'"([a-z_]+)":', body))), sorted(CONTRACT["heartbeat_fields"]))

    def test_reasons_the_coredotprinter_reads_are_in_the_contract(self):
        code = source("app/central.py") + source("app/api.py")
        read = set(re.findall(r'reason == "([a-z-]+)"', code)) | set(re.findall(r'\.reason == "([a-z-]+)"', code))
        self.assertTrue(read, "읽는 이유 값이 없습니다 — 정규식을 확인")
        self.assertLessEqual(read, set(CONTRACT["central_reasons"]["values"]))

    def test_commands_handled_are_the_contract(self):
        handled = set(re.findall(r'kind == "([a-z-]+)"', source("app/central.py")))
        self.assertEqual(handled, set(CONTRACT["commands"]))

    def test_result_stages_are_the_contract(self):
        raised = set(re.findall(r'CommandFailed\("([a-z]+)"', source("app/central.py")))
        self.assertEqual(raised, set(CONTRACT["result_stages"]))

    @unittest.skipUnless(os.path.exists(SIBLING), "중앙 저장소가 옆에 없음")
    def test_the_copy_is_the_central_original(self):
        with open(SIBLING, encoding="utf-8") as f:
            theirs = f.read().replace("\r\n", "\n")
        with open(os.path.join(HERE, "contract.json"), encoding="utf-8") as f:
            mine = f.read().replace("\r\n", "\n")
        self.assertEqual(mine, theirs, "중앙 contract/contract.json 을 이리로 복사하세요")


if __name__ == "__main__":
    unittest.main()
