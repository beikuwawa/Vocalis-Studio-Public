"""Native inference UI metadata and persistence checks; no tensor loading."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QCheckBox, QScrollArea, QWidget

from voicepack_backend.tool_paths import get_tool_paths, override_tool_paths
from voicepack_ui.audio_workspace import AudioDraftError, AudioDraftStore, AudioWorkspace, load_models, model_key, save_audio_copy
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.gsv_task_contract import EventKind, TaskEvent, TaskKind, TaskRequest, TaskStatus
from voicepack_ui.gsv_task_manager import TaskManager, TaskRecord
from voicepack_ui.project_store import ProjectDraft, ProjectStore, _atomic_json_write
from voicepack_ui.project_workspace import ProjectWorkspaceWindow
from voicepack_ui.training_drafts import TrainingDraftStore


class SilentPlayer(QWidget):
    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.audio_path = None
        self.closed = False
        self.ffmpeg_path = kwargs.get("ffmpeg_path")

    def set_audio(self, path, *, expected_sha256="", private_copy=False):
        self._private_copy = private_copy
        self.audio_path = Path(path) if path else None
        self._expected_sha256 = expected_sha256

    def set_time_precision_ms(self, enabled):
        self._time_precision_ms = bool(enabled)

    def stop(self):
        pass

    def shutdown(self):
        self.closed = True


class AudioWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        temporary = tempfile.TemporaryDirectory(prefix="audio_ui_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        paths = override_tool_paths(self.root / "应用 中文空格")
        paths.__enter__()
        self.addCleanup(paths.__exit__, None, None, None)
        get_tool_paths().gsv_root.mkdir(parents=True)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(category="air", name="音频制作项目",
            parent_dir=self.root / "projects", language="zh", speakers=["甲", "乙"]), layout_version=1)
        self.config = self.store.load_project(self.project)
        self.speakers = [row["id"] for row in self.config["speakers"]]
        drafts = TrainingDraftStore(self.project, self.config)
        self.document = drafts.load()
        drafts.save(self.document)
        self.project_id = self.document["project_id"]
        for target, kwargs in (
            ("voicepack_ui.gsv_task_manager.TaskManager._pump", {}),
            ("voicepack_ui.audio_workspace.AudioPlayer", {"new": SilentPlayer}),
            ("voicepack_ui.training_workspace.TrainingWorkspace._check_inputs", {}),
            ("voicepack_ui.asr_controls.shared_settings_path", {"return_value": self.root / "shared.json"}),
        ):
            replacement = patch(target, **kwargs)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        for method in ('ensure_prepared', 'load_track', 'attach_manager'):
            stub = patch('voicepack_ui.audio_processing_coordinator.AudioExportCoordinator.' + method)
            stub.start()
            self.addCleanup(stub.stop)
        manager_patch = patch("voicepack_ui.training_workspace.get_task_manager", return_value=self.manager)
        manager_patch.start()
        self.addCleanup(manager_patch.stop)
        self.windows = []
        self.widgets = []
        self.addCleanup(self.finish)

    def finish(self):
        for window in self.windows:
            window.close()
        for widget in self.widgets:
            widget.shutdown()
            widget.close()
        self.manager.shutdown()
        self.app.processEvents()

    def workspace(self, speaker=None):
        ui = AudioWorkspace(manager=self.manager)
        ui.set_context(self.project, self.config, self.project_id, speaker or self.speakers[0], "v4")
        ui.resize(850, 700)
        ui.show()
        self.widgets.append(ui)
        self.app.processEvents()
        return ui

    def window(self):
        window = ProjectWorkspaceWindow(self.store, animate=False)
        self.windows.append(window)
        self.assertTrue(window.open_project(self.project))
        # Air now opens its trigger workspace by default; these existing tests
        # continue exercising the explicitly preserved free-synthesis page.
        window.training.audio_workspace.show_free()
        window.show()
        self.app.processEvents()
        return window

    def reference(self):
        path = self.project / "参考 音频.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\x10\x00" * 64000)
        return path

    def models(self, speaker=None, dataset="dataset-v4", gpt_dataset=None):
        speaker = speaker or self.speakers[0]
        models = self.project / "speakers" / speaker / "models"
        result = []
        for kind, identifier, name in ((TaskKind.SOVITS_TRAIN, "sovits-training", "voice-e10.pth"),
                                        (TaskKind.GPT_TRAIN, "gpt-training", "voice-e20.ckpt")):
            directory = models / "v4" / identifier
            path = directory / "exports" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            # Metadata fixtures are never submitted for real tensor loading.
            path.write_bytes(str(kind).encode("ascii"))
            selected_dataset = gpt_dataset or dataset if kind == TaskKind.GPT_TRAIN else dataset
            request = TaskRequest(kind, self.project_id, self.project, speaker, "v4",
                {"gsv_root": str(get_tool_paths().gsv_root)}, {}, dataset_id=selected_dataset)
            state = TaskRecord(identifier, request, self.project / "speakers" / speaker / "tasks" / identifier,
                               status=TaskStatus.SUCCEEDED)
            _atomic_json_write(state.state_path, state.to_dict())
            _atomic_json_write(directory / "run.json", {"schema_version": 1, "task_id": identifier,
                "kind": str(kind), "state": "succeeded", "validated": True, "dataset_id": selected_dataset,
                "request": request.to_dict(identifier), "exports": [str(path)]})
            result.append({"task_id": identifier, "project_id": self.project_id, "speaker_id": speaker,
                "kind": str(kind), "gsv_version": "v4", "dataset_id": selected_dataset, "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "verified_loadable": True,
                "created_at": "2026-10-01T00:00:00+00:00"})
        _atomic_json_write(models / "index.json", {"schema_version": 1, "records": result})
        return result

    def fill(self, ui):
        ui.reference_edit.setText(str(self.reference()))
        ui.prompt_edit.setPlainText("参考音频实际文本。")
        ui.text_edit.setPlainText("需要生成的测试句。")

    def test_completed_models_and_pending_pair_are_distinct(self):
        models = self.models()
        ui = self.workspace()
        self.assertTrue(ui.generate_button.isEnabled())
        self.assertIn("等待真实合成验证", ui.pair_status.text())
        self.assertEqual(ui.selected_models()[0]["epoch"], 10)
        self.assertEqual(ui.selected_models()[1]["epoch"], 20)
        self.assertEqual(ui.sovits_combo.currentData(), model_key(models[0]))
        self.assertEqual(ui.gpt_combo.currentData(), model_key(models[1]))

    def test_foreign_uncompleted_and_escaped_models_are_rejected(self):
        models = self.models()
        index = self.project / "speakers" / self.speakers[0] / "models/index.json"
        invalid = [dict(models[0], project_id="other"), dict(models[0], speaker_id=self.speakers[1]),
                   dict(models[0], verified_loadable=False), dict(models[0], path=str(self.reference())),
                   {"bad": "row"}, None]
        _atomic_json_write(index, {"schema_version": 1, "records": models + invalid})
        choices, message = load_models(self.project, self.project_id, self.speakers[0])
        self.assertEqual(len(choices), 2)
        self.assertIn("6 项", message)
        state = self.project / "speakers" / self.speakers[0] / "tasks/sovits-training/state.json"
        data = json.loads(state.read_text(encoding="utf-8"))
        data["status"] = "cancelled"
        _atomic_json_write(state, data)
        self.assertEqual(len(load_models(self.project, self.project_id, self.speakers[0])[0]), 1)

    def test_dataset_mismatch_disables_generation(self):
        self.models(gpt_dataset="different-dataset")
        ui = self.workspace()
        self.assertFalse(ui.generate_button.isEnabled())
        with self.assertRaises(AudioDraftError):
            ui.request()

    def test_request_uses_builtin_root_run_directories_and_exact_supported_parameters(self):
        models = self.models()
        ui = self.workspace()
        self.fill(ui)
        request = ui.request()
        self.assertEqual(request.kind, TaskKind.INFERENCE)
        self.assertEqual(request.inputs["gsv_root"], str(get_tool_paths().gsv_root))
        self.assertEqual(request.inputs["sovits_run"], str(Path(models[0]["path"]).parent.parent))
        self.assertEqual(request.inputs["gpt_run"], str(Path(models[1]["path"]).parent.parent))
        self.assertEqual(request.parameters["sample_steps"], 32)
        self.assertEqual(request.parameters["seed"], 42)
        self.assertEqual(request.parameters["speed_factor"], 1.0)
        self.assertEqual(request.parameters["text_lang"], "all_zh")
        self.assertEqual(request.parameters["prompt_lang"], "all_zh")
        self.assertEqual(request.parameters["device"], "cuda:0")
        self.assertTrue(request.parameters["is_half"])
        self.assertEqual(TaskRequest.from_dict(request.to_dict()).to_dict(), request.to_dict())

    def test_free_workspace_has_no_batch_generation_widgets_or_import_slot(self):
        self.models()
        ui = self.workspace()
        for name in ('batch_check', 'batch_edit', 'import_txt_button', 'import_txt', '_batch_changed'):
            self.assertFalse(hasattr(ui, name), name)
        self.assertFalse(any('批量生成' in control.text() for control in ui.findChildren(QCheckBox)))
        buttons = [button.text() for button in ui.findChildren(QPushButton)]
        self.assertNotIn('导入 TXT…', buttons)
        self.assertIn('导出全部成功项…', buttons)
        self.assertIn('导出选中成功项…', buttons)

    def test_multiline_generation_remains_one_frozen_request(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        text = '第一行。\n第二行。'
        ui.text_edit.setPlainText(text)
        with patch.object(self.manager, 'submit', wraps=self.manager.submit) as submit:
            ui.generate_button.click()
        submit.assert_called_once()
        record = self.manager.get(ui._task_id)
        self.assertEqual(record.request.parameters['text'], text)
        self.assertNotIn('texts', record.request.parameters)
        self.assertNotIn('items', record.request.parameters)
        from voicepack_backend.inference import inference_items
        self.assertEqual(len(inference_items(record.request.parameters)), 1)
        self.assertTrue(record.request.postprocess_settings)

    def test_legacy_batch_draft_is_preserved_but_cannot_reenable_generation(self):
        self.models()
        store = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        values, revision = store.load('all_zh')
        values.update(batch_enabled=True, batch_text='旧第一条。\n旧第二条。', text='当前单条。',
            ref_audio_path=str(self.reference()), prompt_text='实际参考文本。')
        store.save(values, revision)
        ui = self.workspace()
        self.assertTrue(ui.text_edit.isVisible())
        self.assertEqual(ui.text_edit.toPlainText(), '当前单条。')
        self.assertFalse(ui.settings()['batch_enabled'])
        ui.text_edit.setPlainText('修改当前单条。')
        self.assertTrue(ui.save_current())
        persisted = store.load()[0]
        self.assertEqual(persisted['batch_text'], '旧第一条。\n旧第二条。')
        self.assertFalse(persisted['batch_enabled'])
        request = ui.request()
        self.assertEqual(request.parameters['text'], '修改当前单条。')
        self.assertNotIn('items', request.parameters)

    def test_historical_multi_retry_is_disabled_and_direct_invocation_rejected(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        from dataclasses import replace
        from voicepack_backend.inference import inference_items
        request = ui.request()
        request = replace(request, parameters={**request.parameters, 'items': [
            {'item_id': 'failed-first', 'text': '历史第一条。'},
            {'item_id': 'failed-second', 'text': '历史第二条。'}]})
        task_id = self.manager.submit(request)
        record = self.manager.get(task_id)
        record.status = TaskStatus.FAILED
        record.result_data = {'project_id': self.project_id, 'speaker_id': self.speakers[0],
            'task_id': task_id, 'gsv_version': request.gsv_version,
            'items': [dict(item, status='failed', error='历史诊断') for item in inference_items(request.parameters)]}
        ui._task_id = task_id
        ui._display_task()
        self.assertFalse(ui.retry_failed_button.isEnabled())
        with patch.object(self.manager, 'retry_failed_inference') as retry, patch.object(QMessageBox, 'warning') as warning:
            ui.retry_failed()
        retry.assert_not_called()
        warning.assert_called_once()

    def test_single_failed_retry_keeps_frozen_text_and_submits_only_once(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        ui.generate()
        record = self.manager.get(ui._task_id)
        from voicepack_backend.inference import inference_items
        record.status = TaskStatus.FAILED
        record.result_data = {'project_id': self.project_id, 'speaker_id': self.speakers[0],
            'task_id': record.task_id, 'gsv_version': record.request.gsv_version,
            'items': [dict(item, status='failed', error='单条诊断') for item in inference_items(record.request.parameters)]}
        ui._display_task()
        self.assertTrue(ui.retry_failed_button.isEnabled())
        ui.text_edit.setPlainText('此后修改不用于重试。')
        with patch.object(self.manager, 'retry_failed_inference', wraps=self.manager.retry_failed_inference) as retry:
            ui.retry_failed_button.click()
        retry.assert_called_once_with(record.task_id)
        retried = self.manager.get(ui._task_id)
        self.assertEqual(len(inference_items(retried.request.parameters)), 1)
        self.assertEqual(inference_items(retried.request.parameters)[0]['text'], '需要生成的测试句。')

    def test_real_queue_freezes_reference_text_and_owner_after_speaker_switch(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        original_audio = self.reference().read_bytes()
        submitted = QSignalSpy(ui.task_submitted)
        ui.generate()
        self.assertEqual(submitted.count(), 1)
        record = self.manager.get(ui._task_id)
        self.assertEqual(record.status, TaskStatus.QUEUED)
        self.assertEqual(record.request.postprocess_settings, ui.export_settings_panel.values())
        self.assertFalse(ui.generate_button.isEnabled())
        frozen_reference = Path(record.request.inputs["ref_audio_path"])
        self.assertEqual(frozen_reference.parent, record.task_dir)
        self.assertEqual(frozen_reference.read_bytes(), original_audio)
        self.assertEqual(json.loads(record.request_path.read_text(encoding="utf-8"))["speaker_id"], self.speakers[0])
        ui.text_edit.setPlainText("提交以后修改的句子。")
        self.reference().write_bytes(b"modified")
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1])
        self.assertEqual(record.request.speaker_id, self.speakers[0])
        self.assertEqual(record.request.parameters["text"], "需要生成的测试句。")
        self.assertEqual(frozen_reference.read_bytes(), original_audio)
        self.assertIsNone(ui.player.audio_path)
        self.assertEqual(ui._task_id, "")

    def test_verified_output_only_is_playable_and_logs_restore(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        ui.generate()
        record = self.manager.get(ui._task_id)
        output = record.task_dir / "test.wav"
        output.write_bytes(self.reference().read_bytes())
        record.result_data = {"audio_path": str(output), "verified_synthesis": True}
        record.status = TaskStatus.FAILED
        ui._display_task()
        self.assertIsNone(ui.player.audio_path)
        record.status = TaskStatus.SUCCEEDED
        record.result_data["verified_synthesis"] = False
        ui._display_task()
        self.assertIsNone(ui.player.audio_path)
        record.result_data["verified_synthesis"] = True
        ui._display_task()
        self.assertIsNone(ui.player.audio_path, '生成成功不代表音轨处理已完成')
        ui._set_playback_source('editing')
        self.assertIsNone(ui.player.audio_path, '旧原源模式不能绕过音轨准备')
        from voicepack_backend.storage import file_hash
        from tests.audio_track_fixtures import track_record_fixture
        ready = lambda item: track_record_fixture(item, item['audio_path'], file_hash(item['audio_path']))
        ui._prepared_record = ready
        ui._select_output()
        self.assertEqual(ui.player.audio_path, output)
        record.log_path.write_text("任务持久日志。\n", encoding="utf-8")
        restored = self.workspace()
        restored._prepared_record = ready
        restored._set_playback_source('prepared')
        self.assertEqual(restored.player.audio_path, output)
        self.assertIn("任务持久日志", restored.log.toPlainText())
        self.manager.task_event.emit(TaskEvent(EventKind.LOG, record.task_id, "新的实时日志。"))
        restored._flush_log()
        self.assertIn("新的实时日志", restored.log.toPlainText())

    def test_pairs_require_completed_owned_inference_task(self):
        models = self.models()
        ui = self.workspace()
        self.fill(ui)
        ui.generate()
        record = self.manager.get(ui._task_id)
        pairs = self.project / "speakers" / self.speakers[0] / "models/pairs.json"
        row = {"task_id": record.task_id, "project_id": self.project_id, "speaker_id": self.speakers[0],
            "gsv_version": "v4", "dataset_id": "dataset-v4", "status": "usable", "verified_synthesis": True,
            "sovits_sha256": models[0]["sha256"], "gpt_sha256": models[1]["sha256"]}
        _atomic_json_write(pairs, {"schema_version": 1, "records": [row]})
        ui._pair_status()
        self.assertIn("等待真实", ui.pair_status.text())
        record.status = TaskStatus.SUCCEEDED
        ui._pair_status()
        self.assertIn("可使用", ui.pair_status.text())
        record.status = TaskStatus.CANCELLED
        ui._pair_status()
        self.assertIn("等待真实", ui.pair_status.text())

    def test_multi_output_selection_and_save_copy_leave_originals_unchanged(self):
        self.models()
        ui = self.workspace()
        self.fill(ui)
        ui.generate()
        record = self.manager.get(ui._task_id)
        outputs = []
        for index in range(3):
            output = record.task_dir / f"test_{index}.wav"
            output.write_bytes(self.reference().read_bytes())
            outputs.append({"path": str(output), "text": f"第 {index + 1} 句。"})
        record.status = TaskStatus.SUCCEEDED
        record.result_data = {"verified_synthesis": True, "audios": outputs, "audio_path": outputs[0]["path"]}
        ui._display_task()
        self.assertEqual(ui.result_combo.count(), 3)
        self.assertEqual([item['filename'] for item in ui._result_items],
            ['0001.wav', '0002.wav', '0003.wav'], '旧audios/path结果仍沿用各条原编号，不同名覆盖')
        from voicepack_backend.storage import file_hash
        from tests.audio_track_fixtures import track_record_fixture
        ui._prepared_record = lambda item: track_record_fixture(item, item['audio_path'], file_hash(item['audio_path']),
            preparation_id='fixture-' + item['item_id'])
        ui._set_playback_source('prepared')
        self.assertTrue(ui.save_audio_button.isEnabled())
        ui.result_combo.setCurrentIndex(2)
        ui._set_playback_source('prepared')
        self.assertEqual(ui.player.audio_path, Path(outputs[2]["path"]))
        destination = self.root / "交付副本.wav"
        original = ui.player.audio_path.read_bytes()
        with patch("voicepack_ui.audio_workspace.QFileDialog.getSaveFileName", return_value=(str(destination), "")):
            ui.save_audio()
        self.assertEqual(destination.read_bytes(), original)
        self.assertEqual(ui.player.audio_path.read_bytes(), original)
        with patch("voicepack_ui.audio_workspace.QFileDialog.getSaveFileName", return_value=(outputs[0]["path"], "")):
            with patch.object(QMessageBox, "warning") as warning:
                ui.save_audio()
                self.assertEqual(warning.call_count, 1)
        self.assertEqual(Path(outputs[0]["path"]).read_bytes(), original)

    def test_export_atomic_failure_preserves_destination_and_never_overwrites_reference(self):
        source = self.reference()
        destination = self.root / "copy.wav"
        destination.write_bytes(b"original destination")
        with patch("voicepack_ui.audio_workspace.os.replace", side_effect=OSError("replace denied")):
            with self.assertRaises(OSError):
                save_audio_copy(source, destination)
        self.assertEqual(destination.read_bytes(), b"original destination")
        self.assertFalse(list(self.root.glob(".copy.wav-*.tmp")))
        with self.assertRaises(AudioDraftError):
            save_audio_copy(source, source)
        with self.assertRaises(AudioDraftError):
            save_audio_copy(source, self.project / "speakers" / self.speakers[0] / "tasks/new.wav",
                protected_roots=[self.project / "speakers" / self.speakers[0] / "tasks"])

    def test_draft_selection_and_text_restore_per_speaker_and_shutdown_reopen(self):
        models = self.models()
        ui = self.workspace()
        self.fill(ui)
        self.assertTrue(ui.save_current())
        first = copy.deepcopy(ui.settings())
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1])
        self.assertEqual(ui.text_edit.toPlainText(), "")
        ui.text_edit.setPlainText("乙的独立草稿。")
        ui.set_context(self.project, self.config, self.project_id, self.speakers[0])
        self.assertEqual(ui.settings(), first)
        self.assertEqual(ui.sovits_combo.currentData(), model_key(models[0]))
        old_player = ui.player
        ui.shutdown()
        ui.set_context(self.project, self.config, self.project_id, self.speakers[0])
        self.assertIsNot(ui.player, old_player)
        self.assertFalse(ui.player.closed)
        self.assertEqual(ui.settings(), first)

    def test_internal_reference_is_portable_and_custom_external_is_preserved(self):
        store = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        values, revision = store.load("all_zh")
        values["ref_audio_path"] = str(self.reference())
        revision = store.save(values, revision)
        persisted = json.loads(store.path.read_text(encoding="utf-8"))["settings"]
        self.assertEqual(persisted["ref_audio_path"], "参考 音频.wav")
        self.assertEqual(store.load()[0]["ref_audio_path"], str(self.reference()))
        external = self.root / "自定义 音频.wav"
        values["ref_audio_path"] = str(external)
        store.save(values, revision)
        self.assertEqual(store.load()[0]["ref_audio_path"], str(external))

    def test_cas_conflict_and_invalid_draft_preserve_original(self):
        store = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        values, revision = store.load()
        store.save(values, revision)
        original = store.path.read_bytes()
        with self.assertRaises(AudioDraftError):
            store.save(dict(values, text="stale"), revision)
        self.assertEqual(store.path.read_bytes(), original)
        for data in ([], {"schema_version": 1, "project_id": "other", "speaker_id": self.speakers[0],
                         "revision": 1, "settings": values}, "not JSON"):
            store.path.write_text(json.dumps(data), encoding="utf-8")
            before = store.path.read_bytes()
            with self.assertRaises(AudioDraftError):
                store.load()
            self.assertEqual(store.path.read_bytes(), before)

    def test_workspace_native_page_speaker_switch_save_and_reopen(self):
        self.models()
        window = self.window()
        training = window.training
        training.main_tabs.setCurrentIndex(1)
        ui = training.audio_workspace
        self.assertIs(training.main_pages.currentWidget(), ui)
        self.fill(ui)
        ui.speaker_combo.setCurrentIndex(1)
        self.assertEqual(training.speaker_tabs.currentIndex(), 1)
        self.assertEqual(ui.speaker_id, self.speakers[1])
        self.assertEqual(ui.text_edit.toPlainText(), "")
        ui.text_edit.setPlainText("乙的保存文本。")
        window.show_overview()
        self.assertFalse(ui.dirty)
        window.show_training()
        ui.speaker_combo.setCurrentIndex(0)
        self.assertEqual(ui.text_edit.toPlainText(), "需要生成的测试句。")
        window.close()
        self.assertTrue(ui.player.closed)
        again = self.window()
        self.assertEqual(again.training.audio_workspace.text_edit.toPlainText(), "需要生成的测试句。")
        again.training.audio_workspace.speaker_combo.setCurrentIndex(1)
        self.assertEqual(again.training.audio_workspace.text_edit.toPlainText(), "乙的保存文本。")

    def test_audio_first_save_persists_project_identity_without_unsaved_training_fields(self):
        draft = self.project / "training_workspace.json"
        draft.unlink()
        window = self.window()
        training = window.training
        identifier = training.document["project_id"]
        self.assertFalse(draft.exists())
        training.experiment_edit.setText("unsaved_experiment")
        ui = training.audio_workspace
        ui.text_edit.setPlainText("首次音频草稿。")
        self.assertTrue(ui.save_current())
        data = json.loads(draft.read_text(encoding="utf-8"))
        self.assertEqual(data["project_id"], identifier)
        self.assertNotEqual(data["speakers"][self.speakers[0]]["experiment_name"], "unsaved_experiment")
        self.assertTrue(training.dirty)
        window.close()
        again = self.window()
        self.assertEqual(again.training.document["project_id"], identifier)
        self.assertEqual(again.training.audio_workspace.text_edit.toPlainText(), "首次音频草稿。")
        self.assertEqual(again.training.experiment_edit.text(), "unsaved_experiment")

    def test_corrupt_other_speaker_audio_draft_cannot_switch_or_overwrite(self):
        window = self.window()
        training, ui = window.training, window.training.audio_workspace
        store = AudioDraftStore(self.project, self.project_id, self.speakers[1])
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text("corrupt", encoding="utf-8")
        with patch.object(QMessageBox, "warning"):
            ui.speaker_combo.setCurrentIndex(1)
        self.assertEqual(ui.speaker_id, self.speakers[0])
        self.assertEqual(training._speaker_id, self.speakers[0])
        self.assertEqual(training.speaker_tabs.currentIndex(), 0)
        self.assertEqual(store.path.read_text(encoding="utf-8"), "corrupt")

    def test_audio_dropdown_wheel_keeps_selection_and_scrolls(self):
        self.models()
        ui = self.workspace()
        ui.resize(720, 360)
        self.app.processEvents()
        scroll = ui.findChild(QScrollArea)
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        for combo in (ui.speaker_combo, ui.sovits_combo, ui.gpt_combo, ui.prompt_language, ui.text_language, ui.steps):
            self.assertIsInstance(combo, ScrollSafeComboBox)
            selection = combo.currentIndex()
            bar.setValue(0)
            wheel = QWheelEvent(QPointF(5, 5), QPointF(combo.mapToGlobal(QPoint(5, 5))), QPoint(),
                               QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                               Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(combo, wheel)
            self.assertEqual(combo.currentIndex(), selection)
            self.assertGreater(bar.value(), 0)


if __name__ == "__main__":
    unittest.main()
