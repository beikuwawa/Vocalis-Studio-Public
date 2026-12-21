"""Algorithm identity, stale records, and queue freezing (isolated fixtures)."""
import array
import copy
import math
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from voicepack_backend import audio_processing
from voicepack_backend.audio_export import export_audio_items, export_record_is_current
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.tool_paths import get_tool_paths


class ProcessingIdentityTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = get_tool_paths().export_ffmpeg
        temporary = tempfile.TemporaryDirectory(prefix="算法 缓存 ")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        source = self.project / "speakers/s1/audio/generated/t1/voice.wav"
        source.parent.mkdir(parents=True)
        with wave.open(str(source), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(32000)
            audio.writeframes(array.array("h", [round(7000 * math.sin(frame * .1))
                for frame in range(160000)]).tobytes())
        self.item = {"item_id": "one", "status": "succeeded", "speaker_id": "s1",
            "task_id": "t1", "audio_path": str(source), "sha256": file_hash(source),
            "filename": "0001.wav", "text": "明确标注的缓存测试夹具"}
        write_json(self.project / "speakers/s1/tasks/t1/state.json", {"task_id": "t1",
            "status": "succeeded", "request": {"project_id": "p1", "speaker_id": "s1",
                "project_path": str(self.project)}, "result_data": {"items": [self.item]}})
        self.settings = dict(audio_processing.DEFAULT_PROCESSING, loudness_enabled=False)

    def require_ffmpeg(self):
        if not self.ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")

    def export(self, **kwargs):
        return export_audio_items([self.item], self.project / "exports", project_path=self.project,
            project_id="p1", speaker_id="s1", task_id="t1", settings=self.settings,
            ffmpeg_path=self.ffmpeg, **kwargs)

    def test_frozen_mismatched_policy_blocks_before_creating_a_job(self):
        identity = audio_processing.processing_identity()
        identity["policy"]["limiter"]["release_ms"] += 1
        with self.assertRaisesRegex(ValueError, "重新提交"):
            self.export(preview=True, processing_policy=identity)
        self.assertFalse((self.project / "audio_processing/jobs").exists())

    def test_old_record_is_stale_without_modifying_history_or_file(self):
        self.require_ffmpeg()
        result = self.export()
        record = result["items"][0]
        original = copy.deepcopy(record)
        digest = file_hash(record["audio_path"])
        self.assertTrue(export_record_is_current(record, self.item, self.settings))
        old = copy.deepcopy(record)
        old.pop("processing_identity")
        self.assertFalse(export_record_is_current(old, self.item, self.settings))
        changed = copy.deepcopy(record)
        changed["processing_identity"]["policy"]["limiter"]["release_ms"] += 1
        self.assertFalse(export_record_is_current(changed, self.item, self.settings))
        self.assertEqual(record, original)
        self.assertEqual(digest, file_hash(record["audio_path"]))

    def test_preview_cache_contains_full_identity_and_invalidates_changed_policy(self):
        self.require_ffmpeg()
        first = self.export(preview=True)
        row = first["items"][0]
        identity = audio_processing.processing_identity()
        self.assertEqual(first["processing_identity"], identity)
        self.assertEqual(row["measurement"]["processing_identity"], identity)
        metadata = Path(row["audio_path"]).parent / "metadata.json"
        cache = read_json(metadata)
        self.assertEqual(cache["processing_identity"], identity)
        self.assertTrue(self.export(preview=True)["items"][0]["cache_hit"])
        cache.pop("processing_identity")
        write_json(metadata, cache)
        self.assertFalse(self.export(preview=True)["items"][0]["cache_hit"])
        new_identity = copy.deepcopy(identity)
        new_identity["algorithm_id"] += "-test"
        with mock.patch.object(audio_processing, "_PROCESSING_IDENTITY", new_identity):
            changed = self.export(preview=True)
        self.assertFalse(changed["items"][0]["cache_hit"])
        self.assertNotEqual(changed["items"][0]["cache_key"], row["cache_key"])
        self.assertTrue(Path(row["audio_path"]).is_file())

    def test_coordinator_freezes_independent_policy_and_arguments_when_queued(self):
        from PySide6.QtWidgets import QApplication
        from voicepack_ui.audio_workspace import AudioExportCoordinator
        app = QApplication.instance() or QApplication([])
        coordinator = AudioExportCoordinator(app)
        arguments = {"settings": self.settings, "items": [self.item]}
        pool = mock.Mock()
        with mock.patch("voicepack_ui.audio_workspace.QThreadPool.globalInstance", return_value=pool):
            identifier = coordinator.start(arguments)
        worker = pool.start.call_args.args[0]
        frozen = copy.deepcopy(worker.arguments)
        self.settings["target_lufs"] = -19
        self.item["text"] = "后来修改"
        self.assertEqual(worker.arguments, frozen)
        self.assertEqual(worker.arguments["processing_policy"], audio_processing.processing_identity())
        self.assertNotIn("processing_policy", arguments)
        coordinator._finished(identifier)
        coordinator.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
