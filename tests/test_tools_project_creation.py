"""Real isolated project-store I/O and shared-wizard UI; no model tasks."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, PropertyMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from voicepack_backend.project_paths import project_descriptor_path, project_record
from voicepack_backend.storage import read_json, write_json
from voicepack_ui.project_store import ProjectDraft, ProjectError, ProjectStore, ToolProjectDraft
from voicepack_ui.create_wizard import CreationWizard
from voicepack_ui.tool_creation import ToolCreationWizard


class ToolProjectStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="tools project 中文 ")
        self.addCleanup(self.temporary.cleanup)
        self.parent = Path(self.temporary.name)
        self.store = ProjectStore(self.parent / "recent.json")

    def test_air_and_land_create_and_reopen_without_gsv_or_model_directories(self):
        with patch("voicepack_backend.tool_paths.ToolPaths.gsv_root", new_callable=PropertyMock,
                   side_effect=AssertionError("GSV lookup not needed")):
            for category in ("air", "land"):
                with self.subTest(category=category):
                    root = self.store.create_tool_project(ToolProjectDraft(category=category,
                        name="工具 空格 " + category, parent_dir=self.parent, language="jp"))
                    config = self.store.load_project(root)
                    self.assertEqual(config["workflow"], "tools")
                    self.assertEqual(config["category"], category)
                    self.assertEqual(config["language"], "jp")
                    self.assertEqual(config["lyrics"], {"status": "tool_slots"})
                    self.assertEqual(project_descriptor_path(root), root / "info/project.json")
                    self.assertFalse((root / "project.json").exists())
                    self.assertEqual(len(config["speakers"]), 1)
                    owner = config["speakers"][0]
                    self.assertEqual((owner["name"], owner["resource_dir"], owner["role"]),
                        ("音频", "音频", "tool_audio_owner"))
                    self.assertFalse((root / owner["dataset_path"]).exists())
                    self.assertFalse((root / owner["models_path"]).exists())
                    self.assertTrue(project_record(root, "export_settings.json").is_file())
                    self.store.record_opened(root)
                    reopened = ProjectStore(self.store.recent_index).load_project(root)
                    self.assertEqual(reopened["project_id"], config["project_id"])
                    self.assertEqual(reopened["speakers"], config["speakers"])

    def test_normal_gsv_creation_contract_remains_unchanged(self):
        root = self.store.create_project(ProjectDraft(category="air", name="普通项目",
            parent_dir=self.parent, language="zh", speakers=["原说话人"]))
        config = self.store.load_project(root)
        self.assertNotIn("workflow", config)
        self.assertEqual(config["lyrics"], {"status": "builtin_pending"})
        self.assertEqual(config["speakers"][0]["name"], "原说话人")
        self.assertTrue((root / config["speakers"][0]["dataset_path"]).is_dir())
        self.assertTrue((root / config["speakers"][0]["models_path"]).is_dir())

    def test_invalid_workflow_or_owner_not_treated_as_blank_gsv(self):
        root = self.store.create_tool_project(ToolProjectDraft(category="air", name="已存在",
            parent_dir=self.parent, language="en"))
        descriptor = project_descriptor_path(root)
        config = read_json(descriptor)
        config["workflow"] = "unknown"
        write_json(descriptor, config)
        with self.assertRaisesRegex(ProjectError, "工作流"):
            self.store.load_project(root)
        config["workflow"] = "tools"
        config["speakers"][0].pop("role")
        write_json(descriptor, config)
        with self.assertRaisesRegex(ProjectError, "内部音频归属"):
            self.store.load_project(root)

    def test_invalid_name_and_duplicate_keep_existing_project(self):
        draft = ToolProjectDraft(category="land", name="CON", parent_dir=self.parent, language="zh")
        with self.assertRaises(ProjectError):
            self.store.create_tool_project(draft)
        draft.name = "保留项目"
        root = self.store.create_tool_project(draft)
        before = project_descriptor_path(root).read_bytes()
        with self.assertRaises(ProjectError):
            self.store.create_tool_project(draft)
        self.assertEqual(before, project_descriptor_path(root).read_bytes())
        self.assertFalse(list(self.parent.glob(".voicepack-creating-*")))


class ToolCreationWizardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="tools wizard 中文 ")
        self.addCleanup(self.temporary.cleanup)
        self.parent = Path(self.temporary.name)
        self.store = ProjectStore(self.parent / "recent.json")
        self.host = QWidget()
        self.host.resize(1240, 820)
        self.wizard = ToolCreationWizard(QPixmap(), self.store, self.host, False)
        self.wizard.resize(self.host.size())
        self.wizard.parent_input.setText(str(self.parent))
        self.addCleanup(self.close_host)

    def close_host(self):
        from shiboken6 import isValid
        if isValid(self.host):
            self.host.deleteLater()
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

    def wait_finished(self):
        deadline = time.monotonic() + 4
        while self.wizard._busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)  # Let the existing Python pool job run.
        self.assertFalse(self.wizard._busy)

    def to_last_step(self, category="land", name="工具验收"):
        (self.wizard.land_button if category == "land" else self.wizard.air_button).click()
        self.wizard._go_next()
        self.wizard.name_input.setText(name)
        self.wizard._go_next()
        self.wizard.language_input.setCurrentText("jp")

    def test_reuses_real_wizard_three_pages_and_same_panel_geometry(self):
        self.assertIsInstance(self.wizard, CreationWizard)
        self.assertNotIsInstance(self.wizard, QDialog)
        self.assertEqual(self.wizard._steps(), ("类别", "项目名称", "制作语种"))
        self.assertEqual(self.wizard.pages.count(), 3)
        self.assertFalse(self.wizard.speaker_rows)
        self.assertFalse(hasattr(self.wizard, "speakers_layout"))
        self.assertFalse(hasattr(self.wizard, "lyrics_scroll"))
        self.assertFalse(hasattr(self.wizard, "file_button"))
        self.assertEqual(self.wizard.language_input.count(), 3)
        ordinary = CreationWizard(QPixmap(), self.store, self.host, False)
        ordinary.resize(self.host.size())
        for step in range(3):
            self.wizard.step_index = ordinary.step_index = step
            self.wizard._update_step()
            ordinary._update_step()
            self.assertEqual(self.wizard.panel.geometry(), ordinary.panel.geometry())
            self.assertEqual(self.wizard.progress.position, float(step))
            self.assertEqual(self.wizard.progress.steps, self.wizard._steps())
        ordinary.land_button.click()
        self.assertEqual(len(ordinary._steps()), 5)
        ordinary.air_button.click()
        self.assertEqual(len(ordinary._steps()), 4)
        self.assertTrue(ordinary.speaker_rows)
        ordinary.deleteLater()

    def test_both_categories_create_with_no_speaker_lyrics_or_gsv_requirement(self):
        for category in ("air", "land"):
            self.wizard = ToolCreationWizard(QPixmap(), self.store, self.host, False)
            self.wizard.parent_input.setText(str(self.parent))
            self.to_last_step(category, "三步 " + category)
            created = QSignalSpy(self.wizard.created)
            self.wizard._go_next()
            self.wait_finished()
            self.assertEqual(created.count(), 1)
            config = self.store.load_project(Path(created.at(0)[0]))
            self.assertEqual((config["workflow"], config["category"], config["language"]),
                             ("tools", category, "jp"))

    def test_async_create_deduplicates_and_busy_blocks_back_escape_close(self):
        from threading import Event
        entered, release = Event(), Event()
        real_create = self.store.create_tool_project
        def create(draft):
            entered.set()
            release.wait(3)
            return real_create(draft)
        self.to_last_step()
        created = QSignalSpy(self.wizard.created)
        dismissed = QSignalSpy(self.wizard.dismissed)
        with patch.object(self.store, "create_tool_project", side_effect=create) as call:
            self.wizard._go_next()
            self.assertTrue(entered.wait(1))
            self.assertFalse(self.wizard.next_button.isEnabled())
            self.assertFalse(self.wizard.close_button.isEnabled())
            self.wizard._go_next()
            self.wizard._go_back()
            self.wizard.request_close()
            self.assertEqual(self.wizard.step_index, 2)
            self.assertEqual(dismissed.count(), 0)
            self.assertFalse(self.wizard.confirm_close())
            release.set()
            self.wait_finished()
        self.assertEqual(call.call_count, 1)
        self.assertEqual(created.count(), 1)

    def test_async_failure_preserves_draft_and_retry_succeeds(self):
        self.to_last_step()
        created = QSignalSpy(self.wizard.created)
        with patch.object(self.store, "create_tool_project", side_effect=ProjectError("模拟写入失败")):
            self.wizard._go_next()
            self.wait_finished()
        self.assertEqual(created.count(), 0)
        self.assertEqual(self.wizard.name_input.text(), "工具验收")
        self.assertEqual(self.wizard.language_input.currentText(), "jp")
        self.assertIn("写入失败", self.wizard.error_label.text())
        self.assertTrue(self.wizard.next_button.isEnabled())
        self.wizard._go_next()
        self.wait_finished()
        self.assertEqual(created.count(), 1)

    def test_close_confirmation_and_back_keep_unsaved_values(self):
        self.assertTrue(self.wizard.confirm_close())
        self.to_last_step(name="保留输入")
        self.wizard._go_back()
        self.assertEqual(self.wizard.name_input.text(), "保留输入")
        self.wizard._go_next()
        self.assertEqual(self.wizard.language_input.currentText(), "jp")
        with patch("voicepack_ui.create_wizard.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(self.wizard.confirm_close())
        with patch("voicepack_ui.create_wizard.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.assertTrue(self.wizard.confirm_close())

    def test_same_interruptible_progress_animation_and_reduced_motion(self):
        animated = ToolCreationWizard(QPixmap(), self.store, self.host, True)
        animated.resize(self.host.size())
        animated.air_button.click()
        animated._go_next()
        self.assertEqual(animated._progress_animation.duration(), 180)
        animated.name_input.setText("快速切页")
        animated.parent_input.setText(str(self.parent))
        animated._go_next()
        animated._go_back()
        animated._go_next()
        QTest.qWait(220)
        self.assertEqual(animated.pages.currentIndex(), 2)
        self.assertAlmostEqual(animated.progress.position, 2, places=1)
        self.assertIsNone(self.wizard._progress_animation)
        animated.stop_animations()
        animated.deleteLater()

    def test_small_and_scaled_host_keeps_panel_and_actions_inside(self):
        self.to_last_step()
        self.host.show()
        self.wizard.show()
        for width, height in ((820, 620), (1100, 760), (1600, 940)):
            self.host.resize(width, height)
            self.wizard.resize(self.host.size())
            self.app.processEvents()
            panel = self.wizard.panel
            self.assertTrue(self.wizard.rect().contains(panel.geometry()))
            for widget in (self.wizard.language_input, self.wizard.next_button, self.wizard.back_button):
                self.assertTrue(widget.isVisible())
                point = widget.mapTo(panel, widget.rect().bottomRight())
                self.assertTrue(panel.rect().contains(point))

    def test_parent_destroyed_during_async_job_does_not_access_deleted_qt_object(self):
        from threading import Event
        from PySide6.QtCore import QThreadPool
        from shiboken6 import isValid
        entered, release = Event(), Event()
        def create(draft):
            entered.set()
            release.wait(3)
            return self.parent / "销毁后完成"
        self.to_last_step()
        completed = []
        self.wizard.created.connect(completed.append)
        with patch.object(self.store, "create_tool_project", side_effect=create):
            self.wizard._go_next()
            self.assertTrue(entered.wait(1))
            self.host.deleteLater()
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertFalse(isValid(self.wizard))
            release.set()
            self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            self.app.processEvents()
        self.assertEqual(completed, [])

    def test_window_reuses_overlay_and_entry_names_without_modal_dialog(self):
        from voicepack_ui.tools_window import ToolsProjectWindow
        window = ToolsProjectWindow(self.store, object(), animate=False)
        self.addCleanup(window.deleteLater)
        window.show()
        window.open_wizard()
        self.app.processEvents()
        wizard = window.wizard
        self.assertIsInstance(wizard, ToolCreationWizard)
        self.assertFalse(window.base.isEnabled())
        self.assertEqual(window.layers.count(), 2)
        window.open_wizard()
        self.assertIs(window.wizard, wizard)
        self.assertEqual(window.layers.count(), 2)
        self.assertEqual(window.begin_button.text(), "新建项目")
        self.assertEqual(window.create_button.text(), "＋ 新建项目")
        wizard.request_close()
        self.assertIsNone(window.wizard)
        self.assertTrue(window.base.isEnabled())
        window.close()

    def test_locate_external_product_does_not_require_model_or_export_history(self):
        from types import SimpleNamespace
        from voicepack_ui.tools_window import ToolsProjectWindow
        window = ToolsProjectWindow(self.store, object(), animate=False)
        self.addCleanup(window.deleteLater)
        product = self.parent / '外部 成品.wav'
        product.write_bytes(b'fixture')
        window.view = SimpleNamespace(config={'category': 'land'}, _active_slot='slot1',
            _completion_snapshot={'completed': {'slot1': {'path': str(product)}}})
        window.controller = object()
        with patch('PySide6.QtCore.QProcess.startDetached', return_value=True) as launch:
            window.locate_export('slot1')
        launch.assert_called_once_with('explorer.exe', ['/select,', str(product)])
        window.view = window.controller = None


if __name__ == "__main__":
    unittest.main()
