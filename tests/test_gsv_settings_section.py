"""Presentation-only checks; no task, model, ASR or GPU is started."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QScrollArea, QVBoxLayout, QWidget

from voicepack_ui.gsv_settings_section import SynthesisSettingsSection
from voicepack_ui.ui_theme import apply_theme
from tests import test_land_workspace as _existing_land_tests
from tests import test_air_workspace as _existing_air_tests
from tests import test_audio_workspace as _existing_audio_tests


def setUpModule():
    global _theme_app
    _theme_app = QApplication.instance() or QApplication([])
    _theme_app.setFont(QFont("Microsoft YaHei UI", 10))
    apply_theme(_theme_app)


class SynthesisSectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = QWidget()
        layout = QVBoxLayout(self.host)
        self.content = QWidget()
        self.content.setMinimumHeight(160)
        form = QVBoxLayout(self.content)
        self.input = QLineEdit("保留当前模型与参考草稿")
        form.addWidget(self.input)
        self.section = SynthesisSettingsSection(self.content)
        self.section.setContentHeight(160)
        layout.addWidget(self.section)
        self.space = QWidget()
        layout.addWidget(self.space, 1)
        self.host.resize(700, 500)
        self.host.show()
        self.app.processEvents()

    def tearDown(self):
        self.host.close()
        self.host.deleteLater()
        self.app.processEvents()

    def test_collapse_reuses_original_controls_and_releases_content_space(self):
        original = self.input
        available = self.space.height()
        with patch("voicepack_ui.gsv_settings_section.animations_enabled", return_value=False):
            QTest.mouseClick(self.section.toggle, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertFalse(self.section.body.isVisible())
            self.assertGreater(self.space.height(), available + 100)
            QTest.mouseClick(self.section.toggle, Qt.MouseButton.LeftButton)
        self.assertIs(self.input, original)
        self.assertEqual("保留当前模型与参考草稿", self.input.text())
        self.assertTrue(self.section.body.isVisible())

    def test_animation_interrupt_and_responsive_budget_do_not_reopen_closed_panel(self):
        with patch("voicepack_ui.gsv_settings_section.animations_enabled", return_value=True):
            self.section.setExpanded(False)
            QTest.qWait(30)
            self.section.setExpanded(True)
            QTest.qWait(30)
            self.section.setExpanded(False)
            self.section.setContentHeight(120)
            QTest.qWait(200)
            self.app.processEvents()
        self.assertFalse(self.section.isExpanded())
        self.assertFalse(self.section.body.isVisible())
        self.assertEqual(0, self.section.body.maximumHeight())
        self.section.setExpanded(True)
        QTest.qWait(200)
        self.assertEqual(120, self.section.body.maximumHeight())


class LandDisclosureTests(unittest.TestCase):
    """Reuse the small fake-settings fixture without rerunning its whole module."""
    setUpClass = classmethod(_existing_land_tests.LandWorkspaceTests.setUpClass.__func__)
    setUp = _existing_land_tests.LandWorkspaceTests.setUp
    tearDown = _existing_land_tests.LandWorkspaceTests.tearDown
    def test_settings_fold_preserves_1103_rows_selection_scroll_and_controls(self):
        identity = self.store["order"][18]
        self.page.select_slot(identity)
        self.page.tree.verticalScrollBar().setValue(200)
        before = self.page.tree.verticalScrollBar().value()
        content, settings = self.page.content.height(), self.page.settings_panel
        with patch("voicepack_ui.gsv_settings_section.animations_enabled", return_value=False):
            self.page.settings_section.setExpanded(False)
            self.app.processEvents()
            self.assertGreater(self.page.content.height(), content)
            self.assertEqual(before, self.page.tree.verticalScrollBar().value())
            self.assertEqual(identity, self.page.current_slot_id())
            self.assertIs(settings, self.page.settings_panel)
            self.page.resize(850, 680)
            self.app.processEvents()
            self.assertFalse(self.page.settings_section.body.isVisible())
            self.page.settings_section.setExpanded(True)
            self.app.processEvents()
        self.assertEqual(1103, len(self.page.model.items))

    def test_leaf_checks_hidden_without_removing_selection_or_allocation_signals(self):
        index = self.page.model.index_for_slot(self.store["order"][0])
        self.assertIsNone(index.data(Qt.ItemDataRole.CheckStateRole))
        self.assertFalse(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        self.assertEqual(self.store["items"][self.store["order"][0]]["filename"], index.data())
        self.page.select_slot(self.store["order"][0])
        self.assertTrue(self.page.current_family_id())
        actions = []
        self.page.allocation_requested.connect(lambda *values: actions.append(values))
        self.page._allocate("fill")
        self.assertEqual(1, len(actions))


class AirDisclosureTests(unittest.TestCase):
    setUpClass = classmethod(_existing_air_tests.AirWorkspaceTests.setUpClass.__func__)
    setUp = _existing_air_tests.AirWorkspaceTests.setUp
    wait = _existing_air_tests.AirWorkspaceTests.wait
    check_slots = _existing_air_tests.AirWorkspaceTests.check_slots
    finish = _existing_air_tests.AirWorkspaceTests.finish
    workspace = _existing_air_tests.AirWorkspaceTests.workspace

    def test_air_fold_retains_all_rows_language_and_original_settings_widget(self):
        page = self.workspace()
        self.wait(lambda: page.model.rowCount() == 65)
        panel, language = page.settings_panel, page.language.currentData()
        before = page.table.viewport().height()
        with patch("voicepack_ui.gsv_settings_section.animations_enabled", return_value=False):
            page.settings_section.setExpanded(False)
            self.app.processEvents()
            self.assertGreater(page.table.viewport().height(), before)
            page.resize(960, 640)
            self.app.processEvents()
            self.assertFalse(page.settings_section.body.isVisible())
            page.settings_section.setExpanded(True)
        self.assertEqual(65, page.model.rowCount())
        self.assertEqual(language, page.language.currentData())
        self.assertIs(panel, page.settings_panel)
        self.assertEqual([], self.manager.records())


class FreeDisclosureTests(unittest.TestCase):
    setUpClass = classmethod(_existing_audio_tests.AudioWorkspaceTests.setUpClass.__func__)
    setUp = _existing_audio_tests.AudioWorkspaceTests.setUp
    finish = _existing_audio_tests.AudioWorkspaceTests.finish
    workspace = _existing_audio_tests.AudioWorkspaceTests.workspace

    def test_free_fold_keeps_target_text_visible_and_does_not_request_model_task(self):
        page = self.workspace()
        page.text_edit.setPlainText("保留自由合成文本")
        reference, target = page.reference_edit, page.text_edit
        with patch("voicepack_ui.gsv_settings_section.animations_enabled", return_value=False):
            QTest.mouseClick(page.settings_section.toggle, Qt.MouseButton.LeftButton)
            self.app.processEvents()
        self.assertFalse(page.settings_section.body.isVisible())
        self.assertTrue(page.text_edit.isVisible())
        scroll = page.text_edit.parentWidget()
        while not isinstance(scroll, QScrollArea):
            scroll = scroll.parentWidget()
        viewport = scroll.viewport()
        for widget in (page.text_edit, page.settings_section.toggle):
            displayed = QRect(widget.mapTo(viewport, QPoint()), widget.size())
            self.assertTrue(viewport.rect().contains(displayed),
                            (widget.objectName(), displayed, viewport.rect()))
        self.assertIs(reference, page.reference_edit)
        self.assertIs(target, page.text_edit)
        self.assertEqual("保留自由合成文本", page.text_edit.toPlainText())
        self.assertEqual([], self.manager.records())


if __name__ == "__main__":
    unittest.main()
