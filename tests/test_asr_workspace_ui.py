"""ASR workspace integration using persisted revisions, without recognition."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase, QWheelEvent  # noqa: E402
from PySide6.QtTest import QSignalSpy  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from voicepack_backend.annotations import AnnotationStore  # noqa: E402
from voicepack_backend.tool_paths import get_tool_paths, override_tool_paths  # noqa: E402
from voicepack_ui.controls import ScrollSafeComboBox  # noqa: E402
from voicepack_ui.gsv_task_manager import TaskManager  # noqa: E402
from voicepack_ui.main_window import MainWindow  # noqa: E402
from voicepack_ui.project_store import ProjectDraft, ProjectStore  # noqa: E402


class SilentPreview(QWidget):
    def __init__(self, parent=None, **unused):
        super().__init__(parent)
        self.closed = False

    def set_audio(self, path):
        pass

    def shutdown(self):
        self.closed = True


class AsrWorkspaceUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        font = Path("C:/Windows/Fonts/msyh.ttc")
        if font.is_file():
            QFontDatabase.addApplicationFont(str(font))
            cls.app.setFont(QFont("Microsoft YaHei UI", 10))

    def setUp(self):
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        temporary = tempfile.TemporaryDirectory(prefix="asr_workspace_ui_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        paths = override_tool_paths(self.root / "应用 fixture")
        paths.__enter__()
        self.addCleanup(paths.__exit__, None, None, None)
        bundle = get_tool_paths().gsv_root
        (bundle / "tools/asr").mkdir(parents=True)
        (bundle / "tools/asr/config.py").write_text("model_size_list = ['tiny', 'base', 'large-v3']\n", encoding="utf-8")
        settings = patch("voicepack_ui.asr_controls.shared_settings_path", return_value=self.root / "shared_models.json")
        settings.start()
        self.addCleanup(settings.stop)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(category="air", name="ASR UI项目",
                                parent_dir=self.root / "projects", language="zh", speakers=["甲", "乙"]), layout_version=1)
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        # No ASR/GSV process is submitted; preflight and queue execution have
        # separate tests. Keep these cases focused on controls and callbacks.
        for target, options in (
            ("voicepack_ui.gsv_task_manager.TaskManager._pump", {}),
            ("voicepack_ui.training_workspace.TrainingWorkspace._check_inputs", {}),
            ("voicepack_ui.training_workspace.get_task_manager", {"return_value": self.manager}),
            ("voicepack_ui.main_window.get_task_manager", {"return_value": self.manager}),
            ("voicepack_ui.annotation_editor.AudioPlayer", {"new": SilentPreview}),
        ):
            replacement = patch(target, **options)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.home = MainWindow(animate=False, store=self.store)
        self.home.show()
        self.home._open_workspace(self.project)
        self.window = self.home.project_window
        self.ui = self.window.training
        self.app.processEvents()
        self.assertTrue(self.ui.save_current())
        self.addCleanup(self.close_windows)

    def close_windows(self):
        for editor in self.ui._editors:
            editor.finish_confirmed_close()
        if self.home.project_window is not None:
            self.home.project_window.close()
        self.manager.shutdown()
        self.home.close()
        self.app.processEvents()

    @staticmethod
    def select(combo, value):
        index = combo.findData(value)
        if index < 0:
            index = combo.findText(value)
        if index < 0:
            raise AssertionError(f"Missing combo value: {value}")
        combo.setCurrentIndex(index)

    def managed_revision(self):
        audio = self.root / "音频.wav"
        with wave.open(str(audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(b"\x10\x00\xf0\xff" * 1600)
        external = self.root / "已有标注.list"
        external.write_text(f"{audio}|来源|ZH|测试原文。\n", encoding="utf-8")
        store = AnnotationStore(self.project, self.ui._speaker_id, self.ui.document["project_id"])
        revision = store.import_list(external, confirmed_mapping=True, source_labels=["来源"], expected_revision="")
        self.ui.annotations.adopt_revision(self.project, self.ui._speaker_id, revision)
        return store, revision

    def open_editor(self):
        self.ui._open_annotation_editor()
        self.app.processEvents()
        self.assertTrue(self.ui._editors)
        return self.ui._editors[-1]

    def test_asr_controls_and_engine_profiles_restore_per_speaker_and_reopen(self):
        controls = self.ui.asr_controls
        self.select(controls.size, "tiny")
        self.select(controls.language, "auto")
        self.select(controls.precision, "int8")
        self.select(controls.device, "cpu")
        controls.gpu.setText("2")
        whisper = copy.deepcopy(controls.settings())
        self.select(controls.engine, "funasr")
        self.select(controls.language, "zh")
        self.select(controls.device, "cpu")
        controls.gpu.setText("1")
        first = copy.deepcopy(controls.settings())
        self.assertTrue(self.ui.save_current())
        self.ui.speaker_tabs.setCurrentIndex(1)
        self.select(controls.size, "base")
        self.select(controls.precision, "float32")
        second = copy.deepcopy(controls.settings())
        self.assertTrue(self.ui.save_current())
        self.ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(controls.settings(), first)
        self.select(controls.engine, "faster_whisper")
        for key in ("model_size", "language", "compute_type", "device", "gpu_index"):
            self.assertEqual(controls.settings()[key], whisper[key])
        self.select(controls.engine, "funasr")
        self.assertTrue(self.ui.save_current())
        expected_first = copy.deepcopy(controls.settings())
        self.window.close()
        self.home._open_workspace(self.project)
        self.window = self.home.project_window
        self.ui = self.window.training
        self.app.processEvents()
        self.assertEqual(self.ui.asr_controls.settings(), expected_first)
        self.ui.speaker_tabs.setCurrentIndex(1)
        self.assertEqual(self.ui.asr_controls.settings(), second)

    def test_training_asr_and_preview_share_builtin_tool_paths(self):
        paths = get_tool_paths()
        profile = self.ui._payload("dataset_all")
        asr = self.ui._asr_payload()
        self.assertEqual(profile["inputs"]["gsv_root"], str(paths.gsv_root))
        self.assertEqual(asr["inputs"]["gsv_root"], str(paths.gsv_root))
        self.assertTrue(Path(profile["parameters"]["pretrained_g"]).is_relative_to(paths.gsv_root))
        self.assertEqual(asr["parameters"]["model_path"], str(paths.models_root / "faster-whisper-large-v3"))
        self.managed_revision()
        with patch("voicepack_ui.annotation_editor.AudioPlayer", side_effect=SilentPreview) as player:
            self.ui._open_annotation_editor()
            self.assertEqual(player.call_args.kwargs["ffmpeg_path"], paths.ffmpeg)

    def test_every_asr_dropdown_wheel_scrolls_page_without_changing_selection(self):
        controls = self.ui.asr_controls
        scroll = self.ui.workflow_scroll
        bar = scroll.verticalScrollBar()
        for combo in (controls.engine, controls.size, controls.language, controls.precision, controls.device):
            self.assertIsInstance(combo, ScrollSafeComboBox)
            self.assertTrue(combo.isEnabled())
            for focused in (False, True):
                with self.subTest(combo=combo.accessibleName(), focused=focused):
                    scroll.ensureWidgetVisible(combo)
                    if focused:
                        combo.setFocus()
                    else:
                        self.ui.main_tabs.setFocus()
                    self.app.processEvents()
                    self.assertEqual(combo.hasFocus(), focused)
                    selection = combo.currentIndex()
                    changes = QSignalSpy(combo.currentIndexChanged)
                    before = bar.value()
                    center = QPointF(combo.rect().center())
                    event = QWheelEvent(center, QPointF(combo.mapToGlobal(center.toPoint())),
                                        QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
                    QApplication.sendEvent(combo, event)
                    self.app.processEvents()
                    self.assertTrue(event.isAccepted())
                    self.assertGreater(bar.value(), before)
                    self.assertEqual(combo.currentIndex(), selection)
                    self.assertEqual(changes.count(), 0)

    def test_saved_candidate_updates_list_input_and_clears_selected_dataset(self):
        store, original = self.managed_revision()
        rows = copy.deepcopy(original["rows"])
        rows[0]["text"] = "识别候选。"
        candidate = store.save_revision(rows, expected_revision=original["revision"], activate=False)
        self.ui.draft_store.patch_speaker(self.ui._speaker_id, {
            "asr_candidate_revision": candidate["revision"], "asr_metadata_path": candidate["metadata_path"],
            "asr_stats": candidate["stats"]})
        self.ui.annotations.candidate_added.emit(str(self.project), self.ui._speaker_id, candidate)
        self.ui.dataset_combo.addItem("旧数据集", "old_dataset")
        self.ui.dataset_combo.setCurrentIndex(self.ui.dataset_combo.findData("old_dataset"))
        original_bytes = Path(original["list_path"]).read_bytes()
        self.ui._open_annotation_editor(candidate=True)
        editor = self.ui._editors[-1]
        editor.text_edit.setPlainText("人工校对后的文本。")
        editor.reviewed_checkbox.setChecked(True)
        with patch("voicepack_ui.training_workspace.QMessageBox.warning") as warning:
            self.assertTrue(editor.save_revision())
            warning.assert_not_called()
        active = store.read_revision()
        self.assertEqual(self.ui.list_edit.text(), active["list_path"])
        self.assertEqual(self.ui.dataset_combo.currentData(), "")
        self.assertTrue(self.ui.annotation_ready.isChecked())
        document = json.loads((self.project / "training_workspace.json").read_text(encoding="utf-8"))
        self.assertEqual(document["speakers"][self.ui._speaker_id]["annotation_revision"], active["revision"])
        self.assertEqual(Path(original["list_path"]).read_bytes(), original_bytes)

    def test_annotation_adoption_refreshes_audio_directory_and_preserves_other_draft_edits(self):
        previous = self.root / "旧音频目录"
        previous.mkdir()
        self.ui.audio_edit.setText(str(previous))
        self.assertTrue(self.ui.save_current())
        speaker_id = self.ui._speaker_id
        other_id = self.ui.config["speakers"][1]["id"]
        other_before = copy.deepcopy(self.ui.draft_store.load()["speakers"][other_id])
        self.ui.experiment_edit.setText("待保存的实验名")

        source = self.root / "新标注的来源音频"
        source.mkdir()
        audio = source / "样本.wav"
        with wave.open(str(audio), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(16000)
            handle.writeframes(b"\x10\x00\xf0\xff" * 1600)
        external = self.root / "新的来源标注.list"
        external.write_text("样本.wav|原说话人|ZH|新的来源文本。\n", encoding="utf-8")
        store = AnnotationStore(self.project, speaker_id, self.ui.document["project_id"])
        revision = store.import_list(external, audio_dir=str(source), confirmed_mapping=True,
                                     source_labels=["原说话人"], expected_revision="")
        self.ui.annotations.adopt_revision(self.project, speaker_id, revision)

        self.assertEqual(self.ui.audio_edit.text(), str(source))
        self.assertEqual(self.ui.list_edit.text(), revision["list_path"])
        self.assertEqual(self.ui._payload("dataset_all")["inputs"]["audio_dir"], str(source))
        self.assertEqual(self.ui.experiment_edit.text(), "待保存的实验名")
        self.assertTrue(self.ui.save_current())
        saved = self.ui.draft_store.load()
        self.assertEqual(saved["speakers"][speaker_id]["audio_dir"], str(source))
        self.assertEqual(saved["speakers"][speaker_id]["experiment_name"], "待保存的实验名")
        self.assertEqual(saved["speakers"][other_id], other_before)
        self.ui.speaker_tabs.setCurrentIndex(1)
        self.ui.speaker_tabs.setCurrentIndex(0)
        self.assertEqual(self.ui.audio_edit.text(), str(source))

    def test_workspace_close_confirms_dirty_editor_once(self):
        self.managed_revision()
        editor = self.open_editor()
        editor.text_edit.setPlainText("关闭时丢弃的校对。")
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard) as question:
            self.window.close()
        self.assertEqual(question.call_count, 1)
        self.assertFalse(editor.isVisible())
        self.assertFalse(editor.dirty)
        self.assertTrue(editor.audio_player.closed)
        self.assertIsNone(self.home.project_window)

    def test_later_editor_cancel_preserves_all_open_editor_modifications(self):
        self.managed_revision()
        first = self.open_editor()
        second = self.open_editor()
        first.text_edit.setPlainText("第一处未保存修改。")
        second.text_edit.setPlainText("第二处未保存修改。")
        with patch("voicepack_ui.annotation_editor.QMessageBox.question",
                   side_effect=[QMessageBox.StandardButton.Discard, QMessageBox.StandardButton.Cancel]) as question:
            self.window.close()
        self.assertEqual(question.call_count, 2)
        self.assertTrue(self.window.isVisible())
        for editor in (first, second):
            self.assertTrue(editor.isVisible())
            self.assertTrue(editor.dirty)
            self.assertFalse(editor.audio_player.closed)
        with patch("voicepack_ui.annotation_editor.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard) as question:
            self.window.close()
        self.assertEqual(question.call_count, 2)

    def test_small_window_keeps_task_panel_inside_window_and_renders(self):
        for width, height in ((960, 640), (1280, 800)):
            with self.subTest(width=width):
                self.window.resize(width, height)
                self.app.processEvents()
                self.assertEqual((self.window.width(), self.window.height()), (width, height))
                panel = self.ui.task_panel
                origin = panel.mapTo(self.window, QPoint())
                self.assertGreaterEqual(origin.x(), 0)
                self.assertLessEqual(origin.x() + panel.width(), width)
                self.assertLessEqual(origin.y() + panel.height(), height)
                self.assertEqual(panel.width(), 286)
                self.assertFalse(self.window.grab().isNull())


if __name__ == "__main__":
    unittest.main()
