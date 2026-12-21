"""Offline UI catalog, restart-only preference and data-isolation checks."""
import ast
import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool
from PySide6.QtWidgets import QApplication

from voicepack_backend import ui_i18n
from voicepack_backend.app_settings import AppSettingsError, AppSettingsStore, profile_defaults
from voicepack_backend.application_paths import ApplicationPaths
from voicepack_backend.tool_paths import override_tool_paths
from voicepack_ui.settings_window import SettingsWindow

ROOT = Path(__file__).resolve().parents[1]


class UiCatalogTests(unittest.TestCase):
    def tearDown(self):
        ui_i18n.set_ui_language('zh_CN')

    def test_all_registered_messages_have_both_translations_and_matching_fields(self):
        messages = ui_i18n.load_catalog()
        self.assertGreater(len(messages), 1500)
        for source, translations in messages.items():
            with self.subTest(source=source):
                self.assertTrue(translations['en'])
                self.assertTrue(translations['ja'])

    def test_literal_translation_calls_exist_in_one_shared_catalog(self):
        catalog = ui_i18n.load_catalog()
        missing = []
        for path in [ROOT / 'main.py', *(ROOT / 'voicepack_ui').glob('*.py')]:
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'tr'
                        and node.args and isinstance(node.args[0], ast.Constant)
                        and isinstance(node.args[0].value, str) and node.args[0].value not in catalog):
                    missing.append((path.name, node.lineno, node.args[0].value))
        self.assertEqual(missing, [])

    def test_whole_templates_keep_user_data_and_technical_identifiers_unchanged(self):
        value = '保存 日本語 low GPT-SoVITS D:/中文 空格/vws_low.wav'
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            rendered = ui_i18n.tr('读取失败：{error}', error=value)
            self.assertIn(value, rendered)
            self.assertEqual(value, '保存 日本語 low GPT-SoVITS D:/中文 空格/vws_low.wav')
        self.assertEqual(ui_i18n.tr('保存'), '保存')

    def test_known_status_and_stage_codes_are_displayed_without_mutation(self):
        record = {'status': 'preflighting', 'stage': 'reference_text',
                  'message': '正在启动任务并检查环境'}
        before = copy.deepcopy(record)
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            self.assertEqual(ui_i18n.status_label(record['status']), ui_i18n.tr('预检中'))
            self.assertEqual(ui_i18n.stage_label(record['stage']), ui_i18n.tr('提取参考文本特征'))
            self.assertEqual(ui_i18n.localize_message(record['message']), ui_i18n.tr(record['message']))
        self.assertEqual(record, before)

    def test_dynamic_application_message_is_full_matched_not_substring_replaced(self):
        ui_i18n.set_ui_language('en')
        path = 'D:/用户 台词/保留.wav'
        self.assertEqual(ui_i18n.localize_message('处理文件：' + path), 'Processing file: ' + path)
        raw = 'Third-party log: 处理文件：' + path
        self.assertEqual(ui_i18n.localize_message(raw), raw)
        self.assertEqual(ui_i18n.localize_message('Torch CUDA 错误 (raw details)'), 'Torch CUDA 错误 (raw details)')

    def test_startup_selects_language_before_importing_main_window(self):
        tree = ast.parse((ROOT / 'main.py').read_text(encoding='utf-8'))
        install = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                       and isinstance(node.func, ast.Name) and node.func.id == 'install_ui_language')
        main_import = next(node.lineno for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                           and node.module == 'voicepack_ui.main_window')
        self.assertLess(install, main_import)

    def test_catalog_and_glossary_are_explicit_distribution_resources(self):
        rules = json.loads((ROOT / 'packaging/resource_rules.json').read_text(encoding='utf-8'))
        for filename in ('ui_messages.json', 'ui_glossary.json'):
            self.assertIn('voicepack_backend/data/' + filename, rules['required_source_resources'])


class UiLanguagePreferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ui-language-isolated-')
        self.root = Path(self.temp.name)
        self.override = override_tool_paths(self.root / '软件')
        self.override.__enter__()
        self.store = AppSettingsStore(self.root / '软件/user_data')
        self.windows = []
        ui_i18n.set_ui_language('zh_CN')

    def tearDown(self):
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for window in self.windows:
            with patch.object(window, '_leave_decision', return_value='discard'):
                window.close()
            window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        ui_i18n.set_ui_language('zh_CN')
        self.override.__exit__(None, None, None)
        self.temp.cleanup()

    def wait_for(self, predicate):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail('Settings save did not settle')

    def window(self):
        window = SettingsWindow(store=self.store)
        self.windows.append(window)
        window.show()
        self.wait_for(lambda: not window._busy)
        window.general_navigation.click()
        return window

    def test_legacy_default_and_language_save_preserve_profile_and_portable_parent(self):
        self.store.directory.mkdir(parents=True)
        legacy = {'schema_version': 1, 'revision': 0, 'profile': profile_defaults()}
        legacy['profile']['name'] = '用户昵称 English 日本語'
        self.store.path.write_text(json.dumps(legacy), encoding='utf-8')
        before = self.store.path.read_bytes()
        document = self.store.load()
        self.assertEqual(document['ui_language'], 'zh_CN')
        self.assertEqual(self.store.path.read_bytes(), before)
        self.store.save_general(document['general'], expected_revision=0, ui_language='ja')
        saved = AppSettingsStore(self.store.directory).load()
        self.assertEqual(saved['ui_language'], 'ja')
        self.assertEqual(saved['profile'], legacy['profile'])
        self.assertEqual(saved['general']['project_parent'], '')
        self.assertFalse((self.root / '软件/user_data/projects').exists())

    def test_ui_saves_for_next_start_without_rebuilding_or_changing_current_language(self):
        window = self.window()
        self.assertEqual([window.ui_language_combo.itemText(i) for i in range(3)],
                         ['简体中文', 'English', '日本語'])
        window.ui_language_combo.setCurrentIndex(window.ui_language_combo.findData('en'))
        self.assertTrue(window.general_save_button.isEnabled())
        paths = ApplicationPaths(self.root / '软件')
        with patch('voicepack_backend.app_settings.get_app_paths', return_value=paths), patch.object(
                paths, 'ensure_directory', side_effect=AssertionError('No project writes')) as ensure_directory:
            window.general_save_button.click()
            self.wait_for(lambda: not window._busy)
            ensure_directory.assert_not_called()
        self.assertEqual(ui_i18n.current_ui_language(), 'zh_CN')
        self.assertEqual(window.general_navigation.text(), '常规')
        self.assertIn('下次启动', window.general_status.text())
        self.assertEqual(self.store.load()['ui_language'], 'en')
        self.assertEqual(self.store.load()['general']['project_parent'], '')

    def test_profile_and_path_saves_preserve_selected_ui_language(self):
        document = self.store.load()
        self.store.save_general(document['general'], expected_revision=0, ui_language='en')
        document = self.store.load()
        document['profile']['name'] = '不翻译的昵称'
        self.store.save(document['profile'], expected_revision=document['revision'])
        document = self.store.load()
        target = self.root / '新项目 中文'
        self.store.save_general({'project_parent': str(target)}, expected_revision=document['revision'])
        self.assertEqual(self.store.load()['ui_language'], 'en')

    def test_invalid_or_failed_language_write_keeps_previous_json(self):
        document = self.store.load()
        self.store.save(document['profile'], expected_revision=0)
        document = self.store.load()
        before = self.store.path.read_bytes()
        with self.assertRaises(AppSettingsError):
            self.store.save_general(document['general'], expected_revision=document['revision'], ui_language='jp')
        with patch('voicepack_backend.app_settings.write_json', side_effect=PermissionError('test only')):
            with self.assertRaises(AppSettingsError):
                self.store.save_general(document['general'], expected_revision=document['revision'], ui_language='ja')
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_unrelated_general_fields_survive_language_and_path_saves(self):
        self.store.directory.mkdir(parents=True)
        data = {'schema_version': 1, 'revision': 0, 'profile': profile_defaults(),
                'general': {'project_parent': '', 'preserved_extension': {'keep': True}}}
        self.store.path.write_text(json.dumps(data), encoding='utf-8')
        document = self.store.load()
        self.store.save_general({'project_parent': ''}, expected_revision=0, ui_language='ja')
        document = self.store.load()
        self.assertEqual(document['general']['preserved_extension'], {'keep': True})
        self.store.save_general({'project_parent': str(self.root / '保留扩展字段')},
                                expected_revision=document['revision'])
        self.assertEqual(self.store.load()['general']['preserved_extension'], {'keep': True})


if __name__ == '__main__':
    unittest.main()
