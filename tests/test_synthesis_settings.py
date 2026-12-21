"""Shared settings persistence/request/scroll contracts; no GPU work."""
import copy
import json
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QScrollArea, QPlainTextEdit, QWidget, QTableWidget, QTableWidgetItem, QVBoxLayout
from PySide6.QtTest import QSignalSpy

from tests import test_audio_workspace as fixtures
from tests import test_v5_workspace as v5_fixtures
from voicepack_ui.audio_workspace import AudioDraftError, AudioDraftStore, V5AudioDraftStore
from voicepack_ui.controls import ScrollSafeComboBox, ScrollSafeSpinBox, ScrollSafeDoubleSpinBox
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel
from voicepack_ui.gsv_task_contract import TaskKind, TaskStatus


class SynthesisSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = fixtures.AudioWorkspaceTests.setUp
    finish = fixtures.AudioWorkspaceTests.finish
    models = fixtures.AudioWorkspaceTests.models
    reference = fixtures.AudioWorkspaceTests.reference
    fill = fixtures.AudioWorkspaceTests.fill
    deploy_metadata_fixture = v5_fixtures.V5WorkspaceTests.deploy_metadata_fixture

    def panel(self, speaker=None):
        ui = SynthesisSettingsPanel(manager=self.manager)
        self.widgets.append(ui)
        ui.set_context(self.project, self.config, self.project_id, speaker or self.speakers[0], "v4")
        ui.reference_edit.setText(str(self.reference()))
        ui.prompt_edit.setPlainText("参考音频实际文本。")
        return ui

    def test_lightweight_panel_constructs_no_player_queue_or_execution_controls(self):
        with patch("voicepack_ui.audio_workspace.AudioPlayer", side_effect=AssertionError("hidden player")), patch(
                "voicepack_ui.audio_workspace.get_task_manager", side_effect=AssertionError("new queue")):
            ui = self.panel()
        self.assertFalse(hasattr(ui, "player"))
        self.assertFalse(hasattr(ui, "generate_button"))
        self.assertFalse(hasattr(ui, "_log_timer"))
        self.assertFalse(hasattr(ui, "result_combo"))
        self.assertEqual(len(ui.findChildren(QPlainTextEdit)), 2)
        self.assertFalse(ui.parameters_editor.toggle.isChecked())
        self.assertFalse(ui.parameters_editor.content.isVisible())
        self.assertIs(ui.manager, self.manager)

    def test_full_parameter_request_retains_trigger_and_context_snapshot(self):
        self.models()
        ui = self.panel()
        values = ui.parameters_editor.values()
        values.update(top_k=17, top_p=.82, temperature=.7, repetition_penalty=1.1, speed_factor=1.2,
                      text_split_method="cut5", batch_size=3, batch_threshold=.6, fragment_interval=.1,
                      split_bucket=False, parallel_infer=False, aux_ref_audio_paths=[str(self.reference())])
        ui.parameters_editor.set_values(values)
        ui.seed.setValue(4294967295)
        items = [{"item_id": "air.trigger.1", "index": 3, "text": "新的目标。", "row": {"trigger": "target"}}]
        context = {"revision": 7, "template": "fixed-air"}
        request = ui.request_for_items(items, context)
        for key, value in values.items():
            self.assertEqual(request.parameters[key], value, key)
        self.assertEqual(request.parameters["seed"], 4294967295)
        self.assertEqual(request.parameters["items"], items)
        self.assertEqual(request.parameters["air_context"], context)
        items[0]["text"] = "修改后的值"
        context["revision"] = 8
        self.assertEqual(request.parameters["items"][0]["text"], "新的目标。")
        self.assertEqual(request.parameters["air_context"]["revision"], 7)
        # Reference locking also discovers pre-existing training history.
        # Building a synthesis request must not submit a generation task.
        self.assertFalse([record for record in self.manager.records()
                          if record.request.kind == TaskKind.INFERENCE])

    def test_speaker_isolation_saved_and_reopened_with_all_parameters(self):
        self.models()
        ui = self.panel()
        ui.parameters_editor.controls["top_k"].setValue(23)
        ui.parameters_editor.controls["speed_factor"].setValue(1.4)
        ui.parameters_editor.aux_edit.setPlainText(str(self.reference()))
        self.assertTrue(ui.dirty)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1], "v4")
        self.assertEqual(ui.parameters_editor.controls["top_k"].value(), 5)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.assertEqual(ui.parameters_editor.controls["top_k"].value(), 23)
        self.assertAlmostEqual(ui.settings()["speed_factor"], 1.4)
        self.assertEqual(ui.settings()["aux_ref_audio_paths"], [str(self.reference())])
        self.assertTrue(ui.save_current())
        reopened = self.panel()
        self.assertEqual(reopened.settings()["top_k"], 23)
        self.assertAlmostEqual(reopened.settings()["speed_factor"], 1.4)

    def test_v5_defaults_profiles_and_reference_text_rules(self):
        self.deploy_metadata_fixture("v5turbo")
        self.deploy_metadata_fixture("v5dev")
        ui = self.panel()
        self.assertEqual(ui.steps.currentData(), 4)
        self.assertEqual(ui.cfg.value(), 0)
        ui.parameters_editor.controls["top_k"].setValue(13)
        ui.version_combo.setCurrentIndex(ui.version_combo.findData("v5dev"))
        self.assertEqual(ui.steps.currentData(), 32)
        self.assertAlmostEqual(ui.cfg.value(), 1.3)
        self.assertEqual(ui.parameters_editor.controls["top_k"].value(), 5)
        ui.parameters_editor.controls["top_k"].setValue(19)
        ui.version_combo.setCurrentIndex(ui.version_combo.findData("v5turbo"))
        self.assertEqual(ui.parameters_editor.controls["top_k"].value(), 13)
        self.assertTrue(ui.save_current())
        profiles, _ = ui.v5_store.load()
        self.assertEqual(profiles["profiles"]["v5dev"]["top_k"], 19)
        ui.prompt_edit.clear()
        self.assertIn("实际文本", ui.gate_reason())
        ui.parameters_editor.controls["ref_text_free"].setChecked(True)
        self.assertIn("不支持", ui.gate_reason())
        self.assertFalse(ui.parameters_editor.controls["ref_text_free"].isEnabled())

    def test_supported_reference_free_mode_and_cpu_precision_gate(self):
        self.models()
        ui = self.panel()
        ui.version_combo.setCurrentIndex(ui.version_combo.findData("v2ProPlus"))
        self.assertTrue(ui.parameters_editor.controls["ref_text_free"].isEnabled())
        ui.parameters_editor.controls["ref_text_free"].setChecked(True)
        ui.prompt_edit.clear()
        selected = [{"path": "sovits", "run_path": "run-sovits", "dataset_id": "dataset"},
                    {"path": "gpt", "run_path": "run-gpt"}]
        with patch.object(ui, "selected_models", return_value=selected):
            self.assertEqual(ui.gate_reason(), "")
            self.assertTrue(ui.request_for_items([{"item_id": "trigger1", "text": "目标文本"}]).parameters["ref_text_free"])
            device = ui.parameters_editor.device_controls.mode_combo
            device.setCurrentIndex(device.findData("cpu"))
            self.assertEqual(ui.gate_reason(), "")
            self.assertTrue(ui.parameters_editor.controls["is_half"].isChecked())
            self.assertFalse(ui.request_for_items([{"item_id": "trigger1", "text": "目标文本"}]).parameters["is_half"])

    def test_numeric_wheel_keeps_value_and_scrolls_parent_even_focused(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setMinimumHeight(2200)
        scroll.setWidget(content)
        controls = [ScrollSafeSpinBox(content), ScrollSafeDoubleSpinBox(content)]
        for index, control in enumerate(controls):
            control.setGeometry(20, 30 + index * 60, 160, 40)
            control.setRange(0, 100)
            control.setValue(42)
        scroll.resize(420, 400)
        scroll.show()
        self.addCleanup(scroll.close)
        self.app.processEvents()
        for control in controls:
            for focused in (False, True):
                control.setFocus() if focused else control.clearFocus()
                scroll.verticalScrollBar().setValue(100)
                before = control.value()
                spy = QSignalSpy(control.valueChanged)
                position = QPointF(control.rect().center())
                global_position = QPointF(control.mapToGlobal(control.rect().center()))
                event = QWheelEvent(position, global_position, QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(control, event)
                self.assertEqual(control.value(), before)
                self.assertEqual(spy.count(), 0)
                self.assertGreater(scroll.verticalScrollBar().value(), 100)
                scroll.verticalScrollBar().setValue(100)
                pixel = QWheelEvent(position, global_position, QPoint(0, -36), QPoint(), Qt.MouseButton.NoButton,
                                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
                QApplication.sendEvent(control, pixel)
                self.assertEqual(control.value(), before)
                self.assertGreater(scroll.verticalScrollBar().value(), 100)

    def test_save_conflict_preserves_live_edit(self):
        self.models()
        ui = self.panel()
        self.assertTrue(ui.save_current())
        other = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        values, revision = other.load()
        values["top_k"] = 31
        other.save(values, revision)
        ui.parameters_editor.controls["top_k"].setValue(22)
        with patch("voicepack_ui.audio_workspace.QMessageBox.warning"):
            self.assertFalse(ui.save_current())
        self.assertTrue(ui.dirty)
        self.assertEqual(ui.settings()["top_k"], 22)
        self.assertEqual(other.load()[0]["top_k"], 31)
        # Avoid repeatedly presenting the intentional conflict in cleanup.
        ui.dirty = False

    def test_paused_cancelled_and_interrupted_successes_use_manager_validation(self):
        self.deploy_metadata_fixture()
        ui = fixtures.AudioWorkspaceTests.workspace(self)
        record, audio = v5_fixtures.V5WorkspaceTests.result(self, ui)
        record.result_data["items"][1]["status"] = "pending"
        verified = dict(record.result_data["items"][0], validated=True)
        for status in (TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED, TaskStatus.FAILED):
            record.status = status
            with patch.object(self.manager, "inference_success_items", return_value=[verified]) as validate:
                ui._display_task()
                self.assertEqual(ui.player.audio_path, audio)
                self.assertEqual(ui.result_combo.count(), 1)
                self.assertFalse(ui.retry_failed_button.isEnabled(), '历史多条任务不再从制作页批量重试')
                validate.assert_called_with(record.task_id)
            with patch.object(self.manager, "inference_success_items", return_value=[]):
                ui._display_task()
                self.assertEqual(ui.result_combo.count(), 0)
                self.assertIsNone(ui.player.audio_path)
        record.result_data["speaker_id"] = self.speakers[1]
        with patch.object(self.manager, "inference_success_items", return_value=[verified]):
            ui._display_task()
            self.assertEqual(ui.result_combo.count(), 0)
            self.assertFalse(ui.retry_failed_button.isEnabled())

    def test_closed_shared_panel_ignores_task_events(self):
        ui = self.panel()
        ui.dirty = False
        self.assertTrue(ui.shutdown())
        with patch.object(self.manager, "get", side_effect=AssertionError("closed settings panel")):
            ui._record_changed("unrelated-task")

    def test_toolbar_wheels_route_to_explicit_sibling_table(self):
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        table = QTableWidget(90, 1)
        for row in range(90):
            table.setItem(row, 0, QTableWidgetItem(str(row)))
        controls = [ScrollSafeComboBox(), ScrollSafeSpinBox(), ScrollSafeDoubleSpinBox()]
        controls[0].addItems(["第一项", "第二项", "第三项"])
        for control in controls:
            control.wheel_scroll_area = table
            layout.addWidget(control)
        layout.addWidget(table)
        wrapper.resize(420, 400)
        wrapper.show()
        self.addCleanup(wrapper.close)
        self.app.processEvents()
        for control in controls:
            for focused in (False, True):
                control.setFocus() if focused else control.clearFocus()
                table.verticalScrollBar().setValue(2)
                before = control.currentIndex() if isinstance(control, ScrollSafeComboBox) else control.value()
                event = QWheelEvent(QPointF(control.rect().center()), QPointF(control.mapToGlobal(control.rect().center())),
                    QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(control, event)
                self.assertEqual(control.currentIndex() if isinstance(control, ScrollSafeComboBox) else control.value(), before)
                self.assertGreater(table.verticalScrollBar().value(), 2)

    def test_fixed_chinese_language_survives_profile_switch_and_requests(self):
        self.models()
        ui = self.panel()
        ui.text_language.setCurrentIndex(ui.text_language.findData("en"))
        ui.lock_target_language("all_zh")
        self.assertEqual(ui.settings()["text_lang"], "all_zh")
        self.assertFalse(ui.text_language.isEnabled())
        self.assertEqual(ui.request_for_items([{"item_id": "trigger1", "text": "新的短句"}]).parameters["text_lang"], "all_zh")
        self.assertTrue(ui.save_current())
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1], "v4")
        self.assertEqual(ui.text_language.currentData(), "all_zh")
        self.assertFalse(ui.text_language.isEnabled())
        ui.lock_target_language(None)
        self.assertTrue(ui.text_language.isEnabled())

    def test_clean_shared_panel_refreshes_free_draft_without_shutdown_overwrite(self):
        self.models()
        panel = self.panel()
        self.assertTrue(panel.save_current())
        free = fixtures.AudioWorkspaceTests.workspace(self)
        free.prompt_edit.setPlainText("自由页面已保存的参考文字。")
        free.text_edit.setPlainText("只属于自由合成页面的目标文字。")
        free.parameters_editor.controls["top_k"].setValue(29)
        self.assertTrue(free.save_current())
        path = free.store.path
        original = path.read_bytes()
        self.assertFalse(panel.dirty)
        panel.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.assertEqual(panel.prompt_edit.toPlainText(), "自由页面已保存的参考文字。")
        self.assertEqual(panel.settings()["top_k"], 29)
        self.assertEqual(panel._revision, free._revision)
        self.assertEqual(panel.settings()["text"], "只属于自由合成页面的目标文字。")
        self.assertTrue(panel.save_current())
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(panel.shutdown())
        self.assertEqual(path.read_bytes(), original)
        # Reactivating a clean free page also reloads a shared-page edit.
        panel.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        panel.parameters_editor.controls["top_k"].setValue(33)
        self.assertTrue(panel.save_current())
        free.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.assertEqual(free.settings()["top_k"], 33)
        self.assertEqual(free.text_edit.toPlainText(), "只属于自由合成页面的目标文字。")

    def test_dirty_shared_panel_preserves_input_and_revision_conflict(self):
        self.models()
        panel = self.panel()
        self.assertTrue(panel.save_current())
        free = fixtures.AudioWorkspaceTests.workspace(self)
        panel.prompt_edit.setPlainText("尚未保存的当前输入。")
        free.prompt_edit.setPlainText("另一个页面刚保存的内容。")
        self.assertTrue(free.save_current())
        panel.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.assertEqual(panel.prompt_edit.toPlainText(), "尚未保存的当前输入。")
        with patch("voicepack_ui.audio_workspace.QMessageBox.warning"):
            self.assertFalse(panel.save_current())
        self.assertTrue(panel.dirty)
        self.assertEqual(panel.prompt_edit.toPlainText(), "尚未保存的当前输入。")
        self.assertEqual(free.store.load()[0]["prompt_text"], "另一个页面刚保存的内容。")
        panel.dirty = False

    def test_clean_v5_profile_refreshes_from_other_page_without_extra_write(self):
        self.deploy_metadata_fixture()
        panel = self.panel()
        self.assertEqual(panel._current_version, "v5turbo")
        self.assertTrue(panel.save_current())
        free = fixtures.AudioWorkspaceTests.workspace(self)
        free.prompt_edit.setPlainText("已保存的Turbo参考。")
        free.parameters_editor.controls["speed_factor"].setValue(1.6)
        self.assertTrue(free.save_current())
        before = free.v5_store.path.read_bytes()
        self.assertFalse(panel.dirty)
        # Explicit save on an unedited stale view refreshes rather than CAS-writing it.
        self.assertTrue(panel.save_current())
        self.assertEqual(panel.prompt_edit.toPlainText(), "已保存的Turbo参考。")
        self.assertAlmostEqual(panel.settings()["speed_factor"], 1.6)
        self.assertEqual(panel._v5_revision, free._v5_revision)
        self.assertEqual(free.v5_store.path.read_bytes(), before)
