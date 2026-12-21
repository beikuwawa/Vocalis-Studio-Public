"""第三批 UI 层落盘换入：就地 retry + finally 清理不遮蔽换入真因。

- project_store._atomic_json_write：NamedTemporaryFile → json.dump + 尾换行 → fsync → replace。
  落盘字节用逐字节断言钉住，证明没有误用 write_json 门面把尾换行静默去掉。
- project_store.import_lyrics：copy2 → validate → temporary.rename。
- audio_workspace.save_audio_copy：二进制 copyfileobj → fsync → replace。
全部注入驱动（真实 WinError 形状 + 注入 sleep=0），不依赖真实杀软时机。
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voicepack_ui import audio_workspace, project_store


class _Denied:
    """os.replace/os.rename 替身：按谓词拒绝，形状是真实 WinError（errno 13 + winerror）。"""

    def __init__(self, predicate, denials=1, winerror=5, action=os.replace,
                 message="换入被模拟的句柄占用"):
        self.real = action
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.message = message
        self.hits = 0

    def __call__(self, source, destination, *args, **kwargs):
        source, destination = Path(source), Path(destination)
        if self.denials > 0 and self.predicate(source, destination):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, self.message, None, self.winerror)
        return self.real(str(source), str(destination), *args, **kwargs)


class AtomicJsonWriteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="atomic_json_final_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "project.json"
        self.payload = {"名字": "测试", "items": [1, 2], "nested": {"ok": True}}

    def test_one_transient_denial_is_retried_and_bytes_keep_trailing_newline(self):
        denier = _Denied(lambda src, dst: src.name.startswith(".project.json-") and dst == self.path)
        with mock.patch.object(os, "replace", denier):
            project_store._atomic_json_write(self.path, self.payload)
        self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次，否则用例没有取到证据")
        # 文本层 newline=None 会把每个 \n 转成 os.linesep；尾换行本身必须仍在。
        expected = (json.dumps(self.payload, ensure_ascii=False, indent=2) + "\n").replace("\n", os.linesep).encode("utf-8")
        self.assertEqual(self.path.read_bytes(), expected,
                         "落盘字节必须与 json.dump + 尾换行逐字节一致，不得走 write_json 门面")

    def test_a_persistent_cleanup_failure_does_not_mask_the_swap_failure(self):
        real_replace, real_unlink = os.replace, os.unlink
        cleanup_denied = []

        def denied_swap(src, dst, *args, **kwargs):
            if Path(src).name.startswith(".project.json-"):
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_replace(src, dst, *args, **kwargs)

        def denied_cleanup(target, *args, **kwargs):
            if Path(target).name.startswith(".project.json-"):
                cleanup_denied.append(Path(target).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target, *args, **kwargs)

        with mock.patch.object(os, "replace", denied_swap), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(OSError) as caught:
                project_store._atomic_json_write(self.path, self.payload)
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")
        self.assertFalse(self.path.exists())


class ImportLyricsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="import_lyrics_final_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "lyrics").mkdir()
        self.source = self.root / "source.xlsx"
        self.source.write_bytes(b"xlsx-bytes")
        self.store = mock.Mock()
        self.store.load_project.return_value = {"category": "land",
                                                "lyrics": {"status": "pending_import"}}
        patcher = mock.patch.object(project_store, "validate_xlsx")
        patcher.start()
        self.addCleanup(patcher.stop)

    def import_source(self):
        return project_store.ProjectStore.import_lyrics(self.store, self.root, self.source)

    def test_one_transient_denial_of_the_xlsx_swap_is_retried(self):
        denier = _Denied(lambda src, dst: src.name.startswith(".source-") and dst.name == "source.xlsx",
                         action=os.rename)
        with mock.patch.object(os, "rename", denier):
            updated = self.import_source()
        self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次")
        self.assertEqual((self.root / "lyrics" / "source.xlsx").read_bytes(), b"xlsx-bytes")
        self.assertEqual(updated["lyrics"]["status"], "pending_parse")
        self.assertTrue((self.root / "project.json").is_file())

    def test_a_persistent_cleanup_failure_does_not_mask_the_swap_failure(self):
        real_rename, real_unlink = os.rename, os.unlink
        cleanup_denied = []

        def denied_rename(src, dst, *args, **kwargs):
            if Path(src).name.startswith(".source-"):
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_rename(src, dst, *args, **kwargs)

        def denied_cleanup(target, *args, **kwargs):
            if Path(target).name.startswith(".source-"):
                cleanup_denied.append(Path(target).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target, *args, **kwargs)

        with mock.patch.object(os, "rename", denied_rename), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(project_store.ProjectError) as caught:
                self.import_source()
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")


class SaveAudioCopyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="audio_copy_final_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "source.wav"
        self.source.write_bytes(b"RIFF-fake-wave-bytes")
        self.destination = self.root / "saved" / "copy.wav"

    def test_one_transient_denial_of_the_binary_swap_is_retried(self):
        denier = _Denied(lambda src, dst: src.name.startswith(".copy.wav-") and dst == self.destination)
        with mock.patch.object(os, "replace", denier):
            result = audio_workspace.save_audio_copy(self.source, self.destination)
        self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次")
        self.assertEqual(result, self.destination.resolve())
        self.assertEqual(self.destination.read_bytes(), self.source.read_bytes())

    def test_a_persistent_cleanup_failure_does_not_mask_the_swap_failure(self):
        real_replace, real_unlink = os.replace, os.unlink
        cleanup_denied = []

        def denied_swap(src, dst, *args, **kwargs):
            if Path(src).name.startswith(".copy.wav-"):
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_replace(src, dst, *args, **kwargs)

        def denied_cleanup(target, *args, **kwargs):
            if Path(target).name.startswith(".copy.wav-"):
                cleanup_denied.append(Path(target).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target, *args, **kwargs)

        with mock.patch.object(os, "replace", denied_swap), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(OSError) as caught:
                audio_workspace.save_audio_copy(self.source, self.destination)
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")


if __name__ == "__main__":
    unittest.main()