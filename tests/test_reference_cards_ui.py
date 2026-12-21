"""Preset UI and real project writes, isolated from model execution."""
from __future__ import annotations

import copy
import json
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

from PySide6.QtCore import QObject, QThreadPool, Signal
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from voicepack_backend.reference_cards import ReferenceCardStore
from voicepack_ui.gsv_task_contract import TaskKind, TaskStatus
from voicepack_ui.project_store import ProjectDraft, ProjectStore
from voicepack_ui.training_drafts import TrainingDraftStore
from voicepack_ui.reference_cards import ReferenceCardManagerDialog, ReferenceCardPicker


class QuietPlayer(QWidget):
    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.audio_path = None
        self.play_count = self.stop_count = 0

    def set_audio(self, path):
        self.audio_path = Path(path).resolve() if path else None

    def toggle_playback(self):
        self.play_count += 1

    def stop(self):
        self.stop_count += 1

    def shutdown(self):
        self.stop()


class Manager(QObject):
    record_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.rows = []
        self.submissions = []

    def records(self, project=None, speaker_id=None):
        return [row for row in self.rows if (project is None or row.request.project_path == Path(project))
                and (speaker_id is None or row.request.speaker_id == speaker_id)]


class ReferenceCardUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="reference_ui_")
        self.root = Path(self.temporary.name)
        store = ProjectStore(self.root / "recent.json")
        self.project = store.create_project(ProjectDraft(category="air", name="中文 空格项目",
            parent_dir=self.root, language="zh", speakers=["甲", "乙"]), layout_version=1)
        config = store.load_project(self.project)
        draft = TrainingDraftStore(self.project, config)
        document = draft.load()
        draft.save(document)
        self.project_id = document["project_id"]
        self.speakers = [row["id"] for row in config["speakers"]]
        self.manager = Manager()
        self.widgets = []
        self.values = {"ref_audio_path": "", "prompt_text": "", "prompt_lang": "all_zh",
                       "model_source": "pretrained", "speed_factor": 1.25, "text_lang": "en"}
        self.player_patch = patch("voicepack_ui.reference_cards.AudioPlayer", QuietPlayer)
        self.player_patch.start()

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for widget in reversed(self.widgets):
            if isinstance(widget, ReferenceCardManagerDialog):
                widget.dirty = False
                widget.close()
            elif isinstance(widget, ReferenceCardPicker):
                for dialog in widget._dialogs:
                    dialog.dirty = False
                widget.shutdown()
                widget.close()
            widget.deleteLater()
        self.app.processEvents()
        self.player_patch.stop()
        self.temporary.cleanup()

    def wait(self, condition, seconds=5):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            # QRunnable performs Python file checks. Yield the GIL as the real
            # QApplication event loop does, rather than starving pool workers.
            time.sleep(.005)
        self.assertTrue(condition(), "asynchronous card operation did not complete")

    def reference(self, name="参考 音频.wav", seconds=4):
        path = self.root / name
        with wave.open(str(path), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(16000)
            audio.writeframes(b"\x00\x01\x00\xff" * int(8000 * seconds))
        return path

    def library(self, speaker=None):
        return ReferenceCardStore(self.project, self.project_id, speaker or self.speakers[0])

    def saved(self, name="平静", text="准确的参考文本。", source=None, speaker=None):
        store = self.library(speaker)
        document = store.save_card(name=name, prompt_text=text, prompt_lang="all_zh",
            source_audio=source or self.reference(), expected_revision=store.load()["revision"],
            gsv_version="v5turbo")
        return store.get(document["saved_card_id"])

    def picker(self, speaker=None, selection=None):
        picker = ReferenceCardPicker(manager=self.manager, current_values=lambda: self.values)
        self.widgets.append(picker)
        picker.apply_requested.connect(self.values.update)
        picker.set_context(self.project, self.project_id, speaker or self.speakers[0], "v5turbo", selection)
        self.wait(lambda: not picker.busy)
        return picker

    def dialog(self):
        dialog = ReferenceCardManagerDialog(self.project, self.project_id, self.speakers[0],
            "v5turbo", manager=self.manager, current_values=lambda: self.values)
        self.widgets.append(dialog)
        self.wait(lambda: not dialog.busy)
        return dialog

    def active(self, status=TaskStatus.RUNNING, speaker=None):
        row = SimpleNamespace(task_id="test-active", status=status,
            request=SimpleNamespace(kind=TaskKind.INFERENCE, project_path=self.project,
                speaker_id=speaker or self.speakers[0]))
        self.manager.rows = [row]
        self.manager.record_changed.emit(row.task_id)
        return row

    def test_constructor_does_not_read_incomplete_host_settings(self):
        def invalid():
            raise AssertionError("host controls not constructed")
        picker = ReferenceCardPicker(manager=self.manager, current_values=invalid)
        self.widgets.append(picker)
        self.assertFalse(picker.busy)

    def test_old_project_load_and_optional_manager_skip_do_not_write_cards(self):
        picker = self.picker()
        self.assertFalse(picker.cards)
        self.assertFalse(self.library().path.exists())
        dialog = picker.open_manager()
        self.wait(lambda: not dialog.busy)
        self.assertTrue(picker.confirm_context_change())
        self.assertFalse(self.library().path.exists())

    def test_manager_save_copies_audio_without_applying_or_generating(self):
        source = self.reference()
        picker = self.picker()
        spy = QSignalSpy(picker.apply_requested)
        dialog = self.dialog()
        dialog.name_edit.setText("平静")
        dialog.audio_edit.setText(str(source))
        dialog.text_edit.setPlainText("这是对应文本。")
        before = copy.deepcopy(self.values)
        dialog.save_card()
        self.wait(lambda: not dialog.busy and len(picker.cards) == 1)
        card = picker.cards[0]
        self.assertEqual(before, self.values)
        self.assertEqual(spy.count(), 0)
        self.assertFalse(self.manager.submissions)
        self.assertNotEqual(self.library().resolve_audio(card), source)
        self.assertEqual(source.read_bytes(), self.library().resolve_audio(card).read_bytes())

    def test_two_clicks_apply_reference_trios_only_and_never_submit(self):
        first = self.saved()
        second = self.saved("急促", "第二条准确文本。", self.reference("另一参考.wav"))
        picker = self.picker()
        unchanged = {key: self.values[key] for key in ("model_source", "speed_factor", "text_lang")}
        for card in (first, second):
            self.assertTrue(picker.select_card(card["id"]))
            self.wait(lambda: not picker.busy)
            self.assertEqual(self.values["ref_audio_path"], str(self.library().resolve_audio(card)))
            self.assertEqual(self.values["prompt_text"], card["prompt_text"])
            self.assertEqual(self.values["prompt_lang"], card["prompt_lang"])
            self.assertFalse(picker.selection()["modified"])
        self.assertEqual(unchanged, {key: self.values[key] for key in unchanged})
        self.assertFalse(self.manager.submissions)

    def test_manual_edit_is_deviated_and_does_not_save_library(self):
        card = self.saved()
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        before = self.library().path.read_bytes()
        self.values["prompt_text"] = "临时修改，没有改卡片。"
        picker.refresh_match()
        self.assertTrue(picker.selection()["modified"])
        self.assertIn("当前参考已修改", picker.status.text())
        self.assertEqual(before, self.library().path.read_bytes())
        self.assertTrue(picker.snapshot()["deviated"])

    def test_card_edit_keeps_applied_revision_and_reference_until_click(self):
        card = self.saved()
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        store = self.library()
        changed = store.save_card(name="新名称", prompt_text="保存的新文本。", prompt_lang="all_zh",
            source_audio=store.resolve_audio(card), expected_revision=store.load()["revision"],
            card_id=card["id"], expected_card_revision=card["card_revision"], gsv_version="v5turbo")
        picker.coordinator.library_changed.emit(str(self.project), self.speakers[0], changed)
        self.assertEqual(self.values["prompt_text"], card["prompt_text"])
        self.assertEqual(picker.selection()["card_revision"], 1)
        self.assertEqual(picker.snapshot()["saved_card_revision"], 2)
        self.assertEqual(picker.snapshot()["applied_card_revision"], 1)
        self.assertIn("当前参考未同步", picker.status.text())

    def test_speaker_switch_and_reopen_keep_library_isolated(self):
        card = self.saved()
        picker = self.picker()
        self.assertEqual(len(picker.cards), 1)
        picker.set_context(self.project, self.project_id, self.speakers[1], "v5turbo")
        self.wait(lambda: not picker.busy)
        self.assertFalse(picker.cards)
        picker.set_context(self.project, self.project_id, self.speakers[0], "v5dev")
        self.wait(lambda: not picker.busy)
        self.assertEqual(picker.cards[0]["id"], card["id"])
        reopened = self.picker()
        self.assertEqual(reopened.cards, picker.cards)

    def test_active_other_speaker_locks_existing_dialog_and_unlocks_on_terminals(self):
        card = self.saved()
        picker = self.picker()
        dialog = picker.open_manager()
        self.wait(lambda: not dialog.busy)
        dialog.edit_card(card["id"])
        for status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.CANCELLING):
            row = self.active(status, self.speakers[1])
            self.assertTrue(picker.is_locked())
            self.assertFalse(picker.buttons[card["id"]].isEnabled())
            self.assertFalse(dialog.save_button.isEnabled())
            self.assertFalse(dialog.text_edit.isEnabled())
            self.assertTrue(dialog.card_list.isEnabled())
            self.assertTrue(dialog.preview_button.isEnabled())
            self.assertFalse(picker.select_card(card["id"]))
            self.assertTrue(picker.manage_button.isEnabled())
            row.status = TaskStatus.FAILED
            self.manager.record_changed.emit(row.task_id)
            self.assertFalse(picker.is_locked())
            self.assertTrue(dialog.save_button.isEnabled())

    def test_external_source_moved_project_copy_still_selects_and_previews(self):
        source = self.reference()
        card = self.saved(source=source)
        source.rename(source.with_name("已移动.wav"))
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        dialog = self.dialog()
        dialog.edit_card(card["id"])
        dialog.preview()
        self.assertEqual(dialog.player.audio_path, self.library().resolve_audio(card))
        self.assertEqual(dialog.player.play_count, 1)

    def test_remove_confirmation_preserves_source_and_current_reference(self):
        source = self.reference()
        card = self.saved(source=source)
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        before = copy.deepcopy(self.values)
        dialog = self.dialog()
        dialog.edit_card(card["id"])
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            dialog.remove_card()
        self.assertEqual(len(self.library().load()["cards"]), 1)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            dialog.remove_card()
        self.wait(lambda: not dialog.busy and not picker.cards)
        self.assertTrue(source.exists())
        self.assertEqual(before, self.values)
        self.assertEqual(picker.selection(), {})

    def test_save_failure_retains_form_and_existing_cards(self):
        card = self.saved()
        dialog = self.dialog()
        dialog.edit_card(card["id"])
        dialog.text_edit.setPlainText("尚未保存的新文本")
        with patch.object(dialog.store, "save_card", side_effect=OSError("磁盘测试写入失败")):
            dialog.save_card()
            self.wait(lambda: not dialog.busy)
        self.assertIn("磁盘测试写入失败", dialog.status.text())
        self.assertEqual(dialog.text_edit.toPlainText(), "尚未保存的新文本")
        self.assertTrue(dialog.dirty)
        self.assertEqual(self.library().get(card["id"])["prompt_text"], card["prompt_text"])

    def test_missing_resource_reports_error_without_applying(self):
        card = self.saved()
        picker = self.picker()
        self.library().resolve_audio(card).unlink()
        before = copy.deepcopy(self.values)
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        self.assertIn("缺失", picker.status.text())
        self.assertEqual(before, self.values)
        self.assertFalse(picker.selection())
        self.assertFalse(picker.buttons[card["id"]].isChecked())

    def test_context_change_does_not_discard_unsaved_manager_edits(self):
        picker = self.picker()
        dialog = picker.open_manager()
        self.wait(lambda: not dialog.busy)
        dialog.name_edit.setText("未保存")
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(picker.confirm_context_change())
        self.assertFalse(dialog._closed)
        with patch("voicepack_ui.reference_cards.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(picker.confirm_context_change())

    def test_existing_card_editor_loads_saved_record_after_async_load(self):
        card = self.saved()
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        self.values["prompt_text"] = "当前新文本"
        picker.refresh_match()
        picker.update_selected_card()
        dialog = picker._dialogs[-1]
        self.wait(lambda: not dialog.busy)
        self.assertEqual(dialog._editing_id, card["id"])
        self.assertEqual(dialog.text_edit.toPlainText(), card["prompt_text"])
        self.assertFalse(dialog.dirty)
        dialog.use_current()
        self.assertEqual(dialog.text_edit.toPlainText(), "当前新文本")
        self.assertTrue(dialog.dirty)

    def test_loading_keeps_restored_selection_and_blocks_only_selected_or_applying(self):
        card = self.saved()
        picker = ReferenceCardPicker(manager=self.manager, current_values=lambda: self.values)
        self.widgets.append(picker)
        picker.apply_requested.connect(self.values.update)
        picker.set_context(self.project, self.project_id, self.speakers[0], "v5turbo",
            {"card_id": card["id"], "card_revision": card["card_revision"]})
        picker.refresh_match()
        self.assertEqual(picker.selection()["card_id"], card["id"])
        self.assertIn("正在读取", picker.ready_reason())
        self.wait(lambda: not picker.busy)
        self.assertEqual(picker.ready_reason(), "")
        picker.select_card(card["id"])
        self.assertIn("正在核验", picker.ready_reason())
        self.wait(lambda: not picker.busy)
        picker.set_selection({})
        picker.reload()
        self.assertEqual(picker.ready_reason(), "")
        self.wait(lambda: not picker.busy)

    def test_same_context_draft_reload_keeps_card_ready_for_immediate_request(self):
        card = self.saved()
        picker = self.picker()
        picker.select_card(card["id"])
        self.wait(lambda: not picker.busy)
        selection = picker.selection()
        with patch.object(picker, "reload", side_effect=AssertionError("unchanged ready context reloaded")):
            picker.set_context(self.project, self.project_id, self.speakers[0], "v5turbo", selection)
        self.assertFalse(picker.busy)
        self.assertEqual(picker.ready_reason(), "")
        self.assertEqual(picker.snapshot()["id"], card["id"])

    def test_task_started_during_copy_blocks_commit_with_thread_safe_guard(self):
        dialog = self.dialog()
        dialog.name_edit.setText("将被锁定")
        dialog.audio_edit.setText(str(self.reference()))
        dialog.text_edit.setPlainText("准确对应文本")
        copied, release = threading.Event(), threading.Event()
        original = dialog.store.save_card
        main_thread = threading.get_ident()
        original_records = self.manager.records
        def records(*args, **kwargs):
            self.assertEqual(threading.get_ident(), main_thread, "Qt task catalog accessed from file worker")
            return original_records(*args, **kwargs)
        def delayed(**values):
            copied.set()
            if not release.wait(5):
                raise ValueError("unit test release timed out")
            return original(**values)
        with patch.object(self.manager, "records", side_effect=records), patch.object(dialog.store, "save_card", side_effect=delayed):
            dialog.save_card()
            self.wait(copied.is_set)
            self.active()
            release.set()
            self.wait(lambda: not dialog.busy)
        self.assertIn("生成音频", dialog.status.text())
        self.assertFalse(self.library().path.exists())
        self.assertTrue(dialog.dirty)

    def test_version_switch_ignores_delayed_apply_and_updates_open_manager(self):
        card = self.saved()
        picker = self.picker()
        dialog = picker.open_manager()
        self.wait(lambda: not dialog.busy)
        original = picker.store.resolve_audio
        pending, release = threading.Event(), threading.Event()
        def delayed(*args, **kwargs):
            pending.set()
            release.wait(5)
            return original(*args, **kwargs)
        before = copy.deepcopy(self.values)
        with patch.object(picker.store, "resolve_audio", side_effect=delayed):
            picker.select_card(card["id"])
            self.wait(pending.is_set)
            picker.set_context(self.project, self.project_id, self.speakers[0], "v5dev")
            release.set()
            self.wait(lambda: not picker.busy)
            QThreadPool.globalInstance().waitForDone(5000)
            self.app.processEvents()
        self.assertEqual(before, self.values)
        self.assertEqual(dialog.version, "v5dev")

    def test_old_async_read_cannot_revert_newer_library_change(self):
        first = self.saved()
        picker = self.picker()
        stale = copy.deepcopy(picker.document)
        second = self.saved("第二张", "第二张参考文本", self.reference("第二.wav"))
        fresh = self.library().load()
        picker.coordinator.library_changed.emit(str(self.project), self.speakers[0], fresh)
        picker.coordinator.library_changed.emit(str(self.project), self.speakers[0], stale)
        self.assertEqual({card["id"] for card in picker.cards}, {first["id"], second["id"]})
        picker._job_id, picker._job_kind = "stale-read-test", "load"
        picker._completed("stale-read-test", (picker._context_generation, stale), "")
        self.assertEqual(picker.document["revision"], fresh["revision"])


if __name__ == "__main__":
    unittest.main()
