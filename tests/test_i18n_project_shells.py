"""Offline project-shell translations; fixtures never touch personal data."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from voicepack_backend import ui_i18n
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_ui.card_config import CARDS
from voicepack_ui.air_workspace import AirVoicepackWorkspace
from voicepack_ui.create_wizard import CreationWizard
from voicepack_ui.feature_card import FeatureCard
from voicepack_ui.project_card import ProjectCard
from voicepack_ui.project_overview import ProjectOverview
from voicepack_ui.project_store import ProjectStore, RecentProject
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.tool_creation import ToolCreationWizard
from voicepack_ui.settings_window import SettingsWindow


class ProjectShellI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='ui-language-project-')
        self.root = Path(self.temporary.name)
        self.store = ProjectStore(self.root / 'recent.json',
                                  settings_store=AppSettingsStore(self.root / 'user_data'))
        document = self.store.settings_store.load()
        self.store.settings_store.save_general({'project_parent': str(self.root / 'new-projects')},
                                                expected_revision=document['revision'])
        self.old_language = ui_i18n.current_ui_language()
        self.widgets = []

    def tearDown(self):
        ui_i18n.set_ui_language(self.old_language)
        for widget in reversed(self.widgets):
            widget.close()
            widget.deleteLater()
        self.app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temporary.cleanup()

    def own(self, widget):
        self.widgets.append(widget)
        return widget

    def test_home_cards_translate_at_display_time_without_mutating_source(self):
        source = [(card.id, card.title, card.description) for card in CARDS]
        for language, title in (('zh_CN', '项目制作'), ('en', 'Production'), ('ja', 'プロジェクト制作')):
            ui_i18n.set_ui_language(language)
            card = self.own(FeatureCard(CARDS[0], False))
            self.assertEqual(card.accessibleName(), title)
        self.assertEqual(source, [(card.id, card.title, card.description) for card in CARDS])

    def test_both_creation_shells_translate_labels_but_preserve_production_data(self):
        host = self.own(QWidget())
        host.resize(1200, 820)
        for language, next_label in (('zh_CN', '下一步'), ('en', 'Next'), ('ja', '次へ')):
            ui_i18n.set_ui_language(language)
            for cls in (CreationWizard, ToolCreationWizard):
                with self.subTest(language=language, workflow=cls.__name__):
                    wizard = self.own(cls(QPixmap(), self.store, host, False))
                    self.assertEqual(wizard.next_button.text(), next_label)
                    self.assertEqual([wizard.language_input.itemText(i) for i in range(3)], ['zh', 'en', 'jp'])
                    wizard.category = 'air'
                    wizard.name_input.setText('使用者の名前 中文 空格')
                    wizard.parent_input.setText(str(self.root / '项目 空格'))
                    wizard.language_input.setCurrentText('jp')
                    if isinstance(wizard, CreationWizard) and not isinstance(wizard, ToolCreationWizard):
                        wizard.speaker_rows[0][1].setText('用户说话人')
                    draft = wizard._collect_draft()
                    self.assertEqual(draft.name, '使用者の名前 中文 空格')
                    self.assertEqual(draft.language, 'jp')
                    self.assertEqual(draft.category, 'air')
                    self.assertEqual(draft.parent_dir, self.root / '项目 空格')
                    wizard._dirty = False

    def test_recent_card_and_complete_status_preserve_user_name_and_path(self):
        config = {'name': '日本語 中文项目', 'category': 'air', 'language': 'jp',
                  'speakers': [{'id': 'stable-speaker'}], 'project_id': 'stable-project'}
        original = json.dumps(config, ensure_ascii=False)
        for language, category in (('en', 'Air Battle'), ('ja', '空戦')):
            ui_i18n.set_ui_language(language)
            card = self.own(ProjectCard(RecentProject(self.root / '原始目录', config, None, '')))
            self.assertIn(category, card.meta_label.text())
            self.assertIn(config['name'], card.accessibleName())
            self.assertIn(str(self.root / '原始目录'), card.toolTip())
            bar = self.own(ProjectCompletionBar(animate=False))
            bar.set_snapshot(3, 8, unknown=2)
            self.assertNotIn('{', bar.summary_label.text())
            self.assertIn('3/8', bar.summary_label.text())
        self.assertEqual(json.dumps(config, ensure_ascii=False), original)

    def test_creation_and_overview_describe_current_dialogue_support(self):
        ui_i18n.set_ui_language('zh_CN')
        host = self.own(QWidget())
        wizard = self.own(CreationWizard(QPixmap(), self.store, host, False))
        self.assertIn('内置中、日、英台词', wizard.air_button.text())
        self.assertNotIn('后续阶段', wizard.air_button.text())
        language_hint = wizard.pages.widget(2).layout().itemAt(0).widget().text()
        self.assertIn('初始制作语种', language_hint)
        self.assertIn('参考语种独立设置', language_hint)
        self.assertNotIn('共用该语种', language_hint)
        lyrics_hint = wizard.pages.widget(4).layout().itemAt(0).widget().text()
        self.assertIn('已确认槽位', lyrics_hint)
        self.assertNotIn('暂不解析', lyrics_hint)
        self.assertNotIn('待解析', wizard.file_button.text())

        overview = self.own(ProjectOverview(self.store))
        config = {'name': '用户项目', 'category': 'air', 'language': 'jp',
                  'speakers': [{'id': 'speaker-id', 'name': '用户说话人'}],
                  'lyrics': {'status': 'builtin_pending'}}
        original = json.dumps(config, ensure_ascii=False)
        overview.set_project(self.root / 'existing', config)
        self.assertIn('内置中、日、英台词', overview.lyrics_value.text())
        self.assertIn('可复用台词表', overview.lyrics_detail.text())
        self.assertEqual(json.dumps(config, ensure_ascii=False), original)
        config.update(category='land', lyrics={'status': 'pending_parse',
                                              'original_filename': '用户 原表.xlsx'})
        overview.set_project(self.root / 'existing', config)
        self.assertEqual(overview.lyrics_value.text(), '原始台词表已保存')
        self.assertIn('用户 原表.xlsx', overview.lyrics_detail.text())
        self.assertNotIn('正式规范提供后', overview.lyrics_detail.text())

    def test_mapping_save_reports_actual_language_specific_destination(self):
        project = self.root / '中文 项目'
        summary = self.own(QLabel('unchanged'))
        jobs = []
        def run(function, callback, **options):
            jobs.append(options)
            callback(function())
        context = SimpleNamespace(project=project, _active_language='jp',
                                  store={'project_id': 'fixture'}, summary=summary,
                                  _job=run)
        with patch('voicepack_ui.air_workspace.write_mapping_manifest', return_value={'rows': []}) as writer:
            for language in ('zh_CN', 'en', 'ja'):
                ui_i18n.set_ui_language(language)
                AirVoicepackWorkspace.export_mapping(context)
                self.assertIn(str(project / 'air_voicepack/mapping/jp'), summary.text())
            self.assertEqual(writer.call_args.args,
                             ({'project_id': 'fixture'}, project / 'air_voicepack/mapping/jp', 'jp'))
        self.assertTrue(all(options.get('scoped') for options in jobs))
        previous = summary.text()
        with patch('voicepack_ui.air_workspace.write_mapping_manifest', side_effect=OSError('fixture write failed')):
            with self.assertRaisesRegex(OSError, 'fixture write failed'):
                AirVoicepackWorkspace.export_mapping(context)
        self.assertEqual(summary.text(), previous)
        self.assertFalse(project.exists())

    def test_general_caption_distinguishes_location_and_interface_language(self):
        ui_i18n.set_ui_language('zh_CN')
        context = SimpleNamespace(
            _general_changed=lambda *_: None,
            choose_project_parent=lambda: None,
            _error_label=SettingsWindow._error_label,
            reload=lambda: None,
            save_general=lambda: None)
        page = self.own(SettingsWindow._build_general_page(context))
        captions = [label.text() for label in page.findChildren(QLabel)
                    if label.objectName() == 'generalSubtitle']
        self.assertIn('程序全局设置。默认保存位置只影响新项目；界面语言在下次启动时生效。', captions)
        self.assertNotIn('设置只用于之后新建的项目，不改变已有项目或当前打开的项目。', captions)
        self.assertEqual([context.ui_language_combo.itemData(i) for i in range(3)], ['zh_CN', 'en', 'ja'])


if __name__ == '__main__':
    unittest.main()
