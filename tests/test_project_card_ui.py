"""Focused recent-card presentation tests; no project/model worker is started."""
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from voicepack_ui.project_card import ProjectCard
from voicepack_ui.project_store import RecentProject
from voicepack_ui.project_workspace import RecentProjectRow


def entry(*, error="", tools=False):
    return RecentProject(Path("D:/isolated card fixture/中文 项目"), {
        "name": "空战 中文 验收", "category": "air", "language": "zh",
        "project_id": "fixture-id", "speakers": [{"id": "fixture-owner"}],
        "workflow": "tools" if tools else "gsv",
    }, datetime(2026, 10, 23, tzinfo=timezone.utc), error)


class _Manager(QObject):
    record_changed = Signal(object)
    idle = Signal()

    def records(self):
        return []

    def has_active(self, *_args):
        return False

    def has_live_session(self):
        return False


class ProjectCardUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def card(self, **options):
        card = ProjectCard(entry(**options), compact=True)
        card.resize(270, 91)
        card.show()
        self.app.processEvents()
        self.addCleanup(card.deleteLater)
        self.addCleanup(card.close)
        return card

    def test_shared_name_metadata_and_unknown_progress(self):
        card = self.card(tools=True)
        self.assertIn("空战", card.meta_label.text())
        self.assertIn("工具调用", card.meta_label.text())
        self.assertEqual(card.completion_label.text(), "成品待核验")
        self.assertIn("制作语种 zh", card.accessibleName())
        self.assertTrue(issubclass(RecentProjectRow, ProjectCard))

    def test_focus_reveals_independent_actions_with_no_layout_shift(self):
        card = self.card()
        name_width = card.name_label.width()
        card.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        self.assertTrue(card.remove_button.isVisible())
        self.assertTrue(card.directory_button.isVisible())
        self.assertEqual(card.name_label.width(), name_width)
        opened = QSignalSpy(card.clicked)
        removed = QSignalSpy(card.remove_requested)
        directory = QSignalSpy(card.open_directory_requested)
        QTest.mouseClick(card.remove_button, Qt.MouseButton.LeftButton)
        QTest.mouseDClick(card.remove_button, Qt.MouseButton.LeftButton)
        QTest.mouseClick(card.directory_button, Qt.MouseButton.LeftButton)
        self.assertEqual(opened.count(), 0)
        self.assertEqual(removed.count(), 1)
        self.assertEqual(directory.count(), 1)
        QTest.keyClick(card, Qt.Key.Key_Return)
        self.assertEqual(opened.count(), 1)

    def test_verified_counts_unknown_and_failure_are_distinct(self):
        card = self.card()
        card.set_completion_summary({"total": 65, "completed": {"a": {}}, "unknown": {}, "checking": False})
        self.assertEqual(card.completion_label.text(), "成品 1/65 · 1.5%")
        card.set_completion_summary({"total": 65, "completed": {"a": {}}, "unknown": {"b": "denied"}})
        self.assertIn("部分待核验", card.completion_label.text())
        card.set_completion_summary({"errors": {"authority": "denied"}})
        self.assertEqual(card.completion_label.text(), "成品暂不可读取")
        unavailable = self.card(error="descriptor unavailable")
        unavailable.set_completion_summary({"total": 65, "completed": 65})
        self.assertIn("位置失联", unavailable.completion_label.text())

    def test_completion_binding_is_shared_and_stopped_explicitly(self):
        card = self.card(tools=True)
        with patch("voicepack_ui.project_completion.ProjectCompletionBinding") as binding:
            card.bind_completion()
            binding.assert_called_once_with(card, callback=card.set_completion_summary)
            binding.return_value.set_context.assert_called_once_with(card.entry.path, card.entry.config)
            card.stop_completion()
            binding.return_value.stop.assert_called_once()

    def test_home_reuses_card_and_only_list_removal_preserves_files(self):
        from voicepack_ui.main_window import MainWindow
        from unittest.mock import MagicMock
        store = MagicMock()
        store.list_recent_details.return_value = [entry()]
        manager = _Manager()
        with patch("voicepack_ui.main_window.get_task_manager", return_value=manager):
            window = MainWindow(animate=False, store=store)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        card = window._recent_buttons[0][0]
        self.assertIsInstance(card, ProjectCard)
        with patch.object(window, "_open_project") as opened:
            card.click()
            opened.assert_called_once_with(entry().path)
        with patch.object(window, "_removal_choice", return_value="keep"), patch.object(window, "_delete_project") as deleted:
            window._remove_recent(entry())
            store.remove_recent.assert_called_once_with(entry().path)
            deleted.assert_not_called()

    def test_home_cancel_and_active_delete_retain_project(self):
        from voicepack_ui.main_window import MainWindow
        from unittest.mock import MagicMock
        store, manager = MagicMock(), _Manager()
        store.list_recent_details.return_value = [entry()]
        with patch("voicepack_ui.main_window.get_task_manager", return_value=manager):
            window = MainWindow(animate=False, store=store)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        with patch.object(window, "_removal_choice", return_value="cancel"):
            window._remove_recent(entry())
        store.remove_recent.assert_not_called()
        with patch.object(manager, "has_active", return_value=True), patch(
                "voicepack_ui.main_window.QMessageBox.information") as info, patch(
                "voicepack_ui.main_window.QThreadPool.globalInstance") as pool:
            window._delete_project(entry())
        info.assert_called_once()
        pool.assert_not_called()

    def test_lost_tools_location_does_not_construct_training_workspace(self):
        from voicepack_ui.main_window import MainWindow
        from unittest.mock import MagicMock
        store, manager = MagicMock(), _Manager()
        lost = entry(error="lost location", tools=True)
        store.list_recent_details.return_value = [lost]
        with patch("voicepack_ui.main_window.get_task_manager", return_value=manager):
            window = MainWindow(animate=False, store=store)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        new_root = Path("D:/fixture/new location")
        with patch("voicepack_ui.main_window.relocate_recent_project", return_value=new_root) as relocated, patch.object(
                window, "_open_workspace") as training, patch.object(window, "_open_project") as opened:
            window._open_recent(lost)
        relocated.assert_called_once_with(window, store, lost)
        opened.assert_called_once_with(new_root)
        training.assert_not_called()


if __name__ == "__main__":
    unittest.main()
