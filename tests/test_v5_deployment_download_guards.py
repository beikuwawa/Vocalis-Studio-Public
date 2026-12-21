"""v5_deployment 的传输守卫：https-only、字节流越界、进度留痕、暂存文件形态校验、空来源。

这些守卫锁的是「什么样的字节才允许被发布成 V5 组件」。其中 LFS 指针那一处是真实踩过的：
HuggingFace 官方链接走 `/resolve/main/` 是**浮动**的，同名文件可能被重新打包成完全不同的
东西，直接返回一段 `version https://git-lfs.github.com/spec...` 文本或一个错误网页，
退出码与 HTTP 状态却都是成功的。所以校验必须落在字节上，而不是落在传输成功这件事上。
全部用例零网络。
"""

import json
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from voicepack_backend import v5_deployment
from voicepack_backend.v5_deployment import BadBytes, _fetch, _verify_partial, download, fetch_json


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=(b"",)):
        self.status = status
        self.headers = headers or {}
        self.chunks = list(chunks)

    def read(self, _size=-1):
        return self.chunks.pop(0) if self.chunks else b""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class HttpsOnlyTests(unittest.TestCase):
    def test_a_plain_http_resource_address_is_refused_before_the_socket_opens(self):
        # 187：钉值地址全为 https；非 https 的 V5 资源地址一律显式拒绝。
        with patch.object(urllib.request, "urlopen") as urlopen:
            with self.assertRaises(ValueError) as caught:
                fetch_json("http://hf-mirror.com/v5.json")
        self.assertIn("V5资源地址仅允许 https", str(caught.exception))
        self.assertIn("http://hf-mirror.com/v5.json", str(caught.exception))
        urlopen.assert_not_called()

    def test_an_https_address_does_reach_the_transport(self):
        with patch.object(urllib.request, "urlopen", return_value=FakeResponse(
                chunks=[json.dumps({"ok": True}).encode("utf-8")])):
            self.assertEqual(fetch_json("https://hf-mirror.com/v5.json"), {"ok": True})


class DownloadedShapeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="voicewt v5 bytes ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def partial_named(self, name="blob.part", payload=b""):
        path = self.root / name
        path.write_bytes(payload)
        return path

    def test_a_staged_file_of_the_wrong_size_is_reported_as_invalid_bytes(self):
        # 256
        path = self.partial_named(payload=b"short")
        with self.assertRaises(BadBytes) as caught:
            _verify_partial(path, size=999, sha256=None)
        self.assertIn("下载文件大小无效", str(caught.exception))

    def test_an_empty_or_absent_staged_file_is_invalid_bytes(self):
        for name, payload in (("absent.part", None), ("empty.part", b"")):
            with self.subTest(name=name):
                path = self.root / name
                if payload is not None:
                    path.write_bytes(payload)
                with self.assertRaises(BadBytes):
                    _verify_partial(path, size=None, sha256=None)

    def test_an_lfs_pointer_body_is_named_as_such(self):
        # 260：这就是「同名同链接但内容换代」那次的症状，诊断必须说清收到的是什么。
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:ab\ndsize 8847678312\n"
        with self.assertRaises(BadBytes) as caught:
            _verify_partial(self.partial_named(payload=pointer), size=len(pointer), sha256=None)
        self.assertIn("收到 LFS 指针或错误网页", str(caught.exception))

    def test_an_error_page_body_is_rejected_too(self):
        for payload in (b"<!DOCTYPE html>\n<html>502 Bad Gateway</html>",
                        b"<html><body>Gateway Error</body></html>"):
            with self.subTest(payload=payload[:24]):
                with self.assertRaises(BadBytes) as caught:
                    _verify_partial(self.partial_named(payload=payload), size=len(payload), sha256=None)
                self.assertIn("收到 LFS 指针或错误网页", str(caught.exception))

    def test_a_stream_that_outruns_the_published_size_is_stopped_immediately(self):
        # 238：CDN 多给了字节就是「不是那个包」，不许把它写满再靠 SHA 兜。
        partial = self.root / "over.part"
        response = FakeResponse(200, {"Content-Length": "4"}, chunks=[b"1234", b"5678"])

        def open_url(request, timeout=None):
            return response

        with self.assertRaises(BadBytes) as caught:
            _fetch("https://a.test/x", partial, size=4, retries=1, label="over", open_url=open_url)
        self.assertIn("下载超出发布大小", str(caught.exception))

    def test_a_long_download_leaves_progress_behind_at_the_five_second_cadence(self):
        # 240：装机日志里必须看得见「收到了多少字节」，否则一次慢滴读和卡死无法区分。
        partial = self.root / "slow.part"
        response = FakeResponse(200, {}, chunks=[b"x" * 1024, b"y" * 1024, b""])
        clock = iter([0.0, 10.0, 10.0, 30.0, 30.0, 30.0, 30.0])
        seen = []

        def open_url(request, timeout=None):
            return response

        with patch.object(v5_deployment.time, "monotonic", lambda: next(clock)), \
                patch.object(v5_deployment, "log", lambda phase, **data: seen.append((phase, data))):
            _fetch("https://a.test/x", partial, size=None, retries=1, label="slow", open_url=open_url)
        progress = [data for phase, data in seen if phase == "download"]
        self.assertTrue(progress, "5 秒一次的下行进度必须留痕")
        self.assertEqual(progress[0]["file"], "slow")
        self.assertGreater(progress[0]["bytes"], 0)
        self.assertTrue(partial.is_file())


class NoSourceTests(unittest.TestCase):
    def test_an_empty_candidate_list_is_refused_before_any_destination_is_touched(self):
        # 304：没有来源不是「下载一个空文件」，必须立刻拒绝。
        temporary = TemporaryDirectory(prefix="voicewt v5 nosource ")
        self.addCleanup(temporary.cleanup)
        destination = Path(temporary.name) / "out" / "blob.bin"
        with self.assertRaises(ValueError) as caught:
            download([], destination)
        self.assertIn("下载没有可用来源", str(caught.exception))
        self.assertFalse(destination.exists())
        self.assertFalse(destination.parent.exists())


if __name__ == "__main__":
    unittest.main()
