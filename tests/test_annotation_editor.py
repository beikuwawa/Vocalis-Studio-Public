"""Native annotation review and read-only audio preview; no ASR/training."""

from __future__ import annotations

import copy
import os
import shutil
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QByteArray, QObject, QProcess, QTimer, QUrl, Signal  # noqa: E402
from PySide6.QtTest import QSignalSpy  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox, QWidget  # noqa: E402

from voicepack_backend.annotations import AnnotationError, AnnotationStore  # noqa: E402
from voicepack_backend.tool_paths import get_tool_paths  # noqa: E402
from voicepack_ui.annotation_editor import AnnotationEditorDialog, AnnotationImportDialog  # noqa: E402
from voicepack_ui.controls import ScrollSafeComboBox  # noqa: E402
from voicepack_ui.media_player import AudioPlayer  # noqa: E402
from voicepack_ui.project_store import ProjectDraft, ProjectStore  # noqa: E402
from voicepack_ui.training_drafts import TrainingDraftStore  # noqa: E402


def cleanup_audio_temporary(temporary, app):
    """Wait only for real Windows sharing violations after player shutdown."""
    directory = Path(temporary.name).resolve()
    if (not directory.is_relative_to(Path(tempfile.gettempdir()).resolve())
            or not directory.name.startswith("audio_preview_test_")):
        raise AssertionError("Audio test cleanup target is outside its temporary directory")
    deadline, last_error = time.monotonic() + 2., None
    while directory.exists():
        if last_error is not None and time.monotonic() >= deadline:
            raise last_error
        app.processEvents()
        try:
            # TemporaryDirectory's recursive permission fallback can turn a
            # sharing violation into NotADirectoryError. rmtree preserves the
            # actual WinError 32 so no other cleanup error is retried.
            shutil.rmtree(directory)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) != 32 or time.monotonic() >= deadline:
                raise
            last_error = exc
            time.sleep(min(.01, max(0., deadline - time.monotonic())))
    temporary.cleanup()  # Detach its finalizer after successful removal.


class SilentPreview(QWidget):
    """Editor tests exercise files/UI without opening audio output devices."""

    def __init__(self, parent=None, **unused):
        super().__init__(parent)
        self.path = None
        self.closed = False

    def set_audio(self, path):
        self.path = path

    def shutdown(self):
        self.closed = True


class AnnotationEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="annotation_ui_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        project_store = ProjectStore(self.root / "recent.json")
        self.project = project_store.create_project(ProjectDraft(category="air", name="校对项目",
                              parent_dir=self.root / "projects", language="jp", speakers=["甲", "乙"]), layout_version=1)
        config = project_store.load_project(self.project)
        draft = TrainingDraftStore(self.project, config)
        draft.save(draft.load())
        self.speaker = config["speakers"][0]["id"]
        self.store = AnnotationStore(self.project, self.speaker)
        self.audio = self.root / "原音频"
        self.audio.mkdir()
        for name in ("a.wav", "b.wav"):
            with wave.open(str(self.audio / name), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(16000)
                handle.writeframes(b"\x10\x00\xf0\xff" * 800)
        self.source = self.root / "原标注.list"
        self.source.write_text("a.wav|外部甲|JP|テスト一。\nb.wav|外部甲|JP|テスト二。\n", encoding="utf-8")
        self.record = self.store.import_list(self.source, audio_dir=str(self.audio), confirmed_mapping=True,
                             source_labels=["外部甲"], expected_revision="")
        self.source_bytes = self.source.read_bytes()
        self.audio_bytes = {path: path.read_bytes() for path in self.audio.iterdir()}
        self.patch_audio = patch("voicepack_ui.annotation_editor.AudioPlayer", SilentPreview)
        self.patch_audio.start()
        self.addCleanup(self.patch_audio.stop)

    def editor(self, revision=None):
        dialog = AnnotationEditorDialog(self.project, self.speaker, revision or self.record, store=self.store)
        dialog.show()
        self.app.processEvents()

        def dispose():
            dialog._set_dirty(False)
            dialog.close()
            dialog.deleteLater()
            self.app.processEvents()

        self.addCleanup(dispose)
        return dialog

    def assert_originals(self):
        self.assertEqual(self.source.read_bytes(), self.source_bytes)
        for path, contents in self.audio_bytes.items():
            self.assertEqual(path.read_bytes(), contents)

    def test_search_navigation_and_readonly_metadata_keep_fixed_speaker(self):
        dialog = self.editor()
        self.assertEqual(dialog.entry_list.count(), 2)
        self.assertTrue(dialog.path_edit.isReadOnly())
        self.assertIsInstance(dialog.filter_combo, ScrollSafeComboBox)
        self.assertEqual(dialog.audio_player.path, str(self.audio / "a.wav"))
        dialog.next_button.click()
        self.assertEqual(dialog.text_edit.toPlainText(), "テスト二。")
        dialog.previous_button.click()
        dialog.search_edit.setText("二")
        self.assertEqual(dialog.entry_list.count(), 1)
        self.assertEqual(dialog.path_edit.text(), str(self.audio / "b.wav"))
        self.assertEqual(dialog.speaker_id, self.speaker)
        self.assertFalse(dialog.dirty)
        self.assert_originals()

    def test_dictionary_revision_cannot_redirect_editor_to_another_speaker(self):
        other = copy.deepcopy(self.record)
        other["speaker_id"] = "another_speaker"
        with self.assertRaisesRegex(AnnotationError, "不属于当前项目说话人"):
            AnnotationEditorDialog(self.project, self.speaker, other, store=self.store)

    def test_text_edit_resets_review_and_saves_new_immutable_revision(self):
        original_list = Path(self.record["list_path"]).read_bytes()
        original_metadata = Path(self.record["metadata_path"]).read_bytes()
        dialog = self.editor()
        dirty = QSignalSpy(dialog.dirtyChanged)
        saved = QSignalSpy(dialog.saved)
        dialog.reviewed_checkbox.setChecked(True)
        dialog.text_edit.setPlainText("修正したテキスト。")
        self.assertFalse(dialog.reviewed_checkbox.isChecked())
        dialog.reviewed_checkbox.setChecked(True)
        self.assertTrue(dialog.save_revision())
        self.assertEqual(saved.count(), 1)
        self.assertEqual([dirty.at(index)[0] for index in range(dirty.count())], [True, False])
        current = self.store.read_revision()
        self.assertNotEqual(current["revision"], self.record["revision"])
        self.assertEqual(current["parent_revision"], self.record["revision"])
        self.assertTrue(current["rows"][0]["reviewed"])
        self.assertTrue(current["rows"][0]["edited"])
        self.assertIn("修正したテキスト。", Path(current["list_path"]).read_text(encoding="utf-8"))
        self.assertEqual(Path(self.record["list_path"]).read_bytes(), original_list)
        self.assertEqual(Path(self.record["metadata_path"]).read_bytes(), original_metadata)
        self.assert_originals()

    def test_other_editor_revision_change_does_not_overwrite_or_clear_edits(self):
        dialog = self.editor()
        dialog.text_edit.setPlainText("未保存の校正")
        other = copy.deepcopy(self.record["rows"])
        other[0]["text"] = "別の窓から保存"
        latest = self.store.save_revision(other, expected_revision=self.record["revision"])
        with patch("voicepack_ui.annotation_editor.QMessageBox.warning") as warning:
            self.assertFalse(dialog.save_revision())
        self.assertEqual(warning.call_count, 1)
        self.assertTrue(dialog.dirty)
        self.assertEqual(dialog.text_edit.toPlainText(), "未保存の校正")
        self.assertEqual(self.store.current_revision(), latest["revision"])

    def test_unsaved_cancel_discard_save_and_failed_save(self):
        dialog = self.editor()
        dialog.text_edit.setPlainText("保存する校正")
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(dialog.confirm_close())
            dialog.close()
            self.assertTrue(dialog.isVisible())
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(dialog.confirm_close())
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Save), \
                patch.object(self.store, "save_revision", side_effect=OSError("test write failure")), \
                patch("voicepack_ui.annotation_editor.QMessageBox.warning"):
            self.assertFalse(dialog.confirm_close())
            self.assertTrue(dialog.dirty)
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Save):
            self.assertTrue(dialog.confirm_close())
        self.assertFalse(dialog.dirty)

    def test_host_confirmed_close_stops_preview_without_a_second_prompt(self):
        dialog = self.editor()
        dialog.text_edit.setPlainText("承認した未保存内容")
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", side_effect=AssertionError("must not prompt twice")):
            dialog.finish_confirmed_close()
        self.assertFalse(dialog.isVisible())
        self.assertFalse(dialog.dirty)
        self.assertTrue(dialog.audio_player.closed)

    def test_partial_save_requires_explicit_confirmation_and_exports_valid_rows(self):
        dialog = self.editor()
        dialog.text_edit.setPlainText("")
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(dialog.save_revision())
        self.assertEqual(self.store.current_revision(), self.record["revision"])
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(dialog.save_revision())
        current = self.store.read_revision()
        self.assertEqual(current["stats"]["failed"], 1)
        self.assertEqual(len(Path(current["list_path"]).read_text(encoding="utf-8").splitlines()), 1)
        self.assert_originals()

    def test_candidate_saves_against_frozen_active_and_preserves_candidate_parent(self):
        rows = copy.deepcopy(self.record["rows"])
        rows[0]["text"] = "候補の内容"
        candidate = self.store.save_revision(rows, expected_revision=self.record["revision"], activate=False)
        dialog = self.editor(candidate)
        self.assertEqual(dialog.expected_revision, self.record["revision"])
        self.assertEqual(dialog.base_revision, candidate["revision"])
        destination = self.root / "候选副本.list"
        with patch("voicepack_ui.annotation_editor.QFileDialog.getSaveFileName", return_value=(str(destination), "")):
            self.assertTrue(dialog.save_as())
        self.assertEqual(self.store.current_revision(), self.record["revision"])
        self.assertTrue(dialog.save_revision())
        self.assertEqual(self.store.read_revision()["parent_revision"], candidate["revision"])

    def test_skipped_audio_stays_readonly_and_does_not_require_partial_confirmation(self):
        rows = copy.deepcopy(self.record["rows"])
        rows[0].update(status="skipped", text="", error="too short")
        candidate = self.store.save_revision(rows, expected_revision=self.record["revision"], activate=False)
        dialog = self.editor(candidate)
        self.assertFalse(dialog.text_edit.isEnabled())
        self.assertFalse(dialog.reviewed_checkbox.isEnabled())
        self.assertIn("已跳过", dialog.entry_list.item(0).text())
        with patch("voicepack_ui.annotation_editor.QMessageBox.question") as question:
            self.assertTrue(dialog.save_revision())
            question.assert_not_called()
        self.assertEqual(self.store.read_revision()["stats"]["skipped"], 1)

    def test_failed_foreign_language_stays_readonly_and_requests_fixed_language_retry(self):
        rows = copy.deepcopy(self.record["rows"])
        rows[0].update(language="en", status="failed", text="", error="language mismatch")
        candidate = self.store.save_revision(rows, expected_revision=self.record["revision"], activate=False)
        dialog = self.editor(candidate)
        self.assertFalse(dialog.text_edit.isEnabled())
        self.assertFalse(dialog.reviewed_checkbox.isEnabled())
        self.assertIn("按项目制作语种重新识别", dialog.meta_label.text())
        self.assertEqual((dialog.rows[0]["language"], dialog.rows[0]["status"]), ("en", "failed"))
        self.assertFalse(dialog.dirty)

    def test_save_as_is_a_copy_and_rejects_original_audio_or_list(self):
        dialog = self.editor()
        destination = self.root / "导出的校对.list"
        with patch("voicepack_ui.annotation_editor.QFileDialog.getSaveFileName", return_value=(str(destination), "")):
            self.assertTrue(dialog.save_as())
        self.assertEqual(destination.read_text(encoding="utf-8"), Path(self.record["list_path"]).read_text(encoding="utf-8"))
        for original in (self.source, self.audio / "a.wav", Path(self.record["list_path"])):
            with self.subTest(original=original), \
                    patch("voicepack_ui.annotation_editor.QFileDialog.getSaveFileName", return_value=(str(original), "")), \
                    patch("voicepack_ui.annotation_editor.QMessageBox.warning"):
                self.assertFalse(dialog.save_as())
        self.assert_originals()

    def test_external_import_requires_mapping_confirmation_and_selected_labels(self):
        multiple = self.root / "多人标注.list"
        multiple.write_text("a.wav|外部甲|JP|テスト一。\nb.wav|外部乙|JP|テスト二。\n", encoding="utf-8")
        mapping = AnnotationImportDialog(multiple, self.speaker)
        self.addCleanup(mapping.close)
        self.assertIsInstance(mapping.label_combo, ScrollSafeComboBox)
        button = mapping.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok)
        self.assertFalse(button.isEnabled())
        mapping.accept()
        self.assertNotEqual(mapping.result(), QDialog.DialogCode.Accepted)
        mapping.confirmed_checkbox.setChecked(True)
        self.assertFalse(button.isEnabled())
        mapping.label_combo.setCurrentIndex(mapping.label_combo.findData("外部乙"))
        self.assertTrue(button.isEnabled())
        self.assertEqual(mapping.source_labels, ["外部乙"])

        def confirmed(dialog):
            dialog.confirmed_checkbox.setChecked(True)
            dialog.label_combo.setCurrentIndex(dialog.label_combo.findData("外部乙"))
            return QDialog.DialogCode.Accepted

        with patch.object(AnnotationImportDialog, "exec", confirmed):
            imported = AnnotationEditorDialog.from_external_list(self.project, self.speaker, multiple,
                                      audio_dir=str(self.audio), store=self.store)
        self.addCleanup(imported.close)
        self.assertEqual(len(imported.rows), 1)
        self.assertEqual(imported.rows[0]["name"], "b.wav")
        self.assertTrue(Path(imported.revision["list_path"]).is_relative_to(self.project))
        self.assert_originals()


class AudioPreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="audio_preview_test_")
        self.addCleanup(cleanup_audio_temporary, temporary, self.app)
        self.root = Path(temporary.name)
        self.audio = self.root / "测试 原音频.wav"
        with wave.open(str(self.audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(b"\x10\x00\xf0\xff" * 1600)
        self.original = self.audio.read_bytes()

    def preview(self, ffmpeg=None):
        widget = AudioPlayer(ffmpeg_path=ffmpeg)
        self.addCleanup(widget.shutdown)
        widget.set_audio(self.audio)
        return widget

    def pump_until(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(predicate(), "Timed out waiting for asynchronous audio preview")

    def test_native_player_select_stop_and_missing_audio_are_read_only(self):
        widget = self.preview()
        self.assertIsNotNone(widget.player)
        self.assertEqual(widget.player.source(), QUrl.fromLocalFile(str(self.audio)))
        widget.stop()
        widget.set_audio(self.root / "missing.wav")
        self.assertFalse(widget.play_button.isEnabled())
        self.assertIn("不存在", widget.status_label.text())
        self.assertEqual(self.audio.read_bytes(), self.original)

    @unittest.skipUnless(os.name == "nt", "Actual Win32 sharing-violation cleanup")
    def test_cleanup_retries_real_win32_sharing_violation_until_qt_releases_handle(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                      wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = (wintypes.HANDLE,), wintypes.BOOL
        handle = kernel.CreateFileW(str(self.audio), 0x80000000, 0, None, 3, 0x80, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        owned = [handle]

        def release():
            if owned:
                self.assertTrue(kernel.CloseHandle(owned.pop()))

        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(release)
        timer.start(50)
        try:
            cleanup_audio_temporary(type("TemporaryRef", (), {
                "name": str(self.root), "cleanup": lambda self: None})(), self.app)
        finally:
            timer.stop()
            release()
        self.assertFalse(self.root.exists())

    def test_cleanup_does_not_retry_other_permission_errors(self):
        error = PermissionError("access denied")
        error.winerror = 5
        temporary = type("TemporaryRef", (), {"name": str(self.root), "cleanup": lambda self: None})()
        with patch("tests.test_annotation_editor.shutil.rmtree", side_effect=error) as remove:
            with self.assertRaises(PermissionError) as raised:
                cleanup_audio_temporary(temporary, self.app)
        self.assertIs(raised.exception, error)
        self.assertEqual(remove.call_count, 1)

    def test_cleanup_deadline_raises_original_sharing_violation(self):
        error = PermissionError("file still in use")
        error.winerror = 32
        temporary = type("TemporaryRef", (), {"name": str(self.root), "cleanup": lambda self: None})()
        with patch("tests.test_annotation_editor.shutil.rmtree", side_effect=error) as remove, \
                patch("tests.test_annotation_editor.time.monotonic", side_effect=[0., 0., 0., 2.]), \
                patch("tests.test_annotation_editor.time.sleep"):
            with self.assertRaises(PermissionError) as raised:
                cleanup_audio_temporary(temporary, self.app)
        self.assertIs(raised.exception, error)
        self.assertEqual(remove.call_count, 1)

    def test_real_ffmpeg_qprocess_creates_and_cleans_temporary_pcm_copy(self):
        ffmpeg = get_tool_paths().ffmpeg
        if not ffmpeg.is_file():
            self.skipTest("The fixed local FFmpeg is absent")
        widget = self.preview(ffmpeg)
        widget._start_fallback("forced test of PCM conversion")
        self.pump_until(lambda: widget._conversion is None)
        self.assertIsNotNone(widget._playback_temp)
        converted = Path(widget.player.source().toLocalFile())
        self.assertTrue(converted.is_file())
        self.assertNotEqual(converted, self.audio)
        with wave.open(str(converted), "rb") as handle:
            self.assertEqual((handle.getframerate(), handle.getsampwidth()), (44100, 2))
        widget.shutdown()
        self.pump_until(lambda: not converted.exists())
        self.assertEqual(self.audio.read_bytes(), self.original)

    def test_changing_audio_kills_pending_conversion_and_ignores_stale_output(self):
        class FakeProcess(QObject):
            finished = Signal(int, object)
            errorOccurred = Signal(object)
            ProcessError, ExitStatus, ProcessState = QProcess.ProcessError, QProcess.ExitStatus, QProcess.ProcessState

            def __init__(self, parent):
                super().__init__(parent)
                self.running = False
                self.killed = False

            def start(self, program, arguments):
                self.running = True

            def setProcessEnvironment(self, environment):
                self.environment = environment

            def state(self):
                return self.ProcessState.Running if self.running else self.ProcessState.NotRunning

            def kill(self):
                self.running = False
                self.killed = True
                self.finished.emit(-9, self.ExitStatus.CrashExit)

            def readAllStandardError(self):
                return QByteArray()

            def errorString(self):
                return "test cancellation"

        executable = self.root / "test-only-ffmpeg.exe"
        executable.write_bytes(b"not executed")
        widget = self.preview(executable)
        with patch("voicepack_ui.media_player.QProcess", FakeProcess):
            widget._start_fallback("test conversion")
            entry = widget._conversion
            directory = Path(entry["temporary"].name)
            widget.set_audio(None)
        self.assertTrue(entry["process"].killed)
        self.assertIsNone(widget._conversion)
        self.assertFalse(directory.exists())
        self.assertTrue(widget.player.source().isEmpty())
        self.assertEqual(self.audio.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
