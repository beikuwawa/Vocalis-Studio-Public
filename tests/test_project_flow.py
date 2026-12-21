"""Persistence and focused UI checks for the phase-two project flow."""

from __future__ import annotations

import os
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QScrollArea  # noqa: E402

from voicepack_backend.project_paths import project_descriptor_path  # noqa: E402
from voicepack_ui.main_window import MainWindow  # noqa: E402
from voicepack_ui.project_workspace import RecentProjectRow  # noqa: E402
from voicepack_ui.project_store import (  # noqa: E402
    ProjectDraft, ProjectError, ProjectStore, TEMPLATE_NAME, TEMPLATE_PATH,
)


class ProjectFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.parent = self.root / "projects"
        self.store = ProjectStore(self.root / "appdata" / "recent_projects.json")

    def _draft(self, *, category="air", name="测试项目", speakers=None,
               lyrics_mode=None, lyrics_source=None) -> ProjectDraft:
        return ProjectDraft(category=category, name=name, parent_dir=self.parent,
                            language="简体中文", speakers=speakers or ["甲"],
                            lyrics_mode=lyrics_mode, lyrics_source=lyrics_source)

    def test_air_project_structure_and_restart_recent(self) -> None:
        project = self.store.create_project(self._draft())
        config = self.store.load_project(project)
        self.assertEqual((config["category"], config["language"]), ("air", "zh"))
        self.assertEqual(config["lyrics"], {"status": "builtin_pending"})
        self.assertEqual(len(config["speakers"]), 1)
        self.assertTrue((project / config["speakers"][0]["dataset_path"]).is_dir())
        self.assertTrue((project / config["speakers"][0]["models_path"]).is_dir())
        self.assertFalse((project / "lyrics").exists())
        from voicepack_backend.export_settings import ExportSettingsStore, export_defaults, export_directory
        export_settings, export_revision = ExportSettingsStore(project).load()
        self.assertEqual(export_settings, dict(export_defaults(), export_root='导出成品'))
        self.assertEqual(export_revision, 1)
        self.assertTrue(export_directory(project, config, export_settings,
                                         language=config["language"], air=True).is_dir())
        self.store.record_opened(project)
        reopened_store = ProjectStore(self.store.recent_index)
        recent = reopened_store.list_recent()
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0][0], project)
        self.assertEqual(reopened_store.load_project(recent[0][0])["name"], "测试项目")

    def test_land_later_template_and_supplemental_import(self) -> None:
        project = self.store.create_project(self._draft(
            category="land", name="陆战多人", speakers=["甲", "乙"], lyrics_mode="later"))
        config = self.store.load_project(project)
        self.assertEqual(config["lyrics"]["status"], "pending_import")
        self.assertEqual(config["lyrics"]["template_path"], "台词/导入原表/Vocalis 适配台词表_陆战.xlsx")
        self.assertEqual(len(config["speakers"]), 2)
        self.assertEqual(len({speaker["id"] for speaker in config["speakers"]}), 2)
        self.assertTrue((project / "台词/导入原表" / TEMPLATE_NAME).is_file())
        for speaker in config["speakers"]:
            self.assertTrue((project / speaker["dataset_path"]).is_dir())
            self.assertTrue((project / speaker["models_path"]).is_dir())
        imported = self.store.import_lyrics(project, TEMPLATE_PATH)
        self.assertEqual(imported["lyrics"]["status"], "pending_parse")
        self.assertEqual((project / "台词/导入原表/source.xlsx").read_bytes(), TEMPLATE_PATH.read_bytes())
        self.assertEqual(self.store.load_project(project)["lyrics"]["status"], "pending_parse")
        with self.assertRaises(ProjectError):
            self.store.import_lyrics(project, TEMPLATE_PATH)

    def test_land_existing_workbook_is_copied_without_parsing(self) -> None:
        project = self.store.create_project(self._draft(
            category="land", name="已填台词", lyrics_mode="file", lyrics_source=TEMPLATE_PATH))
        config = self.store.load_project(project)
        self.assertEqual(config["lyrics"]["status"], "pending_parse")
        self.assertEqual(config["lyrics"]["original_filename"], TEMPLATE_NAME)
        self.assertEqual((project / "台词/导入原表/source.xlsx").read_bytes(), TEMPLATE_PATH.read_bytes())

    def test_validation_and_failed_creation_leave_no_project(self) -> None:
        invalid = (
            self._draft(name="   "), self._draft(name="CON"), self._draft(name="bad:name"),
            self._draft(speakers=["甲", "甲"]), self._draft(speakers=[" "]),
            self._draft(category="land", lyrics_mode=None),
        )
        for draft in invalid:
            with self.subTest(draft=draft):
                with self.assertRaises(ProjectError):
                    self.store.create_project(draft)
        bad_xlsx = self.root / "broken.xlsx"
        bad_xlsx.write_text("not an Excel workbook", encoding="utf-8")
        with self.assertRaises(ProjectError):
            self.store.create_project(self._draft(category="land", lyrics_mode="file", lyrics_source=bad_xlsx))
        with patch("voicepack_ui.project_store.shutil.copy2", side_effect=OSError("disk failure")):
            with self.assertRaises(ProjectError):
                self.store.create_project(self._draft(category="land", lyrics_mode="later"))
        with patch("voicepack_backend.export_settings.ExportSettingsStore.ensure", side_effect=OSError("settings disk failure")):
            with self.assertRaises(ProjectError):
                self.store.create_project(self._draft(name="导出设置保存失败"))
        self.assertFalse((self.parent / "导出设置保存失败").exists())
        self.assertFalse((self.parent / "测试项目").exists())
        self.assertEqual(list(self.parent.glob(".voicepack-creating-*")), [])

    def test_duplicate_name_casefold(self) -> None:
        self.store.create_project(self._draft(name="Sample"))
        with self.assertRaises(ProjectError):
            self.store.create_project(self._draft(name="sample"))

    def test_wizard_steps_keyboard_and_restart_overview(self) -> None:
        window = MainWindow(animate=False, store=self.store)
        window.show()
        self.app.processEvents()
        project_card = window.cards[0]
        project_card.setFocus()
        QTest.keyClick(project_card, Qt.Key.Key_Return)
        self.app.processEvents()
        workspace = window.project_window
        self.assertIsNotNone(workspace)
        self.assertFalse(window.isVisible())
        self.assertIsNone(workspace.wizard)
        workspace.new_button.click()
        wizard = workspace.wizard
        self.assertIsNotNone(wizard)
        self.assertFalse(wizard.next_button.isEnabled())
        wizard.land_button.setFocus()
        QTest.keyClick(wizard.land_button, Qt.Key.Key_Return)
        self.assertEqual(len(wizard._steps()), 5)
        wizard.air_button.click()
        self.assertEqual(len(wizard._steps()), 4)
        wizard.next_button.setFocus()
        QTest.keyClick(wizard.next_button, Qt.Key.Key_Return)
        self.assertEqual(wizard.step_index, 1)
        wizard.name_input.setText("界面创建")
        wizard.parent_input.setText(str(self.parent))
        wizard._go_next()
        wizard.language_input.setCurrentText("自定义语种")
        wizard._go_next()
        wizard.speaker_rows[0][1].setText("说话人甲")
        wizard._go_back()
        self.assertEqual(wizard.language_input.currentText(), "自定义语种")
        wizard._go_next()
        wizard._go_next()
        self.app.processEvents()
        self.assertIsNone(workspace.wizard)
        self.assertIs(workspace.pages.currentWidget(), workspace.training)
        self.assertEqual(workspace.overview.config["speakers"][0]["name"], "说话人甲")
        workspace.close()
        self.assertTrue(window.isVisible())
        window.close()

        restarted = MainWindow(animate=False, store=ProjectStore(self.store.recent_index))
        restarted.show()
        self.app.processEvents()
        self.assertEqual(len(restarted._recent_buttons), 1)
        restarted._recent_buttons[0][0].click()
        self.assertEqual(restarted.project_window.overview.config["name"], "界面创建")
        self.assertEqual(restarted.project_window.overview.config["lyrics"]["status"], "builtin_pending")
        restarted.project_window.close()
        restarted.close()

    def test_land_wizard_multi_speaker_restart_and_overview_import(self) -> None:
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        workspace.open_wizard()
        wizard = workspace.wizard
        wizard.land_button.click()
        wizard._go_next()
        wizard.name_input.setText("陆战界面项目")
        wizard.parent_input.setText(str(self.parent))
        wizard._go_next()
        wizard.language_input.setCurrentText("Русский")
        wizard._go_next()
        wizard.speaker_rows[0][1].setText("甲")
        wizard._add_speaker(mark_dirty=True)
        wizard.speaker_rows[1][1].setText("乙")
        wizard._go_next()
        wizard.later_button.click()
        wizard._go_next()
        self.app.processEvents()
        self.assertEqual(workspace.overview.config["lyrics"]["status"], "pending_import")
        workspace.close()
        window.close()

        restarted = MainWindow(animate=False, store=ProjectStore(self.store.recent_index))
        restarted.show()
        self.app.processEvents()
        restarted._recent_buttons[0][0].click()
        workspace = restarted.project_window
        config = workspace.overview.config
        self.assertEqual(config["language"], "Русский")
        self.assertEqual([speaker["name"] for speaker in config["speakers"]], ["甲", "乙"])
        self.assertEqual(config["lyrics"]["status"], "pending_import")
        with patch("voicepack_ui.project_overview.QFileDialog.getOpenFileName", return_value=(str(TEMPLATE_PATH), "")):
            with patch.object(QMessageBox, "information"):
                workspace.overview._import_lyrics()
        self.assertEqual(workspace.overview.config["lyrics"]["status"], "pending_parse")
        workspace.close()
        restarted.close()

    def test_wizard_discard_and_responsive_panel(self) -> None:
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        workspace.open_wizard()
        wizard = workspace.wizard
        for width, height in ((960, 640), (1280, 800), (1600, 960)):
            workspace.resize(width, height)
            self.app.processEvents()
            self.assertLess(wizard.panel.width(), width)
            self.assertLess(wizard.panel.height(), height)
            self.assertGreaterEqual(wizard.panel.x(), 0)
            self.assertGreaterEqual(wizard.panel.y(), 0)
            self.assertLessEqual(wizard.panel.geometry().right(), width)
            self.assertLessEqual(wizard.panel.geometry().bottom(), height)
        wizard.air_button.click()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.assertFalse(wizard.confirm_close())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            QTest.keyClick(wizard.air_button, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertIsNone(workspace.wizard)
        workspace.close()
        window.close()

    def test_legacy_language_and_custom_language_reopen_without_rewrite(self) -> None:
        project = self.store.create_project(self._draft(name="旧项目"))
        config_file = project_descriptor_path(project, must_exist=True)
        content = config_file.read_text(encoding="utf-8")
        config_file.write_text(content.replace('"language": "zh"', '"language": "简体中文"'), encoding="utf-8")
        original = config_file.read_bytes()
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_project(project)
        self.assertEqual(window.project_window.overview.language_value.text(), "zh")
        self.assertEqual(config_file.read_bytes(), original)
        window.project_window.close()
        window.close()
        custom = self.store.create_project(ProjectDraft(
            category="air", name="自定义", parent_dir=self.parent,
            language="Русский", speakers=["甲"],
        ))
        self.assertEqual(self.store.load_project(custom)["language"], "Русский")

    def test_language_combo_states_and_fast_step_changes(self) -> None:
        window = MainWindow(animate=True, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        workspace.open_wizard()
        wizard = workspace.wizard
        wizard.air_button.click()
        wizard._go_next()
        wizard.name_input.setText("快速切换")
        wizard.parent_input.setText(str(self.parent))
        wizard._go_next()
        wizard._go_back()
        wizard._go_next()
        QTest.qWait(260)
        self.assertEqual(wizard.step_index, 2)
        self.assertEqual(wizard.pages.currentIndex(), 2)
        self.assertAlmostEqual(wizard.progress.position, 2.0, places=1)
        combo = wizard.language_input
        self.assertEqual([combo.itemText(i) for i in range(combo.count())], ["zh", "en", "jp"])
        self.assertFalse(combo.grab().isNull())
        combo.setFocus()
        QTest.mouseMove(combo, QPoint(combo.width() - 15, combo.height() // 2))
        self.app.processEvents()
        self.assertFalse(combo.grab().isNull())
        combo.showPopup()
        self.app.processEvents()
        self.assertTrue(combo.view().isVisible())
        combo.hidePopup()
        combo.setEnabled(False)
        self.assertFalse(combo.grab().isNull())
        combo.setEnabled(True)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            workspace.close()
            self.assertTrue(workspace.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            workspace.close()
        self.assertTrue(window.isVisible())
        window.close()

    def test_reduced_motion_stays_immediate_at_minimum_size(self) -> None:
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        workspace.resize(900, 600)
        workspace.open_wizard()
        wizard = workspace.wizard
        wizard.air_button.click()
        wizard._go_next()
        wizard.name_input.setText("无动画")
        wizard.parent_input.setText(str(self.parent))
        wizard._go_next()
        self.app.processEvents()
        self.assertIsNone(wizard._progress_animation)
        self.assertIsNone(wizard.panel.graphicsEffect())
        self.assertIsNone(wizard.pages.currentWidget().graphicsEffect())
        self.assertEqual(wizard.progress.position, 2.0)
        self.assertLess(wizard.panel.geometry().right(), workspace.width())
        self.assertLess(wizard.panel.geometry().bottom(), workspace.height())
        self.assertGreater(wizard.language_input.width(), 300)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            workspace.close()
        window.close()

    def test_recent_metadata_sort_and_legacy_index(self) -> None:
        air = self.store.create_project(self._draft(name="旧空战"))
        land = self.store.create_project(self._draft(
            category="land", name="陆战双人", speakers=["甲", "乙"], lyrics_mode="later"))
        self.store.recent_index.parent.mkdir(parents=True, exist_ok=True)
        self.store.recent_index.write_text(json.dumps({
            "version": 1, "paths": [str(air), str(land)]
        }), encoding="utf-8")
        descriptor = project_descriptor_path(land, must_exist=True)
        project_before = descriptor.read_bytes()
        legacy = self.store.list_recent_details()
        self.assertEqual([entry.path for entry in legacy], [air, land])
        self.assertTrue(all(entry.last_opened_at is None for entry in legacy))
        self.store.record_opened(land)
        restarted_store = ProjectStore(self.store.recent_index)
        recent = restarted_store.list_recent_details()
        self.assertEqual([entry.path for entry in recent], [land, air])
        self.assertIsNotNone(recent[0].last_opened_at)
        self.assertIsNone(recent[1].last_opened_at)
        self.assertIn("最近打开 未记录", RecentProjectRow(recent[1]).accessibleName())
        self.assertEqual(restarted_store.list_recent()[0][0], land)
        self.assertEqual(descriptor.read_bytes(), project_before)
        self.assertEqual(json.loads(self.store.recent_index.read_text(encoding="utf-8"))["version"], 3)
        self.store.record_opened(air)
        self.assertEqual([entry.path for entry in restarted_store.list_recent_details()], [air, land])

        window = MainWindow(animate=False, store=restarted_store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        rows = workspace.landing.findChildren(RecentProjectRow)
        self.assertEqual(len(rows), 2)
        self.assertIn("旧空战", rows[0].accessibleName())
        self.assertIn("制作语种 zh", rows[0].accessibleName())
        self.assertIn("1 位说话人", rows[0].accessibleName())
        self.assertIn("2 位说话人", rows[1].accessibleName())
        self.assertEqual(len(workspace.findChildren(type(workspace.new_button), "newProject")), 1)
        rows[0].click()
        self.assertEqual(workspace.overview.config["name"], "旧空战")
        workspace.close()
        window.close()

    def test_recent_workspace_empty_and_scrollable_limit(self) -> None:
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        labels = [label.text() for label in workspace.landing.findChildren(QLabel)]
        self.assertIn("暂无项目，点击右上角新建项目", labels)
        self.assertEqual(len(workspace.landing.findChildren(type(workspace.new_button), "newProject")), 0)
        workspace.close()
        window.close()

        for index in range(12):
            project = self.store.create_project(self._draft(name=f"项目{index:02d}"))
            self.store.record_opened(project)
        window = MainWindow(animate=False, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        workspace.resize(900, 600)
        self.app.processEvents()
        self.assertEqual(len(workspace.landing.findChildren(RecentProjectRow)), 12)
        self.assertEqual(len(self.store.list_recent()), 5)
        scroll = workspace.landing.findChild(QScrollArea)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        workspace.close()
        window.close()

    def test_wizard_content_is_rendered_immediately_after_switch(self) -> None:
        def has_dark_content(widget) -> bool:
            image = widget.grab().toImage()
            for y in range(0, image.height(), 3):
                for x in range(0, image.width(), 3):
                    color = image.pixelColor(x, y)
                    if color.red() < 110 and color.green() < 110 and color.blue() < 110:
                        return True
            return False

        window = MainWindow(animate=True, store=self.store)
        window.show()
        window._open_workspace()
        workspace = window.project_window
        for category in ("air", "land"):
            workspace.open_wizard()
            wizard = workspace.wizard
            self.assertIsNone(wizard.panel.graphicsEffect())
            self.assertIsNone(wizard.pages.currentWidget().graphicsEffect())
            self.assertTrue(wizard.air_button.isVisible())
            self.assertTrue(wizard.land_button.isVisible())
            self.assertTrue(has_dark_content(wizard.air_button))
            (wizard.air_button if category == "air" else wizard.land_button).click()
            self.assertEqual(len(wizard._steps()), 4 if category == "air" else 5)
            wizard.next_button.click()
            self.assertEqual(wizard.step_index, 1)
            self.assertIsNone(wizard.pages.currentWidget().graphicsEffect())
            self.assertTrue(wizard.name_input.isVisible())
            self.assertTrue(wizard.parent_input.isVisible())
            self.assertTrue(has_dark_content(wizard.parent_input))
            wizard.name_input.setText(f"保留-{category}")
            for _ in range(5):
                wizard.back_button.click()
                self.assertTrue(wizard.air_button.isVisible())
                self.assertTrue(has_dark_content(wizard.air_button))
                wizard.next_button.click()
                self.assertEqual(wizard.name_input.text(), f"保留-{category}")
                self.assertTrue(has_dark_content(wizard.parent_input))
            QTest.qWait(25)
            self.assertTrue(has_dark_content(wizard.parent_input))
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                wizard.request_close()
            self.assertIsNone(workspace.wizard)
        workspace.close()
        window.close()


if __name__ == "__main__":
    unittest.main()
