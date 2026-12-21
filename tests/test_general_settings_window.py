"""General preferences UI, using isolated settings and project directories."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool, Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.application_paths import ApplicationPaths
from voicepack_ui.settings_window import SettingsWindow


class GeneralSettingsWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='general-settings-')
        self.root = Path(self.temp.name)
        self.store = AppSettingsStore(self.root / 'user_data')
        self.windows = []
        self.paths = patch('voicepack_backend.app_settings.get_app_paths',
                           return_value=ApplicationPaths(self.root / '软件'))
        self.paths.start()
        self.motion = patch('voicepack_ui.settings_window.animations_enabled', return_value=False)
        self.motion.start()

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for window in self.windows:
            with patch.object(window, '_leave_decision', return_value='discard'):
                window.close()
            window.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.motion.stop()
        self.paths.stop()
        self.temp.cleanup()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail('Settings operation did not finish')

    def window(self):
        window = SettingsWindow(store=self.store)
        self.windows.append(window)
        window.show()
        self.wait_for(lambda: not window._busy)
        return window

    def test_category_and_default_are_read_only_until_save(self):
        window = self.window()
        self.assertIs(window.pages.currentWidget(), window.right_area)
        self.assertEqual(window.pages.count(), 3)
        window.general_navigation.click()
        self.assertIs(window.pages.currentWidget(), window.general_page)
        self.assertTrue(window.general_navigation.isChecked())
        self.assertFalse(window.navigation.isChecked())
        self.assertEqual(Path(window.project_parent_edit.text()), self.root / '软件/user_data/projects')
        self.assertFalse(window.general_save_button.isEnabled())
        self.assertFalse(self.store.path.exists())

    def test_default_fmod_project_uses_shared_general_save_and_reopens_without_launch(self):
        executable = self.root / 'FMOD Studio.exe'
        executable.write_bytes(b'UI fixture only; never executed')
        selected = self.root / '中文 工程' / '本机默认.fspro'
        selected.parent.mkdir()
        selected.write_text('<project />', encoding='utf-8')
        original = self.store.load()
        original = self.store.save(dict(original['profile'], name='保留昵称'), expected_revision=original['revision'])
        original = self.store.save_general({'project_parent': str(self.root / '未来项目'),
            'fmod_executable': str(executable)}, expected_revision=original['revision'])
        before = self.store.path.read_bytes()
        with patch('PySide6.QtCore.QProcess.start', side_effect=AssertionError('FMOD/model launch forbidden')) as launch:
            window = self.window()
            window.general_navigation.click()
            self.assertEqual(window.fmod_project_edit.text(), '')
            self.assertFalse(window.general_is_dirty())
            with patch('voicepack_ui.settings_window.QFileDialog.getOpenFileName', return_value=(str(selected), '')):
                window.choose_fmod_project_button.click()
            self.assertEqual(self.store.path.read_bytes(), before)
            self.assertEqual(window.fmod_project_edit.text(), str(selected))
            self.assertTrue(window.general_save_button.isEnabled())
            window.general_save_button.click()
            self.wait_for(lambda: not window._busy)
            saved = self.store.load()
            self.assertEqual(saved['general']['fmod_project'], str(selected))
            self.assertEqual(saved['general']['fmod_executable'], str(executable))
            self.assertEqual(saved['general']['project_parent'], original['general']['project_parent'])
            self.assertEqual(saved['profile'], original['profile'])
            self.assertEqual(saved['ui_language'], original['ui_language'])
            self.assertEqual(saved['training_presets'], original['training_presets'])
            window.close()
            reopened = self.window()
            self.assertEqual(reopened.fmod_project_edit.text(), str(selected))
            self.assertFalse(reopened.general_is_dirty())
            saved_bytes = self.store.path.read_bytes()
            missing = self.root / 'missing.fspro'
            reopened.fmod_project_edit.setText(str(missing))
            self.assertFalse(reopened.general_save_button.isEnabled())
            self.assertIn('.fspro', reopened.fmod_project_error.text())
            reopened.save_general()
            self.assertEqual(reopened.fmod_project_edit.text(), str(missing))
            self.assertEqual(self.store.path.read_bytes(), saved_bytes)
            launch.assert_not_called()

    def test_choose_save_reopen_and_profile_draft_are_independent(self):
        window = self.window()
        window.name_edit.setText('未保存的昵称')
        window.general_navigation.click()
        target = self.root / '中文 空格/新项目父目录'
        with patch('voicepack_ui.settings_window.QFileDialog.getExistingDirectory', return_value=str(target)):
            window.choose_project_parent_button.click()
        self.assertFalse(self.store.path.exists())
        saved_profile = QSignalSpy(window.profile_saved)
        window.general_save_button.click()
        self.wait_for(lambda: not window._busy)
        self.assertIn('已保存', window.general_status.text())
        self.assertTrue(target.is_dir())
        self.assertEqual(self.store.default_project_parent(), target)
        self.assertEqual(saved_profile.count(), 0)
        self.assertEqual(window.name_edit.text(), '未保存的昵称')
        self.assertTrue(window.is_dirty())
        self.assertEqual(self.store.load()['profile']['name'], '')
        window.navigation.click()
        window.save_button.click()
        self.wait_for(lambda: not window._busy)
        self.assertEqual(saved_profile.count(), 1)
        self.assertEqual(self.store.load()['general']['project_parent'], str(target))
        reopened = self.window()
        self.assertEqual(reopened.project_parent_edit.text(), str(target))
        self.assertEqual(reopened.name_edit.text(), '未保存的昵称')

    def test_profile_save_does_not_commit_general_draft(self):
        window = self.window()
        target = self.root / '只在草稿里的目录'
        window.project_parent_edit.setText(str(target))
        window.name_edit.setText('已保存昵称')
        window.save_button.click()
        self.wait_for(lambda: not window._busy)
        self.assertEqual(window.project_parent_edit.text(), str(target))
        self.assertTrue(window.general_is_dirty())
        self.assertEqual(self.store.load()['general']['project_parent'], '')
        self.assertFalse(target.exists())

    def test_invalid_path_and_save_failure_preserve_input_and_settings(self):
        original = self.root / '原有效目录'
        document = self.store.load()
        self.store.save_general({'project_parent': str(original)}, expected_revision=document['revision'])
        before = self.store.path.read_bytes()
        window = self.window()
        window.general_navigation.click()
        window.project_parent_edit.setText('relative/path')
        self.assertFalse(window.general_save_button.isEnabled())
        self.assertIn('绝对路径', window.project_parent_error.text())
        target = self.root / '保存失败保留草稿'
        window.project_parent_edit.setText(str(target))
        with patch.object(self.store, 'save_general', side_effect=PermissionError('隔离失败注入')):
            window.general_save_button.click()
            self.wait_for(lambda: not window._busy)
        self.assertIn('保存失败', window.general_status.text())
        self.assertEqual(window.project_parent_edit.text(), str(target))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.store.default_project_parent(), original)
        self.assertTrue(window.general_save_button.isEnabled())

    def test_close_cancel_then_save_both_sections_waits_for_success(self):
        window = self.window()
        target = self.root / '保存后退出'
        window.name_edit.setText('一起保存')
        window.project_parent_edit.setText(str(target))
        with patch.object(window, '_leave_decision', return_value='cancel'):
            self.assertFalse(window.close())
        self.assertTrue(window.isVisible())
        with patch.object(window, '_leave_decision', return_value='save'):
            window.close()
        self.wait_for(lambda: not window.isVisible())
        document = AppSettingsStore(self.store.directory).load()
        self.assertEqual(document['profile']['name'], '一起保存')
        self.assertEqual(document['general']['project_parent'], str(target))

    def test_corrupt_settings_error_is_visible_and_retry_is_explicit(self):
        self.store.directory.mkdir()
        self.store.path.write_bytes(b'broken json')
        window = self.window()
        window.general_navigation.click()
        self.assertIn('读取失败', window.general_status.text())
        self.assertTrue(window.general_retry_button.isVisible())
        self.assertFalse(window.general_save_button.isEnabled())
        self.assertEqual(self.store.path.read_bytes(), b'broken json')
        self.store.path.unlink()  # Only this test fixture is repaired.
        window.general_retry_button.click()
        self.wait_for(lambda: not window._busy)
        self.assertFalse(window.general_retry_button.isVisible())
        self.assertEqual(window.general_status.text(), '')

    def test_general_small_window_and_personal_layout_remain_accessible(self):
        window = self.window()
        window.general_navigation.click()
        for width, height in ((600, 520), (1080, 820), (1600, 1000)):
            window.resize(width, height)
            self.app.processEvents()
            self.assertGreater(window.project_parent_edit.width(), 100)
            for widget in (window.choose_project_parent_button, window.general_save_button):
                self.assertTrue(widget.isVisible())
                bottom = widget.mapTo(window, widget.rect().bottomRight())
                self.assertLess(bottom.x(), window.width())
                self.assertLess(bottom.y(), window.height())
            self.assertEqual(window.general_navigation.x(), 16)
            self.assertEqual(window.navigation.x(), 16)
        window.navigation.click()
        self.assertIs(window.pages.currentWidget(), window.right_area)
        self.assertTrue(window.name_edit.alignment() & Qt.AlignmentFlag.AlignLeft)

    def test_general_scrollbar_aligns_with_components_page_edge(self):
        window = self.window()
        for width, height in ((600, 520), (1080, 820), (1600, 1000)):
            window.resize(width, height)
            with patch.object(window.tools_page, 'activate'):
                window.tools_navigation.click()
                self.app.processEvents()
                reference = window.tools_page.scroll
                reference_right = reference.mapTo(window, reference.rect().topRight()).x()
            window.general_navigation.click()
            self.app.processEvents()
            self.assertEqual(window.general_scroll.mapTo(window, window.general_scroll.rect().topRight()).x(), reference_right)
            self.assertEqual(window.general_scroll.horizontalScrollBar().maximum(), 0)
            if window.general_scroll.verticalScrollBar().isVisible():
                bar = window.general_scroll.verticalScrollBar()
                self.assertEqual(bar.mapTo(window, bar.rect().topRight()).x(), reference_right)


if __name__ == '__main__':
    unittest.main()
