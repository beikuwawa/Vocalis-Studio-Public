"""Visible-page/session UI contracts; the manager here never runs GPU work."""
from __future__ import annotations

import copy
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedWidget, QVBoxLayout, QWidget

from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest
from voicepack_ui.inference_session_controls import InferenceSessionControls


class SessionManager(QObject):
    session_changed = Signal(dict)

    def __init__(self):
        super().__init__()
        self.requests, self.visibility = [], []
        self.releases = 0
        self.state = {"state": "idle"}

    def session_snapshot(self):
        return copy.deepcopy(self.state)

    def request_prewarm(self, request, owner):
        self.requests.append((request, owner))
        self.change({"state": "warming", "phase": "参考文本前端", "pid": 123,
            "session_id": "test-session", "owner": owner, "elapsed_seconds": 1.2})
        return True

    def set_inference_page_visible(self, owner, visible):
        self.visibility.append((owner, visible))

    def release_inference_session(self):
        self.releases += 1
        self.change({"state": "released"})
        return True

    def change(self, state):
        self.state = state
        self.session_changed.emit(copy.deepcopy(state))


class Page(QWidget):
    settings_changed = Signal()

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self._loading = self._closed = False
        self.error = ""
        self.request = TaskRequest(TaskKind.INFERENCE, "project", Path("D:/验证 中文 项目"),
            "speaker", "v5turbo", {"ref_audio_path": "参考.wav",
                "sovits_export": "model.pth", "gpt_export": "model.ckpt"},
            {"text": "", "prompt_text": "准确参考文本。", "prompt_lang": "all_zh",
                "text_lang": "all_zh", "device": "cuda:0", "is_half": True,
                "sample_steps": 4, "cfg_rate": 0, "seed": 42},
            backend_bundle_id="official-v5-a3035089")
        self.controls = InferenceSessionControls(self, manager=manager,
            request_factory=self.make_request, changed=self.settings_changed, debounce_ms=15)
        QVBoxLayout(self).addWidget(self.controls)

    def make_request(self):
        if self.error:
            raise ValueError(self.error)
        return self.request


class InferenceSessionControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.slot_errors = []
        hook = patch.object(sys, "excepthook", side_effect=lambda _kind, value, _trace: self.slot_errors.append(str(value)))
        hook.start()
        self.addCleanup(hook.stop)
        self.addCleanup(lambda: self.assertEqual(self.slot_errors, []))
        self.manager = SessionManager()
        self.page = Page(self.manager)
        self.addCleanup(self.page.close)
        self.addCleanup(self.page.controls.suspend)

    def settle(self):
        QTest.qWait(40)
        self.app.processEvents()

    def test_only_visible_valid_page_warms_without_target_or_audio_task(self):
        self.page.settings_changed.emit()
        self.settle()
        self.assertFalse(self.manager.requests)
        self.page.show()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        request, owner = self.manager.requests[0]
        self.assertEqual(request.parameters["text"], "")
        self.assertEqual(request.expected_outputs, ())
        self.assertEqual(request.kind, TaskKind.INFERENCE)
        self.assertTrue(self.manager.visibility[-1][1])
        self.assertEqual(owner, self.page.controls.owner)
        self.assertIn("参考文本前端", self.page.controls.status.text())
        self.assertIn("会话运行 1.2秒", self.page.controls.status.text())

    def test_warming_clock_advances_latest_session_elapsed_without_new_event(self):
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=100.):
            self.manager.change({"state": "warming", "phase": "初始化语言前端", "elapsed_seconds": 10.})
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=103.5):
            self.page.controls._render_state()
        self.assertIn("会话运行 13.5秒", self.page.controls.status.text())
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=108.):
            self.manager.change({"state": "warming", "elapsed_seconds": 14.})
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=110.):
            self.page.controls._render_state()
        self.assertIn("会话运行 16.0秒", self.page.controls.status.text())
        self.assertEqual(self.page.controls._state["elapsed_seconds"], 14.)

    def test_missing_backend_clock_labels_only_current_warmup_fallback(self):
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=100.):
            self.manager.change({"state": "warming"})
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=102.5):
            self.page.controls._render_state()
        self.assertIn("预热 2.5秒", self.page.controls.status.text())
        self.assertNotIn("会话运行", self.page.controls.status.text())
        self.manager.change({"state": "ready"})
        self.assertNotIn("秒", self.page.controls.status.text())
        with patch("voicepack_ui.inference_session_controls.time.monotonic", return_value=200.):
            self.manager.change({"state": "warming"})
        self.assertIn("预热 0.0秒", self.page.controls.status.text())

    def test_ready_and_running_time_are_session_not_request_duration(self):
        for state in ("ready", "running"):
            with self.subTest(state=state):
                self.manager.change({"state": state, "elapsed_seconds": 44.5})
                self.assertIn("会话运行 44.5秒", self.page.controls.status.text())
                self.assertNotIn("预热 44.5秒", self.page.controls.status.text())

    def test_reenter_long_warmup_restarts_display_refresh_timer(self):
        self.page.show()
        self.settle()
        self.assertTrue(self.page.controls._elapsed.isActive())
        self.page.hide()
        self.assertFalse(self.page.controls._elapsed.isActive())
        self.page.show()
        self.app.processEvents()
        self.assertTrue(self.page.controls._elapsed.isActive())

    def test_invalid_reference_explains_gate_without_submitting(self):
        self.page.error = "参考音频不存在。"
        self.page.show()
        self.settle()
        self.assertFalse(self.manager.requests)
        self.assertIn(self.page.error, self.page.controls.status.text())
        self.page.error = ""
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)

    def test_setting_debounce_uses_latest_reference_once(self):
        self.page.show()
        for index in range(8):
            self.page.request = replace(self.page.request,
                parameters={**self.page.request.parameters, "prompt_text": "新参考%d。" % index})
            self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        self.assertEqual(self.manager.requests[0][0].parameters["prompt_text"], "新参考7。")

    def test_target_and_quality_edits_do_not_reinitialize_but_reference_does(self):
        self.page.show()
        self.settle()
        self.page.request = replace(self.page.request, parameters={**self.page.request.parameters,
            "text": "真正生成的新文本。", "seed": 19, "sample_steps": 32, "cfg_rate": 1.3})
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        self.page.request = replace(self.page.request, inputs={**self.page.request.inputs,
            "ref_audio_path": "另一条.wav"})
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 2)
        self.assertEqual(self.manager.requests[-1][0].parameters["sample_steps"], 32)

    def test_release_does_not_immediately_warm_again_but_reenter_does(self):
        self.page.show()
        self.settle()
        self.manager.change({"state": "ready", "session_id": "session", "elapsed_seconds": 44.5})
        self.assertTrue(self.page.controls.release_button.isEnabled())
        self.page.controls.release_button.click()
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(self.manager.releases, 1)
        self.assertEqual(len(self.manager.requests), 1)
        self.page.hide()
        self.settle()
        self.assertFalse(self.manager.visibility[-1][1])
        self.page.show()
        self.settle()
        self.assertEqual(len(self.manager.requests), 2)

    def test_explicit_generation_resets_release_without_an_extra_warm_request(self):
        self.page.show()
        self.settle()
        self.page.controls.release()
        self.page.controls.generation_started()
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        self.assertFalse(self.page.controls._suppressed)

    def test_failed_session_does_not_loop_when_same_settings_refresh(self):
        self.page.show()
        self.settle()
        self.manager.change({"state": "failed", "message": "模型预热失败：测试故障"})
        for _ in range(5):
            self.page.settings_changed.emit()
            self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        self.assertIn("测试故障", self.page.controls.status.text())
        self.assertFalse(self.page.controls.release_button.isEnabled())

    def test_running_request_cannot_be_released_by_the_page(self):
        self.page.show()
        self.settle()
        self.manager.change({"state": "running", "session_id": "session", "task_id": "task"})
        self.assertFalse(self.page.controls.release_button.isEnabled())

    def test_router_visibility_has_only_current_page_owner(self):
        stack = QStackedWidget()
        self.addCleanup(stack.close)
        second = Page(self.manager, stack)
        first = Page(self.manager, stack)
        stack.addWidget(first)
        stack.addWidget(second)
        stack.show()
        self.settle()
        self.assertEqual([entry[1] for entry in self.manager.requests], [first.controls.owner])
        stack.setCurrentWidget(second)
        self.settle()
        visible = {}
        for owner, value in self.manager.visibility:
            visible[owner] = value
        self.assertFalse(visible[first.controls.owner])
        self.assertTrue(visible[second.controls.owner])
        self.assertEqual(len(self.manager.requests), 2)

    def test_closed_page_cannot_restart_idle_timer_or_warm(self):
        self.page.show()
        self.settle()
        self.page._closed = True
        self.page.controls.suspend()
        self.page.settings_changed.emit()
        self.settle()
        self.assertEqual(len(self.manager.requests), 1)
        self.assertFalse(self.manager.visibility[-1][1])


class SharedReferenceRequestTests(unittest.TestCase):
    """Real UI request builders, with established metadata-only fixtures."""
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    from tests.test_audio_workspace import AudioWorkspaceTests as _Fixture
    setUp = _Fixture.setUp
    finish = _Fixture.finish
    models = _Fixture.models
    reference = _Fixture.reference

    def test_free_prewarm_uses_real_reference_without_a_target_task(self):
        from voicepack_ui.audio_workspace import AudioDraftError, AudioWorkspace
        self.models()
        page = AudioWorkspace(manager=self.manager)
        self.widgets.append(page)
        page.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        page.reference_edit.setText(str(self.reference()))
        page.prompt_edit.setPlainText("参考音频实际文本。")
        page.text_edit.clear()
        warm = page.reference_request()
        self.assertEqual(warm.parameters["text"], "")
        self.assertNotIn("items", warm.parameters)
        self.assertEqual(warm.inputs["ref_audio_path"], str(self.reference()))
        self.assertFalse([r for r in self.manager.records() if r.request.kind == TaskKind.INFERENCE])
        with self.assertRaises(AudioDraftError):
            page.request()

    def test_air_and_free_share_reference_validation_and_pair_mapping(self):
        from voicepack_ui.synthesis_settings import SynthesisSettingsPanel
        self.models()
        page = SynthesisSettingsPanel(manager=self.manager)
        self.widgets.append(page)
        page.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        page.reference_edit.setText(str(self.reference()))
        page.prompt_edit.setPlainText("参考音频实际文本。")
        warm = page.reference_request()
        actual = page.request_for_items([{"item_id": "trigger1", "text": "真实目标。"}])
        self.assertEqual(actual.inputs, warm.inputs)
        self.assertEqual(actual.gsv_version, warm.gsv_version)
        self.assertEqual(actual.backend_bundle_id, warm.backend_bundle_id)
        for key in warm.parameters.keys() - {"text"}:
            self.assertEqual(actual.parameters[key], warm.parameters[key], key)


if __name__ == "__main__":
    unittest.main()
