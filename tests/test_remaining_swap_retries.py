"""第二批剩余换入的代表性注入用例：就地 retry 覆盖三种现场形态。

全部走真实函数入口，用 os.replace/os.rename 替身按谓词拒绝一次，退避等待保持真实
（一次拒绝只多等 0.05s），不依赖真实杀软时机：
- deployment._copy_file：二进制分片 .voicewt-copy-part → 正式文件；
- v5_language_deployment._publish：NamedTemporaryFile(.language-*) → rename；
- v5_deployment.download：.part → destination，成功后 .part.json 收据才允许消失。

其余点位（audio_edits/audio_tracks/asr/reference_cards/setup_install/deploy_ffmpeg/
deployment 下载）与这些是同一句 retry_on_transient_handle，行为回归交给各自既有测试。
"""

import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voicepack_backend import deployment, v5_deployment, v5_language_deployment


class _DeniedSwap:
    """os.replace/os.rename 替身：按谓词拒绝指定次数，形状是真实 WinError（13 + winerror）。"""

    def __init__(self, predicate, denials=1, winerror=5, action=os.replace):
        self.real = action
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.hits = 0

    def __call__(self, source, destination, *args, **kwargs):
        source, destination = Path(source), Path(destination)
        if self.denials > 0 and self.predicate(source, destination):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, "模拟的句柄占用", None, self.winerror)
        return self.real(str(source), str(destination), *args, **kwargs)


class CopyFileRetryTests(unittest.TestCase):
    def test_one_transient_denial_of_the_staged_copy_is_retried(self):
        with tempfile.TemporaryDirectory(prefix="copy_retry_") as name:
            root = Path(name)
            data = b"copy-retry-" * 4096
            source = root / "source.bin"
            source.write_bytes(data)
            destination = root / "out" / "dest.bin"
            partial = destination.with_name(destination.name + ".voicewt-copy-part")
            denier = _DeniedSwap(lambda src, dst: src == partial and dst == destination)
            with mock.patch.object(os, "replace", denier):
                result = deployment._copy_file(source, destination)
            self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次，否则用例没有取到证据")
            self.assertEqual(destination.read_bytes(), data)
            self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
            self.assertFalse(partial.exists(), "重试成功后不得留下 .voicewt-copy-part 分片")


class LanguagePublishRetryTests(unittest.TestCase):
    def test_one_transient_denial_of_the_language_resource_rename_is_retried(self):
        with tempfile.TemporaryDirectory(prefix="language_retry_") as name:
            root = Path(name)
            target = root / "bundle" / "resources" / "resource.json"
            payload = b'{"pinned": true}\n'
            denier = _DeniedSwap(lambda src, dst: src.name.startswith(".language-") and dst == target,
                                 action=os.rename)
            with mock.patch.object(os, "rename", denier):
                v5_language_deployment._publish(root, target, payload)
            self.assertEqual(denier.hits, 1, "rename 必须真的被拒绝过一次，否则用例没有取到证据")
            self.assertEqual(target.read_bytes(), payload)
            self.assertEqual(list(target.parent.glob(".language-*")), [], "换入后不得留下临时文件")


class _PinnedResponse:
    def __init__(self, payload):
        self.payload = payload
        self.sent = False
        self.status = 200
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, _size=-1):
        if self.sent:
            return b""
        self.sent = True
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        return False


class DownloadPartSwapRetryTests(unittest.TestCase):
    def test_one_transient_denial_of_the_part_swap_is_retried_and_receipt_removed(self):
        with tempfile.TemporaryDirectory(prefix="part_retry_") as name:
            root = Path(name)
            payload = b"pinned-v5-bytes" * 2048
            sha256 = hashlib.sha256(payload).hexdigest()
            destination = root / "models" / "model.bin"
            partial = destination.with_name(destination.name + ".part")
            receipt = destination.with_name(destination.name + ".part.json")
            denier = _DeniedSwap(lambda src, dst: src == partial and dst == destination)
            with mock.patch.object(os, "replace", denier), \
                    mock.patch.object(v5_deployment, "log"):
                result = v5_deployment.download(
                    "https://example.invalid/model.bin", destination, len(payload), sha256,
                    open_url=lambda *_args, **_kwargs: _PinnedResponse(payload))
            self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次，否则用例没有取到证据")
            self.assertEqual(result, destination)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertFalse(partial.exists(), "发布后 .part 必须消失")
            self.assertFalse(receipt.exists(), "只有换入成功后 .part.json 收据才允许删除")


if __name__ == "__main__":
    unittest.main()