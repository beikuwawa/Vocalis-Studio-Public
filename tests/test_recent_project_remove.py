"""Recent-card removal never deletes project assets or starts model tasks."""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from voicepack_ui.project_store import ProjectDraft, ProjectError, ProjectStore
from voicepack_ui.project_workspace import ProjectWorkspaceWindow, RecentProjectRow
from voicepack_backend.project_paths import project_descriptor_path


class RecentProjectRemoveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        temporary = tempfile.TemporaryDirectory(prefix="recent 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = ProjectStore(self.root / "appdata/recent.json")
        self.project = self.store.create_project(ProjectDraft(category="air", name="保留项目",
            parent_dir=self.root, language="zh", speakers=["甲"]))
        self.asset = self.project / "用户文件.wav"
        self.asset.write_bytes(b"original user asset")
        self.store.record_opened(self.project)

    def workspace(self):
        window = ProjectWorkspaceWindow(self.store, animate=False)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def rows(self, window):
        return [window.recent_layout.itemAt(i).widget() for i in range(window.recent_layout.count())
                if isinstance(window.recent_layout.itemAt(i).widget(), RecentProjectRow)]

    def test_remove_only_one_location_preserves_same_id_copy_and_reopen(self):
        second = self.root / "同ID 副本"
        shutil.copytree(self.project, second)
        self.store.record_opened(second)
        before = project_descriptor_path(self.project).read_bytes()
        self.assertTrue(self.store.remove_recent(self.project))
        self.assertEqual([e.path for e in self.store.list_recent_details()], [second])
        self.assertEqual(project_descriptor_path(self.project).read_bytes(), before)
        self.assertEqual(self.asset.read_bytes(), b"original user asset")
        self.assertFalse(self.store.remove_recent(self.project))
        self.store.record_opened(self.project)
        self.assertEqual(self.store.list_recent_details()[0].path, self.project)

    def test_legacy_missing_location_can_be_removed_without_deleting_files(self):
        missing = self.root / "失联项目"
        self.store.recent_index.write_text(json.dumps({"version": 1,
            "paths": [str(missing), str(self.project)]}), encoding="utf-8")
        self.assertTrue(self.store.remove_recent(missing))
        self.assertEqual(json.loads(self.store.recent_index.read_text("utf-8"))["paths"], [str(self.project)])
        self.assertTrue(self.asset.exists())

    def test_atomic_write_failure_and_invalid_index_preserve_bytes(self):
        before = self.store.recent_index.read_bytes()
        with patch("voicepack_ui.project_store._atomic_json_write", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(ProjectError, "disk full"):
                self.store.remove_recent(self.project)
        self.assertEqual(self.store.recent_index.read_bytes(), before)
        self.store.recent_index.write_bytes(b"broken")
        with self.assertRaises(ProjectError):
            self.store.remove_recent(self.project)
        self.assertEqual(self.store.recent_index.read_bytes(), b"broken")

    def test_hover_control_is_independent_of_open_and_double_click(self):
        window = self.workspace()
        row = self.rows(window)[0]
        clicked, remove = QSignalSpy(row.clicked), QSignalSpy(row.remove_requested)
        QTest.mouseMove(window.back_button, QPoint(2, 2))
        QTest.mouseMove(row, QPoint(15, 40))
        self.app.processEvents()
        self.assertTrue(row.remove_button.isVisible())
        self.assertTrue(row.rect().contains(row.remove_button.geometry()))
        # Disconnect the confirmation slot to observe only the actual control.
        row.remove_requested.disconnect(window._remove_recent)
        QTest.mouseClick(row.remove_button, Qt.MouseButton.LeftButton)
        QTest.mouseDClick(row.remove_button, Qt.MouseButton.LeftButton)
        self.assertEqual(clicked.count(), 0)
        self.assertEqual(remove.count(), 1)

    def test_confirmation_cancel_failure_and_success_do_not_open_or_delete(self):
        window = self.workspace()
        row = self.rows(window)[0]
        entry = self.store.list_recent_details()[0]
        before = self.store.recent_index.read_bytes()
        with patch.object(window, "open_project") as opened, patch(
                "voicepack_ui.project_workspace.ProjectWorkspaceWindow._removal_choice", return_value="cancel"):
            row.remove_button.click()
            opened.assert_not_called()
        self.assertEqual(self.store.recent_index.read_bytes(), before)
        with patch.object(window, "_removal_choice", return_value="keep"), patch(
                "voicepack_ui.project_store._atomic_json_write", side_effect=OSError("permission failure")), patch(
                "voicepack_ui.project_workspace.QMessageBox.warning") as warning:
            window._remove_recent(entry)
            warning.assert_called_once()
        self.assertEqual(len(self.rows(window)), 1)
        self.assertEqual(self.store.recent_index.read_bytes(), before)
        with patch.object(window, "_removal_choice", return_value="keep"):
            window._remove_recent(entry)
        self.assertEqual(self.rows(window), [])
        self.assertEqual(self.asset.read_bytes(), b"original user asset")
        self.store.record_opened(self.project)
        window.refresh_recent()
        self.assertEqual(len(self.rows(window)), 1)

    def test_three_explicit_choices_show_exact_project_root(self):
        window = self.workspace()
        entry = self.store.list_recent_details()[0]
        seen = {}
        def choose_cancel(dialog):
            seen["labels"] = [button.text() for button in dialog.buttons()]
            seen["text"] = dialog.text()
            next(button for button in dialog.buttons() if button.text() == "取消").click()
            return 0
        with patch.object(QMessageBox, "exec", new=choose_cancel):
            self.assertEqual(window._removal_choice(entry), "cancel")
        self.assertEqual(set(seen["labels"]), {"仅移除列表，保留项目文件", "删除项目及其磁盘文件", "取消"})
        self.assertIn(str(self.project.resolve()), seen["text"])

    def test_disk_delete_guard_preserves_project_when_task_or_session_active(self):
        window = self.workspace()
        entry = self.store.list_recent_details()[0]
        manager = window.training.task_manager
        with patch.object(manager, "has_active", return_value=True), patch.object(
                QMessageBox, "information") as info, patch("voicepack_ui.project_workspace.QThreadPool.globalInstance") as pool:
            window._delete_project(entry)
            info.assert_called_once()
            pool.assert_not_called()
        with patch.object(manager, "has_active", return_value=False), patch.object(
                manager, "has_live_session", return_value=True), patch.object(
                QMessageBox, "information") as info, patch("voicepack_ui.project_workspace.QThreadPool.globalInstance") as pool:
            window._delete_project(entry)
            info.assert_called_once()
            pool.assert_not_called()
        self.assertTrue(project_descriptor_path(self.project).is_file())
        self.assertEqual(self.asset.read_bytes(), b"original user asset")

    def test_recycled_project_restore_is_explicit_not_automatic(self):
        window = self.workspace()
        state = self.project / ".vocalis-access.json"
        identity = self.store.load_project(self.project)["project_id"]
        state.write_text(json.dumps({"state": "deleting", "project_id": identity}), encoding="utf8")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No), patch.object(
                window, "_delete_project") as restore:
            self.assertFalse(window.open_project(self.project))
            restore.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), patch.object(
                window, "_delete_project") as restore:
            self.assertFalse(window.open_project(self.project))
            self.assertEqual(restore.call_args.kwargs, {"restore": True})
        self.assertEqual(json.loads(state.read_text("utf8"))["state"], "deleting")
