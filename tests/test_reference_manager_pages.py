"""The two-page reference editor, real isolated saves and async navigation."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import unittest

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QMessageBox

from tests import test_reference_cards_ui as fixture
from voicepack_ui.reference_cards import ReferenceAudioDropArea


class ReferenceManagerPageTests(unittest.TestCase):
    # Reuse only the isolated fixture/helpers, not its inherited test methods.
    setUpClass = classmethod(fixture.ReferenceCardUiTests.setUpClass.__func__)
    setUp = fixture.ReferenceCardUiTests.setUp
    tearDown = fixture.ReferenceCardUiTests.tearDown
    wait = fixture.ReferenceCardUiTests.wait
    reference = fixture.ReferenceCardUiTests.reference
    library = fixture.ReferenceCardUiTests.library
    saved = fixture.ReferenceCardUiTests.saved
    picker = fixture.ReferenceCardUiTests.picker
    dialog = fixture.ReferenceCardUiTests.dialog
    active = fixture.ReferenceCardUiTests.active

    def fill_new(self, dialog, name="平静", text="这是准确的参考文本。"):
        dialog.new_card()
        dialog.name_edit.setText(name)
        dialog.audio_edit.setText(str(self.reference()))
        dialog.text_edit.setPlainText(text)

    def test_initial_load_is_library_and_new_card_prefills_current_reference(self):
        self.values.update(ref_audio_path=str(self.reference()), prompt_text="上方临时参考文本")
        dialog = self.dialog()
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertFalse(dialog.dirty)
        self.assertFalse(self.library().path.exists())
        dialog.new_card()
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertEqual(dialog.audio_edit.text(), self.values["ref_audio_path"])
        self.assertEqual(dialog.text_edit.toPlainText(), "上方临时参考文本")
        self.assertEqual(dialog.name_edit.text(), "")

    def test_explicit_current_reference_prefill_and_stored_edit_are_distinct(self):
        card = self.saved()
        self.values.update(ref_audio_path=str(self.reference("手动参考.wav")), prompt_text="临时文本")
        picker = self.picker()
        picker.set_selection({"card_id": card["id"], "card_revision": card["card_revision"]})
        picker.update_selected_card()
        dialog = picker._dialogs[-1]
        self.wait(lambda: not dialog.busy)
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertEqual(dialog.text_edit.toPlainText(), card["prompt_text"])
        self.assertFalse(dialog.dirty)
        dialog.use_current()
        self.assertEqual(dialog.text_edit.toPlainText(), "临时文本")
        self.assertTrue(dialog.dirty)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard):
            dialog.back_to_library()
        picker.save_current_as_card()
        self.assertEqual(dialog.text_edit.toPlainText(), "临时文本")
        self.assertEqual(dialog._editing_id, "")

    def test_save_returns_library_without_apply_and_keeps_stable_card(self):
        picker = self.picker()
        spy = QSignalSpy(picker.apply_requested)
        dialog = picker.open_manager()
        self.wait(lambda: not dialog.busy)
        self.fill_new(dialog)
        before = copy.deepcopy(self.values)
        self.assertTrue(dialog.save_card())
        self.wait(lambda: not dialog.busy and len(picker.cards) == 1)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(spy.count(), 0)
        self.assertEqual(self.values, before)
        self.assertFalse(dialog.dirty)
        identifier = dialog._editing_id
        dialog.edit_card(identifier)
        dialog.name_edit.setText("自定义标签")
        dialog.save_card()
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog._editing_id, identifier)
        self.assertEqual(self.library().get(identifier)["card_revision"], 2)

    def test_save_from_back_waits_for_commit_before_navigation(self):
        dialog = self.dialog()
        self.fill_new(dialog)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Save):
            self.assertFalse(dialog.back_to_library())
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertTrue(dialog.busy)
        self.wait(lambda: not dialog.busy)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(len(self.library().load()["cards"]), 1)

    def test_save_failure_during_navigation_keeps_edit_and_pending_is_cleared(self):
        dialog = self.dialog()
        self.fill_new(dialog)
        with patch.object(dialog.store, "save_card", side_effect=OSError("测试保存失败")), patch(
                "voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Save):
            dialog.back_to_library()
            self.wait(lambda: not dialog.busy)
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertTrue(dialog.dirty)
        self.assertEqual(dialog.text_edit.toPlainText(), "这是准确的参考文本。")
        self.assertIsNone(dialog._pending_navigation)
        self.assertIn("测试保存失败", dialog.status.text())
        self.assertFalse(self.library().path.exists())

    def test_close_save_is_async_and_cancel_or_discard_are_explicit(self):
        dialog = self.dialog()
        self.fill_new(dialog)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel):
            dialog.close()
        self.assertFalse(dialog._closed)
        self.assertTrue(dialog.dirty)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Save):
            dialog.close()
        self.assertFalse(dialog._closed)
        self.wait(lambda: dialog._closed)
        self.assertEqual(len(self.library().load()["cards"]), 1)

    def test_discard_to_library_does_not_write_or_apply(self):
        card = self.saved()
        dialog = self.dialog()
        dialog.edit_card(card["id"])
        dialog.text_edit.setPlainText("将丢弃的改动")
        before = self.library().path.read_bytes()
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(dialog.back_to_library())
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(self.library().path.read_bytes(), before)
        self.assertEqual(self.library().get(card["id"])["prompt_text"], card["prompt_text"])

    def test_drop_selects_single_local_file_without_copy_play_or_save(self):
        dialog = self.dialog()
        dialog.new_card()
        source = self.reference("中文 空格拖入.wav")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(source))])
        drop = QDropEvent(QPointF(4, 4), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        dialog.audio_drop.dropEvent(drop)
        self.assertTrue(drop.isAccepted())
        self.assertEqual(dialog.audio_edit.text(), str(source.resolve()))
        self.assertEqual(dialog.audio_drop.filename.text(), source.name)
        self.assertTrue(dialog.dirty)
        self.assertEqual(dialog.player.play_count, 0)
        self.assertFalse(self.library().path.exists())
        self.wait(lambda: dialog.audio_validation_state()[0] is not None)
        self.assertEqual(dialog.audio_validation_state(), (True, ""))

    def test_drop_rejects_multiple_remote_or_locked_files_and_keeps_preview(self):
        dialog = self.dialog()
        self.fill_new(dialog)
        self.wait(lambda: dialog.audio_validation_state()[0] is not None)
        original = dialog.audio_edit.text()
        for urls in ([QUrl("https://example.com/a.wav")],
                     [QUrl.fromLocalFile(original), QUrl.fromLocalFile(original)]):
            mime = QMimeData()
            mime.setUrls(urls)
            event = QDragEnterEvent(QPoint(4, 4), Qt.DropAction.CopyAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            dialog.audio_drop.dragEnterEvent(event)
            self.assertFalse(event.isAccepted())
        self.active()
        self.assertFalse(dialog.audio_drop._writable)
        self.assertTrue(dialog.player.isEnabled())
        self.assertFalse(dialog.text_edit.isEnabled())
        self.assertEqual(dialog.audio_edit.text(), original)

    def test_invalid_audio_reports_then_valid_replacement_clears_error(self):
        dialog = self.dialog()
        dialog.new_card()
        broken = self.root / "损坏.wav"
        broken.write_bytes(b"not an audio file")
        dialog.audio_edit.setText(str(broken))
        self.wait(lambda: dialog.audio_validation_state()[0] is not None)
        self.assertFalse(dialog.audio_validation_state()[0])
        self.assertIn("参考不可用", dialog.audio_status.text())
        dialog.audio_edit.setText(str(self.reference("可用替换.wav")))
        self.wait(lambda: dialog.audio_validation_state()[0] is not None)
        self.assertTrue(dialog.audio_validation_state()[0])

    def test_card_list_scroll_anchor_survives_edit_back_and_library_broadcast(self):
        source = self.reference()
        cards = [self.saved(name=f"卡片{index:02d}", text=f"参考文本{index}", source=source) for index in range(24)]
        dialog = self.dialog()
        dialog.resize(700, 520)
        dialog.show()
        self.app.processEvents()
        dialog.card_list.verticalScrollBar().setValue(dialog.card_list.verticalScrollBar().maximum() // 2)
        self.app.processEvents()
        anchor = dialog._capture_anchor()
        self.assertGreater(anchor["value"], 0)
        dialog.edit_card(cards[12]["id"])
        dialog.back_to_library()
        self.app.processEvents()
        self.assertEqual(dialog._capture_anchor()["top"], anchor["top"])
        dialog.coordinator.library_changed.emit(str(self.project), self.speakers[0], self.library().load())
        self.app.processEvents()
        self.assertEqual(dialog._capture_anchor()["top"], anchor["top"])


if __name__ == "__main__":
    unittest.main()
