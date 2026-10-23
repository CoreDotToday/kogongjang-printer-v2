# -*- coding: utf-8 -*-
"""중앙에 넘긴 장은 그림을 다시 받지 않고 뽑는다 (중앙 개편 D1-8, 기능 image-cache).

- 넘길 때 그림을 들고 있다가, 지시의 sha256 이 같으면 그것으로 뽑는다 — 중앙에는 지금 그 지시인지만 묻는다 (probe)
- probe 가 410(초기화 · 다시 보냄)이면 뽑지 않는다 — 내려받을 때와 같은 막음
- image-cache 를 모르는(또는 아직 못 물은) 중앙 · 지문 없는 지시 · 들고 있지 않은 그림 → 내려받는다
- 넘기기만 하는 PC 는 들고 있지 않는다 · 오래된 것 · 넘치는 것은 버린다
"""
import hashlib
import io
import os
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

from app import central
from app.central import CentralLink
from app.image_cache import ImageCache


class Printers:
    def __init__(self):
        self.printed = []

    def report(self):
        return []

    def print_file(self, path, printer, title, paper="", offset=None):
        with open(path, "rb") as f:
            self.printed.append(f.read())
        os.remove(path)
        return f"gdi -> {printer}|doc={title}|printer={printer}"


class Cfg:
    def __init__(self, path):
        self.path = path
        self.v = {}

    def get(self, k, d=None):
        return self.v.get(k, d)

    def set(self, k, val):
        self.v[k] = val


def gone():
    return urllib.error.HTTPError("http://c", 410, "gone", {}, io.BytesIO(b'{"detail": "x"}'))


class CacheTest(unittest.TestCase):
    def test_a_picture_is_found_by_its_fingerprint_even_while_it_is_being_hashed(self):
        cache = ImageCache()
        started, release = threading.Event(), threading.Event()
        real = hashlib.sha256

        def slow(data):
            started.set()
            release.wait(1)
            return real(data)

        with mock.patch("app.image_cache.hashlib.sha256", side_effect=slow):
            cache.add(b"card-1")
            started.wait(1)
            threading.Timer(0.2, release.set).start()
            self.assertEqual(cache.get(real(b"card-1").hexdigest()), b"card-1")   # 계산이 끝나기를 기다린다
        self.assertIsNone(cache.get(real(b"other").hexdigest(), wait=0.1))
        self.assertIsNone(cache.get(""))

    def test_old_and_overflowing_pictures_are_dropped(self):
        now = [0.0]
        cache = ImageCache(max_bytes=10, max_age=60, clock=lambda: now[0])
        for data in (b"aaaa", b"bbbb", b"cccc"):
            cache._pending += 1
            cache._put(data)
        sha = lambda d: hashlib.sha256(d).hexdigest()   # noqa: E731
        self.assertIsNone(cache.get(sha(b"aaaa"), wait=0))                       # 넘쳐서 오래된 것부터
        self.assertEqual(cache.get(sha(b"cccc"), wait=0), b"cccc")
        now[0] = 61
        self.assertIsNone(cache.get(sha(b"cccc"), wait=0))                       # 오래됨
        self.assertEqual(len(cache), 0)


class LinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.printers = Printers()
        self.link = CentralLink(Cfg(os.path.join(self.tmp, "config.json")), self.printers)
        self.link.client = mock.Mock(target="http://c")
        self.link.client.post_json.return_value = {}
        self.link.client.post_multipart.return_value = {"print_no": 7, "kind": "sticker"}
        self.link.state = "connected"
        self.link.central_caps = {"image-cache", "caps"}
        self.link._local_ip = lambda: ""
        self.data = b"\x89PNG sticker 22MB"
        self.sha = hashlib.sha256(self.data).hexdigest()

    def command(self, **extra):
        return {"id": "cmd-1", "type": "print", "print_no": 7, "printer": "P", "title": "card-0007-abc123",
                "sha256": self.sha, **extra}

    def urls(self):
        return [c.args[0] for c in self.link.client.download.call_args_list]

    def test_a_card_this_pc_sent_is_printed_from_its_own_copy(self):
        self.link.forward_print(self.data, "card.png", kind="sticker")
        self.link.client.download.return_value = b""
        self.link.handle(self.command())
        self.assertEqual(self.printers.printed, [self.data])
        self.assertEqual(self.urls(), ["/jobs/7/image?cmd=cmd-1&probe=true"])    # 그림은 받지 않았다

    def test_a_command_the_central_no_longer_means_is_not_printed(self):
        self.link.forward_print(self.data, "card.png", kind="sticker")
        self.link.client.download.side_effect = gone()
        self.link.handle(self.command())
        self.assertEqual(self.printers.printed, [])
        self.assertEqual(self.link.journal.failed_stage.get("cmd-1"), "download")

    def test_a_central_without_the_feature_or_an_unknown_picture_is_downloaded(self):
        self.link.forward_print(self.data, "card.png", kind="sticker")
        self.link.client.download.return_value = b"from-central"
        self.link.central_caps = None                                             # 아직 못 물었다 — probe 를 묻지 않는다
        self.link.handle(self.command())
        self.link.central_caps = {"image-cache"}
        self.link.handle(self.command(id="cmd-2", sha256="0" * 64))               # 다른 PC 가 보낸 장
        self.link.handle(self.command(id="cmd-3", sha256=""))                     # 지문 없는 지시
        self.assertEqual(self.printers.printed, [b"from-central"] * 3)
        self.assertEqual(self.urls(), ["/jobs/7/image?cmd=cmd-1", "/jobs/7/image?cmd=cmd-2", "/jobs/7/image?cmd=cmd-3"])

    def test_a_forward_only_pc_keeps_nothing(self):
        with mock.patch.object(CentralLink, "forward_only", new_callable=mock.PropertyMock, return_value=True):
            self.link.forward_print(self.data, "card.png", kind="sticker")
        self.assertIsNone(self.link.images.get(self.sha, wait=0.5))

    def test_the_capability_is_announced(self):
        self.assertIn("image-cache", central.CAPS)


if __name__ == "__main__":
    unittest.main()
