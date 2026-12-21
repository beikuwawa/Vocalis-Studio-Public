"""第三批 backend：换入就地 retry，finally 清理失败不得盖掉真因。

- setup_install.patch_owned_pth：users.pth.setup-part → replace 就地 retry；
- audio_tracks.seal_prepared_track、reference_cards.save_card、
  v5_language_deployment._publish：finally 清理失败时必须继续抛原操作/换入的异常。
注入驱动（真实 WinError 形状 + 注入 sleep=0），不依赖真实杀软时机。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_reference_audio import pcm_wav
from voicepack_backend import audio_tracks, deployment, reference_cards, setup_install, v5_language_deployment
from voicepack_backend.storage import file_hash, write_json


class PatchOwnedPthTests(unittest.TestCase):
    def test_one_transient_denial_of_the_users_pth_swap_is_retried(self):
        temporary = tempfile.TemporaryDirectory(prefix="pth_final_")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        source = root / "source"
        pth = source / deployment.USERS_PTH
        pth.parent.mkdir(parents=True, exist_ok=True)
        for name in deployment.USERS_PATHS:
            (pth.parent / name).mkdir(parents=True, exist_ok=True)
        original = "\n".join("old-%d" % index for index in range(6)) + "\n"
        pth.write_text(original, encoding="utf-8")
        backup = root / "backup"
        real_replace = os.replace
        hits = []

        def denied_swap(src, dst, *args, **kwargs):
            if Path(src).name == "users.pth.setup-part" and Path(dst) == pth and not hits:
                hits.append(Path(src).name)
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_replace(src, dst, *args, **kwargs)

        with mock.patch.object(os, "replace", denied_swap), \
                mock.patch("time.sleep", lambda _seconds: None):
            setup_install.patch_owned_pth(source, backup)
        self.assertEqual(len(hits), 1, "换入必须真的被拒绝过一次")
        expected = "\n".join(str((pth.parent / name).resolve()) for name in deployment.USERS_PATHS) + "\n"
        self.assertEqual(pth.read_text(encoding="utf-8"), expected)
        self.assertEqual((backup / "users.pth.original").read_text(encoding="utf-8"), original)
        self.assertFalse((pth.parent / "users.pth.setup-part").exists())


class AudioTrackCleanupTests(unittest.TestCase):
    INFO = {"sample_rate": 48000, "channels": 1, "sample_width": 2, "frames": 100,
            "encoding": "pcm_s16le", "duration": 4.0}

    def test_a_persistent_cleanup_failure_does_not_mask_the_rename_failure(self):
        temporary = tempfile.TemporaryDirectory(prefix="track_final_")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        project = root / "project"
        cache = project / "audio_processing" / "cache" / "prepared.wav"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"prepared-cache-bytes")
        item = {"speaker_id": "speaker1", "task_id": ""}
        prepared = {"audio_path": str(cache), "export_sha256": file_hash(cache),
                    "ready_status": "ready", "source_item": dict(item),
                    "measurement": {"accepted": True,
                                    "specification": {"sample_rate": 48000, "channels": 1,
                                                      "sample_width": 2, "frames": 100}}}
        real_rename, real_unlink = os.rename, os.unlink
        cleanup_denied, rename_denied = [], []

        def denied_rename(src, dst, *args, **kwargs):
            if Path(src).name == ".base.wav":
                rename_denied.append(Path(src).name)
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_rename(src, dst, *args, **kwargs)

        def denied_cleanup(target, *args, **kwargs):
            if Path(target).name == ".base.wav":
                cleanup_denied.append(Path(target).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target, *args, **kwargs)

        def copy_verified(source, destination, expected, cancelled=None):
            destination.write_bytes(Path(source).read_bytes())

        with mock.patch.object(os, "rename", denied_rename), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch.object(audio_tracks, "_copy_verified", side_effect=copy_verified), \
                mock.patch.object(audio_tracks, "pcm16_info", return_value=dict(self.INFO)), \
                mock.patch.object(audio_tracks, "_validate_source"), \
                mock.patch.object(audio_tracks, "_same_prepared", return_value=True), \
                mock.patch("voicepack_backend.audio_preparation.get_prepared_record", return_value=prepared), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(OSError) as caught:
                audio_tracks.seal_prepared_track(project, item, prepared)
        self.assertEqual(len(rename_denied), 6, "rename 重试阶梯必须真的耗尽")
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")


class ReferenceCardCleanupTests(unittest.TestCase):
    def test_a_persistent_cleanup_failure_does_not_mask_the_rename_failure(self):
        temporary = tempfile.TemporaryDirectory(prefix="card_final_")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        project = root / "project"
        write_json(project / "project.json", {"category": "air", "speakers": [{"id": "speaker1"}]})
        write_json(project / "training_workspace.json", {"project_id": "project1"})
        source = pcm_wav(root / "reference.wav")
        real_rename, real_unlink = os.rename, os.unlink
        cleanup_denied, rename_denied = [], []

        def fake_validate(path, **_kwargs):
            return {"sha256": file_hash(source), "duration_seconds": 4.0}

        def denied_rename(src, dst, *args, **kwargs):
            if Path(src).name.startswith(".") and Path(src).suffix == ".wav":
                rename_denied.append(Path(src).name)
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_rename(src, dst, *args, **kwargs)

        def denied_cleanup(target, *args, **kwargs):
            if Path(target).name.startswith(".") and Path(target).suffix == ".wav":
                cleanup_denied.append(Path(target).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target, *args, **kwargs)

        store = reference_cards.ReferenceCardStore(project, "project1", "speaker1")
        with mock.patch.object(reference_cards, "validate_reference_audio", side_effect=fake_validate), \
                mock.patch.object(os, "rename", denied_rename), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(reference_cards.ReferenceCardError) as caught:
                store.save_card(name="平静", prompt_text="这是用户准确提供的参考文本。",
                                prompt_lang="all_zh", source_audio=source, expected_revision=0)
        self.assertEqual(len(rename_denied), 6, "rename 重试阶梯必须真的耗尽")
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")


class LanguagePublishCleanupTests(unittest.TestCase):
    def test_a_persistent_cleanup_failure_does_not_mask_the_rename_failure(self):
        temporary = tempfile.TemporaryDirectory(prefix="language_final_")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        target = root / "bundle" / "resources" / "resource.json"
        payload = b'{"pinned": true}\n'
        real_rename, real_unlink = os.rename, os.unlink
        cleanup_denied, rename_denied = [], []

        def denied_rename(src, dst, *args, **kwargs):
            if Path(src).name.startswith(".language-"):
                rename_denied.append(Path(src).name)
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_rename(src, dst, *args, **kwargs)

        def denied_cleanup(target_path, *args, **kwargs):
            if Path(target_path).name.startswith(".language-"):
                cleanup_denied.append(Path(target_path).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(target_path, *args, **kwargs)

        with mock.patch.object(os, "rename", denied_rename), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda _seconds: None):
            with self.assertRaises(PermissionError) as caught:
                v5_language_deployment._publish(root, target, payload)
        self.assertEqual(len(rename_denied), 6, "rename 重试阶梯必须真的耗尽")
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次")
        self.assertIn("换入被", str(caught.exception))
        self.assertNotIn("清理被", str(caught.exception), "清理失败不得盖掉换入真因")
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()