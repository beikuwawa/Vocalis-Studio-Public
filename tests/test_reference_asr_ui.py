"""Draft-bound ASR UI tests; mocked completion is never a real recognition claim."""
import copy
import time
from types import SimpleNamespace
import unittest

from PySide6.QtWidgets import QMessageBox
from unittest.mock import patch

from tests import test_reference_cards_ui as fixture
from voicepack_ui.gsv_task_contract import TaskStatus


class Queue(fixture.Manager):
    def get(self, identifier):
        return next((row for row in self.rows if row.task_id == identifier), None)

    def submit(self, request, **kwargs):
        identifier = f"reference{len(self.submissions):023d}"
        self.submissions.append((copy.deepcopy(request), copy.deepcopy(kwargs)))
        self.rows.append(SimpleNamespace(task_id=identifier, request=request,
            status=TaskStatus.QUEUED, result_data={}, error="", message="等待识别"))
        self.record_changed.emit(identifier)
        return identifier

    def cancel(self, identifier):
        row = self.get(identifier)
        row.status = TaskStatus.CANCELLED
        row.message = "已取消测试任务"
        self.record_changed.emit(identifier)


class ReferenceAsrUiTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ReferenceCardUiTests.setUpClass.__func__)
    tearDown = fixture.ReferenceCardUiTests.tearDown
    reference = fixture.ReferenceCardUiTests.reference
    library = fixture.ReferenceCardUiTests.library
    dialog = fixture.ReferenceCardUiTests.dialog

    def setUp(self):
        fixture.ReferenceCardUiTests.setUp(self)
        self.manager = Queue()

    def wait(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            # Yield Python's GIL to the shared QRunnable I/O worker. Repeated
            # QTest.qWait calls alone can starve a Python worker in a test loop.
            time.sleep(.005)
        self.assertTrue(condition(), "asynchronous reference ASR UI did not settle")

    def editor(self, text="原有手动文本"):
        dialog = self.dialog()
        dialog.new_card({})
        dialog.name_edit.setText("平静")
        dialog.audio_edit.setText(str(self.reference()))
        dialog.text_edit.setPlainText(text)
        self.wait(lambda: dialog.audio_validation_state()[0] is True)
        self.wait(lambda: dialog.asr_button.isEnabled())
        return dialog

    def start(self, dialog):
        dialog.asr_button.click()
        self.wait(lambda: bool(dialog.asr_controller.task_id))
        return self.manager.get(dialog.asr_controller.task_id)

    def finish(self, row, text="新的识别文本", status=TaskStatus.SUCCEEDED):
        row.status = status
        row.result_data = {"text": text, "language": "zh", "validated": True}
        row.error = "测试识别失败" if status == TaskStatus.FAILED else ""
        self.manager.record_changed.emit(row.task_id)

    def test_selection_never_submits_and_manual_save_does_not_require_asr(self):
        dialog = self.editor()
        self.assertEqual(self.manager.submissions, [])
        dialog.save_card()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(len(self.library().load()["cards"]), 1)
        self.assertEqual(self.manager.submissions, [])

    def test_empty_unchanged_text_receives_candidate_without_saving_card(self):
        dialog = self.editor("")
        row = self.start(dialog)
        self.finish(row)
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertEqual(dialog.text_edit.toPlainText(), "新的识别文本")
        self.assertTrue(dialog.dirty)
        self.assertFalse(self.library().path.exists())

    def test_existing_text_requires_explicit_candidate_use(self):
        dialog = self.editor()
        row = self.start(dialog)
        self.finish(row)
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertEqual(dialog.text_edit.toPlainText(), "原有手动文本")
        self.assertFalse(dialog.asr_controller.candidate_widget.isHidden())
        dialog.asr_controller.use_candidate()
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertEqual(dialog.text_edit.toPlainText(), "新的识别文本")
        self.assertFalse(self.library().path.exists())

    def test_manual_edit_or_audio_change_cancels_and_ignores_late_result(self):
        for change in ("text", "audio"):
            with self.subTest(change=change):
                dialog = self.editor()
                row = self.start(dialog)
                if change == "text":
                    dialog.text_edit.setPlainText("更新后的手动文本")
                else:
                    dialog.audio_edit.setText(str(self.reference("另一个 音频.wav")))
                expected = dialog.text_edit.toPlainText()
                self.assertEqual(row.status, TaskStatus.CANCELLED)
                self.finish(row)
                self.assertEqual(dialog.text_edit.toPlainText(), expected)
                self.assertTrue(dialog.asr_controller.candidate_widget.isHidden())

    def test_leaving_page_and_switching_object_invalidates_result(self):
        dialog = self.editor()
        row = self.start(dialog)
        with patch.object(dialog, "_navigation_choice", return_value=QMessageBox.StandardButton.Discard):
            dialog.back_to_library()
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(row.status, TaskStatus.CANCELLED)
        dialog.new_card({"prompt_text": "另一个草稿"})
        self.finish(row)
        self.assertEqual(dialog.text_edit.toPlainText(), "另一个草稿")

    def test_failure_keeps_text_and_retry_creates_new_task(self):
        dialog = self.editor()
        first = self.start(dialog)
        self.finish(first, status=TaskStatus.FAILED)
        self.assertEqual(dialog.text_edit.toPlainText(), "原有手动文本")
        self.assertIn("失败", dialog.asr_status.text())
        second = self.start(dialog)
        self.assertNotEqual(first.task_id, second.task_id)

    def test_same_path_audio_replaced_during_asr_does_not_fill_empty_text(self):
        dialog = self.editor("")
        row = self.start(dialog)
        # Real filesystem mutation, no path-change signal. The simulated engine
        # still completes its frozen old input, as a real worker would.
        from pathlib import Path
        Path(dialog.audio_edit.text()).write_bytes(b"changed audio")
        self.finish(row)
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertEqual(dialog.text_edit.toPlainText(), "")
        self.assertTrue(dialog.asr_controller.candidate_widget.isHidden())
        self.assertIn("SHA-256", dialog.asr_status.text())

    def test_same_path_audio_replaced_after_candidate_cannot_be_applied(self):
        dialog = self.editor()
        row = self.start(dialog)
        self.finish(row)
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertFalse(dialog.asr_controller.candidate_widget.isHidden())
        from pathlib import Path
        Path(dialog.audio_edit.text()).write_bytes(b"changed after candidate")
        dialog.asr_controller.use_candidate()
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        self.assertEqual(dialog.text_edit.toPlainText(), "原有手动文本")
        self.assertIn("SHA-256", dialog.asr_status.text())

    def test_keep_original_supersedes_pending_candidate_hash_check(self):
        dialog = self.editor()
        self.finish(self.start(dialog))
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        dialog.asr_controller.use_candidate()
        self.assertTrue(dialog.asr_controller._source_check_job)
        dialog.asr_controller.keep_original()
        self.app.processEvents()
        self.assertEqual(dialog.text_edit.toPlainText(), "原有手动文本")
        self.assertTrue(dialog.asr_controller.candidate_widget.isHidden())

    def test_save_supersedes_pending_candidate_use_without_losing_form_text(self):
        dialog = self.editor()
        self.finish(self.start(dialog))
        self.wait(lambda: not dialog.asr_controller._source_check_job)
        dialog.asr_controller.use_candidate()
        self.assertTrue(dialog.asr_controller._source_check_job)
        self.assertTrue(dialog.save_card())
        self.assertFalse(dialog.asr_controller._source_check_job)
        self.wait(lambda: not dialog.busy)
        self.assertEqual(self.library().load()["cards"][0]["prompt_text"], "原有手动文本")
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)

    def test_reference_language_and_settings_do_not_change_training_draft(self):
        dialog = self.editor()
        before = (self.project / "training_workspace.json").read_bytes()
        dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("all_ja"))
        self.wait(lambda: dialog.asr_button.isEnabled())
        row = self.start(dialog)
        self.assertEqual(row.request.parameters["language"], "ja")
        self.assertEqual(row.request.parameters["purpose"], "reference_text")
        self.assertTrue(self.manager.submissions[-1][1]["reference_audio"])
        self.assertEqual((self.project / "training_workspace.json").read_bytes(), before)

    def test_incompatible_temporary_engine_is_explained_not_replaced(self):
        dialog = self.editor()
        dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))
        dialog.asr_controls.engine.setCurrentIndex(dialog.asr_controls.engine.findData("funasr"))
        self.wait(lambda: "FunASR" in dialog.asr_status.text())
        self.assertFalse(dialog.asr_button.isEnabled())
        self.assertEqual(dialog.asr_controls.engine.currentData(), "funasr")
        self.assertEqual(self.manager.submissions, [])

    def test_project_generation_lock_disables_asr_and_editing_then_unlocks(self):
        dialog = self.editor()
        self.manager.rows.append(SimpleNamespace(task_id="generation", status=TaskStatus.RUNNING,
            request=SimpleNamespace(kind=fixture.TaskKind.INFERENCE, project_path=self.project,
                                    speaker_id=self.speakers[1])))
        self.manager.record_changed.emit("generation")
        self.assertFalse(dialog.asr_button.isEnabled())
        self.assertFalse(dialog.text_edit.isEnabled())
        self.manager.rows[-1].status = TaskStatus.FAILED
        self.manager.record_changed.emit("generation")
        self.assertTrue(dialog.text_edit.isEnabled())
        self.wait(lambda: dialog.asr_button.isEnabled())
