"""V5 single-generation UI, historical multi-item results and exports; no GPU loads."""
from __future__ import annotations

import copy
import hashlib
import json
import time
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import PropertyMock, patch
import unittest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from tests import test_audio_workspace as audio_fixtures
from voicepack_backend.audio_export import export_audio_items, get_export_record, export_record_is_current
from voicepack_backend.audio_processing import pcm16_info
from voicepack_backend.storage import file_hash, read_json
from voicepack_backend.inference import inference_items
from voicepack_backend.bundles import V5_BUNDLE, pretrained_paths, resolve_bundle
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui.audio_workspace import AudioDraftError, AudioDraftStore, V5AudioDraftStore
from voicepack_ui.gsv_task_contract import TaskKind, TaskStatus
from voicepack_ui.project_store import _atomic_json_write
from voicepack_ui.training_drafts import V5TrainingDraftStore, TrainingDraftStore, default_v5_profile
from voicepack_ui.training_workspace import TrainingWorkspace


class V5WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = audio_fixtures.AudioWorkspaceTests.setUp
    finish = audio_fixtures.AudioWorkspaceTests.finish
    workspace = audio_fixtures.AudioWorkspaceTests.workspace
    reference = audio_fixtures.AudioWorkspaceTests.reference
    models = audio_fixtures.AudioWorkspaceTests.models
    fill = audio_fixtures.AudioWorkspaceTests.fill

    def deploy_metadata_fixture(self, version="v5turbo"):
        # Presence fixture gates UI only; it is never passed to model loading.
        paths = pretrained_paths(version, get_tool_paths().gsv_root)
        bundle = resolve_bundle(version, get_tool_paths().gsv_root)
        files = [bundle.runtime_python, bundle.source_root / "GPT_SoVITS/TTS_infer_pack/TTS.py"]
        files += [Path(paths[key]) for key in ("sovits_export", "gpt_export", "vocoder_path")]
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"UI-presence-fixture-not-weights")
        for key in ("bert_path", "ssl_path"):
            Path(paths[key]).mkdir(parents=True, exist_ok=True)
        _atomic_json_write(bundle.source_root / "component_manifest.json", {"bundle_id": V5_BUNDLE,
            "status": "runtime_installed", "runtime": {"torch": "2.7.1+cu128", "flash_attention_installed": False}})

    def test_new_speaker_defaults_turbo_and_missing_components_are_explicit(self):
        ui = self.workspace()
        self.assertEqual(ui.version_combo.currentData(), "v5turbo")
        self.assertEqual(ui.model_source_combo.currentData(), "pretrained")
        self.assertEqual(ui.steps.currentData(), 4)
        self.assertEqual(ui.cfg.value(), 0)
        self.assertFalse(ui.generate_button.isEnabled())
        self.assertIn("s2Gv5turbo.pth", ui.generate_button.toolTip())
        self.assertFalse(ui.cuda_graph_check.isEnabled())
        self.assertFalse(ui.flash_check.isChecked())
        self.deploy_metadata_fixture()
        ui.refresh_models()
        self.assertTrue(ui.generate_button.isEnabled())
        self.assertIn("尚未验证", ui.pair_status.text())
        self.assertIn("s2Gv5turbo.pth", ui.sovits_combo.currentText())
        self.assertIn("s1v3.ckpt", ui.gpt_combo.currentText())
        self.assertEqual(ui.sovits_combo.itemData(ui.sovits_combo.currentIndex(), Qt.ItemDataRole.ToolTipRole),
            pretrained_paths("v5turbo", get_tool_paths().gsv_root)["sovits_export"])

    def test_v5_profiles_do_not_rewrite_legacy_audio_draft(self):
        legacy = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        settings, revision = legacy.load("all_zh")
        settings["text"] = "旧版草稿"
        legacy.save(settings, revision)
        before = legacy.path.read_bytes()
        ui = self.workspace()
        self.assertEqual(ui.model_source_combo.currentData(), "finetuned")
        ui.version_combo.setCurrentIndex(ui.version_combo.findData("v5dev"))
        self.assertEqual(ui.steps.currentData(), 32)
        self.assertAlmostEqual(ui.cfg.value(), 1.3)
        ui.text_edit.setPlainText("Dev 草稿")
        ui.version_combo.setCurrentIndex(ui.version_combo.findData("v5turbo"))
        ui.text_edit.setPlainText("Turbo 草稿")
        self.assertTrue(ui.save_current())
        self.assertEqual(legacy.path.read_bytes(), before)
        # Switching versions adds no V5 state to the original draft.
        saved = json.loads(legacy.path.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(saved["text"], "旧版草稿")
        self.assertNotIn("v5", saved.get("synthesis_version", ""))
        side, _ = ui.v5_store.load()
        self.assertEqual(side["profiles"]["v5dev"]["text"], "Dev 草稿")
        self.assertEqual(side["profiles"]["v5turbo"]["text"], "Turbo 草稿")
        reopened = self.workspace()
        self.assertEqual(reopened.version_combo.currentData(), "v5turbo")
        self.assertEqual(reopened.text_edit.toPlainText(), "Turbo 草稿")

    def test_multiline_single_request_and_queue_are_frozen(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        self.fill(ui)
        text = "第一条。\n\n第二条。\n第一条。"
        ui.text_edit.setPlainText(text)
        request = ui.request()
        self.assertEqual(request.backend_bundle_id, V5_BUNDLE)
        self.assertEqual(request.parameters["model_source"], "pretrained")
        self.assertEqual(request.parameters["sample_steps"], 4)
        self.assertEqual(request.parameters['text'], text)
        self.assertEqual(len(inference_items(request.parameters)), 1)
        self.assertNotIn('items', request.parameters)
        self.assertNotIn('texts', request.parameters)
        ui.generate()
        record = self.manager.get(ui._task_id)
        self.assertEqual(record.status, TaskStatus.QUEUED)
        ui.text_edit.setPlainText("提交后修改")
        self.assertEqual(record.request.parameters['text'], text)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1])
        self.assertEqual(record.request.speaker_id, self.speakers[0])
        self.assertEqual(ui.history_combo.count(), 0)

    def result(self, ui, partial=True):
        # Historical multi-item requests still render/export through the same
        # manager. Current user controls intentionally cannot create them.
        self.fill(ui)
        request = ui.request()
        request = replace(request, parameters={**request.parameters, 'items': [
            {'item_id': 'historical-success', 'text': '成功句'},
            {'item_id': 'historical-failed', 'text': '失败句'}]},
            postprocess_settings=ui.export_settings_panel.snapshot())
        ui._task_id = self.manager.submit(request)
        record = self.manager.get(ui._task_id)
        audio = record.task_dir / "success.wav"
        audio.write_bytes(self.reference().read_bytes())
        record.status = TaskStatus.PARTIAL if partial else TaskStatus.SUCCEEDED
        frozen = record.request.parameters["items"]
        record.result_data = {"validated": True, "verified_synthesis": not partial,
            "task_id": record.task_id, "project_id": self.project_id, "speaker_id": self.speakers[0], "gsv_version": record.request.gsv_version,
            "items": [dict(frozen[0], index=1, status="succeeded", audio_path=str(audio), sha256=hashlib.sha256(audio.read_bytes()).hexdigest()),
                      dict(frozen[1], index=2, status="failed", audio_path="", error="真实错误字段")],
            "stats": {"total": 2, "processed": 2, "succeeded": 1, "failed": 1}}
        from tests.audio_track_fixtures import track_record_fixture
        def ready_fixture(item):
            if not item.get('audio_path') or not Path(item['audio_path']).is_file():
                return None
            return track_record_fixture(item, item['audio_path'], file_hash(item['audio_path']),
                rate=16000, frames=64000)
        ui._prepared_record = ready_fixture
        ui._display_task()
        return record, audio

    def test_historical_partial_items_keep_success_and_refuse_multi_retry(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, audio = self.result(ui)
        self.assertEqual(ui.items_table.rowCount(), 2)
        self.assertIn("部分完成", ui.task_status.text())
        self.assertEqual(ui.result_combo.count(), 1)
        self.assertEqual(ui.player.audio_path, audio)
        self.assertFalse(ui.retry_failed_button.isEnabled())
        with patch.object(self.manager, "retry_failed_inference", return_value=record.task_id, create=True) as retry:
            with patch("voicepack_ui.audio_workspace.QMessageBox.warning"):
                ui.retry_failed()
            retry.assert_not_called()
        self.assertTrue(ui.export_all_button.isEnabled())
        ui.items_table.selectRow(1)
        self.assertFalse(ui.export_selected_button.isEnabled())
        ui.items_table.selectRow(0)
        self.assertTrue(ui.export_selected_button.isEnabled())

    def test_async_export_processes_only_success_to_saved_route_without_implicit_overwrite(self):
        ffmpeg = Path(__file__).resolve().parents[1] / "tool/ffmpeg/ffmpeg.exe"
        if not ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署，不能执行真实文件处理验证")
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, audio = self.result(ui)
        # This explicit sinusoid fixture verifies real resampling/encoding, not
        # model synthesis or speech quality. Persist ownership as a finished task.
        from tests.test_audio_export_processing import wav_fixture
        wav_fixture(audio, rate=32000)
        source_hash = file_hash(audio)
        item = record.result_data["items"][0]
        item.update(sha256=source_hash, validated=True)
        self.manager._persist_safe(record)
        ui._display_task()
        item = ui._result_items[0]
        ui.export_settings_panel.loudness.setChecked(False)
        ui.export_settings_panel.rate.setCurrentIndex(ui.export_settings_panel.rate.findData(44100))
        self.assertTrue(ui.export_settings_panel.flush())
        settings = ui.export_settings_panel.snapshot()
        # This legacy task fixture has finished model output; prepare and lock
        # its bytes once before testing the current conversion-only UI export.
        from voicepack_backend.audio_preparation import prepare_audio_items
        from voicepack_backend.audio_tracks import get_track
        ready = prepare_audio_items([ui._result_items[0]], project_path=self.project,
            project_id=self.project_id, speaker_id=self.speakers[0], task_id=record.task_id,
            settings=settings, ffmpeg_path=ffmpeg)
        self.assertEqual(ready['stats']['ready'], 1, ready.get('failures'))
        ui._prepared_record = lambda item: dict(get_track(self.project, item) or {}, state='ready')
        destination = self.project / "exports/air/zh/free" / record.task_id
        with patch.object(type(get_tool_paths()), "export_ffmpeg", new_callable=PropertyMock, return_value=ffmpeg), \
             patch("voicepack_ui.audio_workspace.QFileDialog.getExistingDirectory", side_effect=AssertionError("正常导出不得选择目录")):
            ui.export_audio()
            deadline = time.monotonic() + 10
            while ui._export_id and time.monotonic() < deadline:
                self.app.processEvents()
                # qWait in this PySide build can hold the GIL across repeated
                # calls; release it for the real Python export worker.
                time.sleep(.01)
        self.assertFalse(ui._export_id, ui.export_status.text())
        exported = destination / "0001.wav"
        self.assertTrue(exported.is_file(), ui.export_status.text())
        info = pcm16_info(exported)
        self.assertEqual((info["sample_rate"], info["channels"], info["sample_width"]), (44100, 1, 2))
        self.assertGreater(info["frames"], 0)
        self.assertEqual(file_hash(audio), source_hash)
        manifests = list(destination.glob("manifest_*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = read_json(manifests[0])
        self.assertEqual(manifest["task_id"], record.task_id)
        self.assertEqual([item["item_id"] for item in manifest["items"]], [record.result_data["items"][0]["item_id"]])
        self.assertEqual(manifest["stats"]["exported"], 1)
        saved = get_export_record(self.project, item, speaker_id=self.speakers[0], task_id=record.task_id)
        self.assertTrue(export_record_is_current(saved, item, settings, verify_file=True))
        self.assertEqual(ui.player.audio_path, exported)
        exported_hash = file_hash(exported)
        collision = export_audio_items(record.result_data["items"], destination, project_path=self.project,
            project_id=self.project_id, speaker_id=self.speakers[0], task_id=record.task_id,
            settings=settings, ffmpeg_path=ffmpeg)
        self.assertEqual(collision["stats"]["exported"], 0)
        self.assertIn("确认", collision["failures"][0]["error"])
        self.assertEqual(file_hash(exported), exported_hash)
        cancelled = export_audio_items(record.result_data["items"], destination, project_path=self.project,
            project_id=self.project_id, speaker_id=self.speakers[0], task_id=record.task_id,
            settings=settings, ffmpeg_path=ffmpeg, cancelled=lambda: True)
        self.assertTrue(cancelled["cancelled"])
        self.assertFalse(cancelled["items"])
        self.assertEqual(file_hash(exported), exported_hash)
        self.assertFalse(list(self.root.glob(".audio-export-*")))

    def test_training_v5_side_profiles_preserve_legacy_version(self):
        ui = TrainingWorkspace()
        self.addCleanup(ui.close)
        self.addCleanup(ui.audio_workspace.shutdown)
        ui.set_project(self.project, self.config)
        original_version = ui.document["speakers"][self.speakers[0]]["selected_version"]
        ui.version_combo.setCurrentText("v5turbo")
        ui.sovits_epochs.setValue(10)
        self.assertTrue(ui.save_current())
        legacy = TrainingDraftStore(self.project, self.config).load()
        self.assertEqual(legacy["speakers"][self.speakers[0]]["selected_version"], original_version)
        self.assertNotIn("v5turbo", legacy["speakers"][self.speakers[0]]["profiles"])
        side = V5TrainingDraftStore(self.project, self.config, self.project_id).load()
        self.assertEqual(side["speakers"][self.speakers[0]]["profiles"]["v5turbo"]["sovits_epochs"], 10)
        self.assertTrue(default_v5_profile("v5dev")["pretrained_g"].endswith("s2Gv5dev.pth"))

    def test_side_audio_revision_conflict_and_invalid_types_preserve_data(self):
        side = V5AudioDraftStore(self.project, self.project_id, self.speakers[0])
        settings, revision = side.load()
        next_revision = side.save(settings, revision)
        with self.assertRaisesRegex(AudioDraftError, "另一窗口"):
            side.save(settings, revision)
        data = json.loads(side.path.read_text(encoding="utf-8"))
        data["settings"]["profiles"]["v5turbo"]["seed"] = "bad"
        _atomic_json_write(side.path, data)
        before = side.path.read_bytes()
        with self.assertRaises(AudioDraftError):
            side.load()
        self.assertEqual(side.path.read_bytes(), before)

    def test_real_shared_ffmpeg_converts_export_without_changing_source(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, audio = self.result(ui)
        original = audio.read_bytes()
        destination = self.root / "真实重采样 导出"
        ffmpeg = Path(__file__).resolve().parents[1] / "tool/gsv/runtime/ffmpeg.exe"
        self.assertTrue(ffmpeg.is_file(), "共享 FFmpeg 应随工具组件部署")
        manifest = export_audio_items(record.result_data["items"], destination, project_path=self.project,
            speaker_id=self.speakers[0], task_id=record.task_id, sample_rate=48000, ffmpeg_path=ffmpeg)
        exported = destination / manifest["items"][0]["filename"]
        with wave.open(str(exported), "rb") as output:
            self.assertEqual((output.getframerate(), output.getnchannels(), output.getsampwidth()), (48000, 1, 2))
        self.assertEqual(audio.read_bytes(), original)
        self.assertEqual(manifest["items"][0]["source_sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual(manifest["items"][0]["export_sha256"], hashlib.sha256(exported.read_bytes()).hexdigest())

    def test_acceleration_uses_metadata_capability_and_defaults_off(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        self.fill(ui)
        report = {"use_cuda_graph": {"requestable": True, "verified": False, "reason": "任务核查 GPU 并可回退普通 CUDA"},
                  "use_flash_attention": {"requestable": False, "verified": False, "reason": "未安装 FlashAttention"}}
        with patch("voicepack_ui.audio_workspace.acceleration_capabilities", return_value=report):
            ui.refresh_models()
            self.assertTrue(ui.cuda_graph_check.isEnabled())
            self.assertFalse(ui.cuda_graph_check.isChecked())
            self.assertFalse(ui.flash_check.isEnabled())
            self.assertIn("未安装", ui.flash_check.toolTip())
            ui.cuda_graph_check.setChecked(True)
            self.assertTrue(ui.request().parameters["use_cuda_graph"])
            self.assertFalse(ui.request().parameters["use_flash_attention"])
        ui.refresh_models()
        self.assertFalse(ui.cuda_graph_check.isEnabled())
        self.assertFalse(ui.cuda_graph_check.isChecked())

    def test_failed_history_clears_prior_wav_and_keeps_retry_only(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        successful, audio = self.result(ui, partial=False)
        successful.result_data["items"] = successful.result_data["items"][:1]
        successful.result_data["stats"] = {"total": 1, "processed": 1, "succeeded": 1, "failed": 0}
        ui._display_task()
        failed_id = self.manager.submit(ui.request())
        failed = self.manager.get(failed_id)
        failed.status = TaskStatus.FAILED
        failed.error = "模型加载失败"
        failed.result_data = {"validated": False, "verified_synthesis": False,
            "task_id": failed.task_id, "project_id": self.project_id, "speaker_id": self.speakers[0], "gsv_version": failed.request.gsv_version,
            "items": [dict(item, status="failed", error="模型加载失败") for item in inference_items(failed.request.parameters)],
            "stats": {"total": 1, "processed": 1, "succeeded": 0, "failed": 1}}
        ui._refresh_history()
        ui.history_combo.setCurrentIndex(ui.history_combo.findData(successful.task_id))
        self.assertEqual(ui.player.audio_path, audio)
        ui.history_combo.setCurrentIndex(ui.history_combo.findData(failed_id))
        self.assertIsNone(ui.player.audio_path)
        self.assertEqual(ui.result_combo.count(), 0)
        self.assertEqual(ui.output_path.text(), "")
        self.assertFalse(ui.save_audio_button.isEnabled())
        self.assertFalse(ui.export_all_button.isEnabled())
        self.assertFalse(ui.cancel_button.isEnabled())
        self.assertTrue(ui.retry_failed_button.isEnabled())
        self.assertEqual(ui.items_table.item(0, 0).text(), "失败")
        ui.history_combo.setCurrentIndex(ui.history_combo.findData(successful.task_id))
        self.assertEqual(ui.player.audio_path, audio)
        self.assertTrue(ui.save_audio_button.isEnabled())

    def test_pending_or_foreign_partial_rows_do_not_offer_failed_retry(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, _ = self.result(ui)
        record.result_data["items"][1]["status"] = "pending"
        ui._display_task()
        self.assertFalse(ui.retry_failed_button.isEnabled())
        record.result_data["items"][1]["status"] = "failed"
        record.result_data["speaker_id"] = self.speakers[1]
        ui._display_task()
        self.assertFalse(ui.retry_failed_button.isEnabled())
        self.assertIsNone(ui.player.audio_path)

    def test_partial_invalid_or_missing_wav_is_not_playable(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, audio = self.result(ui)
        record.result_data["items"][0]["sha256"] = "missing-proof"
        ui._display_task()
        self.assertIsNone(ui.player.audio_path)
        self.assertFalse(ui.export_all_button.isEnabled())
        self.assertFalse(ui.save_audio_button.isEnabled())
        record.result_data["items"][0]["sha256"] = hashlib.sha256(audio.read_bytes()).hexdigest()
        audio.unlink()
        ui._display_task()
        self.assertEqual(ui.result_combo.count(), 0)
        self.assertFalse(ui.retry_failed_button.isEnabled())

    def test_corrupt_failed_items_show_error_without_crashing_controls(self):
        self.deploy_metadata_fixture()
        ui = self.workspace()
        record, _ = self.result(ui)
        record.status = TaskStatus.FAILED
        record.result_data["items"] = [None, {"status": {"bad": "shape"}, "audio_path": {"bad": "path"}}]
        ui._display_task()
        self.assertEqual(ui.items_table.rowCount(), 1)
        self.assertEqual(ui.items_table.item(0, 0).text(), "无效结果")
        self.assertFalse(ui.retry_failed_button.isEnabled())
        self.assertIsNone(ui.player.audio_path)
        self.assertFalse(ui.export_all_button.isEnabled())


if __name__ == "__main__":
    unittest.main()
