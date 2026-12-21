"""Land controller integration: real isolated storage/Qt; model/audio jobs fake.

No fake job result is described as real GSV, DSP or listening evidence.
"""
from __future__ import annotations

import copy
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QVBoxLayout, QWidget

from voicepack_backend.export_settings import export_defaults
from voicepack_backend.land_lyrics import land_template_from_store, write_land_workbook
from voicepack_backend.land_voicepack import load_land_store, update_land_text
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.land_controller import LandWorkspaceController
from voicepack_ui.land_workspace import LandVoicepackWorkspace
from tests.test_land_workspace import _Player


class _Settings(QWidget):
    speaker_requested = Signal(str)
    settings_changed = Signal()
    dirty = False

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.project = None
        QVBoxLayout(self)
        self.values = {"text_lang": "en", "prompt_lang": "all_zh", "prompt_text": "准确参考文本"}

    def set_context(self, project, config, project_id, speaker_id, preferred="v5turbo"):
        self.project, self.project_id, self.speaker_id = Path(project), project_id, speaker_id

    def save_current(self):
        return True

    def settings(self):
        return copy.deepcopy(self.values)

    def reference_request(self):
        raise ValueError("测试替身不提供模型预热")

    def request_for_items(self, items, context, context_key="air_context"):
        return TaskRequest(kind=TaskKind.INFERENCE, project_id=self.project_id, project_path=self.project,
            speaker_id=self.speaker_id, gsv_version="v5turbo", inputs={}, parameters={
                **copy.deepcopy(self.values), "items": copy.deepcopy(items), context_key: copy.deepcopy(context)})

    def shutdown(self):
        return True


class _ExportSettings(QWidget):
    settings_changed = Signal(object)
    dirty = False

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = export_defaults()

    def set_context(self, *args):
        pass

    def set_scroll_area(self, *args):
        pass

    def values(self):
        return copy.deepcopy(self.data)

    snapshot = values

    def flush(self):
        return True

    def shutdown(self):
        return True


class _Manager(QObject):
    record_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.data, self.requests, self.cancelled = {}, [], []

    def records(self, **kwargs):
        return list(self.data.values())

    def get(self, task):
        return self.data.get(task)

    def submit(self, request):
        identity = "task" + str(len(self.requests) + 1)
        self.requests.append(copy.deepcopy(request))
        self.data[identity] = SimpleNamespace(request=request, status=TaskStatus.QUEUED,
            message="", stage="", progress=None, error="")
        self.record_changed.emit(identity)
        return identity

    def cancel(self, identity):
        self.cancelled.append(identity)
        return True


class _ExportSignals(QObject):
    preparation_changed = Signal(str, str, object)
    preparations_settled = Signal(str)
    delivery_changed = Signal(str, str, object)
    finished = Signal(str, object, str)
    progress = Signal(str, int, int)


class _Exporter:
    def __init__(self):
        self.signals = _ExportSignals()
        self.pending, self.records = {}, {}
        self.loads, self.prepares, self.adoptions, self.deliveries, self.publishes = [], [], [], [], []

    def attach_manager(self, manager):
        self.manager = manager

    def load_track(self, project, project_id, item, settings, **kwargs):
        self.loads.append(copy.deepcopy(item))
        return ""

    def preparation_record(self, project, item, settings):
        return copy.deepcopy(self.records.get(item.get("item_id")))

    def delivery_record(self, *args):
        return None

    def prepare_delivery(self, *args, **kwargs):
        self.deliveries.append(args)

    def ensure_prepared(self, project, project_id, item, settings, **kwargs):
        self.prepares.append(copy.deepcopy(item))
        return "prepare" + str(len(self.prepares))

    def adopt_land_source(self, project, project_id, item, settings, **kwargs):
        self.adoptions.append(copy.deepcopy(item))
        return "adopt" + str(len(self.adoptions))

    def retry_preparation(self, *args, **kwargs):
        return self.ensure_prepared(*args, **kwargs)

    def refresh_track(self, project, item, record):
        self.records[item["item_id"]] = copy.deepcopy(record)
        self.signals.preparation_changed.emit(str(project), "unused", record)

    def start(self, arguments):
        self.publishes.append(copy.deepcopy(arguments))
        identity = "publish" + str(len(self.publishes))
        self.pending[identity] = threading.Event()
        return identity


class _Coordinator(QObject):
    updated = Signal(str, object, str, str)


class LandControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="land controller 中文 space ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "陆战 独立验证"
        self.project.mkdir()
        self.pid, self.speaker = "project1", "speaker1"
        self.config = {"schema_version": 1, "layout_version": 1, "category": "land",
            "project_id": self.pid, "name": "陆战测试", "language": "zh",
            "speakers": [{"id": self.speaker, "name": "测试"}], "lyrics": {"status": "pending_import"}}
        write_json(self.project / "project.json", self.config)
        self.patches = [patch("voicepack_ui.land_workspace.SynthesisSettingsPanel", _Settings),
            patch("voicepack_ui.land_workspace.ExportSettingsPanel", _ExportSettings),
            patch("voicepack_ui.land_workspace.AudioPlayer", _Player)]
        for context in self.patches:
            context.start()
        self.manager, self.exporter, self.coordinator = _Manager(), _Exporter(), _Coordinator()
        self.page = LandVoicepackWorkspace(manager=self.manager)
        self.page.resize(1050, 800)
        self.page.show()
        self.page.set_context(self.project, self.config, self.pid, self.speaker)
        self.controller = LandWorkspaceController(self.page, self.manager, exporter=self.exporter, coordinator=self.coordinator)
        self.controller.set_context(self.project, self.config, self.pid, self.speaker)
        self.drain()
        self.first, self.second = self.controller.store["order"][:2]

    def drain(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.controller._jobs and time.monotonic() < deadline:
            self.app.processEvents()
            # Release Python's GIL as the production app.exec()/QEventLoop does.
            # QTest.qWait keeps it on this binding and starves Python QRunnables.
            time.sleep(.005)
        self.app.processEvents()
        self.assertFalse(self.controller._jobs, "controller work did not settle")

    def tearDown(self):
        self.drain()
        self.controller._write_errors.clear()
        self.controller._failed_texts.clear()
        self.assertTrue(self.controller.shutdown())
        # close() alone is QWidget.close(), not the router's shutdown contract.
        # Stop the completion reader and let accepted file reads leave their
        # OS handles before TemporaryDirectory removes this fixture.
        self.assertTrue(self.page.shutdown())
        self.page.close()
        self.assertTrue(self.page.completion_binding.pool.waitForDone(5000))
        self.page.deleteLater()
        self.app.processEvents()
        for context in reversed(self.patches):
            context.stop()

    def pcm(self, name="已裁 原音频.wav", value=2500):
        path = self.root / name
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            audio.writeframes(value.to_bytes(2, "little", signed=True) * 9600)
        return path

    def test_real_template_initializes_once_without_synthesis_or_dsp(self):
        self.assertEqual(1103, len(self.controller.store["items"]))
        self.assertEqual(0, len(self.manager.requests))
        self.assertEqual([], self.exporter.prepares)
        self.assertEqual([], self.exporter.adoptions)
        self.assertTrue(all(row["text"] == "" for row in self.controller.store["items"].values()))
        before = file_hash(project_record(self.project, "land_voicepack.json"))
        self.controller.set_context(self.project, self.config, self.pid, self.speaker)
        self.drain()
        self.assertEqual(before, file_hash(project_record(self.project, "land_voicepack.json")))

    def test_single_generate_flushes_active_cell_and_freezes_independent_languages(self):
        self.page.select_slot(self.first)
        self.page.tree.edit(self.page.model.index_for_slot(self.first, 1))
        self.app.processEvents()
        self.page.delegate._active_editor.setText("目标台词")
        self.controller.generate(self.first)
        self.assertEqual(1, len(self.manager.requests))
        request = self.manager.requests[0]
        self.assertEqual("en", request.parameters["text_lang"])
        self.assertEqual("all_zh", request.parameters["prompt_lang"])
        self.assertEqual([self.first], [row["item_id"] for row in request.parameters["items"]])
        self.assertEqual(request.parameters["items"], request.parameters["land_context"]["items"])
        self.assertEqual("目标台词", request.parameters["items"][0]["text"])
        self.assertEqual(-10, request.postprocess_settings["target_lufs"])
        self.page.settings_panel.values["prompt_lang"] = "en"
        self.assertEqual("all_zh", request.parameters["prompt_lang"])

    def test_empty_text_is_not_generated_or_silently_turned_into_silence(self):
        self.controller.generate(self.first)
        self.assertEqual([], self.manager.requests)
        self.assertIn("台词为空", self.page.error_label.text())
        self.assertIsNone(load_land_store(self.project)["items"][self.first]["current_audio"])

    def test_two_own_queued_edits_serialize_but_other_window_same_slot_is_not_overwritten(self):
        self.controller.edit_text(self.first, "本窗第一版")
        self.controller.edit_text(self.first, "本窗第二版")
        self.drain()
        actual = load_land_store(self.project)
        self.assertEqual("本窗第二版", actual["items"][self.first]["text"])
        self.assertEqual(3, actual["items"][self.first]["text_revision"])
        update_land_text(self.project, self.first, "其他窗口已保存", actual["revision"])
        self.controller.edit_text(self.first, "旧窗口草稿")
        self.drain()
        self.assertEqual("其他窗口已保存", load_land_store(self.project)["items"][self.first]["text"])
        self.assertEqual("旧窗口草稿", self.controller._failed_texts[self.first])
        self.assertFalse(self.controller.flush_pending())
        self.assertIn("另一窗口", self.page.error_label.text())

    def test_explicit_retry_requires_confirmation_and_can_save_retained_draft(self):
        current = load_land_store(self.project)
        update_land_text(self.project, self.first, "较新正文", current["revision"])
        self.controller.edit_text(self.first, "本窗草稿")
        self.drain()
        with patch.object(self.controller, "_confirm", return_value=False):
            self.controller.retry_texts()
            self.drain()
        self.assertEqual("较新正文", load_land_store(self.project)["items"][self.first]["text"])
        with patch.object(self.controller, "_confirm", return_value=True):
            self.controller.retry_texts()
            self.drain()
        self.assertEqual("本窗草稿", load_land_store(self.project)["items"][self.first]["text"])
        self.assertTrue(self.controller.flush_pending())

    def test_external_audio_is_copied_by_existing_store_and_prepared_exactly_once(self):
        source = self.pcm()
        before = file_hash(source)
        self.controller.import_audio(self.first, str(source))
        self.drain()
        row = load_land_store(self.project)["items"][self.first]
        self.assertEqual(before, file_hash(source))
        self.assertEqual("external", row["current_audio"]["source_kind"])
        self.assertNotEqual(str(source), row["current_audio"]["audio_path"])
        self.assertEqual(1, len(self.exporter.prepares))
        self.assertEqual([], self.exporter.adoptions)
        self.controller.select_slot(self.first)
        self.drain()
        self.assertEqual(1, len(self.exporter.prepares))

    def test_silence_is_explicit_exact_100ms_and_adopted_without_automatic_dsp(self):
        with patch.object(self.controller, "_confirm", return_value=False):
            self.controller.insert_silence(self.first)
        self.assertEqual([], self.exporter.adoptions)
        with patch.object(self.controller, "_confirm", return_value=True):
            self.controller.insert_silence(self.first)
            self.drain()
        row = load_land_store(self.project)["items"][self.first]
        self.assertEqual("", row["text"])
        self.assertEqual("silence", row["current_audio"]["source_kind"])
        with wave.open(row["current_audio"]["audio_path"], "rb") as audio:
            self.assertEqual(4800, audio.getnframes())
            self.assertEqual(48000, audio.getframerate())
            self.assertFalse(any(audio.readframes(audio.getnframes())))
        self.assertEqual(1, len(self.exporter.adoptions))
        self.assertEqual([], self.exporter.prepares)

    def test_allocation_preview_preserves_occupied_pending_slot(self):
        family = next(row for row in self.controller.store["families"] if len(row["member_ids"]) == 3)
        store = copy.deepcopy(self.controller.store)
        source, pending, empty = family["member_ids"]
        store["items"][source]["current_audio"] = {"source_kind": "external"}
        store["items"][pending]["current_audio"] = {"source_kind": "external", "status": "failed"}
        ready = {source: {"item": {"source_kind": "external"}, "track": {}}}
        def accept():
            for dialog in self.app.topLevelWidgets():
                if isinstance(dialog, QDialog) and dialog.windowTitle() == "槽位分配预览":
                    for button in dialog.findChildren(QPushButton):
                        if button.text() == "确认分配":
                            button.click()
                            return
        QTimer.singleShot(30, accept)
        plan = self.controller._confirm_allocation(family, store, ready, "fill", [])
        self.assertEqual([empty], [row.target_slot_id for row in plan.assignments])
        self.assertIn(pending, plan.preserved_slot_ids)
        self.assertFalse(plan.requires_overwrite_confirmation)

    def test_late_read_callback_cannot_write_another_context(self):
        seen = []
        self.controller._schedule("旧页面读取", lambda _: {"old": True}, seen.append)
        self.controller._generation += 1
        self.drain()
        self.assertEqual([], seen)

    def test_other_speaker_adoption_does_not_refresh_current_view(self):
        before = copy.deepcopy(self.controller.store)
        request = TaskRequest(TaskKind.INFERENCE, self.pid, self.project, "another", "v5turbo", {}, {})
        self.manager.data["foreign"] = SimpleNamespace(request=request, status=TaskStatus.SUCCEEDED)
        changed = copy.deepcopy(before)
        changed["items"][self.first]["text"] = "不应显示"
        self.controller._adopted(str(self.project), changed, "foreign", "")
        self.assertEqual(before, self.controller.store)

    def test_entering_initialized_project_does_not_reimport_original_workbook(self):
        self.controller.edit_text(self.first, "已编辑正文")
        self.drain()
        config = copy.deepcopy(self.config)
        config["lyrics"] = {"status": "pending_parse", "source_path": "missing original.xlsx"}
        self.controller.set_context(self.project, config, self.pid, self.speaker)
        self.drain()
        self.assertEqual("已编辑正文", self.controller.store["items"][self.first]["text"])
        self.assertEqual({}, self.controller._write_errors)

    def test_failed_write_keeps_old_source_and_does_not_start_processing(self):
        source = self.pcm()
        self.controller.import_audio(self.first, str(source))
        self.drain()
        before = copy.deepcopy(load_land_store(self.project)["items"][self.first]["current_audio"])
        with patch.object(self.controller, "_confirm", return_value=True), patch(
                "voicepack_ui.land_controller.register_land_source", side_effect=OSError("模拟复制失败")):
            self.controller.import_audio(self.first, str(source))
            self.drain()
        self.assertEqual(before, load_land_store(self.project)["items"][self.first]["current_audio"])
        self.assertEqual(1, len(self.exporter.prepares))
        self.assertIn("模拟复制失败", self.page.error_label.text())

    def test_same_sha_new_audio_identity_rejects_old_wave_and_play_intent(self):
        source = self.pcm()
        self.controller.import_audio(self.first, str(source))
        self.drain()
        item = self.controller._item(self.first)
        self.page.expand_slot(self.first)
        self.drain()
        prepared = {"state": "ready", "base_id": "old-base", "edit_revision": 0,
            "export_sha256": item["sha256"], "base_specification": {"sample_rate": 48000, "frames": 9600},
            "edit_state": {"segments": [[0, 9600]]}}
        self.exporter.records[self.first] = prepared
        captured = []
        self.controller._wave_signatures.clear()
        self.controller._play_intent[self.first] = (self.controller._scope(), self.controller._audio_identity(item), "prepared")
        with patch.object(self.controller, "_schedule", side_effect=lambda name, function, callback=None, **kwargs:
                captured.append((function, callback)) or "captured"), patch(
                "voicepack_ui.land_controller.resolve_playback_source", return_value={"path": item["audio_path"],
                    "sha256": item["sha256"], "role": "prepared", "state": "ready"}):
            self.controller._bind(self.first)
            old_result = captured[-1][0](lambda: False)
        changed = copy.deepcopy(self.controller.store)
        changed["revision"] += 1
        audio = changed["items"][self.first]["current_audio"]
        audio.update(audio_id="b" * 32, source_id="b" * 32, task_id="b" * 32)
        self.assertEqual(item["sha256"], audio["sha256"])
        self.controller._set_store(changed)
        self.assertNotIn(self.first, self.controller._wave_jobs)
        self.assertNotIn(self.first, self.controller._play_intent)
        with patch.object(self.page, "set_playback") as apply:
            captured[-1][1](old_result)
            apply.assert_not_called()
        self.assertEqual(0, self.page.player.play_calls)
        self.assertIsNone(self.page.player.audio_path)

    def test_default_save_has_no_picker_and_roundtrips_latest_committed_cell(self):
        self.page.select_slot(self.first)
        self.page.tree.edit(self.page.model.index_for_slot(self.first, 1))
        self.app.processEvents()
        self.page.delegate._active_editor.setText("保存时仍在编辑")
        with patch("voicepack_ui.land_controller.QFileDialog.getSaveFileName", side_effect=AssertionError("default save must not pick a folder")):
            self.controller.save_table()
            self.drain()
        destination = self.controller._save_path()
        self.assertTrue(destination.is_file())
        from voicepack_backend.land_lyrics import parse_land_workbook
        parsed = parse_land_workbook(destination)
        text = next(row["text"] for row in parsed["items"] if row["item_id"] == self.first)
        self.assertEqual("保存时仍在编辑", text)
        self.assertEqual(1103, len(parsed["items"]))
        self.assertTrue(load_land_store(self.project).get("lyrics_path"))
        self.assertEqual([], self.manager.requests)

    def test_save_conflict_after_confirmation_snapshot_does_not_overwrite_changed_target(self):
        self.controller.save_table()
        self.drain()
        destination = self.controller._save_path()
        def concurrent_change(*args):
            destination.write_bytes(b"another writer changed this after inspection")
            return True
        with patch.object(self.controller, "_confirm", side_effect=concurrent_change):
            self.controller.save_table()
            self.drain()
        self.assertEqual(b"another writer changed this after inspection", destination.read_bytes())
        self.assertIn("确认覆盖", self.page.error_label.text())

    def test_bad_initial_source_can_close_then_explicit_retry_after_file_repair(self):
        source_table = self.root / "用户 原表.xlsx"
        config = copy.deepcopy(self.config)
        config["lyrics"] = {"status": "pending_parse", "source_path": str(source_table)}
        other = self.root / "未初始化 项目"
        other.mkdir()
        write_json(other / "project.json", config)
        self.page.set_context(other, config, self.pid, self.speaker)
        self.controller.set_context(other, config, self.pid, self.speaker)
        self.drain()
        self.assertIn("加载失败", self.page.summary.text())
        self.assertEqual({}, self.controller._write_errors)
        self.assertTrue(self.controller.flush_pending())
        self.assertFalse(load_land_store(other)["initialized"])
        template = land_template_from_store(load_land_store(self.project))
        write_land_workbook(source_table, template)
        self.controller.reload_table()
        self.drain()
        self.assertEqual(1103, len(self.controller.store["items"]))
        self.assertTrue(load_land_store(other)["initialized"])
        self.assertEqual([], self.manager.requests)
        self.assertEqual([], self.exporter.prepares)

    def test_pending_and_failed_text_stays_dirty_after_editor_closed(self):
        self.controller.edit_text(self.first, "排队中的台词")
        self.assertIsNone(self.page.delegate._active_editor)
        self.assertTrue(self.page.dirty)
        self.drain()
        self.assertFalse(self.page.dirty)
        current = load_land_store(self.project)
        update_land_text(self.project, self.first, "别处的新正文", current["revision"])
        self.controller.edit_text(self.first, "待保留草稿")
        self.drain()
        self.assertIsNone(self.page.delegate._active_editor)
        self.assertTrue(self.controller.has_unsaved_writes)
        self.assertTrue(self.page.dirty)
        self.assertFalse(self.page.save_current())
        self.assertEqual("待保留草稿", self.controller._failed_texts[self.first])

    def test_shutdown_requires_new_view_controller_and_fresh_instance_reopens_saved_project(self):
        old = self.controller
        self.assertTrue(self.page.shutdown())
        with self.assertRaisesRegex(ValueError, "已关闭"):
            old.set_context(self.project, self.config, self.pid, self.speaker)
        with self.assertRaisesRegex(ValueError, "已关闭"):
            self.page.set_context(self.project, self.config, self.pid, self.speaker)
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        self.page = LandVoicepackWorkspace(manager=self.manager)
        self.page.show()
        self.page.set_context(self.project, self.config, self.pid, self.speaker)
        self.controller = LandWorkspaceController(self.page, self.manager, exporter=self.exporter, coordinator=self.coordinator)
        self.controller.set_context(self.project, self.config, self.pid, self.speaker)
        self.drain()
        self.assertEqual(1103, len(self.controller.store["items"]))
        self.assertFalse(self.page._closed)
        self.assertFalse(self.controller._closed)
        self.assertIs(self.page.controller, self.controller)

    def test_unexpanded_existing_track_exports_via_read_only_restore_without_dsp(self):
        self.controller.import_audio(self.first, str(self.pcm()))
        self.drain()
        item = self.controller._item(self.first)
        self.exporter.records.clear()
        track = {"state": "ready", "track_id": "confirmed", "base_id": "base", "edit_revision": 0,
            "audio_path": item["audio_path"], "export_sha256": item["sha256"]}
        before = len(self.exporter.prepares)
        with patch("voicepack_ui.land_controller.get_track", return_value=track) as restored, patch(
                "voicepack_ui.land_controller.confirm_export_targets", return_value=({}, False)):
            self.controller.export([self.first])
            self.drain()
        self.assertTrue(restored.called)
        self.assertEqual(1, len(self.exporter.publishes))
        request = self.exporter.publishes[0]
        self.assertEqual("publish", request["operation"])
        self.assertEqual(self.first, request["items"][0]["item_id"])
        self.assertEqual("confirmed", request["track_records"][self.first]["track_id"])
        self.assertEqual(before, len(self.exporter.prepares))
        self.assertIn("artillery", str(request["destination"]))

    def test_old_source_pending_manual_failure_does_not_open_for_new_source(self):
        self.controller.import_audio(self.first, str(self.pcm()))
        self.drain()
        current = self.controller._item(self.first)
        old = copy.deepcopy(current)
        old.update(audio_id="old-audio", source_id="old-source", task_id="old-task")
        failure = {"failure_id": "old-pending", "project_id": self.pid, "speaker_id": self.speaker,
            "task_id": "old-task", "status": "pending", "remediable": True, "item": old}
        with patch("voicepack_ui.land_controller.read_manual_failures", return_value=[failure]), patch(
                "voicepack_ui.manual_export_support.open_manual_remedies") as opened:
            self.controller.open_manual(automatic=True)
            self.drain()
        opened.assert_not_called()
        self.assertNotIn("old-pending", self.controller._auto_remedy_seen)

    def test_non_generated_pending_source_message_does_not_claim_gsv_generation(self):
        self.controller.import_audio(self.first, str(self.pcm()))
        self.drain()
        self.page.expand_slot(self.first)
        self.drain()
        descriptor = self.page._descriptors[self.first]
        self.assertNotIn("GSV生成", descriptor["message"])

    def test_cancelled_source_is_not_forced_to_manual_but_explicit_later_entry_is_allowed(self):
        self.controller.import_audio(self.first, str(self.pcm()))
        self.drain()
        current = self.controller._item(self.first)
        self.controller._cancelled_tasks.add(current["task_id"])
        failure = {"failure_id": "current-pending", "project_id": self.pid, "speaker_id": self.speaker,
            "task_id": current["task_id"], "status": "pending", "remediable": True, "item": current}
        with patch("voicepack_ui.land_controller.read_manual_failures", return_value=[failure]), patch(
                "voicepack_ui.manual_export_support.open_manual_remedies") as opened:
            self.controller.open_manual(automatic=True)
            self.drain()
            opened.assert_not_called()
            self.controller.open_manual(self.first)
            self.drain()
            self.assertEqual(1, opened.call_count)


if __name__ == "__main__":
    unittest.main()
