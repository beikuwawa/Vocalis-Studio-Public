"""One portable creation default, without touching real profiles or projects."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QWidget

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.tool_paths import override_tool_paths
from voicepack_ui.create_wizard import CreationWizard
from voicepack_ui.project_store import ProjectDraft, ProjectError, ProjectStore, default_project_parent
from voicepack_ui.tool_creation import ToolCreationWizard


class DefaultProjectLocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="新项目位置 中文 ")
        self.root = Path(self.temporary.name)
        self.program = self.root / "程序 空格"
        self.override = override_tool_paths(self.program)
        self.override.__enter__()
        self.settings = AppSettingsStore(self.program / "user_data")
        self.store = ProjectStore(self.root / "recent.json", settings_store=self.settings)
        self.host = QWidget()
        self.host.resize(1200, 800)
        self.home = None

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        if self.home is not None:
            self.home.close()
            self.home.deleteLater()
        self.host.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.override.__exit__(None, None, None)
        self.temporary.cleanup()

    def save_parent(self, parent):
        document = self.settings.load()
        self.settings.save_general({"project_parent": str(parent)},
                                   expected_revision=document["revision"])

    def wizard(self, *, tools=False):
        cls = ToolCreationWizard if tools else CreationWizard
        return cls(QPixmap(), self.store, self.host, False)

    def finish(self, wizard, category, name):
        wizard.category = category
        wizard.name_input.setText(name)
        wizard.language_input.setCurrentText("zh")
        if isinstance(wizard, ToolCreationWizard):
            wizard.step_index = 2
        else:
            wizard.speaker_rows[0][1].setText("测试说话人")
            wizard.later_button.setChecked(True)
            wizard.step_index = 4 if category == "land" else 3
        spy = QSignalSpy(wizard.created)
        wizard._go_next()
        end = time.monotonic() + 5
        while not spy.count() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertEqual(spy.count(), 1, wizard.error_label.text())
        return Path(spy.at(0)[0])

    def test_both_workflows_and_categories_create_separate_projects_in_one_default(self):
        parent = self.root / "共享 默认项目"
        self.save_parent(parent)
        for tools in (False, True):
            for category in ("air", "land"):
                with self.subTest(tools=tools, category=category):
                    wizard = self.wizard(tools=tools)
                    self.assertEqual(Path(wizard.parent_input.text()), parent)
                    name = ("工具" if tools else "制作") + category
                    project = self.finish(wizard, category, name)
                    self.assertEqual(project, parent / name)
                    config = self.store.load_project(project)
                    self.assertEqual(config["category"], category)
                    self.assertEqual(config.get("workflow", "gsv"), "tools" if tools else "gsv")

    def test_reopened_wizard_reads_new_default_but_open_draft_stays_put(self):
        first, second = self.root / "首次位置", self.root / "新位置 空格"
        self.save_parent(first)
        opened = self.wizard()
        opened.name_input.setText("保留当前输入")
        self.save_parent(second)
        reopened = AppSettingsStore(self.settings.directory)
        self.assertEqual(reopened.default_project_parent(), second)
        self.assertEqual(Path(opened.parent_input.text()), first)
        self.assertEqual(opened.name_input.text(), "保留当前输入")
        self.assertEqual(Path(self.wizard().parent_input.text()), second)
        self.assertEqual(Path(self.wizard(tools=True).parent_input.text()), second)

    def test_manual_folder_only_changes_the_current_project(self):
        default, manual = self.root / "全局目录", self.root / "仅本项目"
        self.save_parent(default)
        before = self.settings.path.read_bytes()
        wizard = self.wizard(tools=True)
        with patch("voicepack_ui.create_wizard.QFileDialog.getExistingDirectory", return_value=str(manual)):
            wizard._choose_parent()
        project = self.finish(wizard, "air", "手动位置项目")
        self.assertEqual(project.parent, manual)
        self.assertEqual(self.settings.path.read_bytes(), before)
        self.assertEqual(Path(self.wizard().parent_input.text()), default)

    def test_new_default_does_not_touch_existing_project_or_recent_record(self):
        old_parent = self.root / "已有项目位置"
        project = self.store.create_project(ProjectDraft(category="air", name="保留项目",
            parent_dir=old_parent, language="jp", speakers=["原说话人"]))
        self.store.record_opened(project)
        (project / "用户音频示例.bin").write_bytes(b"existing user audio")
        old_files = {path.relative_to(project): path.read_bytes()
                     for path in project.rglob("*") if path.is_file()}
        old_index = self.store.recent_index.read_bytes()
        self.save_parent(self.root / "今后项目位置")
        self.assertEqual(self.store.recent_index.read_bytes(), old_index)
        loaded = self.store.load_project(project)
        self.assertEqual(loaded["name"], "保留项目")
        self.assertEqual({path.relative_to(project): path.read_bytes()
                          for path in project.rglob("*") if path.is_file()}, old_files)
        self.assertTrue(project.is_dir())

    def test_unset_location_uses_application_directory_not_cwd(self):
        expected = self.program.resolve() / "user_data" / "projects"
        with patch("pathlib.Path.cwd", return_value=Path("C:/unrelated")):
            self.assertEqual(default_project_parent(self.settings), expected)
            self.assertEqual(Path(self.wizard().parent_input.text()), expected)
        self.assertFalse(expected.exists())

    def test_broken_preferences_are_visible_without_silent_fallback(self):
        self.settings.path.parent.mkdir(parents=True)
        self.settings.path.write_bytes(b"broken JSON")
        wizard = self.wizard()
        self.assertEqual(wizard.parent_input.text(), "")
        self.assertIn("无法读取默认项目保存位置", wizard.default_location_error.text())
        wizard.name_input.setText("不应创建")
        wizard.step_index = 1
        with self.assertRaisesRegex(ProjectError, "完整的项目保存路径"):
            wizard._validate_step()
        self.assertFalse((self.program / "user_data/projects").exists())
        self.assertEqual(self.settings.path.read_bytes(), b"broken JSON")
        manual = self.root / "手动有效位置"
        with patch("voicepack_ui.create_wizard.QFileDialog.getExistingDirectory", return_value=str(manual)):
            wizard._choose_parent()
        wizard._validate_step()
        self.assertEqual(Path(wizard.parent_input.text()), manual)
        self.assertEqual(wizard.default_location_error.text(), "")
        self.assertEqual(self.settings.path.read_bytes(), b"broken JSON")

    def test_home_shares_settings_with_creation_shells(self):
        from tests.test_project_card_ui import _Manager
        from voicepack_ui.main_window import MainWindow
        self.save_parent(self.root / "首页及最近项目新建")
        with patch("voicepack_ui.main_window.get_task_manager", return_value=_Manager()):
            self.home = MainWindow(animate=False, store=self.store, profile_store=self.settings)
        self.assertIs(self.home.store.settings_store, self.home.profile_store)
        # Both home cards and recent-project routes use this one store. The
        # creation shells are not instantiated here to avoid model workspaces.
        with patch("voicepack_ui.main_window.ProjectWorkspaceWindow") as shell:
            instance = shell.return_value
            self.home._open_workspace()
            shell.assert_called_once_with(self.store, False)
            self.home.project_window = None
        with patch("voicepack_ui.tools_window.ToolsProjectWindow") as shell:
            self.home._open_tools()
            shell.assert_called_once_with(self.store, self.home.task_manager)
            self.home.project_window = None


if __name__ == "__main__":
    unittest.main()
