"""Qt event regression for the reference list, with isolated card resources.

The inline player is a button/slider test double; these tests verify event
routing and state, not physical sound or codec playback.
"""
from __future__ import annotations

import copy
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt, Signal
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider

from tests import test_reference_cards_ui as fixture


class InlinePlayer(fixture.QuietPlayer):
    """Expose the real player's interactive surfaces without decoder work."""
    failed = Signal(str)

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent, **kwargs)
        self.play_button = QPushButton("播放", self)
        self.position_slider = QSlider(Qt.Orientation.Horizontal, self)
        self.position_slider.setRange(0, 4000)
        self.time_label = QLabel("00:00 / 00:04", self)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.play_button)
        row.addWidget(self.position_slider, 1)
        row.addWidget(self.time_label)
        self.play_button.clicked.connect(self.toggle_playback)


class ReferenceListInteractionTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ReferenceCardUiTests.setUpClass.__func__)
    tearDown = fixture.ReferenceCardUiTests.tearDown
    wait = fixture.ReferenceCardUiTests.wait
    reference = fixture.ReferenceCardUiTests.reference
    library = fixture.ReferenceCardUiTests.library
    saved = fixture.ReferenceCardUiTests.saved
    picker = fixture.ReferenceCardUiTests.picker
    dialog = fixture.ReferenceCardUiTests.dialog
    active = fixture.ReferenceCardUiTests.active

    def setUp(self):
        fixture.ReferenceCardUiTests.setUp(self)
        self.player_patch.stop()
        self.player_patch = patch("voicepack_ui.reference_cards.AudioPlayer", InlinePlayer)
        self.player_patch.start()

    def pump(self, seconds=.2):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)

    def show_dialog(self):
        dialog = self.dialog()
        dialog.resize(760, 650)
        dialog.show()
        self.pump(.03)
        return dialog

    def tile(self, dialog, identifier):
        for index in range(dialog.card_list.count()):
            item = dialog.card_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == identifier:
                return dialog.card_list.itemWidget(item)
        self.fail("reference list did not contain the saved card")

    def test_single_click_body_only_selects_and_does_not_apply_or_generate(self):
        card = self.saved()
        picker = self.picker()
        spy = QSignalSpy(picker.apply_requested)
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        before = copy.deepcopy(self.values)
        QTest.mouseClick(tile.body, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(spy.count(), 0)
        self.assertEqual(self.values, before)
        self.assertFalse(self.manager.submissions)
        self.assertFalse(tile.is_expanded)

    def test_double_click_body_opens_saved_editor_without_apply(self):
        card = self.saved()
        picker = self.picker()
        spy = QSignalSpy(picker.apply_requested)
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        QTest.mouseDClick(tile.body, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertEqual(dialog._editing_id, card["id"])
        self.assertEqual(dialog.text_edit.toPlainText(), card["prompt_text"])
        self.assertEqual(spy.count(), 0)
        self.assertFalse(self.manager.submissions)

    def test_arrow_expands_without_playing_and_collapses(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        with patch("voicepack_ui.reference_cards.animations_enabled", return_value=True):
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
            self.pump()
            self.assertTrue(tile.is_expanded)
            self.assertGreater(tile.preview_host.height(), 0)
            self.assertAlmostEqual(tile.toggle_button.angle, 90.0)
            self.assertEqual(tile.player.play_count, 0)
            self.assertEqual(tile.player.audio_path, self.library().resolve_audio(card))
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
            self.pump()
        self.assertFalse(tile.is_expanded)
        self.assertAlmostEqual(tile.toggle_button.angle, 0.0)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(tile.player.play_count, 0)
        self.assertFalse(self.manager.submissions)

    def test_preview_playback_excludes_other_rows_and_stops_on_collapse_or_edit(self):
        first = self.saved()
        second = self.saved(name="急促", source=self.reference("第二条 参考.wav"))
        dialog = self.show_dialog()
        tiles = [self.tile(dialog, card["id"]) for card in (first, second)]
        for tile in tiles:
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertEqual([tile.player.play_count for tile in tiles], [0, 0])
        QTest.mouseClick(tiles[0].player.play_button, Qt.MouseButton.LeftButton)
        previous_stops = tiles[0].player.stop_count
        QTest.mouseClick(tiles[1].player.play_button, Qt.MouseButton.LeftButton)
        self.assertGreater(tiles[0].player.stop_count, previous_stops)
        previous_stops = tiles[1].player.stop_count
        QTest.mouseClick(tiles[1].toggle_button, Qt.MouseButton.LeftButton)
        self.assertGreater(tiles[1].player.stop_count, previous_stops)
        previous_stops = tiles[0].player.stop_count
        QTest.mouseDClick(tiles[0].body, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertIs(dialog.stack.currentWidget(), dialog.editor_page)
        self.assertGreater(tiles[0].player.stop_count, previous_stops)
        self.assertFalse(self.manager.submissions)

    def test_arrow_double_click_never_opens_editor(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        QTest.mouseDClick(tile.toggle_button, Qt.MouseButton.LeftButton)
        QTest.mouseRelease(tile.toggle_button, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        if tile.player is not None:
            self.assertEqual(tile.player.play_count, 0)
        self.assertFalse(self.manager.submissions)

    def test_play_slider_and_time_double_click_do_not_open_editor(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
        self.pump()
        for control in (tile.player.play_button, tile.player.position_slider,
                        tile.player.time_label):
            QTest.mouseClick(control, Qt.MouseButton.LeftButton)
            QTest.mouseDClick(control, Qt.MouseButton.LeftButton)
            QTest.mouseRelease(control, Qt.MouseButton.LeftButton)
            self.pump(.02)
            self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertGreater(tile.player.play_count, 0)
        self.assertFalse(self.manager.submissions)

    def test_delete_cancel_then_confirm_preserves_external_and_project_audio(self):
        source = self.reference("同名 中文 源音频.wav")
        card = self.saved(source=source)
        resource = self.library().resolve_audio(card)
        source_bytes, resource_bytes = source.read_bytes(), resource.read_bytes()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        self.assertEqual(tile.delete_button.toolTip(), "删除参考")
        with patch("voicepack_ui.reference_cards.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No) as confirmation:
            QTest.mouseClick(tile.delete_button, Qt.MouseButton.LeftButton)
            self.pump()
        self.assertEqual(confirmation.call_count, 1)
        self.assertEqual(len(self.library().load()["cards"]), 1)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        with patch("voicepack_ui.reference_cards.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            QTest.mouseClick(tile.delete_button, Qt.MouseButton.LeftButton)
            self.wait(lambda: not dialog.busy and not dialog.document["cards"])
        self.assertEqual(source.read_bytes(), source_bytes)
        self.assertEqual(resource.read_bytes(), resource_bytes)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)

    def test_delete_double_click_never_opens_editor_and_cancel_keeps_card(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        with patch("voicepack_ui.reference_cards.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No):
            QTest.mouseDClick(tile.delete_button, Qt.MouseButton.LeftButton)
            QTest.mouseRelease(tile.delete_button, Qt.MouseButton.LeftButton)
            self.pump()
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        self.assertEqual(len(self.library().load()["cards"]), 1)

    def test_rapid_toggle_retargets_latest_state_and_reduced_motion_finishes(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        with patch("voicepack_ui.reference_cards.animations_enabled", return_value=True):
            for unused in range(9):
                QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
                self.pump(.012)
            self.pump(.25)
        self.assertTrue(tile.is_expanded)
        self.assertGreater(tile.preview_host.height(), 0)
        self.assertEqual(tile.player.play_count, 0)
        with patch("voicepack_ui.reference_cards.animations_enabled", return_value=False):
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        self.assertFalse(tile.is_expanded)
        self.assertEqual(tile.preview_host.height(), 0)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)

    def test_scrolled_list_expand_and_collapse_preserve_current_anchor(self):
        source = self.reference()
        cards = [self.saved(name=f"参考 {index:02d}", source=source) for index in range(18)]
        dialog = self.show_dialog()
        dialog.resize(700, 520)
        self.pump()
        bar = dialog.card_list.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        self.pump(.02)
        anchor = dialog._capture_anchor()
        self.assertGreater(anchor["value"], 0)
        tile = self.tile(dialog, anchor["top"])
        with patch("voicepack_ui.reference_cards.animations_enabled", return_value=True):
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
            self.pump()
            expanded = dialog._capture_anchor()
            self.assertEqual(expanded["top"], anchor["top"])
            self.assertLessEqual(abs(expanded["offset"] - anchor["offset"]), 2)
            QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
            self.pump()
        collapsed = dialog._capture_anchor()
        self.assertEqual(collapsed["top"], anchor["top"])
        self.assertLessEqual(abs(collapsed["offset"] - anchor["offset"]), 2)

    def test_inference_locks_delete_but_allows_read_only_expansion_and_preview(self):
        card = self.saved()
        dialog = self.show_dialog()
        tile = self.tile(dialog, card["id"])
        active = self.active()
        self.assertFalse(tile.delete_button.isEnabled())
        self.assertTrue(tile.toggle_button.isEnabled())
        QTest.mouseDClick(tile.delete_button, Qt.MouseButton.LeftButton)
        QTest.mouseRelease(tile.delete_button, Qt.MouseButton.LeftButton)
        # Qt routes a disabled child's native mouse event to its enabled
        # parent; verify the control rectangle is excluded there as well.
        delete_position = tile.delete_button.mapTo(tile.body, tile.delete_button.rect().center())
        QTest.mouseDClick(tile.body, Qt.MouseButton.LeftButton, pos=delete_position)
        QTest.mouseRelease(tile.body, Qt.MouseButton.LeftButton, pos=delete_position)
        self.pump(.02)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        QTest.mouseClick(tile.toggle_button, Qt.MouseButton.LeftButton)
        self.pump()
        self.assertTrue(tile.player.isEnabled())
        QTest.mouseClick(tile.player.play_button, Qt.MouseButton.LeftButton)
        self.assertEqual(tile.player.play_count, 1)
        self.assertIs(dialog.stack.currentWidget(), dialog.library_page)
        from voicepack_ui.gsv_task_contract import TaskStatus
        active.status = TaskStatus.FAILED
        self.manager.record_changed.emit(active.task_id)
        self.assertTrue(tile.delete_button.isEnabled())
        self.assertFalse(self.manager.submissions)


if __name__ == "__main__":
    unittest.main()

