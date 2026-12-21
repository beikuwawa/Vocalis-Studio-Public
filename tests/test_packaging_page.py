"""Isolated Qt view and portable FMOD preference checks; no FMOD/model runs."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_ui.packaging_page import PackagingPage


class _Controller:
    def __init__(self, view, manager):
        self.view, self.contexts = view, []

    def set_context(self, project, config):
        self.contexts.append((project, config))

    def shutdown(self):
        return True

    def prepare_shutdown(self):
        return True

    def abort_shutdown(self):
        pass

    def commit_shutdown(self):
        pass


class PackagingPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def page(self, category='land', language='zh'):
        page = PackagingPage(controller_factory=_Controller)
        page.set_context(Path.cwd() / 'verification' / 'view-only-unused',
                         {'name': '原值 项目', 'category': category, 'language': language})
        self.addCleanup(page.deleteLater)
        return page

    def test_issue_first_filters_preserve_exact_route_and_debug_without_delivery(self):
        page = self.page()
        missing = {'status': 'missing', 'trigger': 'chief_m_0_1.wav', 'section': 'crew',
                   'category': 'chief_m', 'expected_path': r'D:\isolated\crew\chief_m\chief_m_0_1.wav',
                   'current_path': '', 'message': 'missing fixture'}
        ready = {'status': 'ready', 'trigger': 'voice_message_v1.1.wav', 'section': 'radio',
                 'category': 'additional_01', 'expected_path': r'D:\isolated\radio\additional_01\voice_message_v1.1.wav',
                 'current_path': r'D:\isolated\radio\additional_01\voice_message_v1.1.wav'}
        page.set_audit({'total': 2, 'ready': 1, 'issues': [missing], 'items': [missing, ready],
                        'alignment_ok': False, 'quality_verified': False})
        self.assertEqual(page.audit_table.rowCount(), 1)
        page.audit_table.selectRow(0)
        self.assertIn(missing['expected_path'], page.problem_details.text())
        emitted = []
        page.open_path_requested.connect(emitted.append)
        page.open_problem.click()
        self.assertEqual(emitted, [missing['expected_path']])
        page.result_filter.setCurrentIndex(1)
        self.assertEqual(page.audit_table.rowCount(), 2)
        page.section_filter.setCurrentIndex(page.section_filter.findData('radio'))
        self.assertEqual(page.audit_table.rowCount(), 1)
        self.assertEqual(page.audit_table.item(0, 2).text(), ready['trigger'])
        self.assertIn('additional_01', page.audit_table.item(0, 1).text())
        page.set_fmod({'executable': r'D:\FMOD\FMOD Studio.exe', 'project_path': r'D:\p\p.fspro',
                       'platforms': ['Desktop'], 'platform': 'Desktop'})
        self.assertTrue(page.debug_button.isEnabled())
        self.assertFalse(page.build_button.isEnabled())
        self.assertTrue(page.distribution_card.isHidden())

    def test_programmatic_context_never_emits_build_or_platform_action(self):
        page = self.page('air', 'en')
        builds, platforms = [], []
        page.build_requested.connect(lambda: builds.append(True))
        page.platform_selected.connect(platforms.append)
        page.set_fmod({'executable': 'FMOD.exe', 'project_path': 'actual.fspro',
                       'platforms': ['Desktop', 'Mobile'], 'platform': 'Desktop', 'can_build': True})
        self.assertEqual(builds, [])
        self.assertEqual(platforms, [])
        page.set_distribution({})
        self.assertFalse(page.distribution_button.isEnabled())
        self.assertIn('没有已确认', page.distribution_summary.text())
        page.platform_combo.setCurrentIndex(page.platform_combo.findData('Mobile'))
        self.assertEqual(platforms, ['Mobile'])
        page.set_busy('build', True)
        self.assertFalse(page.build_button.isEnabled())
        self.assertFalse(page.choose_project_button.isEnabled())

    def test_all_platform_selection_and_authoritative_asset_scope_are_explicit(self):
        page = self.page('air', 'zh')
        selected = []
        page.platform_selected.connect(selected.append)
        info = {'platforms': ['Desktop', 'Mobile'], 'platform': '',
                'asset_mapping': {'scope': 'air_roles', 'required_count': 164, 'registered_count': 200}}
        page.set_fmod(info)
        self.assertEqual(page.platform_combo.currentData(), '')
        self.assertEqual(page.platform_combo.currentText(), '工程全部平台')
        self.assertEqual(selected, [])
        self.assertIn('角色成品 164 项', page.asset_label.text())
        self.assertIn('all 仅作分配来源', page.asset_label.text())
        self.assertIn('工程已登记素材：200', page.asset_label.text())
        page.platform_combo.setCurrentIndex(page.platform_combo.findData('Desktop'))
        page.platform_combo.setCurrentIndex(page.platform_combo.findData(''))
        self.assertEqual(selected, ['Desktop', ''])
        page.set_fmod(dict(info, asset_mapping={'scope': 'formal_products', 'required_count': 7}))
        self.assertIn('全部正式槽位成品 7 项', page.asset_label.text())

    def test_all_results_keeps_extra_file_warnings_outside_authoritative_slots(self):
        page = self.page()
        ready = {'status': 'ready', 'filename': 'actual.wav', 'expected_path': 'expected/actual.wav',
                 'current_path': 'expected/actual.wav', 'message': 'aligned'}
        extra = {'status': 'extra', 'filename': 'unrelated.wav', 'current_path': 'other/unrelated.wav',
                 'message': 'extra_file'}
        page.set_audit({'total': 1, 'ready': 1, 'items': [ready], 'issues': [extra], 'alignment_ok': True})
        self.assertEqual(page.audit_table.rowCount(), 1)
        page.result_filter.setCurrentIndex(1)
        self.assertEqual(page.audit_table.rowCount(), 2)
        self.assertEqual(page.audit_table.item(1, 2).text(), 'unrelated.wav')

    def test_distribution_preview_renders_paths_and_lists_without_dict_reprs(self):
        plan = {'source_root': r'D:\export\all', 'targets': [
            {'name': 'betty', 'path': r'D:\export\betty', 'expected': 2,
             'missing': [{'filename': 'new.wav', 'path': r'D:\export\betty\new.wav'}],
             'overwrites': [{'source': r'D:\export\all\old.wav', 'destination': r'D:\export\betty\old.wav'}],
             'unchanged': [], 'extras': [{'path': r'D:\export\betty\unrelated.wav'}]}]}
        summary, details = PackagingPage.distribution_preview_text(plan)
        self.assertIn(plan['source_root'], summary)
        self.assertIn('适用 2 项', summary)
        self.assertIn(r'D:\export\betty\old.wav', details)
        self.assertIn(r'D:\export\betty\unrelated.wav', details)
        self.assertNotIn("{'", details)
        self.assertNotIn('wrong_route', PackagingPage._message('wrong_route'))

    def test_build_is_single_action_and_debug_project_selection_stay_separate(self):
        from PySide6.QtWidgets import QPushButton
        page = self.page()
        self.assertFalse(hasattr(page, 'asset_sync_button'))
        self.assertFalse(any('同步已映射成品' in button.text() for button in page.findChildren(QPushButton)))
        page.set_fmod({'executable': 'FMOD.exe', 'project_path': 'actual.fspro',
                       'can_debug': True, 'can_build': True, 'can_sync': True,
                       'asset_mapping': {'verified': False, 'can_synchronize': True}})
        self.assertTrue(page.build_button.isEnabled())
        self.assertTrue(page.debug_button.isEnabled())
        self.assertIn('备份并替换', page.build_hint.text())
        self.assertIn('.bank', page.build_hint.text())
        actions = []
        page.asset_sync_requested.connect(lambda: actions.append('sync'))
        page.build_requested.connect(lambda: actions.append('build'))
        page.build_cancel_requested.connect(lambda: actions.append('cancel'))
        page.debug_requested.connect(lambda: actions.append('debug'))
        page.build_button.click()
        page.debug_button.click()
        self.assertEqual(actions, ['build', 'debug'])
        selected = []
        page.project_file_selected.connect(selected.append)
        chosen = str(Path(__file__).resolve().parent / 'isolated 工程' / 'selected.fspro')
        with patch('voicepack_ui.packaging_page.QFileDialog.getOpenFileName', return_value=(chosen, '')):
            page.choose_project_button.click()
        self.assertEqual(selected, [chosen])
        self.assertEqual(actions, ['build', 'debug'])
        page.set_busy('build', True)
        self.assertFalse(page.build_button.isEnabled())
        self.assertFalse(page.choose_project_button.isEnabled())
        self.assertFalse(page.debug_button.isEnabled())
        page.set_busy('build', False)
        page.set_busy('fmod_build', True)
        self.assertTrue(page.build_button.isEnabled())
        self.assertEqual(page.build_button.text(), '取消构建')
        self.assertFalse(page.choose_project_button.isEnabled())
        self.assertFalse(page.debug_button.isEnabled())
        page.build_button.click()
        self.assertEqual(actions, ['build', 'debug', 'cancel'])
        page.set_busy('fmod_build', False)
        self.assertEqual(page.build_button.text(), '构建 .bank')
        self.assertTrue(page.build_button.isEnabled())
        page.set_fmod({'executable': 'FMOD.exe', 'project_path': 'actual.fspro',
                       'can_debug': True, 'can_build': False, 'can_sync': True})
        self.assertFalse(page.build_button.isEnabled())  # Only the controller grants build permission.
        self.assertTrue(page.debug_button.isEnabled())
        rows = [{'source_path': 'source/' + name + '.wav', 'target_path': 'Assets/' + name + '.wav', 'action': name}
                for name in ('same', 'copy', 'overwrite')]
        summary, details = page.asset_sync_preview_text({'assets_root': 'Assets', 'mappings': rows})
        self.assertIn('将复制 2 项', summary)
        self.assertIn('其中覆盖 1 项', summary)
        self.assertIn('保持不变 1 项', summary)
        for row in rows:
            self.assertIn(row['source_path'], details)
            self.assertIn(row['target_path'], details)
        self.assertNotIn("{'", details)

    def test_external_source_action_only_appears_for_explicit_registered_conflicts(self):
        page = self.page('air', 'zh')
        self.assertTrue(page.external_sources_button.isHidden())
        page.set_distribution({'issues': [{'reason': 'some unrelated error'}]})
        self.assertTrue(page.external_sources_button.isHidden())
        page.set_distribution({'issues': [{'code': 'registered_export_conflict'}]})
        self.assertFalse(page.external_sources_button.isHidden())
        actions = []
        page.external_sources_requested.connect(lambda: actions.append('external'))
        page.external_sources_button.click()
        self.assertEqual(actions, ['external'])
        source = r'D:\isolated\all\actual_0_1.wav'
        summary, details = page.external_sources_preview_text({'receipts': [{'trigger_id': 'actual_0_1', 'path': source}]})
        self.assertIn('1', summary)
        self.assertIn(source, details)
        self.assertNotIn("{'", details)
        page.set_distribution({'issues': []})
        self.assertTrue(page.external_sources_button.isHidden())

    def test_new_view_messages_translate_without_changing_user_names_or_paths(self):
        from voicepack_backend.ui_i18n import set_ui_language, load_catalog
        load_catalog()  # Validate both languages and every placeholder.
        try:
            for language in ('en', 'ja'):
                set_ui_language(language)
                page = self.page()
                self.assertIn('原值 项目', page.title.text())
                self.assertNotEqual(page.check_button.text(), '重新核对')
                path = r'D:\中文素材\chief_m\actual_0_1.wav'
                item = {'status': 'missing', 'trigger': 'actual_0_1', 'filename': 'actual_0_1.wav',
                        'expected_path': path, 'message': 'missing_file'}
                page.set_audit({'total': 1, 'ready': 0, 'issues': [item], 'items': [item]})
                page.audit_table.selectRow(0)
                self.assertIn(path, page.problem_details.text())
                self.assertNotIn('missing_file', page.problem_details.text())
                self.assertEqual(page.audit_table.item(0, 2).text(), 'actual_0_1.wav')
        finally:
            set_ui_language('zh_CN')

    def test_responsive_cards_reflow_without_a_second_page(self):
        page = self.page()
        page.resize(1250, 850)
        page.show()
        self.app.processEvents()
        wide = page.columns.getItemPosition(page.columns.indexOf(page.fmod_card))
        self.assertEqual(wide[:2], (0, 1))
        page.resize(780, 850)
        self.app.processEvents()
        narrow = page.columns.getItemPosition(page.columns.indexOf(page.fmod_card))
        self.assertEqual(narrow[:2], (1, 0))
        self.assertIs(page.controller.view, page)
        page.hide()

    def test_ordinary_and_tools_tabs_route_current_project_language_to_shared_page(self):
        from voicepack_ui.training_workspace import TrainingWorkspace
        from voicepack_ui.tools_workbench import ToolsWorkbench
        from voicepack_ui.gsv_task_manager import TaskManager
        from voicepack_backend.tool_paths import override_tool_paths
        from tests.device_fixtures import install_fake_device_inventory
        from tests.test_land_workspace import _Player
        from tests.test_project_layout_resources import normalized_fixture

        install_fake_device_inventory(self)
        factory = lambda parent=None, manager=None: PackagingPage(parent, manager=manager, controller_factory=_Controller)
        with tempfile.TemporaryDirectory(prefix='packaging-entry-') as temporary:
            root = Path(temporary)
            with override_tool_paths(root / 'app'):
                manager = TaskManager(catalog_dir=root / 'catalog')
                with patch('voicepack_ui.training_workspace.get_task_manager', return_value=manager), \
                     patch('voicepack_ui.annotation_coordinator.get_annotation_coordinator', return_value=MagicMock()), \
                     patch('voicepack_ui.training_workspace.PackagingPage', side_effect=factory), \
                     patch('voicepack_ui.tools_workbench.PackagingPage', side_effect=factory):
                    ordinary = TrainingWorkspace()
                    ordinary.project_dir = root / 'normal'
                    ordinary.config = {'name': 'normal', 'category': 'air', 'language': 'zh'}
                    ordinary.audio_workspace.air = SimpleNamespace(_active_language='jp')
                    with patch.object(ordinary.audio_workspace, 'save_current', return_value=True):
                        ordinary.main_tabs.setCurrentIndex(2)
                    self.assertIs(ordinary.main_pages.currentWidget(), ordinary.packaging_page)
                    self.assertEqual(ordinary.packaging_page.controller.contexts[-1][1]['language'], 'jp')
                    ordinary.config['category'] = 'land'
                    ordinary.main_tabs.setCurrentIndex(0)
                    with patch.object(ordinary.audio_workspace, 'save_current', return_value=True):
                        ordinary.main_tabs.setCurrentIndex(2)
                    self.assertTrue(ordinary.packaging_page.distribution_card.isHidden())
                    ordinary._log_timer.stop()
                    ordinary._check_timer.stop()
                    ordinary._inventory_cancelled.set()
                    ordinary.deleteLater()

                    tools = ToolsWorkbench(player=_Player(), manager=manager)
                    tools_config = dict(normalized_fixture(root / 'tools', 'air'), workflow='tools')
                    tools.set_context(root / 'tools', tools_config, 'p1', 's1')
                    tools.language.setCurrentIndex(tools.language.findData('en'))
                    with patch.object(tools.export_settings_panel, 'flush', return_value=True):
                        tools.tabs.setCurrentIndex(1)
                    self.assertIs(tools.workspace_pages.currentWidget(), tools.packaging_page)
                    self.assertEqual(tools.packaging_page.controller.contexts[-1][1]['language'], 'en')
                    self.assertTrue(tools.distribute_air.isHidden())
                    self.assertTrue(tools.tabs.isTabEnabled(1))
                    self.assertIsInstance(tools.packaging_page, PackagingPage)
                    tools.shutdown()
                    tools.deleteLater()
                manager.shutdown()
                self.app.processEvents()


class FmodPreferencesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_fmod_only_save_preserves_other_settings_without_creating_project_parent(self):
        with tempfile.TemporaryDirectory(prefix='packaging-settings-') as temporary:
            root = Path(temporary)
            store = AppSettingsStore(root / 'settings')
            parent = root / 'existing-parent'
            original = store.save_general({'project_parent': str(parent)}, expected_revision=0, ui_language='zh_CN')
            executable = root / 'FMOD Studio.exe'
            executable.write_bytes(b'isolated-executable-path-fixture')
            with patch('voicepack_backend.app_settings.get_app_paths') as paths:
                paths.return_value.ensure_directory.side_effect = AssertionError('unrelated project directory touched')
                saved = store.save_general({'fmod_executable': str(executable)}, expected_revision=original['revision'], ui_language='zh_CN')
            self.assertEqual(saved['general']['fmod_executable'], str(executable))
            self.assertEqual(saved['general']['project_parent'], str(parent))
            self.assertEqual(AppSettingsStore(root / 'settings').load(), saved)
            self.assertEqual(saved['profile']['name'], '')
            updated = store.save_general({'project_parent': str(root / 'new-parent')},
                                         expected_revision=saved['revision'], ui_language='zh_CN')
            self.assertEqual(updated['general']['fmod_executable'], str(executable))

    def test_general_form_saves_fmod_path_and_rejects_new_missing_executable(self):
        from PySide6.QtCore import QThreadPool
        from PySide6.QtTest import QTest
        from voicepack_ui.settings_window import SettingsWindow
        from voicepack_backend.tool_paths import override_tool_paths

        with tempfile.TemporaryDirectory(prefix='packaging-settings-ui-') as temporary:
            root = Path(temporary)
            with override_tool_paths(root / 'app'):
                store = AppSettingsStore(root / 'settings')
                window = SettingsWindow(store=store)
                for _ in range(100):
                    self.app.processEvents()
                    if not window._busy:
                        break
                    QTest.qWait(5)
                self.assertIsNotNone(window._document)
                executable = root / 'FMOD Studio.exe'
                executable.write_bytes(b'isolated-path-fixture')
                window.fmod_executable_edit.setText(str(executable))
                self.assertTrue(window.general_save_button.isEnabled())
                with patch('subprocess.Popen', side_effect=AssertionError('settings must not launch a process')):
                    window.save_general()
                    QThreadPool.globalInstance().waitForDone(5000)
                    self.app.processEvents()
                self.assertEqual(store.load()['general']['fmod_executable'], str(executable))
                revision = store.load()['revision']
                window.fmod_executable_edit.setText(str(root / 'missing.exe'))
                self.assertFalse(window.general_save_button.isEnabled())
                self.assertIn('路径无效', window.fmod_executable_error.text())
                window.save_general()
                self.assertEqual(store.load()['revision'], revision)
                with patch.object(window, '_leave_decision', return_value='discard'):
                    window.close()
                window.deleteLater()
                self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
