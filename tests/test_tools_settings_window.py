"""Small tools/settings UI regression; no real tools, models or user profile."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.component_overview import DirectorySizeCache
from voicepack_backend.tool_paths import ToolPaths
from voicepack_backend.ui_i18n import set_ui_language
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class RecordingSizeCache(DirectorySizeCache):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()

    def measure(self, path, cancel=None, force=False, categories=None):
        self.calls.append((Path(path), force))
        self.started.set()
        while self.block and not self.release.wait(.005):
            if self._cancelled(cancel):
                break
        return super().measure(path, cancel=cancel, force=force, categories=categories)


class ToolsSettingsWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        set_ui_language("zh_CN")
        temporary_root = Path(__file__).resolve().parents[1] / "verification/test_tmp"
        temporary_root.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="tools-settings-", dir=temporary_root)
        self.root = Path(self.temporary.name)
        self.store = AppSettingsStore(self.root / "isolated application/user_data")
        self.paths = ToolPaths(self.root / "isolated application")
        self.projects = ProjectStore(self.root / "recent.json", settings_store=self.store)
        self.sizes = RecordingSizeCache()
        self.windows = []

    def tearDown(self):
        self.sizes.release.set()
        for widget in self.windows:
            shutdown = getattr(widget, "shutdown", None)
            if shutdown:
                shutdown()
            widget.close()
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for widget in self.windows:
            widget.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temporary.cleanup()
        set_ui_language("zh_CN")

    def wait_for(self, predicate, message="Tools settings operation did not finish"):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail(message)

    def create_project(self):
        project = self.projects.create_project(ProjectDraft(category="air", name="隔离 项目",
            parent_dir=self.root / "projects", language="zh", speakers=["测试说话人"]))
        (project / "fixture.bin").write_bytes(b"safe fixture" * 20)
        self.projects.record_opened(project)
        return project

    def page(self, **kwargs):
        from voicepack_ui.settings_window import _Job
        from voicepack_ui.components_settings import ToolsComponentsPage
        overview = kwargs.pop('overview_provider', lambda *_a, **_k: [])
        versions = kwargs.pop('versions_provider', lambda *_a, **_k: [])
        page = ToolsComponentsPage(store=self.store, job_factory=_Job,
            paths=self.paths, project_store=self.projects, size_cache=self.sizes,
            overview_provider=overview, versions_provider=versions, **kwargs)
        self.windows.append(page)
        page.set_document(self.store.load())
        page.resize(880, 760)
        page.show()
        page.activate()
        self.app.processEvents()
        return page

    def test_no_project_context_does_not_measure_recent_projects(self):
        project = self.create_project()
        page = self.page()
        self.wait_for(lambda: page.project_combo.count() >= 2)
        self.assertIn("未选择项目", page.project_status.text())
        self.assertFalse(page.refresh_project_button.isEnabled())
        self.assertFalse(any(path == project for path, _force in self.sizes.calls))

    def test_explicit_tool_refresh_bypasses_cached_size(self):
        directory = self.root / 'tiny tool fixture'
        directory.mkdir()
        resource = directory / 'fixture.txt'
        resource.write_bytes(b'first')
        def overview(**_kwargs):
            return [dict(tool_id='vocalis.ffmpeg', name='FFmpeg', version=None,
                         path=str(directory), roots=[str(directory)], state='resources_ready', details=[])]
        page = self.page(overview_provider=overview)
        self.wait_for(lambda: not page._jobs)
        self.assertEqual(self.sizes.calls, [(directory, False)])
        resource.write_bytes(b'changed fixture bytes')
        page.tools_refresh_button.click()
        self.wait_for(lambda: not page._jobs)
        self.assertEqual(self.sizes.calls, [(directory, False), (directory, True)])

    def test_explicit_registered_project_is_only_measured_project(self):
        project = self.create_project()
        page = self.page()
        self.wait_for(lambda: page.project_combo.count() >= 2)
        index = next(i for i in range(page.project_combo.count())
                     if page.project_combo.itemData(i) and
                     Path(page.project_combo.itemData(i)) == project)
        page.project_combo.setCurrentIndex(index)
        self.wait_for(lambda: bool(self.sizes.calls) and not page.cancel_project_button.isEnabled())
        self.assertEqual({path for path, _force in self.sizes.calls}, {project})
        self.assertEqual(page.project_path.text(), str(project))

    def test_project_measurement_can_cancel_without_blocking_gui(self):
        project = self.create_project()
        self.sizes.block = True
        page = self.page()
        self.wait_for(lambda: page.project_combo.count() >= 2)
        index = next(i for i in range(page.project_combo.count())
                     if page.project_combo.itemData(i) and
                     Path(page.project_combo.itemData(i)) == project)
        page.project_combo.setCurrentIndex(index)
        self.wait_for(self.sizes.started.is_set)
        # A real GUI event is delivered while the worker is deliberately held.
        page.scroll.verticalScrollBar().setValue(20)
        self.app.processEvents()
        self.assertTrue(page.cancel_project_button.isEnabled())
        page.cancel_project_button.click()
        self.sizes.release.set()
        self.wait_for(lambda: not page.cancel_project_button.isEnabled())
        self.assertIn("取消", page.project_status.text())
        self.sizes.block = False
        page.refresh_project_button.click()
        self.wait_for(lambda: len(self.sizes.calls) == 2 and not page.cancel_project_button.isEnabled())
        self.assertTrue(self.sizes.calls[-1][1])

    def test_presets_save_and_group_reset_preserve_other_settings(self):
        document = self.store.load()
        profile = dict(document['profile'], name='保留的个人资料')
        document = self.store.save(profile, expected_revision=document['revision'])
        document = self.store.save_general(document['general'], expected_revision=document['revision'], ui_language='ja')
        page = self.page()
        page.preset_controls['v4']['gpt_epochs'].setValue(22)
        page.preset_controls['v5turbo']['gpt_epochs'].setValue(24)
        self.assertTrue(page.save_button.isEnabled())
        page.save_button.click()
        self.wait_for(lambda: not page.saving)
        saved = AppSettingsStore(self.store.directory).load()
        self.assertEqual(saved['profile'], profile)
        self.assertEqual(saved['general'], document['general'])
        self.assertEqual(saved['ui_language'], 'ja')
        self.assertEqual(saved['training_presets']['v4']['gpt_epochs'], 22)
        self.assertEqual(saved['training_presets']['v5turbo']['gpt_epochs'], 24)
        page.reset_version('v4')
        self.assertEqual(page.preset_controls['v4']['gpt_epochs'].value(), 15)
        self.assertEqual(page.preset_controls['v5turbo']['gpt_epochs'].value(), 24)
        self.assertTrue(page.is_dirty())

    def test_failed_preset_save_keeps_draft_and_original_json(self):
        document = self.store.load()
        self.store.save(document['profile'], expected_revision=document['revision'])
        original = self.store.path.read_bytes()
        page = self.page()
        page.preset_controls['v4']['gpt_epochs'].setValue(21)
        with patch.object(self.store, 'save_training_presets', side_effect=PermissionError('隔离写入失败')):
            page.save_button.click()
            self.wait_for(lambda: not page.saving)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(page.preset_controls['v4']['gpt_epochs'].value(), 21)
        self.assertTrue(page.is_dirty())
        self.assertIn('保存失败', page.status.text())

    def test_four_sections_stack_and_small_window_has_no_horizontal_scroll(self):
        page = self.page()
        self.assertEqual(len(page.sections), 4)
        for width, height in ((424, 472), (856, 772)):
            page.resize(width, height)
            self.app.processEvents()
            self.assertEqual(page.scroll.horizontalScrollBar().maximum(), 0)
            positions = [section.mapTo(page.scroll.widget(), section.rect().topLeft()).y()
                         for section in page.sections]
            self.assertEqual(positions, sorted(set(positions)))
            self.assertGreater(page.scroll.verticalScrollBar().maximum(), 0)
            captions = [label for label in page.preset_form.findChildren(QLabel)
                        if label.text() in ('训练轮数', '保存间隔（轮）', '批大小')]
            self.assertEqual(len(captions), 24)
            for label in captions:
                self.assertGreater(label.width(), 20, 'A training parameter caption collapsed')
                self.assertGreater(label.height(), 0)
            for controls in page.preset_controls.values():
                for widget in controls.values():
                    self.assertGreater(widget.width(), 35)
                    self.assertLessEqual(widget.width(), page.scroll.viewport().width())

    def test_settings_category_integrates_without_starting_model_or_changing_profile(self):
        from voicepack_ui.settings_window import SettingsWindow
        manager = MagicMock()
        manager.has_active.return_value = False
        with patch('voicepack_ui.gsv_task_manager.TaskManager.submit', side_effect=AssertionError('Forbidden model task')) as submit, \
                patch('voicepack_ui.gsv_task_manager.TaskManager.request_prewarm', side_effect=AssertionError('Forbidden prewarm')) as warm:
            window = SettingsWindow(store=self.store, project_store=self.projects, manager=manager,
                paths=self.paths, components_options={'overview_provider': lambda **_k: [],
                'versions_provider': lambda **_k: [], 'size_cache': self.sizes})
            self.windows.append(window)
            window.show()
            self.wait_for(lambda: not window._busy)
            self.assertEqual(window.pages.count(), 3)
            window.name_edit.setText('未保存昵称')
            window.tools_navigation.click()
            self.wait_for(lambda: window.tools_page._active and not window.tools_page._jobs)
            self.assertIs(window.pages.currentWidget(), window.tools_page)
            self.assertEqual(window.name_edit.text(), '未保存昵称')
            self.assertFalse(self.store.path.exists())
            self.assertFalse(self.sizes.calls)
            submit.assert_not_called()
            warm.assert_not_called()
            # This fixture has an unsaved profile draft; close it explicitly.
            with patch.object(window, '_leave_decision', return_value='discard'):
                window.close()

    def test_close_save_sequences_all_three_settings_groups(self):
        from voicepack_ui.settings_window import SettingsWindow
        window = SettingsWindow(store=self.store, project_store=self.projects, paths=self.paths,
            components_options={'overview_provider': lambda **_k: [],
                                'versions_provider': lambda **_k: [], 'size_cache': self.sizes})
        self.windows.append(window)
        window.show()
        self.wait_for(lambda: not window._busy)
        parent = self.root / 'future projects only'
        window.name_edit.setText('三个设置组')
        window.project_parent_edit.setText(str(parent))
        window.tools_page.preset_controls['v5dev']['gpt_epochs'].setValue(19)
        with patch.object(window, '_leave_decision', return_value='save'):
            self.assertFalse(window.close())
        self.wait_for(lambda: window._closed)
        saved = AppSettingsStore(self.store.directory).load()
        self.assertEqual(saved['profile']['name'], '三个设置组')
        self.assertEqual(saved['general']['project_parent'], str(parent))
        self.assertEqual(saved['training_presets']['v5dev']['gpt_epochs'], 19)


if __name__ == "__main__":
    unittest.main()
