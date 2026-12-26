"""Project persistence and UI integration; fixtures do not claim acoustic quality."""
import copy
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from voicepack_backend.export_settings import (ExportSettingsStore, export_defaults,
    export_directory, resolve_export_root, processing_hash)
from voicepack_backend.storage import write_json, file_hash
from voicepack_ui.export_controls import ExportSettingsPanel, confirm_export_targets, reference_protected_paths


class ExportSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="导出 设置 space ")
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)
        self.config = {"category": "air", "language": "zh"}
        self.panels = []
        self.addCleanup(self._close)

    def _close(self):
        for panel in self.panels:
            panel.flush()
            panel.pool.waitForDone(5000)
            panel.close()

    def panel(self):
        panel = ExportSettingsPanel()
        self.panels.append(panel)
        panel.set_context(self.project, self.config)
        self.assertTrue(panel.flush())
        panel.show()
        self.app.processEvents()
        return panel

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertTrue(predicate())

    def test_defaults_root_and_existing_project_are_compatible(self):
        original = {"schema_version": 1, "name": "原项目"}
        write_json(self.project / "project.json", original)
        before = (self.project / "project.json").read_bytes()
        settings, revision = ExportSettingsStore(self.project).ensure()
        self.assertEqual(settings, export_defaults())
        self.assertEqual(revision, 1)
        self.assertTrue((self.project / "exports").is_dir())
        self.assertEqual((self.project / "project.json").read_bytes(), before)
        self.assertEqual(ExportSettingsStore(self.project).load(), (settings, revision))

    def test_shared_project_settings_and_conflict_keep_original(self):
        first, second = ExportSettingsStore(self.project), ExportSettingsStore(self.project)
        settings, revision = first.ensure()
        settings["sample_rate"] = 44100
        next_revision = first.save(settings, revision)
        self.assertEqual(second.load(), (settings, next_revision))
        with self.assertRaisesRegex(ValueError, "另一窗口"):
            second.save({**settings, "sample_rate": 16000}, revision)
        self.assertEqual(first.load(), (settings, next_revision))

    def test_known_routes_preserve_task_and_trigger_names(self):
        settings = export_defaults()
        self.assertEqual(export_directory(self.project, self.config, settings, language="all_zh", air=True),
                         self.project / "exports/air/zh")
        self.assertEqual(export_directory(self.project, {"category": "land"}, settings, language="all_ja", task_id="whole_task_id"),
                         self.project / "exports/land/jp/free/whole_task_id")
        settings["export_root"] = "输出 空格"
        self.assertEqual(resolve_export_root(self.project, settings), self.project / "输出 空格")
        with self.assertRaises(ValueError):
            resolve_export_root(self.project, {**settings, "export_root": "../outside"})

    def test_panel_disables_retained_loudness_and_reopens(self):
        panel = self.panel()
        self.assertFalse(panel.toggle.icon().isNull())
        panel.toggle.setChecked(True)
        self.assertFalse(panel.toggle.icon().isNull())
        self.assertIn("48000 Hz", panel.toggle.text())
        self.assertIn("PCM16", panel.toggle.text())
        panel.rate.setCurrentIndex(panel.rate.findData(None))
        self.assertIn("源采样率", panel.toggle.text())
        panel.encoding.setCurrentIndex(panel.encoding.findData("pcm_s24le"))
        self.assertIn("PCM24", panel.toggle.text())
        panel.loudness.setChecked(False)
        self.assertFalse(panel.target.isEnabled())
        self.assertEqual(panel.target.value(), -10)
        self.assertEqual(panel.peak.value(), -1)
        self.assertIn("关闭", panel.processing_toggle.text())
        panel.channels.setCurrentIndex(panel.channels.findData(2))
        self.assertTrue(panel.flush())
        reopened = self.panel()
        self.assertFalse(reopened.loudness.isChecked())
        self.assertIsNone(reopened.rate.currentData())
        self.assertEqual(reopened.encoding.currentData(), "pcm_s24le")
        self.assertEqual(reopened.channels.currentData(), 2)

    def test_two_panels_refresh_shared_preference_and_root_does_not_invalidate_cache(self):
        first, second = self.panel(), self.panel()
        first.rate.setCurrentIndex(first.rate.findData(32000))
        self.assertTrue(first.flush())
        self.wait(lambda: second.rate.currentData() == 32000)
        original = second.values()
        self.assertEqual(processing_hash(original), processing_hash({**original, "export_root": "another root"}))

    def test_closed_panel_stops_shared_reload_and_reopens_with_saved_settings(self):
        first, second = self.panel(), self.panel()
        self.assertTrue(first.shutdown())
        token = first._token
        second.target.setValue(-17)
        self.assertTrue(second.flush())
        self.app.processEvents()
        self.assertEqual(first._token, token)
        self.assertFalse(first._pending)
        self.assertFalse(first._bus_connected)
        first.set_context(self.project, self.config)
        self.assertTrue(first.flush())
        self.assertTrue(first._bus_connected)
        self.assertFalse(first._closed)
        self.assertEqual(first.target.value(), -17)

    def test_playback_control_does_not_retain_itself_through_signal_closure(self):
        import gc
        import weakref
        from voicepack_ui.export_controls import ExportPlaybackControls
        controls = ExportPlaybackControls()
        reference = weakref.ref(controls)
        del controls
        gc.collect()
        self.assertIsNone(reference())

    def test_initial_load_disables_edits_and_preserves_existing_fields(self):
        store = ExportSettingsStore(self.project)
        settings, revision = store.ensure()
        settings.update(sample_rate=44100, channels=2, export_root="已有 输出")
        store.save(settings, revision)
        panel = ExportSettingsPanel()
        self.panels.append(panel)
        panel.set_context(self.project, self.config)
        self.assertFalse(panel.details.isEnabled())
        self.assertTrue(panel.flush())
        self.assertEqual(panel.values(), settings)
        self.assertTrue(panel.details.isEnabled())

    def test_custom_project_language_defers_route_without_unsaved_state(self):
        self.config["language"] = "自定义语种"
        panel = self.panel()
        self.assertFalse(panel.dirty)
        self.assertFalse(panel._error)
        self.assertIn("实际生成请求", panel.status.text())
        self.assertEqual(panel.snapshot(), export_defaults())
        self.assertEqual(panel.directory(language="all_zh", air=True), self.project / "exports/air/zh")
        self.assertEqual(self.config["language"], "自定义语种")

    def test_initial_invalid_configuration_blocks_export_not_closing(self):
        path = self.project / "export_settings.json"
        path.write_text("broken settings fixture", encoding="utf-8")
        before = path.read_bytes()
        panel = self.panel()
        self.assertFalse(panel.dirty)
        self.assertIn("暂不可用", panel.status.text())
        with self.assertRaises(ValueError):
            panel.snapshot()
        self.assertEqual(path.read_bytes(), before)

    def test_initial_unwritable_root_retains_settings_and_can_change_root(self):
        saved, revision = ExportSettingsStore(self.project).ensure()
        saved["export_root"] = "原目录"
        ExportSettingsStore(self.project).save(saved, revision)
        with patch.object(ExportSettingsStore, "ensure", side_effect=PermissionError("旧目录不可写测试")):
            panel = self.panel()
        self.assertFalse(panel.dirty)
        self.assertEqual(panel.values(), saved)
        with self.assertRaisesRegex(ValueError, "不可写"):
            panel.snapshot()
        new_root = self.project / "新的 目录"
        with patch("voicepack_ui.export_controls.QFileDialog.getExistingDirectory", return_value=str(new_root)):
            panel._change_root()
        self.assertTrue(panel.flush())
        self.assertEqual(panel.snapshot()["export_root"], "新的 目录")
        self.assertTrue(new_root.is_dir())

    def test_program_and_user_resource_roots_are_rejected(self):
        from voicepack_backend.tool_paths import get_tool_paths
        for path in (get_tool_paths().tool_dir, get_tool_paths().app_root / "voicepack_ui",
                     get_tool_paths().app_root / ".venv", get_tool_paths().app_root / "packaging",
                     self.project / "audio_processing", self.project / "tool", self.project / "speakers/one/tasks"):
            if "speakers" in path.parts:
                (self.project / "speakers/one").mkdir(parents=True, exist_ok=True)
            with self.assertRaises(ValueError):
                resolve_export_root(self.project, {**export_defaults(), "export_root": str(path)})

    def test_focused_controls_ignore_wheel_changes(self):
        panel = self.panel()
        for control in (panel.rate, panel.channels, panel.target, panel.tolerance, panel.peak):
            control.setFocus()
            before = panel.values()
            event = QWheelEvent(QPointF(4, 4), QPointF(control.mapToGlobal(QPoint(4, 4))), QPoint(), QPoint(0, -120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(control, event)
            self.assertEqual(panel.values(), before)

    def test_save_failure_preserves_inputs_and_existing_configuration(self):
        panel = self.panel()
        original = (self.project / "export_settings.json").read_bytes()
        with patch.object(panel.store, "save", side_effect=PermissionError("不可写测试")):
            panel.target.setValue(-15)
            self.assertFalse(panel.flush())
        self.assertEqual(panel.target.value(), -15)
        self.assertIn("不可写", panel.status.text())
        self.assertEqual((self.project / "export_settings.json").read_bytes(), original)

    def test_no_conflict_identity_collection_does_not_open_directory_dialog(self):
        directory = self.project / "exports/air/zh"
        directory.mkdir(parents=True)
        with patch("voicepack_ui.export_controls.QFileDialog.getExistingDirectory", side_effect=AssertionError("正常导出不得选目录")):
            expected, replace = confirm_export_targets(None, directory, [{"filename": "vws_low.wav"}])
        self.assertEqual(expected, {str(directory / "vws_low.wav"): None})
        self.assertFalse(replace)

    def test_reference_protection_includes_external_originals_and_auxiliary_copies(self):
        from types import SimpleNamespace
        paths = [self.project / name for name in ("original.wav", "task.wav", "original aux.wav", "task aux.wav", "current.wav")]
        request = SimpleNamespace(inputs={"ref_audio_path": str(paths[1]), "source_ref_audio_path": str(paths[0]),
            "source_aux_ref_audio_paths": [str(paths[2])], "aux_ref_audio_hashes": [{"path": str(paths[3])}]},
            parameters={"aux_ref_audio_paths": [str(paths[3])]})
        protected = reference_protected_paths(request, {"ref_audio_path": str(paths[4]), "aux_ref_audio_paths": [str(paths[2])]})
        self.assertEqual(set(protected), {str(path) for path in paths})


class ExportPageIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # Existing metadata fixtures provide the actual task manager/page APIs.
        import tests.test_air_workspace as fixtures
        self.fixture = fixtures.AirWorkspaceTests("runTest")
        self.fixture.app = self.app
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_air_submission_uses_saved_route_and_frozen_settings_no_picker(self):
        fixture = self.fixture
        ui = fixture.imported(fixture.workspace())
        fixture.audio_fixture(ui)
        panel = ui.export_settings_panel
        self.assertTrue(panel.flush())
        self.assertEqual(panel.rate.currentData(), 48000)
        panel.rate.setCurrentIndex(panel.rate.findData(None))
        self.assertTrue(panel.flush())
        self.assertIsNone(ExportSettingsStore(fixture.project).load()[0]['sample_rate'])
        captured = []
        with patch.object(ui.exporter, "start", side_effect=lambda args: captured.append(copy.deepcopy(args)) or "captured"), \
             patch("voicepack_ui.air_workspace.QFileDialog.getExistingDirectory", side_effect=AssertionError("正常导出不得选目录")):
            ui.export_rows(ids=["vws_ahead"])
        self.assertEqual(len(captured), 1)
        self.assertEqual(Path(captured[0]["destination"]), fixture.project / "exports/air/zh")
        self.assertIsNone(captured[0]["settings"]["sample_rate"])
        self.assertEqual(captured[0]["items"][0]["filename"], "vws_ahead.wav")
        ui.export_settings_panel.target.setValue(-18)
        self.assertEqual(captured[0]["settings"]["target_lufs"], -10)
        ui._export_id = ""

    def test_settings_changed_during_confirmation_do_not_retarget_frozen_export(self):
        fixture = self.fixture
        ui = fixture.imported(fixture.workspace())
        fixture.audio_fixture(ui)
        self.assertTrue(ui.export_settings_panel.flush())
        prepared = patch.object(ui, '_prepared_record', side_effect=lambda item: dict(state='ready', audio_path=item['audio_path']))
        prepared.start()
        self.addCleanup(prepared.stop)
        captured = []
        def confirmation(parent, destination, items):
            ui.export_settings_panel._values["export_root"] = "后续 导出"
            ui.export_settings_panel.target.setValue(-18)
            return {}, False
        with patch("voicepack_ui.air_workspace.confirm_export_targets", side_effect=confirmation), \
             patch.object(ui.exporter, "start", side_effect=lambda args: captured.append(copy.deepcopy(args)) or "frozen-root"):
            ui.export_rows(ids=["vws_ahead"])
        self.assertEqual(Path(captured[0]["destination"]), fixture.project / "exports/air/zh")
        self.assertEqual(captured[0]["settings"]["export_root"], "exports")
        self.assertEqual(captured[0]["settings"]["target_lufs"], -10)
        ui._export_id = ""

    def test_current_export_keeps_confirmed_track_after_future_sound_settings_change(self):
        fixture = self.fixture
        ui = fixture.imported(fixture.workspace())
        path = fixture.audio_fixture(ui)
        self.assertTrue(ui.export_settings_panel.flush())
        row = ui._rows()[0]
        item = ui._audio_item(row)
        export = fixture.project / "exports/air/zh/vws_ahead.wav"
        export.parent.mkdir(parents=True, exist_ok=True)
        export.write_bytes(path.read_bytes())
        from voicepack_backend.audio_export import _register_export, item_export_key
        from voicepack_backend.audio_processing import processing_identity
        key = item_export_key(item)
        ready = ui._prepared_record(item)
        ui._prepared_record = lambda _: copy.deepcopy(ready)
        record = {"audio_path": str(export), "export_sha256": file_hash(export),
            "preparation_id": ready['preparation_id'],
            "track_id": ready['track_id'], "edit_revision": ready['edit_revision'],
            "source_track_sha256": ready['export_sha256'],
            "delivery_specification": {'sample_rate': ready['sample_rate'], 'channels': ready['channels']},
            "source_sha256": item["sha256"], "audio_id": item["audio_id"],
            "text_revision": item.get("text_revision"), "settings_hash": processing_hash(ui.export_settings_panel.values()),
            "processing_identity": processing_identity()}
        _register_export(fixture.project, [dict(record, export_key=key)])
        ui._playback_trigger = row["trigger_id"]
        ui._playback_modes[key] = "export"
        ui._bind_playback(row)
        self.assertEqual(ui.player.audio_path, export)
        self.assertFalse(hasattr(ui.playback_controls, 'source'))
        self.assertEqual(ui.playback_controls.set_source('export'), 'prepared')
        ui.export_settings_panel.target.setValue(-18)
        self.assertEqual(ui.player.audio_path, export)
        self.assertNotIn("待更新", ui.playback_controls.status.text())
        ui._set_playback_source("editing")
        self.assertEqual(ui.player.audio_path, export)
        self.assertEqual(ui.playback_controls.set_source('editing'), 'prepared')
        self.assertEqual(export.read_bytes(), path.read_bytes())

    def test_export_cancel_remains_available_without_active_gsv_task(self):
        import threading
        fixture = self.fixture
        ui = fixture.workspace()
        cancellation = threading.Event()
        ui._export_id = "cancel-export-fixture"
        ui.exporter.pending[ui._export_id] = cancellation
        ui._refresh_task()
        self.assertTrue(ui.cancel.isEnabled())
        ui.cancel_task()
        self.assertTrue(cancellation.is_set())
        ui.exporter.pending.pop(ui._export_id)
        ui._export_id = ""

    def test_shutdown_flushes_changes_before_debounce_without_training_save(self):
        fixture = self.fixture
        ui = fixture.workspace()
        self.assertTrue(ui.export_settings_panel.flush())
        ui.export_settings_panel.target.setValue(-19)
        self.assertTrue(ui.dirty)
        self.assertTrue(ui.shutdown())
        self.assertEqual(ExportSettingsStore(fixture.project).load()[0]["target_lufs"], -19)

    def test_air_shutdown_settles_read_callbacks_and_reopen_restores_player(self):
        fixture = self.fixture
        ui = fixture.imported(fixture.workspace())
        from PySide6.QtCore import QTimer
        import threading
        released = threading.Event()
        callbacks = []
        ui._job(lambda: released.wait(1), lambda value: callbacks.append(ui._closed))
        QTimer.singleShot(20, released.set)
        original_player = ui.player
        self.assertTrue(ui.shutdown())
        self.assertFalse(any(callbacks), "回调不得更新已关闭页面")
        self.assertFalse(ui._jobs)
        self.assertEqual(ui.io_pool.activeThreadCount(), 0)
        self.assertEqual(ui.wave_pool.activeThreadCount(), 0)
        self.assertFalse(ui._page_signals_connected)
        self.assertTrue(original_player.closed)
        ui.set_context(fixture.project, fixture.config, fixture.project_id, fixture.speakers[0], "v5turbo")
        fixture.wait(lambda: bool(ui.store) and not ui._jobs)
        self.assertTrue(ui._page_signals_connected)
        self.assertFalse(ui._closed)
        self.assertIsNot(ui.player, original_player)
        self.assertFalse(ui.player.closed)
        self.assertTrue(ui.export_settings_panel.flush())
        self.assertFalse(ui.export_settings_panel._closed)

    def test_free_export_uses_request_language_full_task_id_and_numbered_name(self):
        import tests.test_audio_workspace as fixtures
        from voicepack_ui.gsv_task_contract import TaskStatus
        fixture = fixtures.AudioWorkspaceTests("runTest")
        fixture.app = self.app
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.models()
        ui = fixture.workspace()
        fixture.fill(ui)
        ui.generate()
        record = fixture.manager.get(ui._task_id)
        source = record.task_dir / "fixture.wav"
        source.write_bytes(fixture.reference().read_bytes())
        record.status = TaskStatus.SUCCEEDED
        record.result_data = {"verified_synthesis": True, "items": [
            {"item_id": "one", "status": "succeeded", "audio_path": str(source),
             "sha256": file_hash(source), "text": "测试夹具"}]}
        ui._display_task()
        self.assertTrue(ui.export_settings_panel.flush())
        prepared = patch.object(ui, '_prepared_record', side_effect=lambda item: dict(state='ready', audio_path=item['audio_path']))
        prepared.start()
        self.addCleanup(prepared.stop)
        captured = []
        with patch.object(ui.export_coordinator, "start", side_effect=lambda value: captured.append(copy.deepcopy(value)) or "free-captured"), \
             patch("voicepack_ui.audio_workspace.QFileDialog.getExistingDirectory", side_effect=AssertionError("正常导出不得选目录")):
            ui.export_audio()
        self.assertEqual(Path(captured[0]["destination"]), fixture.project / "exports/air/zh/free" / record.task_id)
        self.assertEqual(captured[0]["items"][0]["filename"], "0001.wav")
        self.assertIsNone(captured[0]["settings"]["sample_rate"])
        ui._export_id = ""


if __name__ == "__main__":
    unittest.main()
