"""Qt layout regressions only; no project creation, import or model execution."""
import copy
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QStackedWidget, QVBoxLayout, QWidget

from tests import test_land_workspace as fixtures
from voicepack_ui.land_workspace import LandTreeModel, LandTreeView, LandVoicepackWorkspace


class LandColumnLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for name, replacement in (("SynthesisSettingsPanel", fixtures._Settings),
                                  ("ExportSettingsPanel", fixtures._Export),
                                  ("AudioPlayer", fixtures._Player)):
            replacement_patch = patch("voicepack_ui.land_workspace." + name, replacement)
            replacement_patch.start()
            self.addCleanup(replacement_patch.stop)
        self.host = QWidget()
        self.stack = QStackedWidget()
        QVBoxLayout(self.host).addWidget(self.stack)
        self.placeholder = QWidget()
        self.stack.addWidget(self.placeholder)
        self.page = LandVoicepackWorkspace(manager=object())
        self.stack.addWidget(self.page)
        self.host.resize(1500, 950)
        self.store = fixtures.audited_store()
        self.addCleanup(self.close_host)

    def close_host(self):
        self.host.close()
        self.host.deleteLater()
        self.app.processEvents()

    def settle(self):
        self.app.processEvents()
        QTest.qWait(10)
        self.app.processEvents()

    def assert_filled(self, view=None):
        self.settle()
        view = view or self.page.tree
        available = view.viewport().width()
        widths = [view.columnWidth(i) for i in range(4)]
        self.assertEqual(available, sum(widths), (available, widths))
        self.assertEqual([int(available * ratio) for ratio in (.27, .31, .21)], widths[:3])
        self.assertEqual(0, view.horizontalScrollBar().maximum())

    def show_page(self):
        self.host.show()
        self.stack.setCurrentWidget(self.page)
        self.settle()

    def test_first_show_with_data_loaded_while_hidden_fills_all_four_columns(self):
        self.page.set_store(self.store)
        self.assertFalse(self.page.tree.isVisible())
        self.host.show()
        self.settle()
        self.stack.setCurrentWidget(self.page)
        self.assert_filled()
        self.assertEqual(1103, len(self.page.model.items))
        self.assertEqual(self.store, self.page.store)
        self.assertEqual(0, self.page.player.play_calls)

    def test_async_load_reveals_hidden_tree_without_resizing_page(self):
        self.page.set_store({})
        self.show_page()
        self.assertIs(self.page.list_stack.currentWidget(), self.page.empty)
        page_width = self.page.width()
        received = []
        self.page.generate_requested.connect(received.append)
        QTimer.singleShot(0, lambda: self.page.set_store(self.store))
        self.assert_filled()
        self.assertEqual(page_width, self.page.width())
        self.assertIs(self.page.list_stack.currentWidget(), self.page.tree)
        self.assertEqual(1103, len(self.page.model.items))
        self.assertEqual([], received)

    def test_resize_and_scrollbar_geometry_changes_use_actual_viewport(self):
        self.page.set_store(self.store)
        self.show_page()
        for width, height in ((1050, 780), (1780, 1000), (1280, 850)):
            self.host.resize(width, height)
            self.assert_filled()
        page_width = self.page.width()
        self.page.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assert_filled()
        without_scrollbar = self.page.tree.viewport().width()
        self.page.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.assert_filled()
        self.assertLess(self.page.tree.viewport().width(), without_scrollbar)
        self.assertEqual(page_width, self.page.width())

    def test_all_categories_preserve_1103_lyrics_audio_and_mapping(self):
        identity = self.store["order"][0]
        self.store["items"][identity].update(text="保留已有台词", text_revision=7,
            current_audio={"audio_id": "existing-audio", "sha256": "a" * 64},
            history=[{"audio_id": "previous-audio"}])
        before = copy.deepcopy(self.store)
        self.page.set_store(self.store)
        self.show_page()
        expected = ((32, 3, 31, 239, 146, 102, 75), (312, 66, 97))
        for section, categories in enumerate(expected):
            self.page.sections.setCurrentIndex(section)
            for number, count in enumerate(categories):
                self.page.categories.setCurrentIndex(number)
                self.assert_filled()
                self.assertEqual(count, len(self.page.model.slot_nodes))
                self.assertEqual(1103, len(self.page.model.items))
                self.assertEqual(before, self.page.store)
        self.assertEqual(before, self.store)
        self.assertEqual(0, self.page.player.play_calls)

    def test_return_to_hidden_page_uses_new_size_and_preserves_current_slot(self):
        self.page.set_store(self.store)
        self.show_page()
        identity = self.store["order"][0]
        self.assertTrue(self.page.select_slot(identity))
        self.stack.setCurrentWidget(self.placeholder)
        self.host.resize(1750, 1000)
        self.settle()
        self.stack.setCurrentWidget(self.page)
        self.assert_filled()
        self.assertEqual(identity, self.page.current_slot_id())
        self.assertEqual(self.store, self.page.store)

    def test_narrow_view_does_not_use_480_pixel_fallback(self):
        view = LandTreeView()
        model = LandTreeModel(view)
        model.set_store(fixtures.fixture_store())
        view.setModel(model)
        view.header().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        view.header().setStretchLastSection(False)
        self.addCleanup(view.close)
        self.addCleanup(view.deleteLater)
        view.resize(360, 260)
        view.show()
        self.assert_filled(view)
        self.assertLess(sum(view.columnWidth(i) for i in range(4)), 480)
        view.resize(720, 300)
        self.assert_filled(view)


if __name__ == "__main__":
    unittest.main()
